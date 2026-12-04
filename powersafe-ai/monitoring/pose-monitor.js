import { createFallDetector } from './fall-detector.js'

const MAX_RECENT_ALERTS = 5
const video = document.getElementById('video')

const monitors = [
  mountDetector('fall', createFallDetector(), '疑似倒地'),
]
const enabled = document.getElementById('toggle-pose').getAttribute('aria-pressed') === 'true'
for (const monitor of monitors) monitor.reset(enabled)

video.addEventListener('pose:frame', ({ detail }) => {
  const markedPoseIndices = monitors.flatMap(monitor => monitor.update(detail))
  video.dispatchEvent(new CustomEvent('pose:highlights', { detail: markedPoseIndices }))
})

video.addEventListener('pose:reset', ({ detail }) => {
  for (const monitor of monitors) monitor.reset(detail.enabled)
})

function mountDetector(id, detector, alertLabel) {
  const state = document.getElementById(`${id}-state`)
  const banner = document.getElementById(`${id}-banner`)
  const actions = document.getElementById(`${id}-actions`)
  const acknowledge = document.getElementById(`${id}-acknowledge`)
  const eventsList = document.getElementById(`${id}-events`)
  const empty = document.getElementById(`${id}-events-empty`)
  const storageKey = `powersafe-ai:${id}:pending-alert`
  let pending = readAlarm()
  let idleState = '未开启'
  let receivedFrame = false
  let located = false
  let acknowledged = false

  function readAlarm() {
    try {
      const alarm = JSON.parse(window.localStorage.getItem(storageKey))
      if (typeof alarm?.token === 'string' && Number.isFinite(alarm.time)) return alarm
    } catch {
      // Keep the alarm in this page when browser storage is unavailable.
    }
    return null
  }

  function saveAlarm() {
    try {
      if (pending) window.localStorage.setItem(storageKey, JSON.stringify(pending))
      else window.localStorage.removeItem(storageKey)
    } catch {
      // The on-page latch still requires manual acknowledgement.
    }
  }

  function renderState() {
    let message = acknowledged ? '告警已人工解除' : idleState
    if (pending) {
      message = receivedFrame && !located ? '已告警 · 位置暂失' : `${alertLabel} · 待人工确认`
      if (banner.textContent !== message) banner.textContent = message
    }
    if (state.textContent !== message) state.textContent = message
    banner.hidden = !pending || video.hidden
    actions.hidden = !pending
  }

  function recordEvents(events) {
    for (const { time, trackId } of events) {
      const item = document.createElement('li')
      item.textContent = `${time.toFixed(2)} 秒 · ${alertLabel}`
      item.dataset.trackId = String(trackId)
      eventsList.prepend(item)
    }
    while (eventsList.children.length > MAX_RECENT_ALERTS) eventsList.lastElementChild.remove()
    eventsList.hidden = false
    empty.hidden = true
  }

  function applyStoredAlarm(alarm) {
    if (alarm?.token === pending?.token) return
    pending = alarm
    acknowledged = !alarm
    if (alarm) recordEvents([alarm])
    else video.dispatchEvent(new Event('pose:clear-highlights'))
    renderState()
  }

  acknowledge.addEventListener('click', () => {
    const token = pending?.token
    if (!token || !window.confirm('确认现场已经安全，并解除当前告警？')) return
    if (pending?.token !== token) return
    const stored = readAlarm()
    if (stored && stored.token !== token) {
      applyStoredAlarm(stored)
      return
    }
    applyStoredAlarm(null)
    saveAlarm()
  })

  window.addEventListener('storage', ({ key }) => {
    if (key === storageKey) applyStoredAlarm(readAlarm())
  })

  if (pending) recordEvents([pending])

  return {
    update(frame) {
      const { observed, events, markedPoseIndices } = detector.update(frame)
      receivedFrame = true
      located = markedPoseIndices.length > 0
      idleState = observed > 0 ? `未发现${alertLabel}` : '未获取到可用骨架'
      if (events.length) {
        pending = { ...events.at(-1), token: crypto.randomUUID() }
        acknowledged = false
        saveAlarm()
        recordEvents(events)
      }
      renderState()
      return pending ? markedPoseIndices : []
    },
    reset(enabled) {
      detector.reset()
      idleState = enabled ? '等待骨架数据' : '未开启'
      receivedFrame = false
      located = false
      acknowledged = false
      if (!pending) {
        eventsList.replaceChildren()
        eventsList.hidden = true
        empty.hidden = false
      }
      renderState()
    },
  }
}
