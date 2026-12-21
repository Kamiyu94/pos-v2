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
  bankLines,
  empty,
  login,
  register,
  config,
  manageMenu,
  orderTree,
  orderPane,
  board,
  pendingReturns,
  refundableLines,
  extra,
  records,
  recordList,
  remakeForm,
  active,
  password,
  passwordField,
  reason,
  suffix,
  counts,
  units,
  exchangeFields,
  exchangeHistory,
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
  reportData = null,
  syncing = false
const messages = {
  PASSWORD_INVALID: '請輸入 8 至 256 字的新密碼',
  PASSWORD_UNCHANGED: '請使用與原密碼不同的新密碼',
  PASSWORDS_MUST_DIFFER: '店主與廚房密碼不能相同',
  INGREDIENT_INVALID: '配料已變更，請重新點選',
  INGREDIENT_PAID: '此配料未開放免費加量，請核對菜單設定與付費加料',
  ADDON_INVALID: '加料不適用或已變更，請重新點選',
  FALLBACK_REASON_REQUIRED: '請填寫代完成原因',
  ERP_KEY_NOT_CONFIGURED: '請維護人員安裝 ERP 驗簽公鑰並重啟 POS',
  RECEIPT_OUTDATED: '已有較新的回條，請至 ERP 重新下載',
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
  MENU_SELECTION_STALE: '菜單已更新，請返回後重新操作。',
  MENU_ORDER_INVALID: '排序項目不完整或分組有誤，請返回後重新排序。',
  SKU_UNAVAILABLE: '品項已移除，請重新查看菜單。',
  MENU_RESET_STALE: '菜單或班次已變更，請返回重新核對。',
  OPENING_CHANGED: '營業日或前班已變更。請返回並重新開啟「輸入開班現金」核對。',
  SHIFT_EXISTS: '目前已有班次，請先完成關帳。',
  MENU_INVALID: '菜單格式有誤',
  BANK_ALREADY_RESOLVED: '此單已處理或不適用未入帳處理，請核對出餐記錄，勿重收。',
  BANK_REASON_REQUIRED: '請填寫未入帳處理原因',
  KITCHEN_ONLINE: '廚房已連線，不能代完成。請由廚房確認餐點。',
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
  SHIFT_NOT_FOUND: '查無該日班次，請重新選擇',
  SHIFT_NOT_OPEN: '班次已變更，請重新查看',
  HANDOVER_REQUIRED: '還有未出餐訂單，請到出餐進度處理',
  INVALID_INPUT: '輸入內容不完整或格式錯誤',
  RECOUNT_LIMIT: '本班已覆點一次',
  RETENTION_INVALID: '保留數量超過可用數量',
  EXCHANGE_CHANGED: '換鈔紀錄已更新，請返回查看最新面額，勿重複換鈔。',
  EXCHANGE_INVALID: '換出與換入須等額且大於零，同一面額只能填一邊。',
  EXCHANGE_UNAVAILABLE: '換出數量超過可用數量，請重新確認。',
  REFUND_UNAVAILABLE: '本次退款已處理或紀錄有異動，請返回核對',
  REFUND_ITEMS_INVALID: '品項已退或無法退款，請重新核對原單',
  REFUND_MISMATCH: '請核對退款金額並填寫原因',
  ORDER_BUSY: '這張單還有退款或補做進行中，請先完成',
}
function notice(text) {
  const el = $('#notice')
  el.textContent = text
  el.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => (el.hidden = true), 5500)
}
const presets = {
  bell: ['雙音鈴', 660, 880],
  chime: ['清脆三音', 784, 988, 1175],
  soft: ['柔和提示', 523, 659],
  till: ['收銀叮咚', 1175, 880],
}
const soundTypes = { notice: '通知音效', payment: '收銀音效' }
let sounds = {
  notice: { mode: 'bell', volume: 60 },
  payment: { mode: 'till', volume: 60 },
}
const loadedSounds = queue.readSounds().then((saved) => {
  if (saved) sounds = saved
}).catch(() => { /* Keep built-in sounds if local storage is unavailable. */ })
function unlock() {
  if (!window.AudioContext) return
  try {
    audio ??= new AudioContext()
    if (audio.state !== 'running') audio.resume().catch(() => {})
  } catch { /* The visual notification must still be delivered. */ }
}
function playSound(choice) {
  if (!choice.volume || audio?.state !== 'running') return
  const volume = choice.volume / 100
  const out = audio.createGain()
  out.gain.value = volume
  out.connect(audio.destination)
  if (choice.mode === 'custom' && choice.samples?.length) {
    const source = audio.createBufferSource()
    source.buffer = audio.createBuffer(1, choice.samples.length, 24000)
    source.buffer.copyToChannel(choice.samples, 0)
    source.connect(out)
    source.start()
    return
  }
  const [, ...notes] = presets[choice.mode] || presets.bell
  for (const [i, hz] of notes.entries()) {
    const tone = audio.createOscillator()
    const gain = audio.createGain()
    const t = audio.currentTime + i * 0.17
    tone.frequency.value = hz
    gain.gain.setValueAtTime(0.20, t)
    gain.gain.exponentialRampToValueAtTime(0.001, t + 0.32)
    tone.connect(gain)
    gain.connect(out)
    tone.start(t)
    tone.stop(t + 0.34)
  }
}
function chime(kind) {
  try { playSound(sounds[kind]) } catch { /* Never interrupt payment or synchronization. */ }
}
function alertOrder(text) {
  notice(text)
  chime('notice')
}
async function readClip(file) {
  if (!file.size || file.size > 2 * 1024 * 1024) throw new Error('請選擇 2 MB 以內的短音檔')
  // Store only the short audio samples, never the filename, original file or metadata.
  let decoded
  try {
    const context = new OfflineAudioContext(1, 1, 24000)
    decoded = await context.decodeAudioData(await file.arrayBuffer())
  } catch {
    throw new Error('無法讀取音檔，請改用 MP3 或 WAV')
  }
  if (decoded.duration > 5) throw new Error('請選擇 5 秒以內的音檔')
  const samples = new Float32Array(decoded.length)
  for (let i = 0; i < decoded.numberOfChannels; i++) {
    const channel = decoded.getChannelData(i)
    for (let j = 0; j < samples.length; j++) samples[j] += channel[j] / decoded.numberOfChannels
  }
  return samples
}
async function settings() {
  await loadedSounds
  const choices = structuredClone(sounds)
  const kinds = owner ? ['notice', 'payment'] : ['notice']
  const editor = (kind) => {
    const choice = choices[kind]
    return `<fieldset class="sound-box" data-sound="${kind}">
      <legend>${soundTypes[kind]}</legend>
      <div class="sound-row"><select aria-label="${soundTypes[kind]}種類">
        ${Object.entries(presets).map(([value, [title]]) =>
          `<option value="${value}" ${choice.mode === value ? 'selected' : ''}>${title}</option>`).join('')}
        <option value="custom" ${choice.mode === 'custom' ? 'selected' : ''}>自訂音檔</option></select>
        <button type="button" class="preview">試聽</button></div>
      <label class="clip" hidden><span>${choice.samples ? '已儲存音檔，可選新檔替換' : '選擇音檔'} · 最長 5 秒，最多 2 MB</span>
        <input type="file" accept="audio/*"></label>
      <label class="sound-row">音量<input type="range" min="0" max="100" value="${choice.volume}">
        <output>${choice.volume}%</output></label>
      <small>${kind === 'payment' ? '主機確認收到收款紀錄時播放，離線暫存時不播放。' : '音量為 0 時仍顯示畫面通知。'}</small>
    </fieldset>`
  }
  const getChoice = async (kind) => {
    const box = form.querySelector('[data-sound="' + kind + '"]')
    const mode = box.querySelector('select').value
    const volume = box.querySelector('input[type=range]').valueAsNumber
    if (mode !== 'custom') return { mode, volume }
    const file = box.querySelector('input[type=file]').files[0]
    const samples = file ? await readClip(file) : choices[kind].samples
    if (!samples) throw new Error('請選擇' + soundTypes[kind] + '的音檔')
    return { mode, volume, samples }
  }
  ask('本機設定',
    (owner ? btn('change-password', '更改密碼', '', '', offline) : '') +
    '<p class="muted">音效只儲存在這台裝置。切換至內建音效並儲存，會移除該自訂音檔。</p>' +
    kinds.map(editor).join(''), '儲存音效', async () => {
      for (const kind of kinds) choices[kind] = await getChoice(kind)
      try {
        await queue.saveSounds(choices)
      } catch { throw new Error('無法儲存音效，請確認此裝置有足夠空間。') }
      sounds = choices
      notice('本機音效已儲存')
    })
  for (const kind of kinds) {
    const box = $('[data-sound="' + kind + '"]')
    const select = box.querySelector('select')
    select.onchange = () => { box.querySelector('.clip').hidden = select.value !== 'custom' }
    select.onchange()
    box.querySelector('input[type=range]').oninput = (e) => {
      box.querySelector('output').textContent = e.target.value + '%'
    }
    box.querySelector('.preview').onclick = () => {
      unlock()
      run(async () => {
        $('#form > .error').textContent = ''
        if (!audio) throw new Error('此瀏覽器不支援試聽')
        await audio.resume()
        const choice = await getChoice(kind)
        if (!choice.volume) return notice('目前音量為 0')
        playSound(choice)
      })
    }
  }
}
function changePassword() {
  ask('更改密碼',
    '<label>更改哪個帳號<select name="username"><option value="owner">店主（收銀）</option><option value="worker">廚房</option></select></label>' +
    '<p>請輸入目前的店主密碼。新密碼至少 8 個字，兩個帳號的密碼不能相同。更改後，該帳號需重新登入。</p>' +
    password + passwordField('new-secret', '新密碼', 'new_password') +
    passwordField('repeat-secret', '再次輸入新密碼', 'repeat'), '確認更改', async (f) => {
      const username = f.get('username')
      const secret = f.get('new_password')
      if (secret !== f.get('repeat')) throw new Error('兩次輸入的新密碼不同')
      if ([...secret].length < 8 || !secret.trim()) throw new Error(messages.PASSWORD_INVALID)
      await api('accounts/' + username + '/password', { owner_password: f.get('password'), new_password: secret })
      if (username === 'owner') signedOut()
      notice(username === 'owner' ? '店主密碼已變更，請重新登入' : '廚房密碼已變更，請在廚房平板重新登入')
    })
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
    if (path === 'payments/review' && data.error === 'MENU_CHANGED')
      e.message = body.confirm_original_price || !body.original.lines.some(line =>
        Object.values(line.ingredients || {}).includes('extra'))
        ? '無法核對原單版本、配方或金額。請保留待查單並下載原單，請勿重收。'
        : '原單與收款時的菜單不同。若僅調價，請核對原價並勾選確認。請勿重收。'
    e.status = r.status
    e.code = data.error
    e.rejected = r.status >= 400 && r.status < 500
    throw e
  }
  if (path === 'state') {
    // Anchor offline timestamps to the host clock even when the tablet clock is skewed.
    const stamp = Date.parse(r.headers.get('X-POS-Time'))
    if (Number.isFinite(stamp)) data.hostOffset = stamp - Date.now()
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
  for (const toggle of f.querySelectorAll('.password-toggle')) {
    showPassword(toggle, false)
    document.getElementById(toggle.getAttribute('aria-controls')).value = ''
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
  reportData = null
  $('#sync').hidden = true
  $('#overnight').hidden = true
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
let beating = false
async function heartbeat() {
  if (beating || !state || owner || document.hidden || offline || !navigator.onLine) return
  beating = true
  try {
    const result = await api('kitchen/heartbeat', {})
    if (state && !owner && result.cursor !== state.cursor) refresh()
  } catch {
    // A missed beat is not evidence that a kitchen order failed. Refresh the actual state.
    if (state && !owner) refresh()
  } finally {
    beating = false
  }
}
setInterval(heartbeat, 3000)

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
    `<span class="${live ? 'live' : 'warn'}">${offline ? '離線' : live ? '● 即時連線' : '正在重連'}</span>${btn('sound', audio?.state === 'running' ? '試音' : '開啟音效')}${btn('settings', '設定')}${btn('logout', '登出')}`
}
function render() {
  if (!state) return
  const s = state
  const overnight = $('#overnight')
  overnight.hidden = !s.shift_day || (!offline && s.shift_day === s.today)
  overnight.textContent = overnight.hidden ? '' :
    `${offline ? '離線' : '已跨午夜'} · 本班營業日 ${s.shift_day}，關帳前的訂單都歸本班`
  const ready = s.orders.filter((o) => o.status === 'ready' && !o.refund_pending && !o.needs_check).length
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
    .map(([key, label]) => btn('tab', label, key === tab ? 'on' : '', key, busy))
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
  const opened = new Set([...main.querySelectorAll('details[data-fold][open]')].map(d => d.dataset.fold))
  if (owner && tab === 'sync') main.innerHTML = queueList(queued)
  else if (owner && tab === 'report' && reportData)
    main.innerHTML = reports(reportData, state, offline)
  else if (tab === 'menu' && owner && menuMode && s.menu_token)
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
  else main.innerHTML = board(s, owner, offline)
  for (const d of main.querySelectorAll('details[data-fold]')) d.open = opened.has(d.dataset.fold)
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
function cashierAlert(order, prior, lastSeq) {
  if (['handed', 'cancelled'].includes(order.status) || order.refund_pending) return ''
  const pendingDrink = (i) => !i.cancelled && i.route === 'cashier_drink' && i.status !== 'completed'
  const drinks = order.lines.filter(pendingDrink).length
  const ready = order.needs_check ? '請先核對轉帳' : '可出餐'
  if (order.kitchen_ready_id && (prior ? prior.kitchen_ready_id !== order.kitchen_ready_id
    : order.kitchen_ready_seq > lastSeq || order.can_resolve))
    return `#${order.number} 製作區已完成，` + (drinks ? `尚有 ${drinks} 份飲品待完成` : ready)
  if (!prior || drinks) return ''
  // A cancellation alone must not be announced as a finished drink.
  const before = new Set(prior.lines.filter(pendingDrink).map((i) => i.id))
  if (order.lines.some((i) => before.has(i.id) && !i.cancelled && i.status === 'completed'))
    return `#${order.number} 飲品已完成，` + (order.status === 'ready' ? ready : '等待製作區')
  return ''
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
  if (modal.open && form.elements.kitchen_confirmed && next.kitchen_status === 'online') {
    modal.close()
    notice(messages.KITCHEN_ONLINE)
  }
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
      if (owner) {
        const alert = cashierAlert(o, old, lastSeq)
        if (alert) alerts.push(alert)
      } else if (!old && active(o)) alerts.push('#' + o.number + ' 新單')
      else if (o.remake_reason && !old?.remake_reason) alerts.push('#' + o.number + ' 補做')
      else if (o.transfer_action === 'cancel' && !old?.transfer_action) alerts.push('#' + o.number + ' 已撤單，請停做')
      else if (o.lines.some((i, n) => i.cancelled && !old?.lines[n]?.cancelled))
        alerts.push('#' + o.number + ' 有餐點取消')
    }
    if (alerts.length) alertOrder(alerts.join('、'))
  }
  const previous = reportData
  const refreshReport = owner && tab === 'report' && previous && !offline &&
    (previous.cursor !== next.cursor || oldOffline)
  if (refreshReport) {
    const data = await fetchReport(previous.business_date, previous.shift_id)
    if (reportData === previous) reportData = data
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
    reload || refreshReport ||
    prior?.today !== next.today ||
    prior?.kitchen_status !== next.kitchen_status ||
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
    if (!owner && (!prior || oldOffline || prior.actor.id !== next.actor.id)) heartbeat()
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
  $('#back').textContent = '返回'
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
  for (const button of document.querySelectorAll('nav button')) button.disabled = true
  $('#yes').disabled = $('#back').disabled = true
  try {
    await fn()
  } catch (e) {
    const msg = e.rejected
      ? e.message
      : e instanceof TypeError || e.name === 'TimeoutError'
        ? '連線中斷，結果尚未確認，請先重新核對'
        : e.message
    if (e.code === 'KITCHEN_ONLINE' && form.elements.kitchen_confirmed) modal.close()
    if (modal.open) $('#form > .error').textContent = msg
    else notice(msg)
    await refresh()
  } finally {
    busy = false
    for (const button of document.querySelectorAll('nav button')) button.disabled = false
    $('#back').disabled = false
    $('#yes').disabled = !!form.elements.exchanged?.disabled
  }
}
form.onsubmit = (e) => {
  e.preventDefault()
  unlock()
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
    if (sent.includes('confirmed')) chime('payment')
    await local()
    render()
    if (sent.length) await refresh()
    else if (options) notice('原單尚未確認，請保留紀錄並核對')
  } finally {
    syncing = false
  }
}
function transferFields(knownSuffix = null) {
  return (knownSuffix ? '' :
      '<label>顧客轉帳畫面末 4 或 5 碼<input name="customer_suffix" inputmode="numeric" pattern="[0-9]{4,5}" maxlength="5" required></label>') +
    suffix +
    '<label>銀行實際入帳（元）<input name="amount" required inputmode="numeric" type="number" min="0" max="1000000000"></label>' +
    '<label class="check"><input name="observed" type="checkbox" required>已查看店家銀行入帳明細</label>'
}

function bankProof(f, due) {
  const customer_suffix = f.get('customer_suffix')
  const bank_suffix = f.get('suffix')
  const amount_minor = Number(f.get('amount')) * 100
  if (!f.has('observed') || (customer_suffix && customer_suffix !== bank_suffix) || amount_minor !== due)
    throw new Error(messages.BANK_MISMATCH)
  return { customer_suffix, bank_suffix, amount_minor }
}

function payment() {
  if (!queued || !cart.length) throw queue.unavailable()
  if (cart.some((i) => !state.menu.some((m) => m.sku_id === i.line.sku_id)))
    throw new Error('草稿含已移除的餐點，請先移除該項或恢復販售。')
  queue.checkChoices(state.addons, cart.map((i) => i.line), state.menu)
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
        captured_at: new Date(Date.now() + (state.hostOffset || 0)).toISOString(),
        method,
      }
      if (method === 'cash') body.tendered_minor = Number(f.get('cash')) * 100
      else if (f.get('bank_mode') === 'later') body.bank_pending = true
      else {
        const proof = bankProof(f, due)
        Object.assign(body, { bank_observed: true, customer_suffix: proof.customer_suffix,
          bank_suffix: proof.bank_suffix, bank_received_minor: proof.amount_minor })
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
        '已存本機 · ' + (method === 'cash' ? '找零 ' + money(body.tendered_minor - due) : body.bank_pending ? '轉帳待核對' : '已核對轉帳'),
      )
      if (!offline) flush().catch((e) => notice(e.message))
    },
  )
  const method = form.elements.method
  method.onchange = () => {
    $('#yes').textContent = '確認收款'
    $('#yes').disabled = false
    if (method.value === 'bank') {
      $('#tender').innerHTML = `<label>入帳核對<select name="bank_mode">
        <option value="later">轉帳待核對，先送製作</option><option value="now">現在核對入帳</option>
        </select></label><div id="bank-fields" class="stack"></div>`
      const mode = form.elements.bank_mode
      mode.onchange = () => {
        const later = mode.value === 'later'
        $('#bank-fields').innerHTML = later
          ? '<p>請先看顧客的轉帳畫面。送出後可在「出餐進度」核對，核對前不能出餐或退現。</p>'
          : transferFields()
        $('#yes').textContent = later ? '先送製作' : '確認收款'
        $('#form > .error').textContent = ''
      }
      mode.onchange()
      return
    }
    $('#tender').innerHTML = `<label>實收（元）<input type="number" min="${due / 100}" name="cash" max="1000000000" inputmode="numeric" required value="${due / 100}"></label><div class="price" id="change" aria-live="polite">找零 $0</div>`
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
    line = item.line,
    p = state.menu.find((m) => m.sku_id === line.sku_id && m.catalog_version_id === line.catalog_version_id)
  if (!p) throw new Error('菜單已變更，請移除這份餐點後重新點選')
  const modifier = (name, label, current, allowExtra) =>
    `<label>${esc(label)}<select name="${name}">${Object.entries(sauceLabels)
      .filter(([key]) => key !== 'extra' || allowExtra)
      .map(([key, text]) => `<option value="${key}" ${current === key ? 'selected' : ''}>${text}</option>`)
      .join('')}</select></label>`
  const ingredients = (p.ingredients || []).map((i) =>
    modifier('ingredient-' + i.id, i.name, line.ingredients?.[i.id], i.extra_key && i.free_extra)).join('')
  const sauces = p.sauces.map((s) => modifier(s.id, s.name, line.sauces[s.id], true)).join('')
  const options = state.addons.filter((a) => queue.applies(a, p))
  queue.checkChoices(options, [line], [p])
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
    (ingredients && '<b>基本配料</b>' + ingredients) +
    (sauces && '<b>基本醬料</b>' + sauces) +
    (add && '<b>付費加料</b>' + add) + `<label>備註<input name="note" maxlength="200" value="${esc(line.note)}"></label>`,
    '儲存',
    async (f) => {
      item.pricedAddons = []
      line.note = f.get('note').normalize('NFC')
      line.addons = []
      item.due = p.price_minor
      const notes = []
      delete line.ingredients
      for (const i of p.ingredients || []) {
        const level = f.get('ingredient-' + i.id)
        if (level === 'normal') continue
        line.ingredients ??= {}
        line.ingredients[i.id] = level
        notes.push(i.name + sauceLabels[level])
      }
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

function transferDetails() {
  return bankLines(state.orders.filter(o => o.method === 'bank').map(o => ({
    number:o.number, suffix:o.bank_suffix, amount:o.due_minor, refund:o.refunded_minor,
    pending:o.reserved_minor, checked:!o.needs_check,
  })))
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
  if (state.pending_cross?.length) return panel(pendingReturns(state, offline))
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
        transferDetails() + btn('tab', cart.length ? '返回點餐' : '查看出餐進度', 'primary', cart.length ? 'sale' : 'board'),
    )
  const bank = state.bank_reconciliation
  if (!b)
    return panel(
      `<p>銀行轉帳 ${bank.transfer_count} 筆　應入帳總額 ${money(bank.expected_minor)}</p>
      ${transferDetails()}<p>請先清點抽屜內現金，送出後才會顯示帳面現金，再核對銀行入帳。</p>` +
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
    <div class="panel stack"><div class="row"><h2>備用金換鈔</h2>${btn('exchange', '等額換鈔')}</div>
      <p>完成盤點或覆點後，如需調整留存面額，可先等額換鈔。</p>
      ${exchangeHistory(b.exchanges.filter(e => e.count_id === b.count.count_id))}
    </div>
    <div class="panel stack"><h2>銀行入帳核對</h2>${bankSummary(bank)}${transferDetails()}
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
    ${transferDetails()}<label>銀行實際入帳金額（元）<input required type="number" name="actual" min="0" max="1000000000" inputmode="numeric"></label>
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
function exchangeDialog() {
  const b = state.balance
  const ref = { ...command(), count_id: b.count.count_id, previous_id: b.exchange_id }
  const entries = (data, prefix) => Object.fromEntries(units
    .filter(n => Number(data.get(prefix + n)))
    .map(n => [n * 100, Number(data.get(prefix + n))]))
  const sum = rows => Object.entries(rows).reduce((total, [u, n]) => total + Number(u) * n, 0)
  function amounts(data) {
    const outgoing = entries(data, 'out-'), incoming = entries(data, 'in-')
    const given = sum(outgoing), taken = sum(incoming)
    const valid = given > 0 && given === taken && !Object.keys(outgoing).some(u => incoming[u])
    return { outgoing, incoming, given, taken, valid }
  }
  ask('備用金等額換鈔', exchangeFields(b.available), '登記換鈔', async f => {
    const { outgoing, incoming, valid } = amounts(f)
    if (!valid || !f.has('exchanged')) throw new Error(messages.EXCHANGE_INVALID)
    await queue.guardCount(state, pending => api('shifts/exchange', { ...ref, outgoing, incoming, pending }))
    await refresh()
    notice('已登記換鈔，留存數量將以換後面額計算。')
  })
  const update = () => {
    form.elements.exchanged.checked = false
    const { given, taken, valid } = amounts(new FormData(form))
    const mismatch = !valid || !!form.querySelector('.exchange-grid :invalid')
    const output = $('#exchange-total')
    output.textContent = '換出 ' + money(given) + ' · 換入 ' + money(taken) +
      (given || taken ? mismatch ? ' · 請核對金額及數量' : ' · 等額' : '')
    output.classList.toggle('error', mismatch && !!(given || taken))
    form.elements.exchanged.disabled = mismatch
    $('#yes').disabled = mismatch
  }
  $('.exchange-grid').oninput = update
  update()
}

function countDialog(action) {
  const b = state.balance,
    closing = action === 'close',
    exception = !!(b?.difference_minor || state.bank_reconciliation?.difference_minor)
  const ref = command()
  const opening = action === 'open'
  if (opening && !state.opening) throw new Error('主機的開班資料尚未就緒，請連線後重新載入。')
  const retained = opening ? state.opening.retained.filter(d => d.count) : []
  const prior = retained.reduce((sum, d) => sum + d.denomination_minor * d.count, 0)
  if (opening) Object.assign(ref, { shift_id: uuid(), opening_token: state.opening.token })
  if (closing) Object.assign(ref, { exchange_id: b.exchange_id, count_id: b.count.count_id, bank_check_id: state.bank_reconciliation.check_id, exception })
  const heading = {
    open: '開班現金',
    count: '抽屜實點',
    recount: '覆點 · 僅限一次',
    close: '確認留存與取出',
  }[action]
  ask(
    heading,
    (opening ? `<section class="opening-summary">
      <strong>本班營業日 ${esc(state.today)}</strong>
      ${state.opening.previous_day ? `<p>前班（${esc(state.opening.previous_day)}）留存 ${money(prior)}</p>` : ''}
      ${prior ? '<p>已帶入前班數量，請依抽屜實點調整。</p>' : '<p>請輸入各面額數量，未填視為 0。</p>'}
      </section>` : `<p>${closing ? '請輸入各面額留存數量，其餘取出。千元及兩千元鈔預設不留。' : '請輸入各面額數量，未填視為 0。'}</p>`) +
      counts(closing ? b.available : null, retained, closing && !!b.exchange_id) +
      (prior ? '<label class="check"><input id="handoff-confirm" type="checkbox" required>已核對本班各面額與開班金額</label>' : '') +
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
      let pieces = 0
      for (const cell of form.querySelectorAll('[data-withdraw]')) {
        const input = form.elements.namedItem(cell.dataset.withdraw)
        const take = Number(input.max) - Number(input.value)
        pieces += take
        cell.textContent = input.validity.valid ? take : '請核對'
        const amount = cell.parentElement.querySelector('[data-subtotal]')
        amount.textContent = input.validity.valid ? '小計 ' + money(Number(cell.dataset.withdraw) * 100 * take)
          : money(Number(cell.dataset.withdraw) * 100) + ' 留存數量有誤'
        amount.classList.toggle('error', !input.validity.valid)
      }
      const invalid = !!form.querySelector('.denoms :invalid')
      $('#subtotal').classList.toggle('error', invalid)
      if (invalid) {
        $('#subtotal').textContent = b.exchange_id ? '請核對保留數量，不可超過換後數量' : '請核對保留數量，不可超過實盤數量'
        return
      }
      $('#subtotal').textContent = '保留零用金 ' + money(value) + ' · 取出 ' + pieces +
        ' 張／枚 · 總應取出金額 ' + money(b.count.total_minor - value)
    } else if (prior) {
      const delta = value - prior
      const changed = retained.some(d => Number(form.elements.namedItem(String(d.denomination_minor / 100)).value) !== d.count)
      const message = delta ? (delta > 0 ? '比前班多 ' : '比前班少 ') + money(Math.abs(delta))
        : changed ? '總額相同，面額已調整' : '與前班留存相符'
      $('#subtotal').textContent = '開班合計 ' + money(value) + ' · ' + message
      $('#subtotal').classList.toggle('error', !!delta)
      $('#handoff-confirm').checked = false
    } else $('#subtotal').textContent = '合計 ' + money(value)
  }
  $('.denoms').oninput = sum
  sum()
}
function resolveTransfer(o, ref, cash) {
  if (!owner || offline || !o.can_resolve || !o.needs_check) throw new Error(messages.BANK_ALREADY_RESOLVED)
  const title = cash ? '改付現金' : '取消未入帳訂單'
  ask(title + ' · #' + o.number,
    `<b>原應收 ${money(o.due_minor)}</b><p>請先查看店家銀行明細。若只是延遲入帳，請保留待核對，避免重收。</p>` +
    (cash ? `<label>實收現金（元）<input name="cash" type="number" required inputmode="numeric" min="${o.due_minor/100}" max="1000000000"></label>
       <b id="change" aria-live="polite"></b>`
      : '<p class="error">整筆撤單，通知廚房停做。不會退現或扣庫存，已製作餐點請另核對耗料。</p>') +
    '<label>處理原因<input required maxlength="200" name="reason"></label>' +
    `<label class="check"><input type="checkbox" required name="verified">已核實轉帳未入帳，${cash ? '並已收到現金' : '確認整筆取消且沒有收款'}</label>` + password,
    cash ? '確認收現' : '確認撤單', async f => {
      if (!f.has('verified') || !f.get('reason').trim()) throw new Error(messages.BANK_REASON_REQUIRED)
      const tendered = cash ? Number(f.get('cash')) * 100 : null
      if (cash && (!Number.isSafeInteger(tendered) || tendered < o.due_minor)) throw new Error('請核對實收現金')
      if (!navigator.onLine || offline) throw new Error('未能確認連線，請先核對原單，勿重收。')
      const result = await write('payments/resolve', {
        ...ref, action: cash ? 'cash' : 'cancel', tendered_minor: tendered,
        reason: f.get('reason').trim().normalize('NFC'), password: f.get('password'),
      })
      if (cash) chime('payment')
      notice('#' + o.number + (cash ? ' 已改收現金 · 找零 ' + money(result.change_minor) : ' 已撤單，請確認廚房已停做'))
    })
  if (cash) {
    const field = form.elements.cash
    field.oninput = () => {
      form.elements.verified.checked = false
      const delta = Number(field.value) * 100 - o.due_minor
      $('#change').textContent = (delta < 0 ? '尚差 ' : '找零 ') + money(Math.abs(delta))
      $('#change').classList.toggle('error', delta < 0)
    }
    field.oninput()
  }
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
function refund(o, original) {
  const ref = orderRef(o)
  const source = original ? `原單 ${history.data.business_date} 第 ${original.number} 班 #${esc(o.number)}` : ''
  if (original) {
    ref.original_shift_id = original.id
    ref.revision = o.refund_revision || o.revision
  }
  const lines = refundableLines(o)
  const label = i => `${i.position}. ${esc(i.name)} · ${esc(i.size)}　${money(i.due_minor)}${extra(i) ? `<br><small>${esc(extra(i))}</small>` : ''}`
  ask(
    original ? '跨班退款' : '取消餐點 · #' + o.number,
    (original ? `<p><b>${source}</b> · ${o.method === 'bank' ? '轉帳' : '現金'}</p>
      <p>請勾選退現品項。原班關帳金額不變，本班退現時請從抽屜取款。</p>` : '') +
    lines
      .map(
        (i) =>
          `<label class="remake-choice"><input type="checkbox" name="items" value="${i.id}"><span>${label(i)}</span></label>`,
      )
      .join(''),
    '退款試算',
    async (f) => {
      const { command_id, ...quote } = ref
      quote.item_ids = f.getAll('items')
      if (!quote.item_ids.length) throw new Error('請選擇要退款的品項')
      const q = await api('refunds/quote', quote)
      const selected = lines.filter(i => quote.item_ids.includes(i.id))
      ask(
        '核准退現 ' + money(q.refund_minor),
        (original ? `<b>${source}</b>${selected.map(i => `<p>${label(i)}</p>`).join('')}
          <p>退款列入 ${state.shift_day} 第 ${state.shift_number} 班。${o.method === 'bank' ? '原轉帳入帳不變，請退現金。' : ''}</p>` : '') +
          `<p>退款後原單剩餘 ${money(q.remaining_due_minor)}。核准後請另行確認已退現。</p>` +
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
function ingredientPolicy() {
  const menu_token = state.menu_token
  const choices = new Map()
  for (const p of [...state.menu, ...state.removed_menu]) {
    for (const i of p.ingredients || []) {
      if (!choices.has(i.extra_key)) choices.set(i.extra_key, { ...i, products: [] })
      choices.get(i.extra_key).products.push(p.name + ' · ' + p.size)
    }
  }
  if (!choices.size) return notice('目前沒有可設定的餐點配料')
  const rows = [...choices.values()].map((i) =>
    `<label class="check"><input type="checkbox" name="allowed" value="${esc(i.extra_key)}" ${i.free_extra ? 'checked' : ''}>
      <span><b>${esc(i.name)}（${esc(i.unit)}）</b><br><small>${esc(i.products.join('、'))}</small></span></label>`,
  ).join('')
  ask(
    '免費加量設定',
    `<p>只勾選可免費加量的配料。未勾選的配料仍可選正常、不加、少量。需收費的主料請用「付費加料」。</p>
     <div class="menu-review">${rows}</div>
     <p>設定適用於使用同一配料的所有餐點。新增或更名後預設不開放。</p>` + password,
    '儲存設定',
    async (f) => {
      const allowed = f.getAll('allowed')
      await write('menu/ingredient-policy', { menu_token, allowed, password: f.get('password') })
      notice(`已開放 ${allowed.length} 種配料免費加量`)
    },
  )
}
// Capture only the grip so the rest of the row still scrolls on touch screens.
function dragOrder(list, move) {
  let drag
  function preview() {
    if (!list.isConnected) return
    const { top, bottom } = list.getBoundingClientRect()
    const y = drag.y
    const delta = y < top + 28 ? -7 : y > bottom - 28 ? 7 : 0
    const before = list.scrollTop
    if (delta) list.scrollTop += delta
    const rows = list.children
    let target = 0
    while (target < rows.length - 1 && y >= rows[target].getBoundingClientRect().bottom) target++
    if (target !== drag.target) {
      rows[drag.target].classList.remove('drop-before', 'drop-after')
      if (target !== drag.from)
        rows[target].classList.add(target < drag.from ? 'drop-before' : 'drop-after')
      drag.target = target
    }
    if (list.scrollTop !== before) drag.frame = requestAnimationFrame(preview)
  }
  list.onpointerdown = (e) => {
    if (busy || drag || e.button !== 0 || !e.isPrimary || !e.target.closest('.sort-grip')) return
    e.preventDefault()
    const row = e.target.closest('li')
    const from = Number(row.dataset.index)
    drag = { id: e.pointerId, from, target: from, y: e.clientY }
    list.setPointerCapture(e.pointerId)
    row.classList.add('sorting')
  }
  list.onpointermove = (e) => {
    if (drag?.id !== e.pointerId) return
    drag.y = e.clientY
    cancelAnimationFrame(drag.frame)
    preview()
  }
  list.onpointerup = list.onpointercancel = list.onlostpointercapture = (e) => {
    if (drag?.id !== e.pointerId) return
    const { from, target, frame } = drag
    drag = null
    cancelAnimationFrame(frame)
    list.children[from].classList.remove('sorting')
    list.children[target].classList.remove('drop-before', 'drop-after')
    if (e.type === 'pointerup' && !busy && from !== target) move(from, target)
  }
}

function sortMenu() {
  const { menu_token, menu } = state
  const tree = orderTree(menu)
  const path = []
  let reset = false
  ask('自訂菜單排序', '<div id="menu-sort" tabindex="-1" autofocus></div>' + password, '儲存排序', async (f) => {
    const sku_ids = reset ? null : tree.flatMap((category) =>
      category.children.flatMap((product) => product.children.map((size) => size.sku)))
    await write('menu/order', { menu_token, sku_ids, password: f.get('password') })
    notice(reset ? '已恢復 ERP 預設排序' : '已儲存菜單排序')
  })
  $('#back').textContent = '取消排序'
  const pane = $('#menu-sort')
  function show() {
    const rows = path.at(-1)?.children || tree
    pane.innerHTML = orderPane(path, rows, reset)
    $('#yes').textContent = reset ? '確認恢復預設' : '儲存排序'
    const list = pane.querySelector('.sort-list')
    function move(from, to, direction) {
      const scroll = list.scrollTop
      rows.splice(to, 0, ...rows.splice(from, 1))
      show()
      const next = pane.querySelector('.sort-list')
      next.scrollTop = scroll
      const row = next.children[to]
      row.scrollIntoView({ block: 'nearest' })
      if (direction) {
        const button = row.querySelector(`[data-sort="${direction}"]`)
        const focus = button.disabled ? row.querySelector('button:enabled') : button
        focus?.focus({ preventScroll: true })
      }
    }
    if (list) dragOrder(list, move)
    pane.onclick = (e) => {
      const button = e.target.closest('[data-sort]')
      if (!button || busy) return
      const action = button.dataset.sort
      const i = Number(button.closest('li')?.dataset.index)
      if (action === 'reset') reset = !reset
      if (action === 'back') path.pop()
      if (action === 'open') path.push(rows[i])
      if (action === 'up' || action === 'down') return move(i, i + (action === 'up' ? -1 : 1), action)
      show()
    }
  }
  show()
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
    `<p>將清除第 ${snapshot.menu_version} 版全部 ${snapshot.menu.length + snapshot.removed_menu.length} 個規格，並重設自訂排序、售完、移除標記與免費加量設定。舊菜單、回執、訂單、帳務及付費加料會保留。</p>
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
async function fetchReport(day, shift = '') {
  const params = new URLSearchParams({ business_date: day })
  if (shift) params.set('shift_id', shift)
  const data = await api('reports/daily?' + params)
  if (!owner || data.actor_id !== state?.actor.id) throw new Error('帳號已切換，請重新查詢')
  return data
}
async function showReport(day, shift) {
  reportData = await fetchReport(day, shift)
  render()
}
async function click(action, id) {
  const [key, line] = id.split(':')
  const o = state.orders.find((x) => x.id === key)
  if (action === 'refund-cross' || action === 'deliver-cross') {
    if (!owner || offline || !state.shift_id || state.counted) throw new Error('請在連線且開班後、盤點前操作')
    if (action === 'refund-cross') {
      const shift = history?.data?.shifts.find(s => s.closed && s.orders.some(x => x.id === id))
      if (!shift) throw new Error(messages.ORDER_CHANGED)
      return refund(shift.orders.find(x => x.id === id), shift)
    }
    const r = state.pending_cross?.find(x => x.refund_id === id)
    if (!r) throw new Error(messages.REFUND_UNAVAILABLE)
    const body = { ...command(), order_id: r.order_id, refund_id: id }
    return ask('確認已退現 ' + money(r.amount_minor),
      `<b>原單 ${r.original_day} 第 ${r.original_number} 班 #${esc(r.number)}</b>
       <p>${esc(r.items.join('、'))}</p><p>確定已將本班現金交給顧客？請勿重複交付。</p>`,
      '已交付現金', () => write('refunds/deliver', body))
  }
  if (action === 'sound') {
    if (!audio) throw new Error('此裝置無法播放音效')
    await audio.resume()
    alertOrder(sounds.notice.volume ? '提示音已開啟' : '通知音量為 0，請到設定調整')
    tools()
    return
  }
  if (action === 'settings') return settings()
  if (action === 'change-password' && owner && !offline) return changePassword()
  if (action === 'logout') {
    if (offline) throw new Error('請連線後登出')
    await api('logout', {})
    signedOut()
    return
  }
  if (action === 'report-date' && owner) {
    const today = new Date(state.today + 'T00:00:00Z')
    const yesterday = new Date(today.getTime() - 86400000).toISOString().slice(0,10)
    return showReport(id === 'active' ? state.shift_day : id === 'today' ? state.today : yesterday)
  }
  if (action === 'tab') {
    menuMode = null
    selectedSkus.clear()
    $('#notice').hidden = true
    reportData = id === 'report' ? await fetchReport(state.shift_day || state.today) : null
    expandedCategories.clear()
    tab = id
    history = false
    render()
    return
  }
  if (action === 'history') {
    if (!history) return openRecords(state.shift_day || '')
    history = false
    render()
    return
  }
  if (action === 'today') return openRecords()
  if (action === 'active-day') return openRecords(state.shift_day)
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
    const hasExtra = row.body.lines.some((line) => Object.values(line.ingredients || {}).includes('extra'))
    return ask(
      '核對原單 · ' + money(row.body.expected_minor),
      '<p>已核對現金或轉帳及實際供餐？核准後以原單、原價補登，請勿再收款。</p>' +
        (hasExtra || row.error === 'INGREDIENT_PAID'
          ? '<p>主機會核對收款當時的配料授權。若無法核對，請保留待查單並下載原單交由維護人員確認。</p>' : '') +
        (hasExtra
          ? `<label class="check"><input type="checkbox" name="confirm_original_price">若收款前僅有調價，確認按原單 ${money(row.body.expected_minor)} 補登</label>` : '') +
        reason + password,
      '核准補登',
      (f) => flush({ seq: row.seq, approval: {
        reason: f.get('reason'), password: f.get('password'),
        confirm_original_price: f.has('confirm_original_price'),
      } }),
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
        const result = await r.json()
        reportData = await fetchReport(reportData.business_date, reportData.shift_id)
        render()
        notice([result.financial_state, result.inventory_state].includes('pending')
          ? '回條已驗證，仍有待核對項目，請查看 ERP 匯入紀錄'
          : '已驗證簽章與匯出批次')
      },
    )
  if (action === 'import') return importMenu()
  if (action === 'sort-menu') return sortMenu()
  if (action === 'ingredient-policy') return ingredientPolicy()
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
    const save = (name, price, active, sku_ids = item?.sku_ids || null) => write('addons', {
      sku_ids,
      addon_id: item?.addon_id || uuid(), version_id: uuid(), name, unit_price_minor: price, active,
    })
    if (action === 'toggle-addon') {
      const verb = item.active ? '停用' : '啟用'
      return ask(verb + ' ' + item.name, '既有訂單會保留原有加料及售價。', '確認' + verb,
        () => save(item.name, item.unit_price_minor, !item.active))
    }
    const foods = [...state.menu, ...(state.removed_menu || [])].filter((m) => m.route === 'kitchen')
    const common = new Map([['加大腸', 25], ['加蚵仔', 30], ['加純羹湯', 30]])
    const presets = item ? '' : `<label>常用加料<select name="preset"><option value="">自行輸入</option>
      ${Array.from(common, ([name, price]) => `<option value="${name}">${name} · ${money(price * 100)}</option>`).join('')}</select></label>`
    ask(item ? '編輯加料' : '新增加料',
      presets + `<label>名稱<input required name="name" maxlength="80" value="${esc(item?.name)}"></label>
      <label>售價（元）<input type="number" min="1" name="price" required value="${item ? item.unit_price_minor / 100 : ''}"></label>
      <label>適用範圍<select name="scope"><option value="all">全部餐點（不含飲品）</option>
      <option value="specific" ${item?.sku_ids ? 'selected' : ''}>指定餐點規格</option></select></label>
      <div id="addon-targets">${foods.map((m) => `<label class="check"><input type="checkbox" name="skus"
        value="${m.sku_id}" ${item?.sku_ids?.includes(m.sku_id) ? 'checked' : ''}>${esc(m.name)} · ${esc(m.size)}</label>`).join('') || '請先匯入菜單'}</div>`,
      '儲存', (f) => {
        const selected = f.get('scope') === 'all' ? null : f.getAll('skus')
        if (selected && !selected.length) throw new Error('請至少勾選一種餐點規格')
        return save(f.get('name').trim().normalize('NFC'), Number(f.get('price')) * 100,
          item ? !!item.active : true, selected)
      })
    const fields = form.elements
    fields.scope.onchange = () => { $('#addon-targets').hidden = fields.scope.value === 'all' }
    fields.scope.onchange()
    if (!item) fields.preset.onchange = () => {
      fields.namedItem('name').value = fields.preset.value
      fields.price.value = common.get(fields.preset.value) || ''
    }
    return
  }
  if (action === 'stock')
    return write('availability', {
      ...command(),
      sku_id: id,
      unavailable: !state.menu.find((m) => m.sku_id === id).sold_out,
    })
  if (['count', 'open', 'recount', 'close'].includes(action)) return countDialog(action)
  if (action === 'exchange') return exchangeDialog()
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
    if (action === 'switch-cash' || action === 'void-bank')
      return resolveTransfer(o, ref, action === 'switch-cash')
    if (action === 'refund') return refund(o)
    if (action === 'bankcheck' || (action === 'handover' && o.needs_check)) {
      const due = o.bank_suffix ? o.received_minor : o.due_minor
      return ask(
        '核對轉帳 · #' + o.number,
        `<p>應入帳 ${money(due)}。請先核對入帳，核對完成後再按「確認出餐」。</p>` + transferFields(o.bank_suffix),
        '確認相符',
        async (f) => {
          await write('payments/check', {
            order_id: o.id,
            shift_id: ref.shift_id,
            ...bankProof(f, due),
          })
          if (!o.bank_suffix) chime('payment')
          notice('#' + o.number + ' 轉帳已核對')
        },
      )
    }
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
    if (action === 'kitchen_fallback' && state.kitchen_status === 'online')
      throw new Error(messages.KITCHEN_ONLINE)
    if (action === 'kitchen_fallback')
      return ask('廚房離線代完成 · #' + o.number,
        '僅限廚房平板斷線或沒電時使用。請確認剩餘廚房餐點都已做好。這項操作不會完成飲品。' +
        '<label class="check"><input required type="checkbox" name="kitchen_confirmed">已聯絡廚房，確認平板無法操作且餐點已做好</label>' +
        '<label>代完成原因<input required maxlength="200" name="reason"></label>' + password,
        '確認代完成', (f) => write('progress', { ...ref, action,
          reason: f.get('reason').trim().normalize('NFC'), password: f.get('password') }))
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
  if (reportData && ['report-day','report-shift'].includes(input.id)) {
    const value = input.value
    const date = input.id === 'report-day'
    input.value = date ? reportData.business_date : reportData.shift_id || ''
    return run(() => date ? showReport(value || state.today) : showReport(reportData.business_date, value))
  }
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
    for (const toggle of document.querySelectorAll('.password-toggle[aria-pressed="true"]'))
      showPassword(toggle, false)
  } else {
    if (audio) unlock()
    heartbeat()
    refresh()
  }
})
setInterval(() => {
  if (state || !$('#login')) refresh()
}, 4500)
refresh()
