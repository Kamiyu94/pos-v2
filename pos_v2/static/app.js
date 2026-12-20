import * as queue from './outbox.js?v=3'
import { install } from './updates.js?v=3'
import {
  queueList,
  reports,
  esc,
  btn,
  money,
  sauceLabels,
  difference,
  bankDifference,
  bankSummary,
  empty,
  login,
  register,
  config,
  manageMenu,
  board,
  records,
  recordList,
  remakeForm,
  active,
  password,
  reason,
  suffix,
  counts,
  quantity,
  total,
} from './views.js?v=3'
const $ = (selector) => document.querySelector(selector)
const uuid = () => crypto.randomUUID()
const selectedSkus = new Set()
let menuMode = null
const expandedCategories = new Map()
const main = $('main'),
  modal = $('dialog'),
  form = $('#form')
let state,
  owner,
  tab,
  cart = [],
  history = false,
  feed,
  live = false,
  audio,
  busy = false,
  fetching,
  again,
  timer
let submit,
  version = null,
  offline = false,
  queued = null,
  reportRows = [],
  syncing = false
const messages = {
  ERP_KEY_NOT_CONFIGURED: '尚未設定 ERP 驗章公鑰',
  EXPORT_NOT_FOUND: '找不到對應的 ERP 匯出批次',
  LOGIN_FAILED: '密碼不正確，請重新輸入',
  LOGIN_REQUIRED: '請重新登入',
  OWNER_REQUIRED: '請由店主操作',
  OWNER_CONFIRMATION_FAILED: '店主密碼不正確',
  TRY_AGAIN_LATER: '嘗試次數過多，請稍後再試',
  SOLD_OUT: '有品項已售完，請調整本次點餐',
  MENU_CHANGED: '菜單已更新，請移除舊品項後重新選取',
  MENU_HASH_MISMATCH: '檔案內容不一致，請重新從 ERP 匯出',
  MENU_STALE: '這是舊版菜單',
  MENU_SOURCE_CHANGED: '菜單來自其他 ERP，請先關帳，再到「菜單 → 進階設定」清除測試菜單。',
  MENU_SELECTION_STALE: '菜單已更新，請返回重新勾選。',
  SKU_UNAVAILABLE: '品項已移除，請重新查看菜單。',
  MENU_RESET_STALE: '菜單或班次已變更，請返回重新核對。',
  SHIFT_EXISTS: '目前已有班次，請先完成關帳。',
  MENU_INVALID: '菜單格式有誤',
  BANK_MISMATCH: '轉帳金額或末碼不符，請重新核對',
  BANK_CONFIRMATION_REQUIRED: '請先確認銀行入帳',
  INSUFFICIENT_CASH: '實收金額不足',
  REMAKE_ITEMS_INVALID: '餐點已變更，請返回重新勾選要補做的品項',
  REMAKE_DETAIL_REQUIRED: '選擇「其他」時請填寫補做原因',
  ORDER_UNAVAILABLE: '這筆訂單目前無法操作，請返回查看最新進度',
  ORDER_CHANGED: '訂單已更新，請返回查看最新進度',
  ORDER_ALREADY_PAID: '本單已收款，請查看出餐進度',
  ORDER_NOT_READY: '還有餐點未完成',
  REFUND_PENDING: '請先到出餐進度確認退款已交付',
  BANK_CHECK_REQUIRED: '請先核對本班銀行實際入帳金額',
  BANK_CHECK_CHANGED: '銀行核對已更新，請返回核對最新金額',
  BANK_APPROVAL_REQUIRED: '銀行有差額，請填寫原因並以店主密碼核准',
  BANK_AMOUNT_INVALID: '請輸入正確的銀行入帳金額',
  BANK_PENDING: '請先到出餐進度核對銀行轉帳',
  COUNT_CHANGED: '盤點已更新，請重新檢查差額',
  COUNT_LOCKED: '已盤點，不能再變更本班交易',
  SYNC_UNKNOWN: '無法確認同步狀態，請重新連線',
  SYNC_PENDING: '還有待確認的紀錄，請先核對',
  SHIFT_NOT_OPEN: '班次已變更，請重新查看',
  HANDOVER_REQUIRED: '還有未出餐訂單，請到出餐進度處理',
  INVALID_INPUT: '輸入內容不完整或格式錯誤',
  RECOUNT_LIMIT: '本班已覆點一次',
  RETENTION_INVALID: '保留數量超過實盤數量',
  REFUND_UNAVAILABLE: '本次退款已處理或紀錄有異動，請返回核對',
}
function notice(text) {
  const el = $('#notice')
  el.textContent = text
  el.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => (el.hidden = true), 5500)
}
function unlock() {
  if (!window.AudioContext) return
  audio ??= new AudioContext()
  audio.resume().catch(() => {})
}
function alertOrder(text) {
  notice(text)
  if (audio?.state !== 'running') return
  for (const [i, hz] of [660, 880].entries()) {
    const tone = audio.createOscillator(),
      gain = audio.createGain(),
      t = audio.currentTime + i * 0.17
    tone.frequency.value = hz
    gain.gain.setValueAtTime(0.12, t)
    gain.gain.exponentialRampToValueAtTime(0.001, t + 0.32)
    tone.connect(gain)
    gain.connect(audio.destination)
    tone.start(t)
    tone.stop(t + 0.34)
  }
}
async function api(path, body) {
  const r = await fetch('/api/' + path, {
    method: body ? 'POST' : 'GET',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(12000),
  })
  const data = r.status === 204 ? {} : await r.json()
  if (!r.ok) {
    if (data.error === 'LOGIN_REQUIRED') signedOut()
    const e = new Error(messages[data.error] || '未完成，請重新核對（' + (data.error || r.status) + '）')
    e.status = r.status
    e.code = data.error
    e.rejected = r.status >= 400 && r.status < 500
    throw e
  }
  return data
}
function showPassword(toggle, visible) {
  const input = document.getElementById(toggle.getAttribute('aria-controls'))
  input.type = visible ? 'text' : 'password'
  toggle.setAttribute('aria-pressed', String(visible))
  toggle.setAttribute('aria-label', visible ? '隱藏密碼' : '顯示密碼')
}
function submission(f) {
  const data = new FormData(f)
  const toggle = f.querySelector('.password-toggle')
  if (toggle) {
    showPassword(toggle, false)
    f.elements.password.value = ''
  }
  return data
}
function signedOut() {
  expandedCategories.clear()
  history = false
  menuMode = null
  selectedSkus.clear()
  feed?.close()
  feed = null
  state = null
  cart = []
  queue.invalidate().catch(() => {})
  owner = false
  version = null
  queued = null
  reportRows = []
  $('#sync').hidden = true
  live = false
  modal.close()
  $('nav').innerHTML = ''
  $('#tools').innerHTML = ''
  main.innerHTML = login()
  $('#login').onsubmit = async (e) => {
    e.preventDefault()
    unlock()
    const f = e.target
    const loginButton = f.querySelector('button[type="submit"]')
    loginButton.disabled = true
    try {
      await api('login', Object.fromEntries(submission(f)))
      await refresh()
    } catch (err) {
      f.querySelector('.error').textContent = err.message
      loginButton.disabled = false
    }
  }
}
function listen() {
  if (feed || !window.EventSource) return
  feed = new EventSource('/api/events')
  feed.onmessage = (e) => {
    live = true
    tools()
    if (state?.cursor !== e.data) refresh()
  }
  feed.onerror = () => {
    live = false
    tools()
  }
  feed.addEventListener('expired', signedOut)
}
function tools() {
  if (!state) return
  $('#tools').innerHTML =
    `<span class="${live ? 'live' : 'warn'}">${offline ? '離線' : live ? '● 即時連線' : '正在重連'}</span>${btn('sound', audio?.state === 'running' ? '試音' : '開啟音效')}${btn('logout', '登出')}`
}
function render() {
  if (!state) return
  const s = state
  const ready = s.orders.filter((o) => o.status === 'ready' && !o.refund_pending).length
  const tabs = owner
    ? [
        ['sale', '點餐'],
        ['board', ready ? '可出餐 ' + ready : '出餐進度'],
        ['menu', '菜單'],
        ['close', '關帳'],
        ['report', '報表'],
      ]
    : [
        ['board', '出餐看板'],
        ['menu', '售完管理'],
      ]
  $('nav').innerHTML = tabs
    .map(([key, label]) => btn('tab', label, key === tab ? 'on' : '', key))
    .join('')
  tools()
  const hold = queued?.filter((r) => r.status === 'quarantined').length
  const el = $('#sync')
  el.hidden = !(offline || (owner && (!queued || queued.length)))
  el.className = 'strip ' + (owner && (!queued || hold) ? 'danger' : '')
  el.innerHTML = owner
    ? !queued
      ? '<b>本機訂單狀態未知，已暫停收款與關帳。請勿清除資料。</b>'
      : `<b>${offline ? '離線 · 僅收現金，請口頭通知廚房　' : ''}${hold ? hold + ' 筆待人工處理　' : ''}未同步 ${queued.length} 筆</b>${btn('tab', '同步清單', '', 'sync')}`
    : '離線 · 暫停更新，請與收銀台確認餐點'
  if (queued?.length === 0 && !cart.length && !modal.open) $('#update small').textContent = ''
  if (owner && tab === 'sync') main.innerHTML = queueList(queued)
  else if (owner && tab === 'report') {
    const opened = new Set([...main.querySelectorAll('.shift-report[open]')].map((d) => d.dataset.shift))
    main.innerHTML = reports(reportRows)
    for (const d of main.querySelectorAll('.shift-report')) d.open = opened.has(d.dataset.shift)
  } else if (tab === 'menu' && owner && menuMode && s.menu_token)
    main.innerHTML = manageMenu(s, menuMode === 'removed', selectedSkus, expandedCategories)
  else if (tab === 'menu') main.innerHTML = config(s, owner, expandedCategories)
  else if (tab === 'board' && history) {
    const input = document.activeElement
    const selection = input?.id === 'record-query' && [input.selectionStart, input.selectionEnd]
    main.innerHTML = records(history.data, history, owner, s, offline)
    if (selection) {
      const search = $('#record-query')
      search.focus({ preventScroll: true })
      search.setSelectionRange(...selection)
    }
  } else if (!s.shift_id)
    main.innerHTML = `<section class="panel stack login"><h1>尚未開班</h1>${owner ? btn('open', '輸入開班現金', 'primary') : '請等候收銀台開班'}${tab === 'board' ? btn('history', '出餐記錄') : ''}${owner && s.last_closed_id ? btn('export', '匯出本班 ERP 關帳檔（ZIP）', '', s.last_closed_id) : ''}</section>`
  else if (tab === 'close' || (s.counted && tab === 'sale')) main.innerHTML = closing()
  else if (tab === 'sale') main.innerHTML = register(s, cart, expandedCategories)
  else main.innerHTML = board(s, owner)
}
async function local() {
  const current = state
  if (!owner || !current) return
  try {
    const [items, d] = await queue.lock(async () => [
      await queue.rows(),
      current.shift_id ? await queue.draft(current.shift_id) : { cart: [], version: null },
    ])
    if (state !== current) return
    queued = items
    cart = d.cart
    version = d.version
  } catch {
    queued = null
  }
}
async function take(next, disconnected = false) {
  const oldOffline = offline,
    oldQueue = JSON.stringify(queued),
    oldVersion = version
  offline = disconnected || !navigator.onLine
  const prior = state
  if (prior?.menu_token !== next.menu_token) {
    if (selectedSkus.size && !modal.open) notice('菜單已更新，請重新勾選。')
    selectedSkus.clear()
    if (!next.menu_version) menuMode = null
  }
  if (prior?.shift_id !== next.shift_id) $('#notice').hidden = true
  if (!prior || prior.actor.id !== next.actor.id) {
    modal.close()
    owner = next.actor.username === 'owner'
    tab = owner ? 'sale' : 'board'
    history = false
    cart = []
    version = null
    queued = null
  }
  state = next
  if (owner) {
    try {
      if (!disconnected) await queue.lock(() => queue.remember(next, () => api('state')))
      await local()
    } catch {
      queued = null
    }
  } else if (prior?.actor.username === 'owner') await queue.invalidate().catch(() => {})
  if (prior?.shift_id !== next.shift_id) {
    expandedCategories.clear()
    modal.close()
  }
  if (prior && prior.cursor !== next.cursor) {
    const alerts = []
    const lastSeq = Number((prior.lastSyncedCursor || prior.cursor).split('-')[0])
    for (const o of next.orders) {
      const old = prior.orders.find((x) => x.id === o.id)
      if (!owner && !old && active(o)) alerts.push('#' + o.number + ' 新單')
      else if (owner && o.kitchen_ready_seq > lastSeq)
        alerts.push('#' + o.number + ' 餐點已完成')
      else if (!owner && o.remake_reason && !old?.remake_reason) alerts.push('#' + o.number + ' 補做')
      else if (!owner && o.lines.some((i, n) => i.cancelled && !old?.lines[n]?.cancelled))
        alerts.push('#' + o.number + ' 有餐點取消')
    }
    if (alerts.length) alertOrder(alerts.join('、'))
  }
  const view = history
  const reload = view && !offline && (view.data.cursor !== next.cursor ||
    (!view.day && view.data.business_date !== next.today))
  if (reload) {
    const data = await fetchRecords(view.day)
    if (history === view) {
      if (data.business_date !== view.data.business_date) view.shift = ''
      view.data = data
    }
  }
  if (
    reload ||
    prior?.today !== next.today ||
    oldOffline !== offline ||
    prior?.menu_token !== next.menu_token ||
    JSON.stringify(prior?.menu) !== JSON.stringify(next.menu) ||
    oldQueue !== JSON.stringify(queued) ||
    oldVersion !== version ||
    !prior ||
    prior.cursor !== next.cursor ||
    prior.actor.id !== next.actor.id
  )
    render()
  if (!offline) {
    listen()
    if (owner && !syncing && queued?.some((r) => r.status === 'pending' && r.actorId === next.actor.id))
      flush().catch((e) => notice(e.message))
  }
}
async function refresh() {
  if (fetching) {
    again = true
    return fetching
  }
  fetching = (async () => {
    do {
      again = false
      try {
        await take(await api('state'))
      } catch (e) {
        if (!e.rejected) {
          offline = true
          live = false
          if (!state) {
            const saved = await queue.restore().catch(() => null)
            if (saved) await take(saved, true)
            else main.innerHTML = empty('請連線登入，系統正在重試…')
          } else if (owner && Date.now() >= state.expires_at * 1000) signedOut()
          else render()
        } else if (!state && !$('#login')) signedOut()
      }
    } while (again)
  })()
  try {
    await fetching
  } finally {
    fetching = null
  }
}
function ask(title, html, ok, fn) {
  $('#fields').innerHTML = '<h2>' + esc(title) + '</h2>' + html
  $('#yes').textContent = ok
  $('#form > .error').textContent = ''
  submit = fn
  if (!modal.open) {
    modal.append($('#notice'))
    modal.showModal()
  }
}
$('#back').onclick = () => modal.close()
modal.oncancel = (e) => {
  if (busy) e.preventDefault()
}
modal.onclose = () => {
  if (!modal.open) {
    document.body.append($('#notice'))
    $('#fields').innerHTML = ''
    if (queued?.length === 0 && !cart.length) $('#update small').textContent = ''
  }
}
async function run(fn) {
  if (busy) return
  busy = true
  $('#yes').disabled = $('#back').disabled = true
  try {
    await fn()
  } catch (e) {
    const msg = e.rejected
      ? e.message
      : e instanceof TypeError || e.name === 'TimeoutError'
        ? '連線中斷，結果尚未確認，請先重新核對'
        : e.message
    if (modal.open) $('#form > .error').textContent = msg
    else notice(msg)
    await refresh()
  } finally {
    busy = false
    $('#yes').disabled = $('#back').disabled = false
  }
}
form.onsubmit = (e) => {
  e.preventDefault()
  const action = submit
  run(async () => {
    await action(submission(form))
    if (action === submit) modal.close()
  })
}
const command = () => ({ command_id: uuid(), shift_id: state.shift_id })
const orderRef = (o) => ({ ...command(), order_id: o.id, revision: o.revision })
async function write(path, body) {
  const response = await api(path, body)
  await refresh()
  return response
}
async function persist(items, expected = version) {
  const saved = await queue.saveCart(state, items, expected)
  cart = items
  version = saved
  render()
}
async function flush(options) {
  if (syncing || !owner || !state || offline) {
    if (options) throw new Error('請等候連線與同步完成後重試')
    return
  }
  syncing = true
  try {
    const sent = await queue.drain(state.actor.id, api, options)
    await local()
    render()
    if (sent.length) await refresh()
    else if (options) notice('原單尚未確認，請保留紀錄並核對')
  } finally {
    syncing = false
  }
}
function payment() {
  if (!queued || !cart.length) throw queue.unavailable()
  if (cart.some((i) => !state.menu.some((m) => m.sku_id === i.line.sku_id)))
    throw new Error('草稿含已移除的餐點，請先移除該項或恢復販售。')
  queue.checkAddons(state.addons, cart.map((i) => i.line))
  if (cart.length > 200 || cart.some((i) => i.line.addons.length > 20) || total(cart) > 100000000000)
    throw new Error('本單超過單筆上限，請拆單收款。')
  const items = cart,
    serial = version
  const due = total(items)
  const ref = { ...command(), order_id: uuid(), lines: cart.map((v) => v.line), expected_minor: due }
  ask(
    '收款 · ' + money(due),
    `<label>收款方式<select name="method"><option value="cash">現金</option><option value="bank" ${offline || !navigator.onLine ? 'disabled' : ''}>銀行轉帳</option></select></label><div id="tender" class="stack"></div>`,
    '確認收款',
    async (f) => {
      if (!queued) throw queue.unavailable()
      const method = f.get('method')
      const body = {
        ...ref,
        captured_at: new Date().toISOString(),
        method,
        ...(method === 'cash'
          ? { tendered_minor: Number(f.get('cash')) * 100 }
          : { bank_suffix: f.get('suffix'), bank_observed: f.has('observed') }),
      }
      if (method === 'bank' && (offline || !navigator.onLine)) throw new Error('離線期間僅能收現金')
      if (method === 'cash' && (!Number.isSafeInteger(body.tendered_minor) || body.tendered_minor < due))
        throw new Error('請核對實收金額')
      await queue.enqueue(state, body, items, serial)
      cart = []
      version = null
      await local()
      modal.close()
      render()
      notice(
        '已存本機 · ' + (method === 'cash' ? '找零 ' + money(body.tendered_minor - due) : '轉帳待核對'),
      )
      if (!offline) flush().catch((e) => notice(e.message))
    },
  )
  const method = form.elements.method
  method.onchange = () => {
    $('#tender').innerHTML =
      method.value === 'bank'
        ? suffix +
          '<label class="check"><input name="observed" type="checkbox" required>已確認銀行實際入帳 ' +
          money(due) +
          '</label>'
        : `<label>實收（元）<input type="number" min="${due / 100}" name="cash" max="1000000000" inputmode="numeric" required value="${due / 100}"></label><div class="price" id="change" aria-live="polite">找零 $0</div>`
    $('#yes').disabled = false
    const cash = form.elements.cash
    if (cash) cash.oninput = () => {
      const delta = Number(cash.value) * 100 - due
      const short = delta < 0
      $('#change').textContent = (short ? '尚差 ' : '找零 ') + money(Math.abs(delta))
      $('#change').classList.toggle('error', short)
      $('#yes').disabled = !cash.validity.valid
    }
  }
  method.onchange()
}
function edit(index) {
  const serial = version,
    items = structuredClone(cart),
    item = items[index],
    p = item.product,
    line = item.line
  const sauces = p.sauces
    .map(
      (s) =>
        `<label>${esc(s.name)}<select name="${s.id}">${Object.entries(sauceLabels)
          .map(
            ([key, label]) =>
              `<option value="${key}" ${line.sauces[s.id] === key ? 'selected' : ''}>${label}</option>`,
          )
          .join('')}</select></label>`,
    )
    .join('')
  const options = state.addons
  queue.checkAddons(options, [line])
  const add = options
    .map(
      (a) => {
        const count = line.addons.find((x) => x.addon_id === a.addon_id)?.count || 0
        return `<div class="addon-choice"><label class="check"><input type="checkbox" ${count ? 'checked' : ''}>
          ${esc(a.name)} ＋${money(a.unit_price_minor)}</label>
          <input aria-label="${esc(a.name)}數量" name="addon-${a.addon_id}" inputmode="numeric" type="number" min="0" max="10" value="${count}"></div>`
      },
    )
    .join('')
  ask(
    item.title,
    sauces + add + `<label>備註<input name="note" maxlength="200" value="${esc(line.note)}"></label>`,
    '儲存',
    async (f) => {
      item.pricedAddons = []
      line.note = f.get('note').normalize('NFC')
      line.addons = []
      item.due = p.price_minor
      const notes = []
      for (const s of p.sauces) {
        const level = f.get(s.id)
        line.sauces[s.id] = level
        if (level !== 'normal') notes.push(s.name + sauceLabels[level])
      }
      for (const a of options) {
        const count = Number(f.get('addon-' + a.addon_id))
        if (count) {
          line.addons.push({ addon_id: a.addon_id, version_id: a.version_id, count })
          item.pricedAddons.push({ ...a, count })
          item.due += count * a.unit_price_minor
          notes.push(a.name + ' × ' + count)
        }
      }
      item.detail = [...notes, line.note].filter(Boolean).join(' · ')
      await persist(items, serial)
    },
  )
  for (const row of form.querySelectorAll('.addon-choice')) {
    const [box, count] = row.querySelectorAll('input')
    box.onchange = () => { count.value = box.checked ? 1 : 0 }
    count.oninput = () => { box.checked = Number(count.value) > 0 }
  }
}

function closing() {
  const b = state.balance,
    waiting = state.orders.filter(active)
  const panel = (content) => '<section class="panel stack"><h1>本班關帳</h1>' + content + '</section>'
  if (!queued) return panel('<p>本機訂單狀態未知，無法盤點或關帳。</p>')
  if (queued.length)
    return panel(
      '尚有 ' + queued.length + ' 筆未同步或待查。' + btn('tab', '檢視未同步訂單', 'primary', 'sync'),
    )
  if (offline) return panel('請連線後再盤點與關帳。')
  if (cart.length || waiting.length)
    return panel(
      (cart.length
        ? `<h2>未付款草稿 · ${cart.length} 份 · ${money(total(cart))}</h2>${cart.map((i) => '<p>' + esc(i.title) + ' ' + money(i.due) + '</p>').join('')}${btn('clear', '取消草稿')}`
        : '') +
        waiting
          .map(
            (o) =>
              `<p>#${esc(o.number)} · ${o.refund_pending ? '待退現' : o.needs_check ? '轉帳待核對' : '待完成或出餐'}</p>`,
          )
          .join('') +
        btn('tab', cart.length ? '返回點餐' : '查看出餐進度', 'primary', cart.length ? 'sale' : 'board'),
    )
  const bank = state.bank_reconciliation
  if (!b)
    return panel(
      `<p>銀行轉帳 ${bank.transfer_count} 筆　應入帳總額 ${money(bank.expected_minor)}</p>
      <p>請先清點抽屜內現金，送出後才會顯示帳面現金，再核對銀行入帳。</p>` +
        btn('count', '開始盤點', 'primary'),
    )
  const delta = b.difference_minor
  const cashPending = delta && !b.approved
  const bankPending = bank.actual_minor == null
  const exception = delta || bank.difference_minor
  const recount =
    b.count.phase === 'closing' ? btn('recount', '重新覆點（限一次）') : '<p>已使用一次覆點</p>'
  return panel(
    `<div class="panel stack"><h2>現金盤點</h2>
      <p>應有現金 ${money(b.expected_minor)}　實盤現金 ${money(b.count.total_minor)}</p>
      <h2 class="${delta ? 'error' : ''}">${difference(delta)}</h2>${recount}
      ${cashPending ? btn('approve', '查核並核准差額', 'accent') : b.approved ? '<b>現金差額已核准</b>' : ''}
    </div>
    <div class="panel stack"><h2>銀行入帳核對</h2>${bankSummary(bank)}
      ${btn('bank-total', bankPending ? '輸入銀行實際入帳金額' : '重新核對銀行入帳', bankPending ? 'primary' : '')}
    </div>
    <p>現金和銀行分開核對，差額不能互抵。</p>
    ${cashPending || bankPending ? '' : btn('close', exception ? '例外關帳' : '正常關帳', 'primary')}`,
  )
}
function bankDialog() {
  const bank = state.bank_reconciliation
  const ref = { ...command(), previous_id: bank.check_id }
  ask('本班銀行入帳核對',
    `<p>銀行轉帳 ${bank.transfer_count} 筆　應入帳總額 ${money(bank.expected_minor)}</p>
    <label>銀行實際入帳金額（元）<input required type="number" name="actual" min="0" max="1000000000" inputmode="numeric"></label>
    <strong id="bank-result" aria-live="polite"></strong>
    <div id="bank-reason">${reason}</div><div id="bank-approval">${password}</div>
    ${bank.check_id ? '<p>重新核對會保留原紀錄，請輸入店主密碼。</p>' : ''}`,
    '確認入帳相符', (f) => write('shifts/bank', {
      ...ref, actual_minor: Number(f.get('actual')) * 100,
      reason: f.get('reason') || '', password: f.get('password') || null,
    }))
  const actual = form.elements.actual
  actual.oninput = () => {
    const delta = actual.validity.valid ? Number(actual.value) * 100 - bank.expected_minor : null
    const mismatch = !!delta
    const approve = mismatch || !!bank.check_id
    $('#bank-result').textContent = bankDifference(delta)
    $('#bank-result').classList.toggle('error', mismatch)
    $('#bank-reason').hidden = form.elements.reason.disabled = !mismatch
    $('#bank-approval').hidden = form.elements.password.disabled = !approve
    $('#yes').textContent = mismatch ? '核准銀行差額' : '確認入帳相符'
  }
  actual.oninput()
}
function countDialog(action) {
  const b = state.balance,
    closing = action === 'close',
    exception = !!(b?.difference_minor || state.bank_reconciliation?.difference_minor)
  const ref = command()
  if (action === 'open') ref.shift_id = uuid()
  if (closing) Object.assign(ref, { count_id: b.count.count_id, bank_check_id: state.bank_reconciliation.check_id, exception })
  const heading = {
    open: '開班現金',
    count: '抽屜實點',
    recount: '覆點 · 僅限一次',
    close: '確認留存與取出',
  }[action]
  ask(
    heading,
    '<p>' +
      (closing ? '請輸入各面額數量作為保留零用金，其餘取出。' : '請輸入各面額數量，未填視為 0。') +
      '</p>' +
      counts(closing ? b.count.denominations : null) +
      (closing && exception ? password : ''),
    closing ? (exception ? '確認例外關帳' : '確認關帳') : '確認送出',
    async (f) => {
      const body = { ...ref, counts: quantity(f) }
      if (closing && exception) body.password = f.get('password')
      if (action === 'open') await write('shifts/open', body)
      else {
        await queue.guardCount(state, (n) => api('shifts/' + action, { ...body, pending: n }))
        await refresh()
      }
      tab = action === 'open' || closing ? 'sale' : 'close'
      render()
    },
  )
  const sum = () => {
    const value = Object.entries(quantity(new FormData(form))).reduce(
      (s, [u, n]) => s + Number(u) * n,
      0,
    )
    if (closing) {
      for (const cell of form.querySelectorAll('[data-withdraw]')) {
        const input = form.elements.namedItem(cell.dataset.withdraw)
        cell.textContent = input.validity.valid ? Number(input.max) - Number(input.value) : '請核對'
      }
      const invalid = !!form.querySelector('.denoms :invalid')
      $('#subtotal').classList.toggle('error', invalid)
      if (invalid) {
        $('#subtotal').textContent = '請核對保留數量，不可超過實盤數量'
        return
      }
    }
    $('#subtotal').textContent = closing
      ? '保留零用金 ' + money(value) + ' · 總應取出金額 ' + money(b.count.total_minor - value)
      : '合計 ' + money(value)
  }
  $('.denoms').oninput = sum
  sum()
}
function remake(o, ref) {
  ask('補做 · #' + o.number, remakeForm(o), '確認補做', (f) => {
    const item_ids = f.getAll('items')
    const reason = f.get('reason')
    const detail = f.get('detail').trim()
    if (!item_ids.length) throw new Error('請勾選要補做的餐點')
    if (reason === '其他' && !detail) throw new Error(messages.REMAKE_DETAIL_REQUIRED)
    return write('remake', { ...ref, item_ids, reason, detail })
  })
  $('.reasons').onchange = () => {
    const other = form.elements.reason.value === '其他'
    $('#detail-label').textContent = other ? '補做說明（必填）' : '補充說明（選填）'
    form.elements.detail.required = other
  }
}
function refund(o) {
  const ref = orderRef(o)
  ask(
    '取消餐點 · #' + o.number,
    o.lines
      .filter((i) => !i.cancelled)
      .map(
        (i) =>
          `<label class="check"><input type="checkbox" name="items" value="${i.id}">${esc(i.name)} · ${esc(i.size)}　${money(i.due_minor)}</label>`,
      )
      .join(''),
    '退款試算',
    async (f) => {
      const { command_id, ...quote } = ref
      quote.item_ids = f.getAll('items')
      if (!quote.item_ids.length) throw new Error('請選擇要取消的餐點')
      const q = await api('refunds/quote', quote)
      ask(
        '核准退現 ' + money(q.refund_minor),
        '<p>取消後應收 ' +
          money(q.remaining_due_minor) +
          '。核准後請另行確認已退現。</p>' +
          reason +
          password,
        '店主核准',
        (data) =>
          write('refunds/approve', {
            ...quote,
            command_id,
            amount_minor: q.refund_minor,
            reason: data.get('reason'),
            password: data.get('password'),
          }),
      )
    },
  )
}
function download(blob, name) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 15000)
}
function confirmMenuSelection() {
  const hidden = menuMode === 'selling'
  const items = (hidden ? state.menu : state.removed_menu).filter((m) => selectedSkus.has(m.sku_id))
  if (!items.length || items.length !== selectedSkus.size) throw new Error(messages.MENU_SELECTION_STALE)
  const menu_token = state.menu_token
  const verb = hidden ? '移除' : '恢復'
  ask(
    `確認${verb} ${items.length} 項？`,
    `<div class="menu-review">${items.map((m) => `<p>${esc(m.name)} · ${esc(m.size)}　${money(m.price_minor)}</p>`).join('')}</div>
    <p>${hidden ? '只從門市菜單移除，已收款訂單照常出餐。可到「已移除」恢復。' : '將恢復到門市菜單，已售完的規格仍會標為售完。'}</p>` + password,
    '確認' + verb,
    async (f) => {
      await write('menu/visibility', {
        menu_token, hidden, sku_ids: items.map((m) => m.sku_id), password: f.get('password'),
      })
      notice(`已${verb} ${items.length} 項`)
    },
  )
}
function clearMenu() {
  const snapshot = state
  ask(
    '清除測試菜單？',
    `<p>將清除第 ${snapshot.menu_version} 版全部 ${snapshot.menu.length + snapshot.removed_menu.length} 個規格，並重設售完與移除標記。舊菜單、回執、訂單、帳務及付費加料會保留。</p>
     <p>請先備妥新菜單 JSON。清除後需重新匯入才能點餐。</p>` + password,
    '確認清除',
    async (f) => {
      await queue.guardMenuClear(snapshot, (pending) =>
        api('menu/clear', { cursor: snapshot.cursor, pending, password: f.get('password') }),
      )
      await refresh()
      notice('已清除測試菜單。請選「匯入 ERP 菜單」套用新檔。')
    },
  )
}
function importMenu() {
  ask(
    '匯入 ERP 菜單',
    '<label>選取 ERP 菜單 JSON（peiding-menu.v1）<input type="file" name="file" accept=".json" required></label><p>套用後自動下載回執 JSON。這是測試帳本，請勿將回執匯入正式 ERP。</p>',
    '套用菜單',
    async (f) => {
      const file = f.get('file')
      const r = await fetch('/api/menu', {
        method: 'POST',
        body: file,
        headers: { 'Content-Type': 'application/json' },
      })
      const doc = await r.json()
      if (!r.ok) throw new Error(messages[doc.error] || doc.error)
      download(
        new Blob([JSON.stringify(doc)], { type: 'application/json' }),
        'menu-receipt-' + doc.version + '.json',
      )
      await refresh()
      notice('菜單已套用，版本 ' + doc.version)
    },
  )
}
async function fetchRecords(day) {
  let data
  try {
    data = await api('fulfillment' + (day ? '?business_date=' + encodeURIComponent(day) : ''))
  } catch (e) {
    if (e.rejected) throw e
    throw new Error('出餐記錄需要主機連線，請確認網路後再查詢。')
  }
  if (data.actor_id !== state?.actor.id) throw new Error('帳號已切換，請重新查詢')
  return data
}
async function openRecords(day = '') {
  const data = await fetchRecords(day)
  history = { data, day, shift: '', query: '', kind: 'all' }
  render()
}
async function click(action, id) {
  const [key, line] = id.split(':')
  const o = state.orders.find((x) => x.id === key)
  if (action === 'sound') {
    alertOrder('提示音已開啟')
    tools()
    return
  }
  if (action === 'logout') {
    if (offline) throw new Error('請連線後登出')
    await api('logout', {})
    signedOut()
    return
  }
  if (action === 'tab') {
    menuMode = null
    selectedSkus.clear()
    $('#notice').hidden = true
    if (id === 'report') reportRows = await api('reports')
    expandedCategories.clear()
    tab = id
    history = false
    render()
    return
  }
  if (action === 'history') {
    if (!history) return openRecords()
    history = false
    render()
    return
  }
  if (action === 'today') return openRecords()
  if (action === 'save') {
    const row = queued.find((r) => r.seq === Number(id))
    return download(
      new Blob([JSON.stringify(row)], { type: 'application/json' }),
      'payment-' + row.body.order_id + '.json',
    )
  }
  if (offline && !['add', 'edit', 'copy', 'remove', 'clear', 'pay'].includes(action))
    throw new Error('此操作需要主機連線')
  if (action === 'retry') return flush({ seq: Number(id) })
  if (action === 'review') {
    const row = queued.find((r) => r.seq === Number(id))
    return ask(
      '核對原單 · ' + money(row.body.expected_minor),
      '<p>已核對現金或轉帳及實際供餐？核准後以原單、原價補登，請勿再收款。</p>' + reason + password,
      '核准補登',
      (f) => flush({ seq: row.seq, approval: Object.fromEntries(f) }),
    )
  }
  if (action === 'export') {
    const r = await fetch('/api/shifts/' + encodeURIComponent(id) + '/export')
    if (!r.ok) throw new Error('匯出失敗，請核對登入狀態與班次')
    return download(await r.blob(), 'peiding-' + id + '.zip')
  }
  if (action === 'receipt')
    return ask(
      '匯入 ERP 簽章回條',
      '<input type="file" name="file" accept=".json" required>',
      '驗證回條',
      async (f) => {
        const r = await fetch('/api/receipts', {
          method: 'POST',
          body: f.get('file'),
          headers: { 'Content-Type': 'application/json' },
        })
        if (!r.ok) {
          const doc = await r.json()
          throw new Error(messages[doc.error] || '驗章失敗，請確認來源與批次')
        }
        reportRows = await api('reports')
        render()
        notice('已驗證簽章與匯出批次')
      },
    )
  if (action === 'import') return importMenu()
  if (action === 'manage-menu') {
    expandedCategories.clear()
    menuMode = id === 'removed' ? 'removed' : 'selling'
    selectedSkus.clear()
    return render()
  }
  if (action === 'select-menu') {
    selectedSkus.clear()
    if (id === 'all') {
      const items = menuMode === 'removed' ? state.removed_menu : state.menu
      for (const item of items) selectedSkus.add(item.sku_id)
    }
    return render()
  }
  if (action === 'apply-menu') return confirmMenuSelection()
  if (action === 'clear-menu') return clearMenu()
  if (['addon', 'edit-addon', 'toggle-addon'].includes(action)) {
    const item = [...state.addons, ...(state.inactive_addons || [])].find((a) => a.addon_id === id)
    if (action !== 'addon' && !item) throw new Error(messages.MENU_CHANGED)
    const save = (name, price, active) => write('addons', {
      addon_id: item?.addon_id || uuid(), version_id: uuid(), name, unit_price_minor: price, active,
    })
    if (action === 'toggle-addon') {
      const verb = item.active ? '停用' : '啟用'
      return ask(verb + ' ' + item.name, '既有訂單會保留原有加料及售價。', '確認' + verb,
        () => save(item.name, item.unit_price_minor, !item.active))
    }
    return ask(item ? '編輯加料' : '新增加料',
      `<label>名稱<input required name="name" maxlength="80" value="${esc(item?.name)}"></label>
      <label>售價（元）<input type="number" min="1" name="price" required value="${item ? item.unit_price_minor / 100 : ''}"></label>`,
      '儲存', (f) => save(f.get('name').trim().normalize('NFC'), Number(f.get('price')) * 100, item ? !!item.active : true))
  }
  if (action === 'stock')
    return write('availability', {
      ...command(),
      sku_id: id,
      unavailable: !state.menu.find((m) => m.sku_id === id).sold_out,
    })
  if (['count', 'open', 'recount', 'close'].includes(action)) return countDialog(action)
  if (action === 'bank-total') return bankDialog()
  if (action === 'approve') {
    const ref = { ...command(), count_id: state.balance.count.count_id }
    return ask(difference(state.balance.difference_minor), reason + password, '核准差額', (f) =>
      write('shifts/approve', { ...ref, ...Object.fromEntries(f) }),
    )
  }
  if (action === 'pay') return payment()
  if (action === 'edit') return edit(Number(id))
  if (action === 'add') {
    const p = state.menu.find((m) => m.sku_id === id)
    if (!p || p.sold_out) throw new Error(messages.MENU_CHANGED)
    await persist([
      ...cart,
      {
        product: p,
        title: p.name + ' · ' + p.size,
        due: p.price_minor,
        line: {
          sku_id: p.sku_id,
          catalog_version_id: p.catalog_version_id,
          sauces: {},
          addons: [],
          note: '',
        },
      },
    ])
  }
  if (action === 'copy') await persist([...cart, structuredClone(cart[Number(id)])])
  if (action === 'remove') await persist(cart.filter((_, i) => i !== Number(id)))
  if (action === 'clear') {
    const serial = version
    return ask('清空本次點餐？', '尚未收款的餐點將移除。', '清空', () => persist([], serial))
  }
  if (o) {
    const ref = orderRef(o)
    if (action === 'refund') return refund(o)
    if (action === 'bankcheck')
      return ask(
        '核對轉帳 · #' + o.number,
        suffix + '<label>入帳金額（元）<input name="amount" required type="number" min="0"></label>',
        '確認相符',
        (f) =>
          write('payments/check', {
            order_id: o.id,
            shift_id: ref.shift_id,
            amount_minor: Number(f.get('amount')) * 100,
            bank_suffix: f.get('suffix'),
          }),
      )
    if (action === 'deliver')
      return ask(
        '確認已退現 ' + money(o.reserved_minor),
        '確定已將現金交給顧客？請勿重複交付。',
        '已交付現金',
        () =>
          write('refunds/deliver', {
            command_id: ref.command_id,
            shift_id: ref.shift_id,
            order_id: o.id,
            refund_id: o.refund_id,
          }),
      )
    if (action === 'remake') return remake(o, ref)
    if (action === 'handover') return write('handover', ref)
    if (action === 'kitchen_fallback')
      return ask('廚房離線代完成 · #' + o.number,
        '僅限廚房平板斷線或沒電時使用。請確認剩餘廚房餐點都已做好。這項操作不會完成飲品。',
        '確認代完成', () => write('progress', { ...ref, action }))
    if (['finish', 'complete', 'complete_drinks', 'accept', 'start'].includes(action))
      return write('progress', { ...ref, action: line ? 'complete' : action, item_id: line })
  }
  render()
  if (action === 'add' || action === 'copy') $('.cartlist').scrollTop = 1e6
}
// Keep independent folds when a cart update or server notification redraws the view.
main.addEventListener('toggle', (e) => {
  const group = e.target
  if (group.matches('details[data-category]')) expandedCategories.set(group.dataset.category, group.open)
}, true)
main.addEventListener('input', (e) => {
  if (history && e.target.id === 'record-query') {
    history.query = e.target.value
    $('#record-list').innerHTML = recordList(history.data, history, owner, state, offline)
  }
})
main.addEventListener('change', (e) => {
  const input = e.target
  if (history && input.id === 'record-day') {
    const day = input.value
    input.value = history.data.business_date
    return run(() => openRecords(day))
  }
  if (history && ['record-shift', 'record-kind'].includes(input.id)) {
    if (input.id === 'record-shift') history.shift = input.value
    else history.kind = input.value
    return render()
  }
  if (!input.matches('.menu-option input')) return
  if (input.checked) selectedSkus.add(input.value)
  else selectedSkus.delete(input.value)
  $('.menu-selection b').textContent = `已選取 ${selectedSkus.size} 項`
  $('[data-action="apply-menu"]').disabled = !selectedSkus.size
  $('[data-action="select-menu"][data-id=""]').disabled = !selectedSkus.size
})
document.addEventListener('pointerdown', (e) => {
  // Keep the input focused and the tablet keyboard open while checking a password.
  if (e.target.closest('.password-toggle')) e.preventDefault()
})
document.addEventListener('click', (e) => {
  const toggle = e.target.closest('.password-toggle')
  if (toggle) return showPassword(toggle, toggle.getAttribute('aria-pressed') !== 'true')
  const b = e.target.closest('[data-action]')
  if (b && state) {
    unlock()
    run(() => click(b.dataset.action, b.dataset.id))
  }
})
queue.onChange(async () => {
  if (owner) {
    await local()
    render()
  }
})
function startUpdates() {
  install().catch(() => {
    if (!navigator.serviceWorker?.controller) notice('離線畫面尚未就緒，正在重試')
    if (navigator.onLine) setTimeout(startUpdates, 60000)
    else window.addEventListener('online', startUpdates, { once: true })
  })
}
startUpdates()
window.addEventListener('online', refresh)
window.addEventListener('offline', () => {
  live = false
  offline = true
  render()
})
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    const toggle = $('.password-toggle[aria-pressed="true"]')
    if (toggle) showPassword(toggle, false)
  } else refresh()
})
setInterval(() => {
  if (state || !$('#login')) refresh()
}, 4500)
refresh()
