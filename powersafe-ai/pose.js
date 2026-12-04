(() => {
  'use strict'

  const video = document.getElementById('video')
  const layer = document.getElementById('pose-layer')
  const toggle = document.getElementById('toggle-pose')
  const status = document.getElementById('pose-state')
  const count = document.getElementById('pose-count')
  const inspector = document.getElementById('pose-inspector')
  const output = document.getElementById('pose-data')
  if (location.protocol === 'file:') {
    toggle.addEventListener('click', () => {
      status.textContent = '请先启动本机服务'
      output.textContent = 'macOS 双击 start-pose.command，Windows 双击 start-pose.cmd。'
      inspector.open = true
    })
    return
  }

  const edges = [
    [0, 1], [1, 2], [2, 3], [3, 7], [0, 4], [4, 5], [5, 6], [6, 8], [9, 10],
    [11, 12], [11, 13], [13, 15], [15, 17], [15, 19], [15, 21], [17, 19],
    [12, 14], [14, 16], [16, 18], [16, 20], [16, 22], [18, 20],
    [11, 23], [12, 24], [23, 24], [23, 25], [25, 27], [27, 29], [29, 31], [27, 31],
    [24, 26], [26, 28], [28, 30], [30, 32], [28, 32],
  ]
  const colors = ['#60ffee', '#ffce73', '#b0a4ff']
  const alertColor = '#ff5665'
  const sampleIntervalMs = 125
  const poseSession = crypto.randomUUID()
  const overlay = layer.getContext('2d')
  const input = document.createElement('canvas')
  const pixels = input.getContext('2d', { willReadFrequently: true })
  let enabled = false
  let pending = false
  let generation = 0
  let lastTime = -1
  let lastTimestampMs = -1
  let poses = []
  let highlightedPoses = new Set()
  let frameInfo = null
  let lastDisplay = 0
  let nextSampleAt = 0

  function visible(point) {
    return point && point[2] >= 0.5 && point[3] >= 0.5
      && point[0] >= 0 && point[0] <= 1 && point[1] >= 0 && point[1] <= 1
  }

  function drawHighlight(points, left, top, frameWidth, frameHeight) {
    if (points.length === 0) return
    const x = points.map(point => point[0] * frameWidth)
    const y = points.map(point => point[1] * frameHeight)
    const padding = 10 * devicePixelRatio
    const inset = 2 * devicePixelRatio
    const minX = Math.max(inset, Math.min(...x) - padding)
    const maxX = Math.min(frameWidth - inset, Math.max(...x) + padding)
    const minY = Math.max(inset, Math.min(...y) - padding)
    const maxY = Math.min(frameHeight - inset, Math.max(...y) + padding)
    if (maxX <= minX || maxY <= minY) return

    overlay.save()
    overlay.strokeStyle = alertColor
    overlay.lineWidth = 3 * devicePixelRatio
    overlay.shadowColor = '#170911'
    overlay.shadowBlur = 4 * devicePixelRatio
    overlay.strokeRect(left + minX, top + minY, maxX - minX, maxY - minY)
    overlay.restore()
  }

  function draw() {
    const width = Math.round(layer.clientWidth * devicePixelRatio)
    const height = Math.round(layer.clientHeight * devicePixelRatio)
    if (layer.width !== width || layer.height !== height) {
      layer.width = width
      layer.height = height
    }
    overlay.clearRect(0, 0, width, height)
    if (!width || !height || !video.videoWidth || !video.videoHeight) return

    const scale = Math.min(width / video.videoWidth, height / video.videoHeight)
    const frameWidth = scale * video.videoWidth
    const frameHeight = scale * video.videoHeight
    const left = (width - frameWidth) / 2
    const top = (height - frameHeight) / 2
    overlay.lineWidth = 2.2 * devicePixelRatio
    overlay.lineCap = 'round'

    for (const [index, pose] of poses.entries()) {
      overlay.strokeStyle = highlightedPoses.has(index) ? alertColor : colors[index % colors.length]
      overlay.fillStyle = overlay.strokeStyle
      overlay.beginPath()
      for (const [a, b] of edges) {
        if (!visible(pose[a]) || !visible(pose[b])) continue
        overlay.moveTo(left + pose[a][0] * frameWidth, top + pose[a][1] * frameHeight)
        overlay.lineTo(left + pose[b][0] * frameWidth, top + pose[b][1] * frameHeight)
      }
      overlay.stroke()
      for (const point of pose) {
        if (!visible(point)) continue
        overlay.beginPath()
        overlay.arc(left + point[0] * frameWidth, top + point[1] * frameHeight, 2.6 * devicePixelRatio, 0, Math.PI * 2)
        overlay.fill()
      }
    }
    for (const index of highlightedPoses) {
      const pose = poses[index]
      if (pose) drawHighlight(pose.filter(visible), left, top, frameWidth, frameHeight)
    }
  }

  function displayData() {
    if (!inspector.open) return
    if (!frameInfo) {
      output.textContent = enabled ? '等待视频帧。' : '开启骨架识别后显示数据。'
      return
    }
    const { time, width, height, inferenceMs } = frameInfo
    const lines = [
      `视频时间 ${time.toFixed(3)} s    输入 ${width} × ${height}    人数 ${poses.length}    推理 ${inferenceMs.toFixed(1)} ms`,
    ]
    for (const [index, pose] of poses.entries()) {
      lines.push('', `当前帧 · 人体 ${index + 1}`, '点位      X        Y        Z      可见性    存在度')
      for (const [id, [x, y, visibility, presence, z]] of pose.entries()) {
        const row = [x, y, z, visibility, presence].map(value => value.toFixed(4).padStart(8))
        lines.push(`${String(id).padStart(2)}    ${row.join(' ')}`)
      }
    }
    output.textContent = lines.join('\n')
  }

  function reset() {
    generation++
    lastTime = -1
    lastTimestampMs = -1
    poses = []
    highlightedPoses.clear()
    frameInfo = null
    lastDisplay = 0
    nextSampleAt = 0
    count.textContent = ''
    status.textContent = enabled ? '等待画面' : '未开启'
    draw()
    displayData()
    video.dispatchEvent(new CustomEvent('pose:reset', { detail: { enabled } }))
  }

  async function detect() {
    const time = video.currentTime
    if (!enabled || pending || video.hidden || video.seeking || video.readyState < 2
        || !video.videoWidth || !Number.isFinite(time) || time < 0 || time === lastTime) return
    const now = performance.now()
    if (now < nextSampleAt) return
    if (time < lastTime) reset()
    pending = true
    nextSampleAt = now + sampleIntervalMs
    const current = generation
    // MediaPipe requires increasing integer milliseconds, even for frames in the same millisecond.
    const timestampMs = Math.max(Math.round(time * 1000), lastTimestampMs + 1)
    lastTime = time
    lastTimestampMs = timestampMs
    let failureMessage = '识别服务未响应'
    try {
      const scale = Math.min(1, 512 / Math.max(video.videoWidth, video.videoHeight))
      const width = Math.max(1, Math.round(video.videoWidth * scale))
      const height = Math.max(1, Math.round(video.videoHeight * scale))
      if (input.width !== width || input.height !== height) {
        input.width = width
        input.height = height
      }
      pixels.drawImage(video, 0, 0, width, height)
      const frame = pixels.getImageData(0, 0, width, height)
      const response = await fetch('/api/pose', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/octet-stream',
          'X-Frame-Width': width,
          'X-Frame-Height': height,
          'X-Pose-Session': poseSession,
          'X-Pose-Epoch': String(current),
          'X-Pose-Timestamp-Ms': String(timestampMs),
        },
        body: frame.data,
        signal: AbortSignal.timeout(5000),
      })
      if (!response.ok) throw new Error('MediaPipe request failed')
      if (response.headers.get('X-Pose-Mode') !== 'video') {
        failureMessage = '请重启本机服务以启用视频跟踪'
        throw new Error('MediaPipe video mode is unavailable')
      }
      const result = await response.json()
      if (current !== generation) return
      poses = result.poses
      frameInfo = { time, width, height, inferenceMs: result.inferenceMs }
      status.textContent = poses.length ? '骨架识别中' : '未检测到人体'
      count.textContent = poses.length ? ` · ${poses.length} 人` : ''
      highlightedPoses.clear()
      video.dispatchEvent(new CustomEvent('pose:frame', { detail: { time, width, height, poses } }))
      draw()
      const displayTime = performance.now()
      if (!lastDisplay || displayTime - lastDisplay >= 250 || video.paused) {
        lastDisplay = displayTime
        displayData()
      }
    } catch {
      if (current !== generation) return
      enabled = false
      toggle.textContent = '重试骨架识别'
      toggle.setAttribute('aria-pressed', 'false')
      reset()
      status.textContent = failureMessage
    } finally {
      pending = false
    }
  }

  toggle.addEventListener('click', () => {
    enabled = !enabled
    toggle.textContent = enabled ? '关闭骨架识别' : '开启骨架识别'
    toggle.setAttribute('aria-pressed', String(enabled))
    reset()
    if (enabled) void detect()
  })
  inspector.addEventListener('toggle', displayData)
  video.addEventListener('pose:highlights', ({ detail }) => {
    highlightedPoses = new Set(detail)
  })
  video.addEventListener('pose:clear-highlights', () => {
    highlightedPoses.clear()
    draw()
  })
  video.addEventListener('emptied', reset)
  video.addEventListener('seeking', reset)
  video.addEventListener('loadeddata', detect)
  video.addEventListener('playing', detect)
  new ResizeObserver(draw).observe(video)
  const timer = setInterval(detect, 25)
  window.addEventListener('pagehide', event => {
    reset()
    if (!event.persisted) clearInterval(timer)
  })
})()
