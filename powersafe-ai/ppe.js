(() => {
  'use strict'

  const video = document.getElementById('video')
  const layer = document.getElementById('ppe-layer')
  const personButton = document.getElementById('toggle-person')
  const equipmentButton = document.getElementById('toggle-ppe')
  const gloveButton = document.getElementById('toggle-glove')
  const status = document.getElementById('ppe-state')
  if (location.protocol === 'file:') {
    for (const button of [personButton, equipmentButton, gloveButton]) {
      button.addEventListener('click', () => {
        status.textContent = '请先启动本机服务。macOS 双击 start-pose.command，Windows 双击 start-pose.cmd。'
      })
    }
    return
  }

  const sampleIntervalMs = 200
  const maxFrameSide = 1280
  const maxFrameAgeMs = 500
  const personColor = '#60d9f7'
  const unknownColor = '#ffce73'
  const equipmentStyles = {
    helmet: ['安全帽', '#61efbe'],
    no_helmet: ['未戴安全帽', '#ffae81'],
    glove: ['手套', '#61efbe'],
    no_glove: ['裸手', '#ffae81'],
  }
  const overlay = layer.getContext('2d')
  const input = document.createElement('canvas')
  const pixels = input.getContext('2d', { willReadFrequently: true })
  let peopleEnabled = false
  let equipmentEnabled = false
  let gloveEnabled = false
  let prepared = false
  let pending = false
  let suspended = false
  let generation = 0
  let sequence = 0
  let lastTimestampMs = -1
  let nextSampleAt = 0
  let timer = null
  let frameCallback = null
  let displayed = null
  let errorMessage = ''

  function active() {
    return !suspended && (peopleEnabled || equipmentEnabled || gloveEnabled)
  }

  function setStatus(message) {
    const line = [message, errorMessage].filter(Boolean).join(' · ')
    if (status.textContent !== line) status.textContent = line
  }

  function updateButtons() {
    personButton.textContent = peopleEnabled ? '关闭人员检测' : '开启人员检测'
    personButton.setAttribute('aria-pressed', String(peopleEnabled))
    equipmentButton.textContent = equipmentEnabled ? '关闭安全帽／手套检测' : '开启安全帽／手套检测'
    equipmentButton.setAttribute('aria-pressed', String(equipmentEnabled))
    gloveButton.textContent = gloveEnabled ? '关闭独立手套检测' : '开启独立手套检测'
    gloveButton.setAttribute('aria-pressed', String(gloveEnabled))
  }

  function draw() {
    const width = layer.clientWidth
    const height = layer.clientHeight
    const ratio = window.devicePixelRatio || 1
    const pixelWidth = Math.round(width * ratio)
    const pixelHeight = Math.round(height * ratio)
    if (layer.width !== pixelWidth || layer.height !== pixelHeight) {
      layer.width = pixelWidth
      layer.height = pixelHeight
    }
    overlay.setTransform(ratio, 0, 0, ratio, 0, 0)
    overlay.clearRect(0, 0, width, height)
    if (!displayed || !width || !height || !video.videoWidth || !video.videoHeight) return

    // Match the video element's object-fit: contain, including the letterbox offsets.
    const scale = Math.min(width / video.videoWidth, height / video.videoHeight)
    const frameWidth = video.videoWidth * scale
    const frameHeight = video.videoHeight * scale
    const left = (width - frameWidth) / 2
    const top = (height - frameHeight) / 2
    overlay.font = '600 12px system-ui, sans-serif'
    overlay.textBaseline = 'middle'

    function mark(box, label, color, stroke, below = false) {
      if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isFinite)) return
      const [x1, y1, x2, y2] = box
      if (x2 <= x1 || y2 <= y1) return
      const x = left + x1 * frameWidth
      const y = top + y1 * frameHeight
      const boxHeight = (y2 - y1) * frameHeight
      if (stroke) {
        overlay.lineWidth = 2
        overlay.strokeStyle = color
        overlay.strokeRect(x, y, (x2 - x1) * frameWidth, boxHeight)
      }
      if (!label) return
      const labelWidth = overlay.measureText(label).width + 10
      const labelX = Math.max(0, Math.min(x, width - labelWidth))
      const labelY = Math.max(0, Math.min(below ? y + boxHeight : y - 18, height - 18))
      overlay.fillStyle = '#0c192a'
      overlay.fillRect(labelX, labelY, labelWidth, 18)
      overlay.fillStyle = color
      overlay.fillText(label, labelX + 5, labelY + 9)
    }

    for (const person of displayed.people) {
      const unknownHelmet = equipmentEnabled && person.helmet === 'unknown'
      const label = [peopleEnabled ? '人员' : '', unknownHelmet ? '安全帽未知' : ''].filter(Boolean).join(' · ')
      mark(person.box, label, unknownHelmet ? unknownColor : personColor, peopleEnabled)
      if (!equipmentEnabled) continue
      for (const item of person.equipment ?? []) {
        const style = equipmentStyles[item.kind]
        if (Array.isArray(style)) mark(item.box, style[0], style[1], true, true)
      }
    }

    for (const item of displayed.gloves) {
      if (item.kind !== 'glove' && item.kind !== 'no_glove') continue
      const [label, color] = equipmentStyles[item.kind]
      mark(item.box, label, color, true, true)
    }
  }

  function invalidate() {
    generation++
    lastTimestampMs = -1
    displayed = null
    cancelFrameCallback()
    draw()
  }

  function cancelFrameCallback() {
    if (frameCallback === null) return
    video.cancelVideoFrameCallback(frameCallback)
    frameCallback = null
  }

  function changeMode(mode) {
    if (mode === 'person') peopleEnabled = !peopleEnabled
    else if (mode === 'glove') gloveEnabled = !gloveEnabled
    else equipmentEnabled = !equipmentEnabled
    prepared = false
    errorMessage = ''
    invalidate()
    updateButtons()
    updateTimer()
  }

  function isFresh({ timestampMs, capturedAt }) {
    const paused = video.paused || video.ended
    const drift = Math.abs(video.currentTime * 1000 - timestampMs)
    return drift <= (paused ? 110 : maxFrameAgeMs)
      && (paused || performance.now() - capturedAt <= maxFrameAgeMs)
  }

  async function request(path, options, timeoutMs, failure) {
    const response = await fetch(path, { ...options, signal: AbortSignal.timeout(timeoutMs) })
    const result = await response.json().catch(() => null)
    if (response.status === 429) return null
    if (!response.ok || !result) throw new Error(result?.error || failure)
    return result
  }

  function detectionStatus(people, gloves) {
    const messages = []
    if (peopleEnabled || equipmentEnabled) {
      if (!people.length) messages.push('未检测到人员')
      else if (peopleEnabled) messages.push(`${people.length} 人`)
      else messages.push(gloveEnabled ? '安全帽检测中' : '安全帽／手套检测中')
    }
    if (gloveEnabled) {
      const worn = gloves.filter(item => item.kind === 'glove').length
      const bare = gloves.filter(item => item.kind === 'no_glove').length
      messages.push(worn || bare ? `手套 ${worn} · 裸手 ${bare}` : '未检测到手套或裸手')
    }
    return messages.join(' · ')
  }

  async function inspect(mediaTime) {
    if (!active() || pending || performance.now() < nextSampleAt) return
    const preparing = !prepared
    const timestampMs = Math.round(mediaTime * 1000)
    if (!preparing && (video.hidden || video.seeking || video.readyState < 2 || !video.videoWidth
          || !video.videoHeight || !Number.isFinite(timestampMs) || timestampMs < 0
          || timestampMs === lastTimestampMs)) return

    const epoch = generation
    const equipment = equipmentEnabled
    const glove = gloveEnabled
    const person = peopleEnabled
    pending = true
    nextSampleAt = performance.now() + sampleIntervalMs
    try {
      if (preparing) {
        const models = []
        if (equipment) models.push(glove ? '人员和安全帽' : '人员和装备')
        else if (person) models.push('人员')
        if (glove) models.push('独立手套')
        setStatus(`正在加载${models.join('、')}模型…`)
        const result = await request('/api/ppe/prepare', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(glove ? { equipment, mode: 'glove', person } : { equipment }),
        }, 65_000, '请启动新版电安智瞳本机服务。')
        if (epoch !== generation || !result) return
        if (glove && result.mode !== 'glove') throw new Error('请重启新版电安智瞳本机服务。')
        prepared = true
        setStatus(video.readyState < 2 ? '等待视频画面' : '等待检测画面')
        return
      }

      if (!displayed) setStatus('正在检测…')
      const capturedAt = performance.now()
      const frameSequence = ++sequence
      lastTimestampMs = timestampMs
      const scale = Math.min(1, maxFrameSide / Math.max(video.videoWidth, video.videoHeight))
      const width = Math.max(1, Math.round(video.videoWidth * scale))
      const height = Math.max(1, Math.round(video.videoHeight * scale))
      if (input.width !== width || input.height !== height) {
        input.width = width
        input.height = height
      }
      pixels.drawImage(video, 0, 0, width, height)
      const result = await request('/api/ppe/frame', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/octet-stream',
          'X-Frame-Width': String(width),
          'X-Frame-Height': String(height),
          'X-Ppe-Equipment': equipment ? '1' : '0',
          'X-Ppe-Epoch': String(epoch),
          'X-Ppe-Sequence': String(frameSequence),
          'X-Ppe-Timestamp-Ms': String(timestampMs),
          ...(glove ? { 'X-Ppe-Mode': 'glove', 'X-Ppe-Person': person ? '1' : '0' } : {}),
        },
        body: pixels.getImageData(0, 0, width, height).data,
      }, 18_000, '检测服务未响应，请重新开启检测。')
      if (epoch !== generation || !active()) return
      if (!result) {
        lastTimestampMs = -1
        return
      }
      if (glove && (result.mode !== 'glove' || !Array.isArray(result.gloves))) {
        throw new Error('独立手套检测返回异常，请重启本机服务。')
      }
      const next = { people: result.people, gloves: glove ? result.gloves : [], timestampMs, capturedAt }
      if (result.epoch !== epoch || result.sequence !== frameSequence || result.timestampMs !== timestampMs
          || !Array.isArray(result.people) || !isFresh(next)) return
      displayed = next
      draw()
      setStatus(detectionStatus(next.people, next.gloves))
    } catch (error) {
      if (epoch !== generation) return
      prepared = false
      if (glove) gloveEnabled = false
      else if (equipment) equipmentEnabled = false
      else peopleEnabled = false
      const detail = error.name === 'TimeoutError' ? '检测服务响应超时，请重新开启检测。' : error.message
      errorMessage = glove ? `独立手套检测已关闭：${detail}` : detail
      invalidate()
      updateButtons()
      updateTimer()
    } finally {
      pending = false
    }
  }

  function tick() {
    if (!active()) return
    if (displayed && !isFresh(displayed)) {
      displayed = null
      draw()
      setStatus('等待最新检测结果')
    }
    const useVideoFrames = video.requestVideoFrameCallback && !video.hidden && !video.seeking
      && !video.paused && !video.ended && video.readyState >= 2
    if (!useVideoFrames || !prepared) void inspect(video.currentTime)
    if (useVideoFrames && frameCallback === null) {
      frameCallback = video.requestVideoFrameCallback((_, frame) => {
        frameCallback = null
        void inspect(frame.mediaTime)
      })
    }
  }

  function updateTimer() {
    if (active()) {
      if (timer === null) timer = setInterval(tick, 50)
      setStatus(video.readyState < 2 ? '等待视频画面' : '等待检测画面')
      tick()
    } else {
      if (timer !== null) clearInterval(timer)
      timer = null
      setStatus(errorMessage ? '' : '人员与装备检测未开启')
    }
  }

  personButton.addEventListener('click', () => changeMode('person'))
  equipmentButton.addEventListener('click', () => changeMode('equipment'))
  gloveButton.addEventListener('click', () => changeMode('glove'))
  for (const event of ['emptied', 'seeking']) {
    video.addEventListener(event, () => {
      invalidate()
      if (active()) setStatus('等待视频画面')
    })
  }
  for (const event of ['loadeddata', 'seeked', 'playing', 'pause', 'ended']) video.addEventListener(event, tick)
  new ResizeObserver(draw).observe(video)
  window.addEventListener('pagehide', () => {
    suspended = true
    invalidate()
    updateTimer()
  })
  window.addEventListener('pageshow', () => {
    suspended = false
    updateTimer()
  })
})()
