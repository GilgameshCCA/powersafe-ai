const defaults = Object.freeze({
  minConfidence: 0.5,
  minTorsoLength: 0.045,
  maxHorizontalSlope: 0.53,
  minHorizontalProfile: 1.4,
  maxFallingSlope: 0.67,
  minFallingProfile: 1.15,
  minUprightSlope: 0.82,
  descentWindow: 1.2,
  minHipDescent: 0.55,
  minShoulderDescent: 0.9,
  confirmSeconds: 0.22,
  confirmSamples: 3,
  maxSampleGap: 0.35,
  trackTimeout: 0.7,
  alertTimeout: 1.25,
  recoverySeconds: 0.5,
})

const SHOULDERS = [11, 12]
const HIPS = [23, 24]
const LEGS = [25, 26, 27, 28]
const PROFILE = [0, 7, 8, ...SHOULDERS, ...HIPS, ...LEGS]

function midpoint(first, second) {
  if (!first || !second) return first ?? second
  return { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2 }
}

function distance(first, second) {
  return Math.hypot(first.x - second.x, first.y - second.y)
}

function describePose(points, poseIndex, aspect, config) {
  const joints = new Map()
  for (const index of PROFILE) {
    const point = points[index]
    if (!point) continue
    const [x, y, visibility, presence] = point
    if (visibility >= config.minConfidence && presence >= config.minConfidence
        && x >= 0 && x <= 1 && y >= 0 && y <= 1) {
      // Use the same unit for both axes so that portrait and landscape angles agree.
      joints.set(index, { x: x * aspect, y })
    }
  }

  const shoulders = midpoint(...SHOULDERS.map(index => joints.get(index)))
  const hips = midpoint(...HIPS.map(index => joints.get(index)))
  if (!shoulders || !hips) return null
  const scale = distance(shoulders, hips)
  if (scale < config.minTorsoLength) return null

  const slope = (hips.y - shoulders.y) / scale
  const profile = [...joints.values()]
  const x = profile.map(joint => joint.x)
  const y = profile.map(joint => joint.y)
  const bodyWidth = Math.max(...x) - Math.min(...x)
  const bodyHeight = Math.max(...y) - Math.min(...y)
  const hasLeg = LEGS.some(index => joints.has(index))

  return {
    poseIndex,
    center: midpoint(shoulders, hips),
    shoulders,
    hips,
    scale,
    upright: slope >= config.minUprightSlope,
    horizontal: hasLeg && Math.abs(slope) <= config.maxHorizontalSlope
      && bodyWidth >= bodyHeight * config.minHorizontalProfile,
    tilted: hasLeg && Math.abs(slope) <= config.maxFallingSlope
      && bodyWidth >= bodyHeight * config.minFallingProfile,
  }
}

function matchTracks(tracks, observations) {
  // MediaPipe can reorder people between frames. Match their torso positions first.
  const pairs = []
  for (const track of tracks.values()) {
    for (const observation of observations) {
      const previous = track.observation
      const range = Math.max(0.07, 1.25 * Math.max(previous.scale, observation.scale))
      const displacement = distance(previous.center, observation.center)
      const scaleChange = Math.abs(Math.log(observation.scale / previous.scale))
      if (displacement <= range && scaleChange <= 1) {
        pairs.push({ track, observation, cost: displacement / range + 0.25 * scaleChange })
      }
    }
  }

  pairs.sort((first, second) => first.cost - second.cost)
  const usedTracks = new Set()
  const matches = new Map()
  for (const { track, observation } of pairs) {
    if (matches.has(observation) || usedTracks.has(track.id)) continue
    matches.set(observation, track)
    usedTracks.add(track.id)
  }
  return matches
}

function updateTrack(track, observation, time, config) {
  track.observation = observation
  track.lastSeen = time
  if (observation.upright) track.upright = { time, ...observation }
  const reference = track.upright
  const descended = reference && time - reference.time <= config.descentWindow
    && observation.hips.y - reference.hips.y >= reference.scale * config.minHipDescent
    && observation.shoulders.y - reference.shoulders.y >= reference.scale * config.minShoulderDescent
  const lying = observation.horizontal
    || (observation.tilted && (descended || track.candidate?.descended || track.active))

  if (!lying) {
    track.candidate = null
    if (track.active) {
      track.recoverySince ??= time
      if (time - track.recoverySince >= config.recoverySeconds) track.active = false
    }
    return false
  }

  track.recoverySince = null
  if (!track.candidate || time - track.candidate.lastTime > config.maxSampleGap) {
    track.candidate = { since: time, lastTime: time, samples: 0, descended: false }
  }
  const candidate = track.candidate
  candidate.lastTime = time
  candidate.samples++
  candidate.descended ||= Boolean(descended)
  if (track.active || candidate.samples < config.confirmSamples
      || time - candidate.since < config.confirmSeconds) return false

  track.active = true
  return true
}

// Frames use media seconds and MediaPipe points in [x, y, visibility, presence, z] order.
// Each instance owns the tracks for a single video or camera stream.
export function createFallDetector(options = {}) {
  const config = { ...defaults, ...options }
  const tracks = new Map()
  let lastTime = -Infinity
  let nextId = 1
  let observed = 0

  function reset() {
    tracks.clear()
    lastTime = -Infinity
    nextId = 1
    observed = 0
  }

  function result(events = []) {
    const active = [...tracks.values()].filter(track => track.active)
    // Keep the alert history through short occlusions, but only mark the current lying pose.
    const markedPoseIndices = active
      .filter(track => track.lastSeen === lastTime && track.recoverySince === null)
      .map(track => track.observation.poseIndex)
    return { observed, active: active.map(track => track.id), events, markedPoseIndices }
  }

  function update({ time, width, height, poses }) {
    if (!Number.isFinite(time) || !(width > 0 && height > 0)) return result()
    if (time < lastTime) reset()
    if (time === lastTime) return result()
    lastTime = time

    for (const track of tracks.values()) {
      const timeout = track.active ? config.alertTimeout : config.trackTimeout
      if (time - track.lastSeen > timeout) tracks.delete(track.id)
    }

    const observations = poses
      .map((pose, index) => describePose(pose, index, width / height, config))
      .filter(Boolean)
    observed = observations.length
    const matches = matchTracks(tracks, observations)
    const events = []
    for (const observation of observations) {
      const track = matches.get(observation) ?? { id: nextId++, active: false }
      tracks.set(track.id, track)
      if (updateTrack(track, observation, time, config)) events.push({ trackId: track.id, time })
    }
    return result(events)
  }

  return { update, reset }
}
