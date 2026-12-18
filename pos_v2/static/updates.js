import { lock, readyToUpdate } from './outbox.js?v=3'
export async function install() {
  if (!('serviceWorker' in navigator)) return
  const sw = navigator.serviceWorker,
    banner = document.querySelector('#update')
  let switching = false
  const reg = await sw.register('/sw.js', { updateViaCache: 'none' })
  function show() {
    if (!reg.waiting || !sw.controller) return
    banner.hidden = false
    banner.querySelector('button').onclick = async () => {
      try {
        await lock(async () => {
          if (document.querySelector('dialog[open]') || !(await readyToUpdate())) {
            banner.querySelector('small').textContent = '請先處理待傳訂單、草稿或開啟中的表單。'
            return
          }
          if (!reg.waiting) {
            location.reload()
            return
          }
          switching = true
          reg.waiting.postMessage('ACTIVATE')
        })
      } catch {
        banner.querySelector('small').textContent = '無法確認本機訂單，暫緩更新。'
      }
    }
  }
  sw.addEventListener('controllerchange', () => {
    if (switching) location.reload()
    else if (banner.hidden === false)
      banner.querySelector('small').textContent = '其他分頁已更新，請重新載入。'
  })
  const watch = (worker) =>
    worker?.addEventListener('statechange', () => {
      if (worker.state === 'installed') show()
    })
  reg.addEventListener('updatefound', () => watch(reg.installing))
  watch(reg.installing)
  show()
  const check = () => {
    if (navigator.onLine) reg.update().catch(() => {})
    show()
  }
  setInterval(check, 60000)
  window.addEventListener('online', check)
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) check()
  })
}
