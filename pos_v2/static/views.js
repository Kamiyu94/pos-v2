export const esc = (text) =>
  String(text ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  )
export const money = (minor) => (minor < 0 ? '−$' : '$') + (Math.abs(minor) / 100).toLocaleString('zh-TW')
export const btn = (action, label, style = '', id = '', disabled = false) =>
  `<button type="button" data-action="${action}" data-id="${esc(id)}" class="${style}" ${disabled ? 'disabled' : ''}>${esc(label)}</button>`
export const empty = (msg) => `<div class="empty"><img src="/bowl.svg" alt="">${msg}</div>`
export const total = (rows) => rows.reduce((sum, row) => sum + row.due, 0)
export const passwordField = (id, label, name = 'password') => `
  <div class="password-field">
    <label for="${id}">${label}</label>
    <div class="password-control">
      <input id="${id}" name="${name}" type="password" required maxlength="256" autocomplete="off"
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
  '<label>店家銀行明細末 4 或 5 碼<input name="suffix" inputmode="numeric" pattern="[0-9]{4,5}" maxlength="5" required autocomplete="off"></label>'
export const sauceLabels = { normal: '正常', none: '不加', less: '少量', extra: '加量' }
export const difference = (delta) =>
  delta === 0 ? '帳實相符 $0' : (delta < 0 ? '現金短少 ' : '現金溢收 ') + money(Math.abs(delta))
export const bankDifference = (delta) =>
  delta == null ? '待核對' : delta === 0 ? '銀行相符 $0' : (delta < 0 ? '銀行短少 ' : '銀行溢收 ') + money(Math.abs(delta))

export function bankSummary(bank) {
  if (!bank) return '<p>舊版關帳檔未記錄銀行實收與差額</p>'
  return `<div class="stack"><p>銀行轉帳 ${bank.transfer_count} 筆　應入帳總額 ${money(bank.expected_minor)}</p>
    ${bank.actual_minor == null ? '<b>尚未輸入銀行實際入帳金額</b>' :
      `<p>銀行實際入帳 ${money(bank.actual_minor)}　<b class="${bank.difference_minor ? 'error' : ''}">${bankDifference(bank.difference_minor)}</b></p>`}
    ${bank.reason ? `<p class="error">銀行差額核准原因　${esc(bank.reason)}</p>` : ''}
  </div>`
}
export const units = [2000, 1000, 500, 200, 100, 50, 10, 5, 1]
export const counts = (available = null, retained = [], exchanged = false) =>
  `<div class="denoms">${units
    .map((n) => {
      const prior = retained.find(r => r.denomination_minor === 100 * n)?.count || 0
      const max = available
        ? available.find((r) => r.denomination_minor === 100 * n)?.count || 0
        : 100000
      return `<label>$${n} ×<input type="number" inputmode="numeric" min="0" max="${max}" name="${n}" value="${prior || ''}" placeholder="0" ${max ? '' : 'disabled'}>
        ${retained.length ? `<small>前班留存 ${prior}</small>` : ''}
        ${available ? `<small>${exchanged ? '換後' : '實盤'} ${max} · 應取出數量 <b data-withdraw="${n}">${max}</b><br><span data-subtotal="${n}"></span></small>` : ''}</label>`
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
  ready: '可出餐',
  kitchen_ready: '餐點已完成',
  handed: '已出餐',
  cancelled: '已取消',
}
const progressLabel = (line) =>
  line.route === 'cashier_drink' && line.status !== 'completed' ? '待製作飲品' : status[line.status]
const orderLabel = (o) => {
  if (o.needs_check && o.status === 'ready') return '餐點已好 · 待核對'
  const pending = o.lines.filter((i) => !i.cancelled && i.status !== 'completed')
  return pending.length && pending.every((i) => i.route === 'cashier_drink')
    ? '待製作飲品' : status[o.status]
}
export const extra = (line) =>
  [
    ...(line.ingredients || []).map((i) => i.name + sauceLabels[i.level]),
    ...line.addons.map((a) => a.name + ' × ' + a.count),
    ...line.sauces.map((s) => s.name + sauceLabels[s.level]),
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

function categories(items) {
  const groups = new Map()
  for (const item of items) {
    // An older offline snapshot can lack category metadata.
    const id = item.category_id || 'legacy'
    if (!groups.has(id))
      groups.set(id, { id, name: item.category_name || '未分類', order: item.category_order ?? Infinity, items: [] })
    groups.get(id).items.push(item)
  }
  return [...groups.values()].sort((a, b) => a.order - b.order)
}

function groupedMenu(items, view, expanded, renderGroup) {
  return categories(items).map((group) => {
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

function products(items) {
  const products = new Map()
  for (const m of items) {
    const key = m.product_id || m.sku_id
    if (!products.has(key)) products.set(key, [])
    products.get(key).push(m)
  }
  return products
}

function productGrid(items) {
  return `<div class="grid">${Array.from(products(items).values(), (variants) =>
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
    ${owner ? `<div class="actions">${s.menu_version ? btn('manage-menu', '管理菜單') + btn('ingredient-policy', '免費加量設定') : ''}${btn('import', '匯入 ERP 菜單', 'primary')}</div>` : ''}</div>
    ${stockGroups(s.menu, 'stock', expanded, (m) => `<div class="panel row"><b>${esc(m.name)} · ${esc(m.size)}</b>
      ${btn('stock', m.sold_out ? '恢復供應' : '設為售完', m.sold_out ? 'accent' : '', m.sku_id, !s.shift_id || s.counted)}</div>`,
      s.removed_menu?.length ? '請到「管理菜單 → 已移除」恢復品項。' : '尚未匯入商品')}
    ${
      owner
        ? `<div class="row"><h2>付費加料</h2>${btn('addon', '＋ 新增加料')}</div>
    <div class="board">${[...s.addons, ...(s.inactive_addons || [])].map((a) =>
      `<div class="panel stack addon"><b>${esc(a.name)} · ${money(a.unit_price_minor)}${a.active ? '' : '（已停用）'}</b>
        <small>${a.sku_ids ? '指定 ' + a.sku_ids.length + ' 種餐點規格' : '全部餐點（不含飲品）'}</small>
        <div class="actions">${btn('edit-addon', '編輯', '', a.addon_id)}
        ${btn('toggle-addon', a.active ? '停用' : '啟用', '', a.addon_id)}</div></div>`).join('')}</div>`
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

export function orderTree(menu) {
  return categories(menu).map((group) => ({
    name: group.name,
    children: Array.from(products(group.items).values(), (variants) => ({
      name: variants[0].name,
      children: variants.map((m) => ({ name: m.size, sku: m.sku_id })),
    })),
  }))
}

export function orderPane(path, rows, reset) {
  if (reset) return `<p>確認後將取消所有分類、商品和規格的自訂排序，改用最新 ERP 菜單順序。已移除和售完的設定不變。</p>
    <button type="button" data-sort="reset">繼續編輯</button>`
  const level = path.length
  const labels = ['分類', '商品', '規格']
  return `<div class="row">
      ${level ? `<button type="button" data-sort="back">‹ 返回${labels[level - 1]}</button>` : '<b>分類順序</b>'}
      ${level ? `<b>${path.map((p) => esc(p.name)).join(' ／ ')}</b>` : '<button type="button" data-sort="reset">恢復預設排序</button>'}
    </div>
    <p class="muted">拖曳左側把手或按 ↑ ↓ 調整${labels[level]}順序。儲存時會一起套用三層變更。</p>
    <ol class="sort-list" aria-label="${labels[level]}順序">${rows.map((row, i) => `
      <li data-index="${i}">
        <span class="sort-grip" aria-hidden="true">☰</span>
        <b>${esc(row.name)}</b>
        <button type="button" data-sort="up" aria-label="上移${esc(row.name)}" ${i === 0 ? 'disabled' : ''}>↑</button>
        <button type="button" data-sort="down" aria-label="下移${esc(row.name)}" ${i === rows.length - 1 ? 'disabled' : ''}>↓</button>
        ${row.children ? `<button type="button" data-sort="open" aria-label="${esc(row.name)}的${labels[level+1]}順序">${labels[level+1]} ›</button>` : ''}
      </li>`).join('')}</ol>`
}

export function manageMenu(s, removed, selected, expanded) {
  const items = removed ? s.removed_menu : s.menu
  return `<section class="stack menu-manager">
    <div class="row"><h1>管理菜單</h1><div class="actions">
      ${btn('sort-menu', '自訂排序', '', '', !s.menu.length)}${btn('tab', '完成', '', 'menu')}</div></div>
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
    ${['漏做', '製作錯誤', '其他'].map((name) =>
      `<label class="remake-choice"><input type="radio" name="reason" value="${name}" required>${name}</label>`,
    ).join('')}
  </fieldset>
  <label><span id="detail-label">補充說明（選填）</span>
    <input name="detail" maxlength="490" placeholder="例如：誤加烏醋，請整碗重做">
  </label>
  <p class="muted">只補做勾選的餐點，沿用原單客製要求，不另收費。</p>`
}

function ticketActions(o, owner, locked, kitchen) {
  const todo = o.lines.filter((i) => !i.cancelled && i.status !== 'completed')
  const actions = []
  if (!locked && !o.refund_pending && todo.length && active(o)) {
    if (owner) {
      if (todo.some((i) => i.route === 'cashier_drink'))
        actions.push(btn('complete_drinks', '飲品完成', 'primary', o.id))
      if (kitchen !== 'online' && todo.some((i) => i.route === 'kitchen'))
        actions.push(`<details class="emergency"><summary>店主應急</summary>${btn('kitchen_fallback', '廚房離線代完成', 'fallback', o.id)}</details>`)
    } else if (todo.every((i) => i.status === 'queued'))
      actions.push(btn('accept', '接單', 'primary', o.id))
    else if (todo.every((i) => i.status === 'accepted'))
      actions.push(btn('start', '開始製作', 'primary', o.id))
    else actions.push(btn('complete', '全部完成', 'primary', o.id))
  }
  if (owner && !locked) {
    if (o.needs_check) actions.push(btn('bankcheck', '核對轉帳', 'accent', o.id))
    if (o.can_resolve && o.needs_check)
      actions.push(`<details class="bank-exception"><summary>未入帳處理</summary>
        ${btn('switch-cash', '改付現金', '', o.id)}${btn('void-bank', '取消未入帳訂單', 'danger', o.id)}</details>`)
    if (o.refund_pending)
      actions.push(btn('deliver', '確認退現 ' + money(o.reserved_minor), 'danger', o.id))
    else {
      if (o.status === 'ready') actions.push(btn('handover', '確認出餐', 'primary', o.id))
      if (!o.needs_check && ['ready', 'handed'].includes(o.status)) actions.push(btn('remake', '補做', '', o.id))
      if (!o.needs_check && o.status !== 'cancelled' && !o.remake_reason)
        actions.push(btn('refund', '取消／退款', '', o.id))
    }
  }
  return actions.length ? `<div class="actions">${actions.join('')}</div>` : ''
}

function recipe(i) {
  if (i.route !== 'kitchen' || i.cancelled) return ''
  if (!i.recipe) return '<small>原始配方未記錄</small>'
  const groups = [['ingredients','基本配料'],['sauces','基本醬料']].map(([kind,label]) =>
    `<details class="recipe" data-fold="${i.id}-${kind}"><summary>${label}（${i.recipe[kind].length}）</summary>
    <p>${i.recipe[kind].map(esc).join('、') || '無'}</p></details>`).join('')
  return `<div class="recipe-pair">${groups}</div>`
}

function ticket(o, owner, locked, kitchen) {
  return `<article class="ticket stack ${o.status}" data-revision="${o.revision}"><div class="row"><strong class="number">#${esc(o.number)}</strong>
    ${o.remake ? `<b class="remake-tag">第 ${o.remake_number} 次補做 · ${time(o.remake.at)}</b>` : `<small>${time(o.at)}</small>`}
    <span class="tag status">${o.refund_pending ? '待退現' : orderLabel(o)}</span></div>
    ${o.remake ? `<div class="remake-entry"><b>補做 · ${esc(o.remake.reason)}</b><small>原始下單時間　${time(o.at)}</small>
      ${o.remake.completed_at ? `<b>補做完成 ${time(o.remake.completed_at)} · 待出餐</b>` : ''}</div>` : ''}
    <div>${o.lines
      .map(
        (i) => `<div class="line"><div class="row"><b>${i.remake ? '<span class="remake-tag">補做</span> ' : ''}${lineTitle(i)}</b>
        ${i.cancelled ? '<span class="error">已取消</span>' : !owner && !o.refund_pending && i.status === 'started' ? btn('finish', '完成', '', o.id + ':' + i.id) : `<small>${progressLabel(i)}</small>`}</div>
        ${extra(i) ? `<div class="note">${esc(extra(i))}</div>` : ''}
        ${owner ? '' : recipe(i)}</div>`,
      )
      .join('')}</div>
    ${o.needs_check ? '<b class="error">轉帳待核對</b>' : !owner && o.needs_check === false ? '<b>轉帳已核對</b>' : ''}
    ${owner ? `<div class="row muted"><span>${o.method === 'cash' ? '現金' : o.needs_check ? '應入帳' : '轉帳已核對 · ' + esc(o.bank_suffix)} ${o.refunded_minor ? '已退 ' + money(o.refunded_minor) : ''}</span><b>${money(o.needs_check ? o.due_minor : o.received_minor - o.refunded_minor)}</b></div>` : ''}
    ${o.transfer_action === 'cash' ? '<b>轉帳改付現金 · 已收款</b>' : ''}
    ${ticketActions(o, owner, locked, kitchen)}</article>`
}

export function pendingReturns(s, offline) {
  return (s.pending_cross || []).map(r => `<section class="panel stack cross-pending">
    <div class="row"><b>本班跨班退款 · 待退現 ${money(r.amount_minor)}</b>
      ${btn('deliver-cross', '確認退現 ' + money(r.amount_minor), 'danger', r.refund_id, offline)}</div>
    <p>原單 ${r.original_day} 第 ${r.original_number} 班 #${esc(r.number)}　${esc(r.items.join('、'))}</p>
    <small>${esc(r.reason)} · 請先確認顧客是否已收到現金，避免重複交付。</small>
  </section>`).join('')
}

export function board(s, owner, offline) {
  const orders = s.orders.filter(active)
  return `<section class="stack"><div class="row"><h1>${owner ? '出餐進度' : '廚房出餐'} · ${orders.length}</h1>
    ${btn('history', '出餐記錄')}</div>
    ${owner ? `<div role="status" class="kitchen-link ${!offline && s.kitchen_status === 'online' ? 'connected' : ''}">${offline ? '收銀離線 · 無法確認廚房' : s.kitchen_status === 'online' ? '廚房連線中' : s.kitchen_status === 'offline' ? '廚房未回應 · 請先聯絡廚房，確認平板是否斷線或在背景' : '尚未收到廚房連線訊號 · 請確認廚房平板已開啟'}</div>` : ''}
    ${pendingReturns(s, offline)}
    ${orders.length ? `<div class="board">${orders.map((o) => ticket(o, owner, s.counted || offline, s.kitchen_status)).join('')}</div>` : s.pending_cross?.length ? '' : empty('沒有待處理的訂單')}</section>`
}

const time = (at) => new Date(at).toLocaleTimeString('zh-TW', { timeZone: 'Asia/Taipei', hour12: false })

function remakeTimes(r) {
  return `<p>發起補做時間　${time(r.at)}</p>
    <p>補做完成時間　${r.completed_at ? time(r.completed_at) + '（已完成）' : '進行中'}</p>
    <p>補做後出餐時間　${r.handed_at ? time(r.handed_at) : r.completed_at ? '待出餐' : '尚未完成'}</p>`
}

function remakeHistory(o) {
  if (!o.remakes.length) return ''
  const lines = new Map(o.lines.map((i) => [i.id, i]))
  return o.remakes.map((r, n) => `<div class="remake-entry">
    <b>第 ${n + 1} 次補做</b>
    <p>${esc(r.reason)}</p>
    ${r.item_ids.map((id) => lines.get(id)).filter(Boolean).map((i) =>
      `<p>${lineTitle(i)}${extra(i) ? ' · ' + esc(extra(i)) : ''}</p>`,
    ).join('')}
    ${remakeTimes(r)}
  </div>`).join('')
}

export function refundableLines(o) {
  const later = o.later_refunds || []
  if (later.some(r => !r.delivered_at)) return []
  const returned = new Set(later.flatMap(r => r.item_ids))
  return o.lines.filter(i => !i.cancelled && !returned.has(i.id))
}

function resolutionNote(r) {
  if (!r) return ''
  return `<div class="count-audit"><b>${r.action === 'cash' ? '轉帳改付現金' : '未入帳撤單 · 未收款、未退款'}</b>
    <p>店主核准 · ${time(r.at)} · ${esc(r.reason)}</p>
    ${r.action === 'cash' ? '收現 ' + money(r.tendered_minor) + ' · 找零 ' + money(r.change_minor) : '已製作的餐點請另核對耗料。'}</div>`
}

function recordCard(o, owner, live, allowReturn, kitchen) {
  const handed = o.original_handed_at
  const amounts = `<div class="row summary">
    <span>${o.method === 'cash' ? '現金' : o.bank_suffix ? '轉帳 · ' + esc(o.bank_suffix) : '轉帳'} ${money(o.received_minor)}
      ${o.needs_check ? `<b class="error">待核對 · 應入帳 ${money(o.due_minor)}</b>` : ''}
      ${o.refunded_minor ? ' · 已退現 ' + money(o.refunded_minor) : ''}
      ${o.reserved_minor ? ' · 待退現 ' + money(o.reserved_minor) : ''}</span>
    <b>${o.later_refunds ? '原班' : ''}淨額 ${money(o.received_minor - o.refunded_minor - o.reserved_minor)}</b>
  </div>`
  const current = live.get(o.id)
  return `<article class="ticket record ${o.status}">
    <div class="row"><b>第 ${o.shiftNumber} 班</b><strong class="number">#${esc(o.number)}</strong>
      <small>原始下單 ${time(o.at)}</small><span class="tag">${orderLabel(o)}</span></div>
    ${o.lines.map(i => `<div class="record-line">
      <div class="row"><b>${lineTitle(i)} ${i.cancelled ? '（已取消）' : ''}</b>
      ${money(i.due_minor)}</div>
      ${extra(i) ? `<p class="note">${esc(extra(i))}</p>` : ''}
      <small>${i.completions?.map(t => (t.round ? '第 ' + t.round + ' 次補做' : '原製作') + (t.cashier && i.route === 'kitchen' ? '店主代完成 ' : '完成 ') + time(t.at) + (t.reason ? ' · ' + esc(t.reason) : '')).join('、') || (i.cancelled ? '未完成即取消' : progressLabel(i))}</small>
    </div>`).join('')}
    <p>原始出餐時間　${handed ? time(handed) : '無出餐紀錄'}</p>
    ${remakeHistory(o)}
    ${(o.refunds || []).map(r => `<p class="error">退款 ${money(r.amount_minor)} · ${r.reason ? esc(r.reason) + ' · ' : ''}${r.delivered_at ? time(r.delivered_at) + ' 已退現' : '待退現'}</p>`).join('')}
    ${amounts}
    ${owner ? resolutionNote(o.resolution) : o.transfer_action === 'cancel' ? '<b>未入帳撤單</b>' : o.transfer_action === 'cash' ? '<b>轉帳改付現金</b>' : ''}
    ${(o.later_refunds || []).map(r => `<div class="record-line">
      <b>跨班退款 ${money(r.amount_minor)} · ${r.day} 第 ${r.shift} 班</b>
      <p>${o.lines.filter(i => r.item_ids.includes(i.id)).map(lineTitle).join('、')}</p>
      <small>${r.reason ? esc(r.reason) + ' · ' : ''}${r.delivered_at ? time(r.delivered_at) + ' 已退現' : '待退現'}，原班金額不變</small>
    </div>`).join('')}
    ${allowReturn && o.closed && refundableLines(o).length ? btn('refund-cross', '跨班退款', '', o.id) : ''}
    ${owner && current && current.revision === o.revision ? ticketActions(current, true, false, kitchen) : ''}</article>`
}

export function recordList(data, filter, owner, state, offline) {
  const live = new Map((offline || state.counted ? [] : state.orders).map(o => [o.id, o]))
  const orders = data.shifts.filter(s => !filter.shift || s.id === filter.shift).reverse()
    .flatMap(s => s.orders.map(o => ({ ...o, shiftNumber: s.number, closed: s.closed })))
  const allowReturn = owner && state.shift_id && !state.counted && !offline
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
      case 'check': return o.needs_check || o.refund_pending || o.later_refunds?.some(r => !r.delivered_at)
      case 'remake': return o.remakes.length > 0
      default: return true
    }
  })
  return `<p class="muted">顯示 ${rows.length} / ${orders.length} 筆 · 新單在前</p>
    <div class="board">${rows.map(o => recordCard(o, owner, live, allowReturn, state.kitchen_status)).join('') || empty(orders.length ? '沒有符合條件的訂單' : '所選日期或班次沒有訂單')}</div>`
}

export function records(data, filter, owner, state, offline) {
  const shifts = data.shifts.filter(s => !filter.shift || s.id === filter.shift)
  const orders = shifts.flatMap(s => s.orders)
  const amount = key => money(shifts.reduce((sum, s) => sum + s.totals[key], 0))
  const options = [['all','全部訂單'], ['open','未出餐'], ['handed','已出餐'], ['cancelled','有取消品項'], ['remake','有補做'], ['check','待核對或退現']]
  const handed = orders.filter(o => o.status === 'handed').length
  const cancelled = orders.filter(o => o.status === 'cancelled').length
  return `<section class="stack">
    <div class="row"><h1>出餐記錄</h1>${btn('history', '返回進行中')}</div>
    ${offline ? '<p class="error">目前離線，顯示上次查詢結果。請等連線恢復、待傳單同步完成後再對帳。</p>' : ''}
    <div class="record-filter">
      <label>營業日<input type="date" id="record-day" value="${data.business_date}" max="${state.today}"></label>
      ${btn('today', '今天')}
      ${state.shift_day && state.shift_day !== state.today ? btn('active-day', '本班營業日') : ''}
      <label>班次<select id="record-shift"><option value="">全部班次</option>${data.shifts.map(s =>
        `<option value="${s.id}" ${s.id === filter.shift ? 'selected' : ''}>第 ${s.number} 班 · ${s.closed ? '已關帳' : '營業中'}</option>`).join('')}
      </select></label></div>
    ${pendingReturns(state, offline)}
    <div class="panel record-summary">
      <div class="row"><b>${filter.shift ? '本班' : '全日'}共 ${orders.length} 筆　已出餐 ${handed}　未出餐 ${orders.length - handed - cancelled}　已取消 ${cancelled}</b>
        <strong class="price">營業淨額 ${amount('revenue')}</strong></div>
      <p>現金淨收 ${amount('cash')}　銀行轉帳 ${amount('bank')}　已退現 ${amount('refund')}　待退現 ${amount('pending')}</p>
      <small>合計只計入所選日期和班次已同步的訂單。營業淨額扣除核准退款，現金淨收扣除已退現款，不含開班零用金。</small>
      ${shifts.map(s => (s.cross_refunds || []).map(r => `<p class="record-line">
        第 ${s.number} 班跨班退款 ${money(r.amount_minor)} · ${r.delivered_at ? '已退現' : '待退現'}
        <br>原單 ${r.original_day} 第 ${r.original_number} 班 #${esc(r.number)}　${esc(r.items.join('、'))}
      </p>`).join('')).join('')}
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
    INGREDIENT_PAID: '配料目前不允許免費加量。請店主核對原單與已收金額。主機會核對收款當時的授權。請勿重複收款。',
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
    ${body.lines?.some(line => Object.values(line.ingredients || {}).includes('extra')) ?
      `<small>免費加量 · ${body.ingredient_policy_version ? '收款時設定第 ' + esc(body.ingredient_policy_version) + ' 版' : '舊版原單，依收款時間核對授權'}</small>` : ''}
    ${error ? `<p class="error">${esc(explanations[error] || '請下載原單交由維護人員核對。')}（${esc(error)}）</p>` : ''}
    <div class="actions">${['MENU_CHANGED', 'SOLD_OUT', 'INGREDIENT_PAID'].includes(error) ? btn('review', '店主核對原價', 'accent', seq) : ''}
    ${error ? btn('retry', '重送原單', '', seq) : ''}${btn('save', '下載原單', '', seq)}</div></article>`,
      )
      .join('') || empty(rows ? '已全部同步' : '無法讀取本機訂單')
  }</section>`
}
function grid(headings, rows, className = '') {
  return `<div class="scroll-table"><table class="${className}"><thead><tr>${headings.map(h => `<th>${h}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(cells => `<tr>${cells.map((v, i) => i ? `<td>${v}</td>` : `<th scope="row">${v}</th>`).join('')}</tr>`).join('')}</tbody></table></div>`
}

export function bankLines(rows, key = 'current') {
  if (!rows.length) return ''
  const sum = key => money(rows.reduce((n, r) => n + r[key], 0))
  return `<details class="breakdown" data-fold="bank-${key}">
    <summary>轉帳明細 · ${rows.length} 筆　${sum('amount')}</summary>
    ${grid(['單號','末碼','應入帳','另退現金','單筆核對'], rows.map(r =>
      ['#' + esc(r.number),esc(r.suffix || '待補'),money(r.amount), money(r.refund) +
        (r.pending ? '（待退 ' + money(r.pending) + '）' : ''), r.checked ? '已核對' : '<b class="error">待核對</b>']))}
    <p>應入帳合計 ${sum('amount')}　另已退現 ${sum('refund')}，退現只從現金扣除。</p></details>`
}

function approval(a, label) {
  if (!a) return ''
  return `<p>${a.actor === 'owner' ? '店主' : esc(a.actor)} 於 ${time(a.at)} 核准${a.reason ? ` · ${label}差額核准原因　${esc(a.reason)}` : ''}</p>`
}

const denominationText = rows => rows.filter(r => r.count)
  .map(r => money(r.denomination_minor) + ' × ' + r.count).join('、')

export function exchangeHistory(entries) {
  return entries.map(entry => `<div class="count-audit">
    <b>店主等額換鈔 · ${time(entry.at)} · ${money(entry.amount_minor)}</b>
    <p>換出 ${denominationText(entry.outgoing)}<br>換入 ${denominationText(entry.incoming)}</p>
    <small>換後 ${denominationText(entry.after)}</small>
  </div>`).join('')
}

export function exchangeFields(available) {
  return `<p>請填換出與換入數量，兩邊金額必須相等。換鈔不會更改原盤點與差額。</p>
    <div class="exchange-grid"><b>面額</b><b>可用</b><b>換出</b><b>換入</b>
    ${units.map(n => {
      const max = available.find(d => d.denomination_minor === n * 100)?.count || 0
      return `<b>${money(n * 100)}</b><span>${max}</span>
        <input aria-label="${n} 元換出" type="number" name="out-${n}" inputmode="numeric" min="0" max="${max}" placeholder="0" ${max ? '' : 'disabled'}>
        <input aria-label="${n} 元換入" type="number" name="in-${n}" inputmode="numeric" min="0" max="100000" placeholder="0">`
    }).join('')}</div>
    <b id="exchange-total" aria-live="polite"></b>
    <label class="check"><input type="checkbox" name="exchanged" required>已完成實體換鈔，換出和換入數量正確</label>`
}

function shiftReport(s) {
  const open = s.status === 'open'
  const retained = new Map((s.retained || []).map(d => [d.denomination_minor,d.count]))
  const counted = (s.available || s.denominations || []).filter(d => d.count).reverse()
  const rows = counted.map(d => {
    const keep = retained.get(d.denomination_minor) || 0
    return [money(d.denomination_minor),d.count,keep,d.count - keep,money((d.count - keep) * d.denomination_minor)]
  })
  const exchanged = s.exchanges?.some(e => e.count_id === s.counts.at(-1)?.count_id)
  const audits = s.counts.map((c,i) => `<div class="count-audit"><b>${i ? '覆點' : '初點'} · ${time(c.at)}　${money(c.total_minor)}　${difference(c.difference_minor)}</b>
    <p>${c.denominations.filter(d => d.count).reverse().map(d => money(d.denomination_minor) + ' × ' + d.count).join('　') || '各面額數量皆為 0'}</p>${approval(c.approval,'現金')}${exchangeHistory((s.exchanges || []).filter(e => e.count_id === c.count_id))}</div>`).join('')
  const statusText = open ? '營業中' : s.status === 'normal' ? '正常關帳' : '例外關帳'
  return `<details class="shift-report summary" data-fold="shift-${s.id}" data-shift="${s.id}">
    <summary>第 ${s.number} 班 · ${s.sales} 筆 · 營業淨額 ${money(s.revenue)}
      <span class="${s.difference_minor ? 'error' : ''}">${statusText}${open ? '' : ' · ' + difference(s.difference_minor)}</span>
      ${s.bank_reconciliation ? `<span class="${s.bank_reconciliation.difference_minor ? 'error' : ''}">${bankDifference(s.bank_reconciliation.difference_minor)}</span>` : ''}</summary>
    <div class="stack">
      <p>開班 ${time(s.opened_at)}　${open ? '尚未關帳' : '關帳 ' + time(s.closed_at)}　有效 ${s.valid || 0} 筆</p>
      <p>現金淨收 ${money(s.cash)}　轉帳總額 ${money(s.bank)}　退款金額 ${money(s.refund)}（已從現金扣除）${s.pending ? '　待退現 ' + money(s.pending) : ''}</p>
      ${s.cross_refund ? `<p>含跨班核准退款 ${money(s.cross_refund)}，不重計原單銷量。</p>` : ''}
      ${s.counts.length ? `<p>開班零用金 ${money(s.opening_minor)}${open ? '' : `　應有現金 ${money(s.expected_minor)}　實盤現金 ${money(s.actual_minor)}`}</p>` : ''}
      ${audits}
      ${s.difference_reason && !s.counts.at(-1)?.approval ? `<p class="error">現金差額核准原因　${esc(s.difference_reason)}</p>` : ''}
      ${rows.length ? grid(['面額',exchanged ? '換後數量' : '實盤數量','保留數量','應取出數量','取出小計'], rows, 'withdrawals') : ''}
      ${open ? '' : `<b>保留零用金 ${money(s.retained_minor)}　取出 ${rows.reduce((sum,r) => sum+r[3],0)} 張／枚　總應取出金額 ${money(s.withdrawn_minor)}</b>`}
      ${bankSummary(s.checks.length ? {...s.bank_reconciliation,reason:null} : s.bank_reconciliation)}
      ${s.checks.map((b,i) => `<div>第 ${i+1} 次核對 · ${time(b.at)}　實收 ${money(b.actual_minor)}　${bankDifference(b.difference_minor)}${approval(b.approval,'銀行')}</div>`).join('')}
      ${bankLines(s.transfers, s.id)}
      ${(s.resolutions || []).map(r => `<div><b>#${esc(r.number)} · 原應收 ${money(r.amount)}</b>${resolutionNote(r)}</div>`).join('')}
      ${open ? '' : `<div class="row"><small>${s.financial_state ? 'ERP 帳務 ' + receiptState(s.financial_state) + ' · 庫存 ' + receiptState(s.inventory_state) : '未收到 ERP 回條'}</small>
        ${btn('export', '下載關帳 ZIP', '', s.id)}</div>`}
    </div>
  </details>`
}

function salesGroups(data) {
  const groups = data.categories.map((c,n) => {
    const sizes = Object.entries(c.sizes).map(([name,num]) => esc(name) + ' ' + num).join('　')
    return `<details class="breakdown" data-fold="group-${n}-${esc(c.name)}">
      <summary>${esc(c.name)} · ${c.quantity} 份　${money(c.amount)} <small>${sizes}</small></summary>
      ${c.products.length ? grid(['品項','規格','成交單價','銷量','小計'], c.products.map(p =>
        [esc(p.name),esc(p.size),money(p.price),p.quantity,money(p.amount)])) : '<p>本次查詢沒有有效銷售。</p>'}
    </details>`
  }).join('')
  const addons = data.addons.length ? grid(['加料','單價','數量','小計'],data.addons.map(a =>
    [esc(a.name),money(a.price),a.quantity,money(a.amount)])) : '<p>沒有付費加料。</p>'
  return `<section class="panel stack"><div class="row"><h2>商品銷售 · ${data.totals.quantity} 份</h2>
    <b>商品 ${money(data.totals.product_amount)} ＋ 加料 ${money(data.totals.addon_amount)}</b></div>
    ${groups || '<p>尚無銷售。</p>'}
    <details class="breakdown" data-fold="extras"><summary>付費加料 · ${data.addons.reduce((sum,a)=>sum+a.quantity,0)} 份　${money(data.totals.addon_amount)}</summary>${addons}</details>
    <small>依成交時的規格、版本與單價分列，取消及免費補做不計入銷量。加料另列，合計只計一次。</small></section>`
}

function exceptions(data) {
  const t = data.totals
  const ref = r => `第 ${r.shift} 班 · #${esc(r.order)}　${time(r.at)}`
  return `<section class="panel stack"><h2>取消、退款與補做</h2>
    <details class="breakdown" data-fold="refunds"><summary>整筆取消 ${t.cancelled} 筆 · 部分取消 ${t.partial} 筆 · 共 ${t.cancelled_items} 份${t.cross_refund ? ' · 跨班退款 ' + money(t.cross_refund) : ''}</summary>
    ${data.refunds.map(r => `<div class="count-audit"><b>${r.original_day ? `第 ${r.shift} 班跨班退款 · ${time(r.at)}<br>原單 ${r.original_day} 第 ${r.original_number} 班 #${esc(r.order)}` : ref(r)}　${r.delivered_at ? '已退現 ' + time(r.delivered_at) : '待退現'}　${money(r.amount)}</b>
        <p>${esc(r.reason)}</p>${r.items.map(i=>`<p>${esc(i.name)}　${money(i.amount)}</p>`).join('')}</div>`).join('') || '沒有取消或退款。'}</details>
    <details class="breakdown" data-fold="remakes"><summary>免費補做 ${data.remakes.length} 次 · ${t.remade_items} 份</summary>
    ${data.remakes.map(r => `<div class="count-audit"><b>${ref(r)}　第 ${r.round} 次補做</b>
        <p>${esc(r.reason)}</p>${r.items.map(i=>`<p>${esc(i)}</p>`).join('')}</div>`).join('') || '沒有補做。'}</details></section>`
}

export function reports(data, state, offline) {
  const t = data.totals
  const amount = key => money(t[key])
  const day = data.business_date
  return `<section class="stack daily-report">
    <div class="row"><h1>每日報表</h1>${btn('receipt', '匯入 ERP 簽章回條', '', '', offline)}</div>
    <div class="record-filter">
      <label>營業日<input id="report-day" type="date" max="${state.today}" value="${day}"></label>
      ${btn('report-date','今天','','today')}${btn('report-date','昨天','','yesterday')}
      ${state.shift_day && state.shift_day !== day ? btn('report-date','營業中班次','','active') : ''}
      <label>班次<select id="report-shift"><option value="">全部班次</option>
        ${data.choices.map(s=>`<option value="${s.id}" ${s.id === data.shift_id ? 'selected' : ''}>第 ${s.number} 班 · ${s.closed ? '已關帳':'營業中'}</option>`).join('')}
      </select></label></div>
    ${offline ? '<b class="error">目前離線，顯示上次查詢結果。</b>' : ''}
    ${data.shifts.length ? `<section class="panel stack report-numbers">
      <div class="row"><h2>${day} · ${data.shift_id ? '本班' : '全日'}${data.shifts.some(s=>s.status==='open') ? ' · 營業中' : ''}</h2>
        <strong class="price">營業淨額 ${amount('revenue')}</strong></div>
      <div class="metrics">${[['原始收款',amount('received')],['已退現',amount('refund')],['待退現',amount('pending')],
        ['現金淨收',amount('cash')],['銀行轉帳',amount('bank')],['有效訂單',t.valid + ' / ' + t.sales + ' 筆']].map(([label,v])=>`<div>${label}<b>${v}</b></div>`).join('')}</div>
      <small>只計入已同步訂單。營業淨額已扣核准退款，現金淨收只扣已退現款。零用金和盤點差額不計入營收。</small>
      ${t.cross_refund ? `<p>商品與加料 ${money(t.product_amount + t.addon_amount)} − 跨班退款 ${money(t.cross_refund)} ＝ 營業淨額 ${amount('revenue')}</p>` : ''}
      ${t.product_amount + t.addon_amount - (t.cross_refund || 0) !== t.revenue ? '<b class="error">商品與營收合計不符，請核對交易明細。</b>' : ''}
      </section>${salesGroups(data)}${exceptions(data)}
      <section class="panel stack"><h2>班次明細</h2>${data.shifts.map(shiftReport).join('')}</section>` : empty('所選營業日沒有班次')}
    </section>`
}

function receiptState(state) {
  return { posted: '已入帳', pending: '待核對', not_applicable: '不適用' }[state] || '未確認'
}
