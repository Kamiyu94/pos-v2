export const esc = (text) =>
  String(text ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  )
export const money = (minor) => '$' + (minor / 100).toLocaleString('zh-TW')
export const btn = (action, label, style = '', id = '', disabled = false) =>
  `<button type="button" data-action="${action}" data-id="${esc(id)}" class="${style}" ${disabled ? 'disabled' : ''}>${esc(label)}</button>`
export const empty = (msg) => `<div class="empty"><img src="/bowl.svg" alt="">${msg}</div>`
export const total = (rows) => rows.reduce((sum, row) => sum + row.due, 0)
const passwordField = (id, label) => `
  <div class="password-field">
    <label for="${id}">${label}</label>
    <div class="password-control">
      <input id="${id}" name="password" type="password" required maxlength="256" autocomplete="off"
        autocapitalize="none" autocorrect="off" spellcheck="false">
      <button type="button" class="password-toggle" aria-controls="${id}" aria-label="顯示密碼" aria-pressed="false">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          stroke-width="2" stroke-linecap="round" aria-hidden="true">
          <path d="M2 12Q12 -3 22 12Q12 27 2 12Z"/>
          <circle cx="12" cy="12" r="3"/>
          <path class="slash" d="M3 3L21 21"/>
        </svg>
      </button>
    </div>
  </div>`
export const password = passwordField('owner-password', '店主密碼')
export const reason =
  '<label>原因<input required name="reason" maxlength="500" placeholder="簡短說明原因"></label>'
export const suffix =
  '<label>轉帳末 4 或 5 碼<input name="suffix" inputmode="numeric" pattern="[0-9]{4,5}" maxlength="5" required autocomplete="off"></label>'
export const units = [2000, 1000, 500, 200, 100, 50, 10, 5, 1]
export const counts = (available = null) =>
  `<div class="denoms">${units
    .map((n) => {
      const max = available
        ? available.find((r) => r.denomination_minor === 100 * n)?.count || 0
        : 100000
      return `<label>$${n} ×<input type="number" inputmode="numeric" min="0" max="${max}" name="${n}" placeholder="0" ${max ? '' : 'disabled'}></label>`
    })
    .join('')}</div><strong id="subtotal">合計 $0</strong>`
export const quantity = (data) =>
  Object.fromEntries(units.filter((n) => Number(data.get(n))).map((n) => [n * 100, Number(data.get(n))]))
export const active = (o) =>
  !['handed', 'cancelled'].includes(o.status) || o.refund_pending || o.needs_check
const status = {
  queued: '待接單',
  accepted: '已接單',
  started: '製作中',
  completed: '完成',
  ready: '可交餐',
  handed: '已交餐',
  cancelled: '已取消',
}
const extra = (line) =>
  [
    ...line.addons.map((a) => a.name + ' × ' + a.count),
    ...line.sauces.map((s) => s.name + (s.level === 'none' ? '不加' : '加量')),
    line.note,
  ]
    .filter(Boolean)
    .join(' · ')

export function login() {
  return `<form class="login panel stack" id="login"><img src="/bowl.svg" alt=""><h1>門市工作台</h1>
    <label>工作區<select name="username"><option value="owner">收銀台 · 店主</option><option value="worker">廚房 · 出餐人員</option></select></label>
    ${passwordField('login-password', '密碼')}
    <p class="error" role="alert"></p><button type="submit" class="primary">登入</button></form>`
}

function groupedMenu(items, view, expanded, renderGroup) {
  const groups = new Map()
  for (const item of items) {
    // An older offline snapshot can lack category metadata.
    const id = item.category_id || 'legacy'
    if (!groups.has(id))
      groups.set(id, { id, name: item.category_name || '未分類', order: item.category_order ?? Infinity, items: [] })
    groups.get(id).items.push(item)
  }
  return [...groups.values()].sort((a, b) => a.order - b.order).map((group) => {
    const key = view + '-' + group.id
    const sale = view === 'sale'
    const open = expanded.get(key) ?? true
    const count = sale ? new Set(group.items.map((m) => m.product_id || m.sku_id)).size : group.items.length
    return `<details class="menu-group" data-category="${esc(key)}" ${open ? 'open' : ''}>
      <summary><span>${esc(group.name)}</span><small>${count} ${sale ? '種商品' : '個規格'}</small></summary>
      ${renderGroup(group.items)}
    </details>`
  }).join('')
}

function stockGroups(items, view, expanded, renderItem, fallback) {
  return groupedMenu(items, view, expanded, (rows) =>
    `<div class="board">${rows.map(renderItem).join('')}</div>`,
  ) || empty(fallback)
}

function productGrid(items) {
  const products = new Map()
  for (const m of items) {
    const key = m.product_id || m.sku_id
    if (!products.has(key)) products.set(key, [])
    products.get(key).push(m)
  }
  return `<div class="grid">${Array.from(products.values(), (variants) =>
    `<div class="dish"><b>${esc(variants[0].name)}</b><div class="sizes">${variants.map((m) => {
      const price = m.sold_out ? '已售完' : m.price_minor % 100 ? '請確認售價' : money(m.price_minor)
      return `<button type="button" data-action="add" data-id="${m.sku_id}" class="product"
        aria-label="${esc(m.name)} ${esc(m.size)} ${price}" ${m.sold_out || m.price_minor % 100 ? 'disabled' : ''}>
        <span>${esc(m.size)}</span><strong>${price}</strong></button>`
    }).join('')}</div></div>`,
  ).join('')}</div>`
}

function saleMenu(s, expanded) {
  if (!s.menu.length) return empty(s.removed_menu?.length
    ? '目前沒有販售中的餐點。請到「管理菜單」恢復品項。'
    : '沒有可販售的餐點，請到「菜單」匯入 ERP 菜單。')
  return groupedMenu(s.menu, 'sale', expanded, productGrid)
}

export function register(s, cart, expanded) {
  const lines = cart
    .map(
      (
        v,
        i,
      ) => `<div class="line"><div class="row"><b>${i + 1}. ${esc(v.title)}</b><b>${money(v.due)}</b></div>
    <small>${esc(v.detail)}</small><div class="actions">${btn('edit', '客製', '', i)}${btn('copy', '再一份', '', i)}${btn('remove', '移除', '', i)}</div></div>`,
    )
    .join('')
  return `<div class="layout"><section class="stack sale-menu" aria-label="選擇餐點">
    ${saleMenu(s, expanded)}</section>
    <aside class="panel cart"><div class="row"><h2>本次點餐 · ${cart.length} 份</h2>${cart.length ? btn('clear', '清空') : ''}</div>
    <div class="cartlist">${lines || empty('點選左側餐點開始')}</div>
    <div class="row">應收金額 <span class="price">${money(total(cart))}</span></div>
    ${btn('pay', '收款', 'primary', '', !cart.length)}</aside></div>`
}

export function config(s, owner, expanded) {
  return `<section class="stack"><div class="row"><h1>菜單與售完</h1>
    ${owner ? `<div class="actions">${s.menu_version ? btn('manage-menu', '管理菜單') : ''}${btn('import', '匯入 ERP 菜單', 'primary')}</div>` : ''}</div>
    ${stockGroups(s.menu, 'stock', expanded, (m) => `<div class="panel row"><b>${esc(m.name)} · ${esc(m.size)}</b>
      ${btn('stock', m.sold_out ? '恢復供應' : '設為售完', m.sold_out ? 'accent' : '', m.sku_id, !s.shift_id || s.counted)}</div>`,
      s.removed_menu?.length ? '請到「管理菜單 → 已移除」恢復品項。' : '尚未匯入商品')}
    ${
      owner
        ? `<div class="row"><h2>付費加料</h2>${btn('addon', '＋ 新增加料')}</div>
    <div class="board">${s.addons.map((a) => `<div class="panel row">${esc(a.name)} · ${money(a.unit_price_minor)}${btn('retire', '下架', '', a.addon_id)}</div>`).join('')}</div>`
        : ''
    }
    ${owner && s.menu_version ? `<details class="panel advanced">
      <summary>進階設定</summary>
      <div class="row">
        <div><b>測試菜單 · 第 ${s.menu_version} 版</b>
        <p class="muted">${s.shift_id ? '請先完成同步與關帳，才能清除。' : '只有更換 ERP 來源才需清除整份菜單。一般移除請用「管理菜單」。'}</p></div>
        ${btn('clear-menu', '清除測試菜單', 'danger', '', !!s.shift_id)}
      </div></details>` : ''}</section>`
}

export function manageMenu(s, removed, selected, expanded) {
  const items = removed ? s.removed_menu : s.menu
  return `<section class="stack menu-manager">
    <div class="row"><h1>管理菜單</h1>${btn('tab', '完成', '', 'menu')}</div>
    <div class="row">
      <div class="menu-switch">
        <button type="button" data-action="manage-menu" data-id="" aria-pressed="${!removed}">目前販售（${s.menu.length}）</button>
        <button type="button" data-action="manage-menu" data-id="removed" aria-pressed="${removed}">已移除（${s.removed_menu.length}）</button>
      </div>
      <div class="actions">${btn('select-menu', '全選', '', 'all', !items.length)}${btn('select-menu', '取消選取', '', '', !selected.size)}</div>
    </div>
    <p class="muted">${removed ? '恢復後使用 ERP 最新生效的售價，原本的售完標記會保留。' : '勾選要從點餐畫面移除的規格。暫時缺貨請回上一頁設定售完。'}</p>
    ${stockGroups(items, removed ? 'removed' : 'selling', expanded, (m) => `<label class="panel menu-option">
      <input type="checkbox" value="${m.sku_id}" ${selected.has(m.sku_id) ? 'checked' : ''}>
      <span>${esc(m.name)} · ${esc(m.size)}${m.sold_out ? '（售完）' : ''}</span><b>${money(m.price_minor)}</b>
    </label>`, removed ? '目前沒有已移除的品項' : '沒有販售中的餐點，可從「已移除」恢復。')}
    <div class="panel row menu-selection"><b aria-live="polite">已選取 ${selected.size} 項</b>
      ${btn('apply-menu', removed ? '恢復選取項目' : '移除選取項目', removed ? 'primary' : 'danger', '', !selected.size)}
    </div>
  </section>`
}

const lineTitle = (i) => `${i.position}. ${esc(i.name)} · ${esc(i.size)}`

export function remakeForm(o) {
  const choices = o.lines.filter((i) => !i.cancelled).map((i) =>
    `<label class="remake-choice">
      <input type="checkbox" name="items" value="${i.id}">
      <span>${lineTitle(i)}${i.route === 'cashier_drink' ? '（收銀製作）' : ''}
        ${extra(i) ? `<small>${esc(extra(i))}</small>` : ''}</span>
    </label>`,
  )
  return `<fieldset class="remake-options">
    <legend>選擇要補做的餐點（可多選）</legend>
    ${choices.join('')}
  </fieldset>
  <fieldset class="remake-options reasons">
    <legend>補做原因</legend>
    ${['漏做', '製作錯誤', '餐點打翻', '其他'].map((name) =>
      `<label class="remake-choice"><input type="radio" name="reason" value="${name}" required>${name}</label>`,
    ).join('')}
  </fieldset>
  <label><span id="detail-label">補充說明（選填）</span>
    <input name="detail" maxlength="490" placeholder="例如：誤加烏醋，請整碗重做">
  </label>
  <p class="muted">只補做勾選的餐點，沿用原單客製要求，不另收費。</p>`
}

function ticketActions(o, owner, locked) {
  const todo = o.lines.filter((i) => !i.cancelled && i.status !== 'completed')
  const actions = []
  if (!locked && !o.refund_pending && todo.length && active(o)) {
    if (owner) actions.push(btn('complete', '代完成全部', '', o.id))
    else if (todo.every((i) => i.status === 'queued'))
      actions.push(btn('accept', '接單', 'primary', o.id))
    else if (todo.every((i) => i.status === 'accepted'))
      actions.push(btn('start', '開始製作', 'primary', o.id))
    else actions.push(btn('complete', '全部完成', 'primary', o.id))
  }
  if (owner && !locked) {
    if (o.needs_check) actions.push(btn('bankcheck', '核對轉帳', 'accent', o.id))
    if (o.refund_pending)
      actions.push(btn('deliver', '確認退現 ' + money(o.reserved_minor), 'danger', o.id))
    else {
      if (o.status === 'ready') actions.push(btn('handover', '確認交餐', 'primary', o.id))
      if (['ready', 'handed'].includes(o.status)) actions.push(btn('remake', '補做', '', o.id))
      if (o.status !== 'cancelled' && !o.remake_reason)
        actions.push(btn('refund', '取消／退款', '', o.id))
    }
  }
  return actions.length ? `<div class="actions">${actions.join('')}</div>` : ''
}

function ticket(o, owner, locked) {
  return `<article class="ticket stack ${o.status}"><div class="row"><strong class="number">#${esc(o.number)}</strong>
    <small>${new Date(o.at).toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', hour12: false })}</small>
    <span class="tag status">${o.refund_pending ? '待退現' : status[o.status]}</span></div>
    ${o.remake_reason ? `<div class="note">補做 · ${esc(o.remake_reason)}</div>` : ''}
    <div>${o.lines
      .map(
        (i) => `<div class="line"><div class="row"><b>${i.remake ? '<span class="remake-tag">補做</span> ' : ''}${lineTitle(i)}</b>
        ${i.cancelled ? '<span class="error">已取消</span>' : !owner && !o.refund_pending && i.status === 'started' ? btn('finish', '完成', '', o.id + ':' + i.id) : `<small>${status[i.status]}</small>`}</div>
        ${extra(i) ? `<div class="note">${esc(extra(i))}</div>` : ''}</div>`,
      )
      .join('')}</div>
    ${owner ? `<div class="row muted"><span>${o.method === 'cash' ? '現金' : '轉帳 · ' + esc(o.bank_suffix)} ${o.refunded_minor ? '已退 ' + money(o.refunded_minor) : ''}</span><b>${money(o.received_minor - o.refunded_minor)}</b></div>` : ''}
    ${ticketActions(o, owner, locked)}</article>`
}

export function board(s, owner) {
  const orders = s.orders.filter(active)
  return `<section class="stack"><div class="row"><h1>${owner ? '出餐進度' : '廚房出餐'} · ${orders.length}</h1>
    ${btn('history', '出餐記錄')}</div>
    ${orders.length ? `<div class="board">${orders.map((o) => ticket(o, owner, s.counted)).join('')}</div>` : empty('沒有待處理的訂單')}</section>`
}

const time = (at) => new Date(at).toLocaleTimeString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false })

function remakeHistory(o) {
  if (!o.remakes.length) return ''
  const lines = new Map(o.lines.map((i) => [i.id, i]))
  return o.remakes.map((r, n) => `<div class="remake-entry">
    <b>第 ${n + 1} 次補做 · ${time(r.at)}</b>
    <p>${esc(r.reason)}</p>
    ${r.item_ids.map((id) => lines.get(id)).filter(Boolean).map((i) =>
      `<p>${lineTitle(i)}${extra(i) ? ' · ' + esc(extra(i)) : ''}</p>`,
    ).join('')}
    <small>${r.completed_at ? '補做完成 ' + time(r.completed_at) : '補做中'}</small>
  </div>`).join('')
}

function recordCard(o, owner, live) {
  const handed = o.handovers.map(time).join('、')
  const amounts = `<div class="row summary">
    <span>${o.method === 'cash' ? '現金' : o.bank_suffix ? '轉帳 · ' + esc(o.bank_suffix) : '轉帳'} ${money(o.received_minor)}
      ${o.needs_check ? '<b class="error">待核對</b>' : ''}
      ${o.refunded_minor ? ' · 已退現 ' + money(o.refunded_minor) : ''}
      ${o.reserved_minor ? ' · 待退現 ' + money(o.reserved_minor) : ''}</span>
    <b>淨額 ${money(o.received_minor - o.refunded_minor - o.reserved_minor)}</b>
  </div>`
  const current = live.get(o.id)
  return `<article class="ticket record ${o.status}">
    <div class="row"><b>第 ${o.shiftNumber} 班</b><strong class="number">#${esc(o.number)}</strong>
      <small>下單 ${time(o.at)}</small><span class="tag">${status[o.status]}</span></div>
    ${o.lines.map(i => `<div class="record-line">
      <div class="row"><b>${lineTitle(i)} ${i.cancelled ? '（已取消）' : ''}</b>
      ${money(i.due_minor)}</div>
      ${extra(i) ? `<p class="note">${esc(extra(i))}</p>` : ''}
      <small>${i.completions?.map(t => (t.cashier && i.route === 'kitchen' ? '代完成 ' : '完成 ') + time(t.at)).join('、') || (i.cancelled ? '未完成即取消' : status[i.status])}</small>
    </div>`).join('')}
    ${remakeHistory(o)}
    ${handed ? `<p>交餐 ${handed}</p>` : ''}
    ${(o.refunds || []).map(r => `<p class="error">退款 ${money(r.amount_minor)} · ${r.reason ? esc(r.reason) + ' · ' : ''}${r.delivered_at ? time(r.delivered_at) + ' 已退現' : '待退現'}</p>`).join('')}
    ${amounts}
    ${owner && current && current.revision === o.revision ? ticketActions(current, true, false) : ''}</article>`
}

export function recordList(data, filter, owner, state, offline) {
  const live = new Map((offline || state.counted ? [] : state.orders).map(o => [o.id, o]))
  const orders = data.shifts.filter(s => !filter.shift || s.id === filter.shift).reverse()
    .flatMap(s => s.orders.map(o => ({ ...o, shiftNumber: s.number })))
  const query = filter.query.trim().replace(/^#/, '')
  const rows = orders.filter(o => {
    const match = !query || o.number.includes(query) ||
      o.lines.some(i => (i.name + i.size + i.note).includes(query)) ||
      (owner && o.bank_suffix?.includes(query))
    if (!match) return false
    switch (filter.kind) {
      case 'open': return !['handed', 'cancelled'].includes(o.status)
      case 'handed': return o.status === 'handed'
      case 'cancelled': return o.lines.some(i => i.cancelled)
      case 'check': return o.needs_check || o.refund_pending
      case 'remake': return o.remakes.length > 0
      default: return true
    }
  })
  return `<p class="muted">顯示 ${rows.length} / ${orders.length} 筆 · 新單在前</p>
    <div class="board">${rows.map(o => recordCard(o, owner, live)).join('') || empty(orders.length ? '沒有符合條件的訂單' : '所選日期或班次沒有訂單')}</div>`
}

export function records(data, filter, owner, state, offline) {
  const shifts = data.shifts.filter(s => !filter.shift || s.id === filter.shift)
  const orders = shifts.flatMap(s => s.orders)
  const amount = key => money(shifts.reduce((sum, s) => sum + s.totals[key], 0))
  const options = [['all','全部訂單'], ['open','未交餐'], ['handed','已交餐'], ['cancelled','有取消品項'], ['remake','有補做'], ['check','待核對或退現']]
  const handed = orders.filter(o => o.status === 'handed').length
  const cancelled = orders.filter(o => o.status === 'cancelled').length
  return `<section class="stack">
    <div class="row"><h1>出餐記錄</h1>${btn('history', '返回進行中')}</div>
    ${offline ? '<p class="error">目前離線，顯示上次查詢結果。請等連線恢復、待傳單同步完成後再對帳。</p>' : ''}
    <div class="record-filter">
      <label>營業日<input type="date" id="record-day" value="${data.business_date}" max="${state.today}"></label>
      ${btn('today', '今天')}
      <label>班次<select id="record-shift"><option value="">全部班次</option>${data.shifts.map(s =>
        `<option value="${s.id}" ${s.id === filter.shift ? 'selected' : ''}>第 ${s.number} 班 · ${s.closed ? '已關帳' : '營業中'}</option>`).join('')}
      </select></label></div>
    <div class="panel record-summary">
      <div class="row"><b>${filter.shift ? '本班' : '全日'}共 ${orders.length} 筆　已交餐 ${handed}　未交餐 ${orders.length - handed - cancelled}　已取消 ${cancelled}</b>
        <strong class="price">營業淨額 ${amount('revenue')}</strong></div>
      <p>現金淨收 ${amount('cash')}　銀行轉帳 ${amount('bank')}　已退現 ${amount('refund')}　待退現 ${amount('pending')}</p>
      <small>合計只計入所選日期和班次已同步的訂單。營業淨額扣除核准退款，現金淨收扣除已退現款，不含開班零用金。</small>
    </div>
    <div class="record-filter">
      <input type="search" aria-label="搜尋出餐記錄" id="record-query" value="${esc(filter.query)}" placeholder="單號、餐點、備註${owner ? '或轉帳末碼' : ''}">
      <select id="record-kind" aria-label="篩選訂單">${options.map(([id,name]) => `<option value="${id}" ${id === filter.kind ? 'selected' : ''}>${name}</option>`).join('')}</select>
    </div>
    <div class="stack" id="record-list">${recordList(data, filter, owner, state, offline)}</div>
  </section>`
}

export function queueList(rows) {
  const explanations = {
    MENU_CHANGED: '菜單已更新，請核對收款時的品項和原價。',
    SOLD_OUT: '餐點已售完，請確認實際供餐與收款。',
    IDEMPOTENCY_CONFLICT: '命令編號與主機紀錄衝突，請下載原單交由維護人員對帳。勿再收款。',
    ACK_MISMATCH: '主機回覆與原單不符，請下載原單核對。',
    ORDER_ALREADY_PAID: '此單號已付款，請下載原單核對。',
  }
  return `<section class="stack"><div class="row"><h1>同步清單</h1>${btn('tab', '回到點餐', '', 'sale')}</div>
  ${rows?.length ? '<p>收款已保存在此平板。連線後依序補傳，請勿重複收款或清除資料。</p>' : ''}${
    rows
      ?.map(
        ({ seq, body, created, status, snapshot, error }) => `<article class="panel stack">
    <div class="row"><h2>${esc(new Date(created).toLocaleTimeString('zh-TW'))} · ${body.method === 'cash' ? '現金' : '轉帳'} ${money(body.expected_minor)}</h2>
    <strong class="${error ? 'error' : ''}">${status === 'pending' ? '等待補傳' : '待人工處理'}</strong></div>
    <p>${snapshot.map((i) => esc(i.title) + ' ' + esc(i.detail) + ' ' + money(i.due_minor)).join('、') || '舊版待核對訂單'}</p>
    <small>訂單 ${esc(body.order_id)} · ${esc(new Date(created).toLocaleDateString('zh-TW'))}</small>
    ${error ? `<p class="error">${esc(explanations[error] || '請下載原單交由維護人員核對。')}（${esc(error)}）</p>` : ''}
    <div class="actions">${['MENU_CHANGED', 'SOLD_OUT'].includes(error) ? btn('review', '店主核對原價', 'accent', seq) : ''}
    ${error ? btn('retry', '重送原單', '', seq) : ''}${btn('save', '下載原單', '', seq)}</div></article>`,
      )
      .join('') || empty(rows ? '已全部同步' : '無法讀取本機訂單')
  }</section>`
}
export function reports(rows) {
  const days = new Map()
  for (const row of rows) {
    if (!days.has(row.business_date)) days.set(row.business_date, [])
    days.get(row.business_date).push(row)
  }
  return `<section class="stack"><div class="row"><h1>每日報表</h1>${btn('receipt', '匯入 ERP 簽章回條')}</div>
  <p class="muted">僅列已關帳班次，金額已扣除退款。</p>${
    [...days]
      .map(([date, shifts]) => {
        const sum = (k) => shifts.reduce((n, s) => n + s[k], 0)
        return `<article class="panel stack"><div class="row"><h2>${esc(date)} · ${sum('sales')} 筆</h2><b class="price">${money(sum('revenue'))}</b></div>
    <p>現金淨收 ${money(sum('cash'))}　銀行轉帳 ${money(sum('bank'))}　已退現 ${money(sum('refund'))}</p>
    ${shifts
      .map(
        (s, i) => `<div class="row summary"><div><b>第 ${shifts.length - i} 班　${money(s.revenue)}</b>
    <p class="${s.difference_minor ? 'error' : ''}">${s.status === 'normal' ? '正常關帳' : '例外關帳'} · 差額 ${money(s.difference_minor)}</p>
    <small>${s.financial_state ? 'ERP 帳務 ' + esc(s.financial_state) + ' · 庫存 ' + esc(s.inventory_state) : '未收到 ERP 回條'}</small></div>
    ${btn('export', '下載關帳 ZIP', '', s.id)}</div>`,
      )
      .join('')}</article>`
      })
      .join('') || empty('尚無已關帳班次')
  }</section>`
}
