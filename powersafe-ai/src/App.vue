<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'

// 两个按钮共用一个 video 元素，切换来源时释放旧资源。
const videoElement = ref<HTMLVideoElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const source = ref<'none' | 'local' | 'camera'>('none')
const videoUrl = ref('')
const fileName = ref('')
const ready = ref(false)
const connecting = ref(false)
const error = ref('')
const playback = ref('未接入')
let cameraStream: MediaStream | null = null
let requestId = 0 // 防止摄像头请求较慢时覆盖用户新选择的视频。
const sourceName = computed(() => source.value === 'local' ? '本地视频' : source.value === 'camera' ? '摄像头' : '未接入')

function releaseSource() {
  requestId++
  const video = videoElement.value
  if (video) {
    video.pause()
    video.srcObject = null
    video.removeAttribute('src')
    video.load()
  }
  // 停止摄像头轨道，释放设备，关闭摄像头使用指示。
  cameraStream?.getTracks().forEach(track => track.stop())
  cameraStream = null
  if (videoUrl.value) URL.revokeObjectURL(videoUrl.value)
  videoUrl.value = ''
  fileName.value = ''
  source.value = 'none'
  ready.value = false
  connecting.value = false
  error.value = ''
  playback.value = '未接入'
}
async function selectLocal(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = '' // 再次选择同一文件也能触发 change。
  if (!file) return // 取消选择时保留当前画面。
  releaseSource()
  source.value = 'local'
  fileName.value = file.name
  videoUrl.value = URL.createObjectURL(file) // 只在本机读取，不上传。
  playback.value = '正在加载'
  // 等待 Vue 显示播放器后再绑定本地视频地址。
  await nextTick()
  if (videoElement.value && source.value === 'local') {
    videoElement.value.src = videoUrl.value
    videoElement.value.load()
  }
}
async function connectCamera() {
  releaseSource()
  if (!navigator.mediaDevices?.getUserMedia) {
    error.value = '浏览器不支持摄像头访问，请使用本机 localhost 或 HTTPS 页面。'
    return
  }
  const currentRequest = requestId
  source.value = 'camera'
  connecting.value = true
  playback.value = '等待摄像头授权'
  try {
    // 连接电脑内置或 USB 摄像头；本阶段不采集麦克风。
    const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false })
    if (currentRequest !== requestId) {
      stream.getTracks().forEach(track => track.stop())
      return
    }
    cameraStream = stream
    await nextTick()
    if (currentRequest !== requestId) return
    const video = videoElement.value
    if (!video) throw new Error('播放器未就绪')
    video.srcObject = stream // 摄像头流使用 srcObject，本地文件使用 src。
    for (const track of stream.getVideoTracks()) {
      track.onended = () => {
        if (currentRequest !== requestId) return
        releaseSource()
        error.value = '摄像头已断开，请重新连接。'
      }
    }
    await video.play()
  } catch (cause) {
    if (currentRequest !== requestId) return
    const name = cause instanceof Error ? cause.name : ''
    releaseSource()
    error.value = name === 'NotAllowedError' ? '摄像头权限未允许，请在浏览器中允许后重试。'
      : name === 'NotFoundError' ? '未找到摄像头，请检查设备连接。'
      : name === 'NotReadableError' ? '无法读取摄像头，可能正被其他应用占用。'
      : '摄像头连接失败，请检查权限、设备或重新点击连接。'
  } finally {
    if (currentRequest === requestId) connecting.value = false
  }
}
function loaded() {
  if (source.value === 'none') return
  ready.value = true
  playback.value = '待播放'
}
function failed() {
  if (source.value === 'none') return
  const local = source.value === 'local'
  releaseSource()
  error.value = local ? '视频无法播放，请尝试 MP4（H.264）格式。' : '摄像头画面无法播放，请重新连接。'
}
function setPlayback(state: string) {
  if (source.value !== 'none') playback.value = state
}
onBeforeUnmount(releaseSource)
</script>

<template>
  <main class="dashboard">
    <header>
      <div><p class="eyebrow">POWER SAFE AI</p><h1>电安智瞳 · 电力作业监测</h1><p>选择本地视频，或连接电脑摄像头。</p></div>
      <span class="badge">{{ sourceName }}</span>
    </header>
    <section class="metrics">
      <article><span>视频来源</span><strong>{{ sourceName }}</strong></article>
      <article><span>画面状态</span><strong>{{ ready ? '已接入' : connecting ? '连接中' : '未就绪' }}</strong></article>
      <article><span>识别模型</span><strong>未接入</strong></article>
    </section>
    <section class="workspace">
      <article class="panel">
        <h2>作业画面</h2>
        <div class="video-actions">
          <!-- 两个入口按钮：分别打开文件选择器和请求摄像头。 -->
          <button :class="{ selected: source === 'local' }" @click="fileInput?.click()">本地视频</button>
          <button :class="{ selected: source === 'camera' }" :disabled="connecting" @click="connectCamera">{{ connecting ? '连接中…' : '连接摄像头' }}</button>
          <input ref="fileInput" type="file" accept="video/*,.mp4,.webm,.mov" hidden @change="selectLocal" />
          <button v-if="source !== 'none'" class="secondary" @click="releaseSource">{{ source === 'camera' ? '断开摄像头' : '移除视频' }}</button>
        </div>
        <!-- 摄像头静音避免回声；本地视频保留原声，手动点击播放。 -->
        <video v-show="source !== 'none'" ref="videoElement" class="local-video"
          controls playsinline preload="metadata" :muted="source === 'camera'"
          @loadedmetadata="loaded" @error="failed" @play="setPlayback('播放中')"
          @pause="setPlayback('已暂停')" @ended="setPlayback('播放结束')"></video>
        <div v-if="source === 'none'" class="video-placeholder">请选择“本地视频”或“连接摄像头”。</div>
        <p v-if="fileName" class="file-name">文件：{{ fileName }}</p>
        <p role="status">播放状态：{{ playback }}</p>
        <p v-if="error" class="video-error" role="alert">{{ error }}</p>
        <p>当前只显示视频画面，行为识别模型尚未接入。</p>
      </article>
      <aside class="panel">
        <h2>使用方法</h2>
        <ol><li>本地视频：选择电脑中的视频，再点击播放器的播放按钮。</li><li>连接摄像头：允许浏览器使用摄像头，显示实时画面。</li><li>切换来源时，旧视频和摄像头连接会自动释放。</li></ol>
        <p>此处连接的是电脑内置或 USB 摄像头。网络摄像头的 RTSP 地址需要另行转换接入。</p>
      </aside>
    </section>
  </main>
</template>
