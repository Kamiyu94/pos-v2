// All financial operations wait for transaction completion, not just IDB request success.
const name = 'peiding-pos-v2'
const sessionKey = 'cashier-session'
const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(name) : null
export const onChange = (callback) => {
  if (channel) channel.onmessage = callback
}
export const notifyTabs = () => channel?.postMessage('changed')
export const unavailable = () => new Error('無法讀取本機訂單，狀態未知。請勿清除資料或重複收款。')

export function lock(fn, kind = 'cashier') {
  if (!navigator.locks) throw unavailable()
  return navigator.locks.request(name + '-' + kind, fn)
}

function open() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(name, 1)
    request.onupgradeneeded = () => {
      const db = request.result
      const queue = db.createObjectStore('outbox', { keyPath: 'seq', autoIncrement: true })
      queue.createIndex('command', 'body.command_id', { unique: true })
      queue.createIndex('order', 'body.order_id', { unique: true })
      db.createObjectStore('meta')
      db.createObjectStore('drafts')
    }
    request.onblocked = request.onerror = () => reject(unavailable())
    request.onsuccess = () => resolve(request.result)
  })
}

async function transaction(stores, mode, run) {
  let db
  try {
    db = await open()
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(stores, mode, { durability: 'strict' })
      let result
      tx.oncomplete = () => resolve(result?.result)
      tx.onabort = tx.onerror = () => reject(unavailable())
      try {
        result = run(...stores.map((n) => tx.objectStore(n)))
      } catch {
        tx.abort()
        reject(unavailable())
      }
    })
  } catch {
    throw unavailable()
  } finally {
    db?.close()
  }
}

const read = (store, key) => transaction([store], 'readonly', (s) => s.get(key))
const meta = (key, data) => transaction(['meta'], 'readwrite', (s) => s.put(data, key))
export const rows = () => transaction(['outbox'], 'readonly', (s) => s.getAll())
export const draft = async (id) => (await read('drafts', id)) || { cart: [], version: null }
export async function pending() {
  const count = await transaction(['outbox'], 'readonly', (s) => s.count())
  if (!Number.isSafeInteger(count)) throw unavailable()
  return count
}
export async function readyToUpdate() {
  if (Object.keys(localStorage).some((k) => k.startsWith('pos.pending.')) || (await pending()))
    return false
  return (await transaction(['drafts'], 'readonly', (s) => s.count())) === 0
}

export function guardMenuClear(s, send) {
  return lock(async () => {
    const context = await read('meta', 'cashier')
    if (!context || context.actor.id !== s.actor.id || context.shift_id || context.cursor !== s.cursor)
      throw new Error('請先連線，確認已關帳並重新查看菜單。')
    if (Object.keys(localStorage).some((k) => k.startsWith('pos.pending.'))) throw unavailable()
    const n = await pending()
    if (n !== 0) throw new Error('尚有 ' + n + ' 筆未同步或待查，請到同步清單處理。')
    if ((await transaction(['drafts'], 'readonly', (d) => d.count())) !== 0)
      throw new Error('還有未付款草稿，請先核對。')
    return send(n)
  })
}

export async function invalidate() {
  sessionStorage.removeItem(sessionKey)
  await lock(() => meta('cashier', null))
  notifyTabs()
}

export async function remember(s, confirmState) {
  // No session cookie, financial reports, history or raw API response are cached.
  const { actor, shift_id, menu, addons, counted, expires_at } = s
  const prior = await read('meta', 'cashier')
  if (
    prior?.actor.id === actor.id &&
    prior?.cursor &&
    prior.cursor.split('-').some((n, i) => i < 3 && Number(n) > Number(s.cursor.split('-')[i]))
  )
    throw unavailable()
  // A different tab may have fetched its snapshot just before guardCount acquired the lock.
  if (prior?.frozen && !counted && prior.shift_id === shift_id) {
    const fresh = await confirmState()
    if (
      fresh.counted ||
      fresh.shift_id !== shift_id ||
      fresh.cursor !== s.cursor ||
      fresh.actor.id !== actor.id
    )
      throw unavailable()
  }
  const tag =
    prior?.actor.id === actor.id && prior.expires_at === expires_at ? prior.tag : crypto.randomUUID()
  const snapshot = {
    tag, actor, shift_id, menu, addons, counted, expires_at, cursor: s.cursor,
    shift_day: s.shift_day, today: s.today,
    ingredient_policy_version: s.ingredient_policy_version, hostOffset: s.hostOffset,
  }
  if (
    prior?.frozen ||
    prior?.tag !== tag ||
    prior.cursor !== s.cursor ||
    prior.today !== s.today || prior.shift_day !== s.shift_day ||
    prior.ingredient_policy_version !== s.ingredient_policy_version ||
    Math.abs((prior.hostOffset || 0) - (s.hostOffset || 0)) > 100 ||
    JSON.stringify(prior.menu) !== JSON.stringify(menu)
  )
    await meta('cashier', snapshot)
  sessionStorage.setItem(sessionKey, tag)
  // Upgrade the old single outstanding command without changing its request hash.
  const legacy = 'pos.pending.' + actor.id
  const raw = localStorage.getItem(legacy)
  if (raw !== null) {
    let body
    try {
      body = JSON.parse(raw)
    } catch {
      throw unavailable()
    }
    if (!body?.command_id || !body.order_id || !body.shift_id || !body.lines?.length) throw unavailable()
    const old = (await rows()).find((r) => r.body.command_id === body.command_id)
    if (old && JSON.stringify(old.body) !== JSON.stringify(body)) throw unavailable()
    if (!old)
      await transaction(['outbox'], 'readwrite', (q) =>
        q.add({
          actorId: actor.id,
          body,
          status: 'pending',
          created: new Date().toISOString(),
          snapshot: [],
          legacy: true,
        }),
      )
    localStorage.removeItem(legacy)
  }
}
export async function restore() {
  if (!sessionStorage.getItem(sessionKey)) return null
  const s = await read('meta', 'cashier')
  if (
    !s ||
    s.tag !== sessionStorage.getItem(sessionKey) ||
    s.actor.username !== 'owner' ||
    !s.shift_id ||
    s.counted ||
    !(Date.now() < s.expires_at * 1000)
  )
    return null
  return { ...s, orders: [], lastSyncedCursor: s.cursor, cursor: 'offline' }
}

async function verifyDraft(s, version) {
  const active = await restore()
  if (!active || active.shift_id !== s.shift_id || active.actor.id !== s.actor.id)
    throw new Error('班次或登入狀態已變更，請連線核對後再收款。')
  const stored = await draft(s.shift_id)
  if (stored.version !== version) throw new Error('其他分頁已更新這筆點餐，請重新核對。')
  return active
}
export async function saveCart(s, cart, version) {
  return lock(async () => {
    await verifyDraft(s, version)
    const next = cart.length ? crypto.randomUUID() : null
    await transaction(['drafts'], 'readwrite', (d) =>
      next ? d.put({ cart, version: next }, s.shift_id) : d.delete(s.shift_id),
    )
    notifyTabs()
    return next
  })
}
export const applies = (addon, product) => product?.route === 'kitchen' &&
  (!addon.sku_ids || addon.sku_ids.includes(product.sku_id))
export function checkChoices(options, lines, menu) {
  for (const line of lines) {
    const product = menu.find((p) => p.sku_id === line.sku_id)
    for (const [id, level] of Object.entries(line.ingredients || {})) {
      // Older offline snapshots predate owner consent. They cannot grant free extras.
      if (level === 'extra' && !product?.ingredients?.some((i) => i.id === id && i.extra_key && i.free_extra))
        throw new Error('免費加量設定已變更，請移除這份餐點後重新點選')
    }
  }
  if (lines.some((line) => line.addons.some((x) => !options.some(
    (a) => a.addon_id === x.addon_id && a.version_id === x.version_id &&
      applies(a, menu.find((p) => p.sku_id === line.sku_id)),
  ))))
    throw new Error('加料已變更，請移除這份餐點後重新點選')
}

export async function enqueue(s, body, cart, version) {
  return lock(async () => {
    const active = await verifyDraft(s, version)
    if (cart.some((i) => !active.menu.some((m) => m.sku_id === i.line.sku_id)))
      throw new Error('草稿含已移除的餐點，請先移除該項或恢復販售。')
    checkChoices(active.addons, body.lines, active.menu)
    if (body.lines.some((line) => Object.values(line.ingredients || {}).includes('extra'))) {
      // A second tab can refresh IndexedDB while this tab still shows the previous policy.
      checkChoices(s.addons, body.lines, s.menu)
      const seen = s.ingredient_policy_version
      if (!Number.isSafeInteger(seen) || seen <= 0 ||
          !Number.isSafeInteger(active.ingredient_policy_version) || seen > active.ingredient_policy_version ||
          body.lines.some(line => {
            const match = m => m.sku_id === line.sku_id && m.catalog_version_id === line.catalog_version_id
            const before = s.menu.find(match), after = active.menu.find(match)
            return !before || !after || Object.entries(line.ingredients || {}).some(([id, level]) =>
              level === 'extra' && before.ingredients.find(i => i.id === id).extra_key !==
                after.ingredients.find(i => i.id === id).extra_key)
          }))
        throw new Error('請連線重新核對配料設定和餐點，原草稿已保留。')
      body = { ...body, ingredient_policy_version: seen }
    }
    if (!version || !cart.length || body.shift_id !== s.shift_id) throw unavailable()
    const entry = {
      body,
      actorId: s.actor.id,
      created: body.captured_at,
      status: 'pending',
      snapshot: cart.map((i) => ({
        title: i.title,
        detail: i.detail,
        base_minor: i.product.price_minor,
        due_minor: i.due,
        sku_id: i.line.sku_id,
        catalog_version_id: i.line.catalog_version_id,
        addons: i.pricedAddons || [],
      })),
    }
    await transaction(['outbox', 'drafts'], 'readwrite', (q, d) => {
      d.delete(s.shift_id)
      return q.add(entry)
    })
    notifyTabs()
  })
}

export async function guardCount(s, send) {
  return lock(async () => {
    if ((await draft(s.shift_id)).cart.length) throw new Error('還有未付款草稿，請回到點餐核對。')
    if (localStorage.getItem('pos.pending.' + s.actor.id) !== null) throw unavailable()
    const n = await pending()
    if (n !== 0) throw new Error('尚有 ' + n + ' 筆未同步或待查，請到同步清單處理。')
    const context = await read('meta', 'cashier')
    if (!context || context.shift_id !== s.shift_id || context.actor.id !== s.actor.id)
      throw unavailable()
    // Prevent a stale second tab from selling while the server freezes this shift.
    await meta('cashier', { ...context, counted: true, frozen: true })
    try {
      return await send(n)
    } finally {
      notifyTabs()
    }
  })
}

async function mark(row, code) {
  await transaction(['outbox'], 'readwrite', (q) =>
    q.put({ ...row, status: 'quarantined', error: code }),
  )
  notifyTabs()
}
async function acknowledge(row, result) {
  const p = row.body
  // A placement acknowledgment clears only the corresponding deferred order.
  // No receipt or collection sound until the shop verifies the deposit.
  const mismatch = p.bank_pending
    ? p.method !== 'bank' || result?.payment_state !== 'pending_bank' ||
      result.payment_method !== 'bank' || result.order_id !== p.order_id ||
      result.command_id !== p.command_id || result.shift_id !== p.shift_id ||
      result.due_minor !== p.expected_minor || !!result.payment_id
    : !result?.payment_id ||
    result.movement?.direction !== 'in' ||
    result.movement?.purpose !== 'sale' ||
    (p.method === 'cash' &&
      (result.tendered_minor !== p.tendered_minor ||
        result.change_minor !== p.tendered_minor - p.expected_minor)) ||
    (p.method === 'bank' && result.bank_suffix !== p.bank_suffix) ||
    result.order_id !== p.order_id ||
    result.payment_state !== 'confirmed' ||
    result.movement?.amount_minor !== p.expected_minor ||
    result.movement.account !== p.method ||
    result.movement.custody_shift_id !== p.shift_id
  if (mismatch) {
    await mark(row, 'ACK_MISMATCH')
    return false
  }
  await transaction(['outbox'], 'readwrite', (q) => q.delete(row.seq))
  notifyTabs()
  return true
}

// One sender across tabs. New cash orders can still be saved during a slow request.
export async function drain(actorId, api, { seq, approval } = {}) {
  return lock(async () => {
    const sent = []
    for (const row of await rows()) {
      if (row.actorId !== actorId || (seq ? row.seq !== seq : row.status === 'quarantined')) continue
      let result
      try {
        result = approval
          ? await api('payments/review', { original: row.body, ...approval })
          : await api('payments', row.body)
      } catch (e) {
        if (approval) throw e
        if (!e.rejected || [401, 403, 408, 429].includes(e.status)) break
        await mark(row, e.code || 'INVALID_INPUT')
        continue
      }
      if (await acknowledge(row, result)) sent.push(result.payment_state)
    }
    return sent
  }, 'sender')
}

// Device preferences live outside payment commands and session snapshots.
export const readSounds = () => read('meta', 'sounds')
export const saveSounds = (choices) => meta('sounds', choices)
