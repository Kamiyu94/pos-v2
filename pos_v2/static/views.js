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
      <input id="${id}" name="password" type="password" required autocomplete="off"
        autocapitalize="none" autocorrect="off" spellcheck="false" ${id === 'owner-password' ? 'maxlength="256"' : ''}>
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

export function register(s, cart) {
  const products = s.menu
    .map(
      (
        m,
        i,
      ) => `<button data-action="add" data-id="${i}" class="product" ${m.sold_out || m.price_minor % 100 ? 'disabled' : ''}>
    <b>${esc(m.name)}</b><span class="tag">${esc(m.size)}</span>
    <span class="row"><strong>${m.sold_out ? '已售完' : m.price_minor % 100 ? '請確認售價' : money(m.price_minor)}</strong><em>＋</em></span></button>`,
    )
    .join('')
  const lines = cart
    .map(
      (
        v,
        i,
      ) => `<div class="line"><div class="row"><b>${i + 1}. ${esc(v.title)}</b><b>${money(v.due)}</b></div>
    <small>${esc(v.detail)}</small><div class="actions">${btn('edit', '客製', '', i)}${btn('copy', '再一份', '', i)}${btn('remove', '移除', '', i)}</div></div>`,
    )
    .join('')
  return `<div class="layout"><section class="stack"><div class="row"><h1>選擇餐點</h1><span class="muted">點一下加一份</span></div>
    ${products ? `<div class="grid">${products}</div>` : empty('沒有可販售的餐點，請到「菜單」匯入 ERP 菜單。')}</section>
    <aside class="panel cart"><div class="row"><h2>本次點餐 · ${cart.length} 份</h2>${cart.length ? btn('clear', '清空') : ''}</div>
    <div class="cartlist">${lines || empty('點選左側餐點開始')}</div>
    <div class="row">應收金額 <span class="price">${money(total(cart))}</span></div>
    ${btn('pay', '收款', 'primary', '', !cart.length)}</aside></div>`
}

export function config(s, owner) {
  return `<section class="stack"><div class="row"><h1>菜單與售完</h1>${owner ? btn('import', '匯入 ERP 菜單', 'primary') : ''}</div>
    <div class="board">${
      s.menu
        .map(
          (m) => `<div class="panel row"><b>${esc(m.name)} · ${esc(m.size)}</b>
    ${btn('stock', m.sold_out ? '恢復供應' : '設為售完', m.sold_out ? 'accent' : '', m.sku_id, !s.shift_id || s.counted)}</div>`,
        )
        .join('') || empty('尚未匯入商品')
    }</div>
    ${
      owner
        ? `<div class="row"><h2>付費加料</h2>${btn('addon', '＋ 新增加料')}</div>
    <div class="board">${s.addons.map((a) => `<div class="panel row">${esc(a.name)} · ${money(a.unit_price_minor)}${btn('retire', '下架', '', a.addon_id)}</div>`).join('')}</div>`
        : ''
    }</section>`
}

function ticket(o, owner, locked) {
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
  return `<article class="ticket stack ${o.status}"><div class="row"><strong class="number">#${esc(o.number)}</strong>
    <small>${new Date(o.at).toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', hour12: false })}</small>
    <span class="tag status">${o.refund_pending ? '待退現' : status[o.status]}</span></div>
    ${o.remake_reason ? `<div class="note">補做 · ${esc(o.remake_reason)}</div>` : ''}
    <div>${o.lines
      .map(
        (i) => `<div class="line"><div class="row"><b>${esc(i.name)} · ${esc(i.size)}</b>
        ${i.cancelled ? '<span class="error">已取消</span>' : !owner && !o.refund_pending && i.status === 'started' ? btn('finish', '完成', '', o.id + ':' + i.id) : `<small>${status[i.status]}</small>`}</div>
        ${extra(i) ? `<div class="note">${esc(extra(i))}</div>` : ''}</div>`,
      )
      .join('')}</div>
    ${owner ? `<div class="row muted"><span>${o.method === 'cash' ? '現金' : '轉帳 · ' + esc(o.bank_suffix)} ${o.refunded_minor ? '已退 ' + money(o.refunded_minor) : ''}</span><b>${money(o.received_minor - o.refunded_minor)}</b></div>` : ''}
    <div class="actions">${actions.join('')}</div></article>`
}

export function board(s, owner, history) {
  const orders = s.orders.filter((o) => (history ? !active(o) : active(o)))
  if (history) orders.reverse()
  return `<section class="stack"><div class="row"><h1>${history ? '已結束' : owner ? '出餐進度' : '廚房出餐'} · ${orders.length}</h1>
    ${btn('history', history ? '返回進行中' : '查看已結束')}</div>
    ${orders.length ? `<div class="board">${orders.map((o) => ticket(o, owner, s.counted)).join('')}</div>` : empty(history ? '本班尚無已結束的訂單' : '沒有待處理的訂單')}</section>`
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
