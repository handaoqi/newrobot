<script setup>
import { onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { PCDLoader } from 'three/examples/jsm/loaders/PCDLoader.js'

const props = defineProps({
  manifest: { type: Object, default: null },
  mapMeta: { type: Object, default: null },
  cloudBuffer: { type: ArrayBuffer, default: null },
  mappingTrace: { type: Object, default: null },
  mapName: { type: String, default: '' },
})
const emit = defineEmits(['stats', 'error', 'rename-map'])

const host = ref(null)
const building = ref(true)
const emptyReason = ref('')
const layers = reactive({ points: true, walls: true, ground: true, traj: true, robot: true, conf: false, semantics: false })
const follow = ref(false)
const autoRotate = ref(false)
const quality = ref('high')
const playing = ref(true)
const speed = ref(5)
const time = ref(0)
const duration = ref(0)
const minComponentCells = ref(4)
const tiered = ref(true)
const controlsOpen = ref(typeof window === 'undefined' || window.innerWidth > 900)
const wasdMode = ref(false)
const stats = reactive({
  points: 0, gridW: 0, gridH: 0, res: 0, occupiedPct: 0, trajM: 0, keyframes: 0, loops: 0,
  wallsTotal: 0, wallsShown: 0, wallsHidden: 0,
})
const SPEEDS = [1, 2, 5, 10]

let renderer = null
let scene = null
let camera = null
let controls = null
let root = null
let gridHelper = null
let occupancyPlane = null
let confPlane = null
const confState = reactive({ loaded: false, lowPct: -1, mean: 0 })
const semState = reactive({ loaded: false })
let semanticPlane = null
const raycaster = new THREE.Raycaster()
let pointsObject = null
let wallsObject = null
let wallData = null
let confidenceData = null
let trajLine = null
let trajTube = null
let robot = null
let sun = null
let sunTarget = null
let resizeObserver = null
let raf = 0
let lastTime = 0
let fpsFrames = 0
let fpsStarted = performance.now()
let statsTimer = 0
let mapCenter = new THREE.Vector3()
let mapRadius = 60
let homePosition = new THREE.Vector3()
let poses = []
let clock = 0
let disposed = false
let pointerDown = null
let pointerInsideViewport = false
let wasdRaf = 0
let wasdLast = 0
const wasdKeys = new Set()
const WASD_CODES = new Set(['KeyW', 'KeyA', 'KeyS', 'KeyD', 'KeyQ', 'KeyE', 'ShiftLeft', 'ShiftRight'])

function wrapAngle(a) {
  while (a > Math.PI) a -= Math.PI * 2
  while (a < -Math.PI) a += Math.PI * 2
  return a
}

function bounds() {
  const value = props.manifest?.bounds || {}
  const origin = Array.isArray(props.mapMeta?.origin) ? props.mapMeta.origin : [0, 0, 0]
  const width = Number(props.mapMeta?.width) || 0
  const height = Number(props.mapMeta?.height) || 0
  const resolution = Number(props.mapMeta?.resolution || props.manifest?.resolution) || 0.05
  const minX = Number.isFinite(Number(value.min_x)) ? Number(value.min_x) : Number(origin[0]) || 0
  const minY = Number.isFinite(Number(value.min_y)) ? Number(value.min_y) : Number(origin[1]) || 0
  const maxX = Number.isFinite(Number(value.max_x)) ? Number(value.max_x) : minX + width * resolution
  const maxY = Number.isFinite(Number(value.max_y)) ? Number(value.max_y) : minY + height * resolution
  return {
    minX, minY, maxX, maxY, resolution, width, height,
    minZ: Number.isFinite(Number(value.min_z)) ? Number(value.min_z) : 0,
    maxZ: Number.isFinite(Number(value.max_z)) ? Number(value.max_z) : 3,
  }
}

function discTexture() {
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 64
  const ctx = canvas.getContext('2d')
  const gradient = ctx.createRadialGradient(32, 32, 2, 32, 32, 31)
  gradient.addColorStop(0, 'rgba(255,255,255,1)')
  gradient.addColorStop(0.55, 'rgba(255,255,255,0.75)')
  gradient.addColorStop(1, 'rgba(255,255,255,0)')
  ctx.fillStyle = gradient
  ctx.fillRect(0, 0, 64, 64)
  const texture = new THREE.CanvasTexture(canvas)
  texture.needsUpdate = true
  return texture
}

function disposeMaterial(material) {
  if (!material) return
  const list = Array.isArray(material) ? material : [material]
  list.forEach(item => { item.map?.dispose?.(); item.dispose?.() })
}

function disposeGroup(group) {
  if (!group) return
  group.traverse(node => {
    node.geometry?.dispose?.()
    disposeMaterial(node.material)
  })
  scene?.remove(group)
}

function initRenderer() {
  renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
  renderer.setSize(host.value.clientWidth || 800, host.value.clientHeight || 520)
  renderer.outputColorSpace = THREE.SRGBColorSpace
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = 1.05
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  host.value.appendChild(renderer.domElement)

  scene = new THREE.Scene()
  camera = new THREE.PerspectiveCamera(50, (host.value.clientWidth || 800) / (host.value.clientHeight || 520), 0.1, 4000)
  camera.up.set(0, 1, 0)
  camera.position.set(20, 18, 20)
  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.dampingFactor = 0.08
  controls.maxPolarAngle = Math.PI * 0.495
  controls.minDistance = 2
  controls.maxDistance = 600

  const sky = new THREE.Mesh(
    new THREE.SphereGeometry(1400, 32, 16),
    new THREE.ShaderMaterial({
      side: THREE.BackSide, depthWrite: false, fog: false,
      uniforms: {
        top: { value: new THREE.Color(0x2f5f92) },
        bottom: { value: new THREE.Color(0xcfdde9) },
        offset: { value: 60 },
        exponent: { value: 0.75 },
      },
      vertexShader: 'varying vec3 vW; void main(){ vec4 wp=modelMatrix*vec4(position,1.0); vW=wp.xyz; gl_Position=projectionMatrix*viewMatrix*wp; }',
      fragmentShader: 'uniform vec3 top; uniform vec3 bottom; uniform float offset; uniform float exponent; varying vec3 vW; void main(){ float h=normalize(vW+vec3(0.0,offset,0.0)).y; gl_FragColor=vec4(mix(bottom,top,pow(max(h,0.0),exponent)),1.0); }',
    }),
  )
  sky.frustumCulled = false
  scene.add(sky)

  scene.add(new THREE.HemisphereLight(0xcfe3ff, 0x39404a, 0.9))
  scene.add(new THREE.AmbientLight(0xffffff, 0.25))
  sun = new THREE.DirectionalLight(0xfff1d9, 2.2)
  sun.castShadow = true
  sun.shadow.mapSize.set(2048, 2048)
  sun.shadow.bias = -0.0006
  scene.add(sun)
  sunTarget = new THREE.Object3D()
  scene.add(sunTarget)
  sun.target = sunTarget

  resizeObserver = new ResizeObserver(() => {
    const width = host.value?.clientWidth || 1
    const height = host.value?.clientHeight || 1
    renderer.setSize(width, height)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
  })
  resizeObserver.observe(host.value)
}

function configureForMap(box) {
  const cx = (box.minX + box.maxX) / 2
  const cy = (box.minY + box.maxY) / 2
  mapCenter.set(cx, 0, -cy)
  mapRadius = Math.max(12, Math.max(box.maxX - box.minX, box.maxY - box.minY) * 0.75)

  scene.fog = new THREE.Fog(0xa8bccd, mapRadius * 1.6, mapRadius * 4.2)
  sun.position.set(cx + mapRadius * 0.5, mapRadius * 1.1, -cy + mapRadius * 0.4)
  sunTarget.position.copy(mapCenter)
  sunTarget.updateMatrixWorld()
  const shadowSpan = Math.max(30, mapRadius * 1.2)
  sun.shadow.camera.left = -shadowSpan
  sun.shadow.camera.right = shadowSpan
  sun.shadow.camera.top = shadowSpan
  sun.shadow.camera.bottom = -shadowSpan
  sun.shadow.camera.far = mapRadius * 6
  sun.shadow.camera.updateProjectionMatrix()

  controls.target.copy(mapCenter)
  const d = Math.max(14, Math.max(box.maxX - box.minX, box.maxY - box.minY) * 0.85)
  homePosition.set(cx + d * 0.55, d * 0.65, -cy + d * 0.85)
  camera.position.copy(homePosition)
  controls.maxDistance = Math.max(120, mapRadius * 4)
  controls.update()
}

function resetView() {
  camera.position.copy(homePosition)
  controls.target.copy(mapCenter)
  controls.update()
}

function buildGround(box) {
  const ground = new THREE.Mesh(
    new THREE.CircleGeometry(mapRadius * 1.6, 96),
    new THREE.MeshStandardMaterial({ color: 0x23282e, roughness: 0.95, metalness: 0.04 }),
  )
  ground.rotation.x = -Math.PI / 2
  ground.position.set(mapCenter.x, -0.02, mapCenter.z)
  ground.receiveShadow = true
  ground.userData.replayLayer = 'ground'
  root.add(ground)

  const span = Math.max(box.maxX - box.minX, box.maxY - box.minY)
  const spacing = span <= 60 ? 1 : span <= 160 ? 2 : span <= 400 ? 5 : 10
  const size = Math.ceil((span * 1.6) / spacing) * spacing
  gridHelper = new THREE.GridHelper(size, Math.max(1, Math.round(size / spacing)), 0x4a5866, 0x2f3a45)
  gridHelper.position.set(mapCenter.x, 0, mapCenter.z)
  gridHelper.material.opacity = 0.3
  gridHelper.material.transparent = true
  gridHelper.userData.replayLayer = 'ground'
  root.add(gridHelper)
}

function buildPoints(box) {
  if (!props.cloudBuffer) return
  const cloud = new PCDLoader().parse(props.cloudBuffer, '')
  const source = cloud.geometry.getAttribute('position')
  const count = source.count
  const position = new Float32Array(count * 3)
  const color = new Float32Array(count * 3)
  const cLow = new THREE.Color(0x4c86ff)
  const cMid = new THREE.Color(0x35d0c0)
  const cHigh = new THREE.Color(0xffb347)
  const tmp = new THREE.Color()
  const zBase = box.minZ
  for (let i = 0; i < count; i++) {
    const x = source.getX(i)
    const y = source.getY(i)
    const z = source.getZ(i)
    position[i * 3] = x
    position[i * 3 + 1] = z
    position[i * 3 + 2] = -y
    const t = Math.max(0, Math.min(1, (z - zBase) / 2.5))
    if (t < 0.5) tmp.copy(cLow).lerp(cMid, t * 2)
    else tmp.copy(cMid).lerp(cHigh, (t - 0.5) * 2)
    color[i * 3] = tmp.r
    color[i * 3 + 1] = tmp.g
    color[i * 3 + 2] = tmp.b
  }
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.BufferAttribute(position, 3))
  geometry.setAttribute('color', new THREE.BufferAttribute(color, 3))
  geometry.computeBoundingSphere()
  pointsObject = new THREE.Points(geometry, new THREE.PointsMaterial({
    size: Math.max(0.055, Math.min(0.12, (box.maxX - box.minX) / 2600)),
    vertexColors: true,
    map: discTexture(),
    alphaTest: 0.06,
    transparent: true,
    opacity: 0.94,
    depthWrite: false,
    sizeAttenuation: true,
    toneMapped: false,
  }))
  pointsObject.visible = layers.points
  pointsObject.userData.replayLayer = 'points'
  root.add(pointsObject)
  stats.points = count
  cloud.geometry.dispose()
  disposeMaterial(cloud.material)
}

function parsePgm(buffer) {
  const data = new Uint8Array(buffer)
  let pos = 0
  const tokens = []
  while (tokens.length < 4) {
    while (pos < data.length && data[pos] <= 32) pos++
    if (data[pos] === 35) { while (pos < data.length && data[pos] !== 10) pos++; continue }
    const start = pos
    while (pos < data.length && data[pos] > 32) pos++
    tokens.push(String.fromCharCode(...data.slice(start, pos)))
  }
  if (tokens[0] !== 'P5') throw new Error('仅支持 P5 PGM')
  const width = Number(tokens[1])
  const height = Number(tokens[2])
  pos += 1
  return { data, width, height, offset: pos }
}

function buildOccupancy(pgm) {
  const box = bounds()
  const mw = pgm.width
  const mh = pgm.height
  const res = box.resolution || (box.width && (box.maxX - box.minX) / mw) || 0.05
  const ox = box.minX
  const oy = box.minY
  const cx = ox + mw * res / 2
  const cy = oy + mh * res / 2

  let occupied = 0
  for (let i = 0; i < pgm.width * pgm.height; i++) if (pgm.data[pgm.offset + i] <= 60) occupied++
  stats.gridW = mw
  stats.gridH = mh
  stats.res = res
  stats.occupiedPct = (occupied / Math.max(1, mw * pgm.height)) * 100

  const canvas = document.createElement('canvas')
  canvas.width = mw
  canvas.height = mh
  const ctx = canvas.getContext('2d')
  const image = ctx.createImageData(mw, mh)
  const pixels = image.data
  for (let k = 0; k < mw * mh; k++) {
    const v = pgm.data[pgm.offset + k]
    const o = k * 4
    if (v <= 60) { pixels[o] = 44; pixels[o + 1] = 50; pixels[o + 2] = 60; pixels[o + 3] = 228 }
    else if (v >= 250) { pixels[o] = 214; pixels[o + 1] = 210; pixels[o + 2] = 198; pixels[o + 3] = 56 }
    else { pixels[o + 3] = 0 }
  }
  ctx.putImageData(image, 0, 0)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  occupancyPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(mw * res, mh * res),
    new THREE.MeshStandardMaterial({ map: texture, transparent: true, roughness: 1, metalness: 0, depthWrite: false }),
  )
  occupancyPlane.rotation.x = -Math.PI / 2
  occupancyPlane.position.set(cx, 0.008, -cy)
  occupancyPlane.receiveShadow = true
  occupancyPlane.visible = layers.ground
  occupancyPlane.userData.replayLayer = 'ground'
  root.add(occupancyPlane)

  const step = Math.max(1, Math.floor(Math.max(mw, mh) / 1600))
  const cell = res * step
  const wallHeight = 1.2

  // Connected components tell real walls from stray returns. A one-off hit
  // on the track must not become a 1.2 m wall, so the extruder scales height
  // with component size and drops isolated cells entirely.
  const total = mw * mh
  const occ = new Uint8Array(total)
  for (let k = 0; k < total; k++) occ[k] = pgm.data[pgm.offset + k] <= 60 ? 1 : 0
  const visited = new Uint8Array(total)
  const compSize = new Map()
  for (let seed = 0; seed < total; seed++) {
    if (!occ[seed] || visited[seed]) continue
    const cells = []
    const stack = [seed]
    visited[seed] = 1
    while (stack.length) {
      const idx = stack.pop()
      cells.push(idx)
      const r = (idx / mw) | 0
      const c = idx - r * mw
      for (let dr = -1; dr <= 1; dr++) {
        const nr = r + dr
        if (nr < 0 || nr >= mh) continue
        for (let dc = -1; dc <= 1; dc++) {
          if (!dr && !dc) continue
          const nc = c + dc
          if (nc < 0 || nc >= mw) continue
          const nidx = nr * mw + nc
          if (occ[nidx] && !visited[nidx]) {
            visited[nidx] = 1
            stack.push(nidx)
          }
        }
      }
    }
    for (const idx of cells) compSize.set(idx, cells.length)
  }
  wallData = { occ, compSize, mw, mh, res, step, cell, ox, oy }
  rebuildWalls()
}

function tierHeight(size) {
  if (!tiered.value) return 1.2
  if (size >= 100) return 1.2
  if (size >= 20) return 0.8
  if (size >= 4) return 0.35
  return 0
}

function rebuildWalls() {
  if (!root || !wallData) return
  if (wallsObject) {
    root.remove(wallsObject)
    wallsObject.geometry?.dispose?.()
    wallsObject.material?.dispose?.()
    wallsObject = null
  }
  const { occ, compSize, mw, mh, res, step, cell, ox, oy } = wallData
  const threshold = Math.max(0, Number(minComponentCells.value) || 0)
  const heightAt = (idx) => {
    const size = compSize.get(idx) || 0
    return occ[idx] && size >= threshold ? tierHeight(size) : 0
  }
  let shown = 0
  let total = 0
  for (let idx = 0; idx < occ.length; idx++) {
    if (!occ[idx]) continue
    total++
    if (heightAt(idx) > 0) shown++
  }
  stats.wallsTotal = total
  stats.wallsShown = shown
  stats.wallsHidden = total - shown

  const runs = []
  for (let r = 0; r < mh; r += step) {
    let c = 0
    while (c < mw) {
      const height = heightAt(r * mw + c)
      if (height > 0) {
        const start = c
        while (c < mw && heightAt(r * mw + c) === height) c += step
        runs.push([start, Math.max(step, c - start), r, height])
      } else {
        c += step
      }
    }
  }
  if (!runs.length) return
  const geometry = new THREE.BoxGeometry(1, 1, cell * 1.06)
  const positionAttribute = geometry.getAttribute('position')
  const colors = []
  const cBot = new THREE.Color(0x6c7682)
  const cTop = new THREE.Color(0xcdd3da)
  for (let i = 0; i < positionAttribute.count; i++) {
    const t = positionAttribute.getY(i) + 0.5
    const cc = cBot.clone().lerp(cTop, t)
    colors.push(cc.r, cc.g, cc.b)
  }
  geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3))
  wallsObject = new THREE.InstancedMesh(
    geometry,
    new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.85, metalness: 0.05 }),
    runs.length,
  )
  const matrix = new THREE.Matrix4()
  const quaternion = new THREE.Quaternion()
  const scale = new THREE.Vector3()
  const pos = new THREE.Vector3()
  runs.forEach(([start, length, row, height], index) => {
    const width = Math.max(cell, length * cell) * 1.02
    const x = ox + (start + Math.max(length, step) / 2) * res
    const y = oy + (mh - (row + step / 2)) * res
    pos.set(x, height / 2, -y)
    scale.set(width, height, 1)
    matrix.compose(pos, quaternion, scale)
    wallsObject.setMatrixAt(index, matrix)
  })
  wallsObject.instanceMatrix.needsUpdate = true
  wallsObject.castShadow = false
  wallsObject.receiveShadow = true
  wallsObject.visible = layers.walls
  wallsObject.userData.replayLayer = 'walls'
  wallData.runs = runs
  root.add(wallsObject)
  applyWallConfidence()
}

function buildConfidence(pgm) {
  const box = bounds()
  const mw = pgm.width
  const mh = pgm.height
  const res = box.resolution || 0.05
  const cx = box.minX + mw * res / 2
  const cy = box.minY + mh * res / 2
  const q = new Float32Array(mw * mh)
  let occupied = 0
  let low = 0
  let sum = 0
  for (let k = 0; k < mw * mh; k++) {
    const v = pgm.data[pgm.offset + k] / 255
    q[k] = v
    if (v > 0) { occupied++; sum += v; if (v < 0.5) low++ }
  }
  confState.loaded = true
  confState.lowPct = occupied ? (low / occupied) * 100 : 0
  confState.mean = occupied ? sum / occupied : 0
  confidenceData = { q, mw, mh }
  applyWallConfidence()

  const canvas = document.createElement('canvas')
  canvas.width = mw
  canvas.height = mh
  const ctx = canvas.getContext('2d')
  const image = ctx.createImageData(mw, mh)
  const px = image.data
  for (let k = 0; k < mw * mh; k++) {
    const v = q[k]
    const o = k * 4
    if (v <= 0) { px[o + 3] = 0; continue }
    // 红（单帧/单点）→ 琥珀 → 绿（多帧多点是墙）
    const hue = 4 + Math.min(1, Math.max(0, v)) * 136
    const [r, g, b] = hslToRgb(hue / 360, 0.78, 0.52)
    px[o] = r; px[o + 1] = g; px[o + 2] = b
    px[o + 3] = v < 0.5 ? 235 : 200
  }
  ctx.putImageData(image, 0, 0)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  confPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(mw * res, mh * res),
    new THREE.MeshBasicMaterial({ map: texture, transparent: true, opacity: 0.92, depthWrite: false }),
  )
  confPlane.rotation.x = -Math.PI / 2
  confPlane.position.set(cx, 0.02, -cy)
  confPlane.visible = layers.conf
  confPlane.userData.replayLayer = 'conf'
  confPlane.userData.grid = { q, mw, mh, res, minX: box.minX, minY: box.minY }
  root.add(confPlane)
}

function hslToRgb(h, s, l) {
  const hue2rgb = (p, q, t) => {
    if (t < 0) t += 1
    if (t > 1) t -= 1
    if (t < 1 / 6) return p + (q - p) * 6 * t
    if (t < 1 / 2) return q
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6
    return p
  }
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s
  const p = 2 * l - q
  return [Math.round(hue2rgb(p, q, h + 1 / 3) * 255),
          Math.round(hue2rgb(p, q, h) * 255),
          Math.round(hue2rgb(p, q, h - 1 / 3) * 255)]
}

async function loadConfidence() {
  const meta = props.mapMeta || {}
  const id = meta.id
  if (!id) return
  // 图层文件跟地图 PGM 同目录同前缀（<id>_map_confidence.pgm），旧写法漏了 _map。
  const url = meta.confidence_url
    || (meta.pgm_url ? String(meta.pgm_url).replace(/\.[^./]+$/, '_confidence.pgm') : `/media/maps/${id}_map_confidence.pgm`)
  let response
  try {
    response = await fetch(url, { cache: 'force-cache' })
  } catch {
    return
  }
  if (!response.ok) return          // 老地图没有置信度图层，静默跳过
  buildConfidence(parsePgm(await response.arrayBuffer()))
}

function buildSemanticPlane(bitmap) {
  const box = bounds()
  const res = box.resolution || 0.05
  const mw = bitmap.width || 0
  const mh = bitmap.height || 0
  if (!mw || !mh) return
  const canvas = document.createElement('canvas')
  canvas.width = mw
  canvas.height = mh
  const ctx = canvas.getContext('2d')
  ctx.drawImage(bitmap, 0, 0)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  const cx = box.minX + mw * res / 2
  const cy = box.minY + mh * res / 2
  semanticPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(mw * res, mh * res),
    new THREE.MeshBasicMaterial({ map: texture, transparent: true, opacity: 0.9, depthWrite: false }),
  )
  semanticPlane.rotation.x = -Math.PI / 2
  semanticPlane.position.set(cx, 0.03, -cy)
  semanticPlane.visible = layers.semantics
  semanticPlane.userData.replayLayer = 'semantics'
  root.add(semanticPlane)
  semState.loaded = true
  applyLayerVisibility()
}

async function loadSemantics() {
  const meta = props.mapMeta || {}
  const id = meta.id
  const url = meta.semantic_classes_url || (id ? `/media/maps/${id}_map_semantic_classes.png` : '')
  if (!url) return
  let response
  try {
    response = await fetch(url, { cache: 'force-cache' })
  } catch {
    return
  }
  if (!response.ok) return
  try {
    const bitmap = await createImageBitmap(await response.blob())
    if (disposed) {
      bitmap.close?.()
      return
    }
    buildSemanticPlane(bitmap)
    bitmap.close?.()
  } catch {
    // 语义分层图层缺失或图片损坏：静默跳过，不影响基础回放
  }
}

async function loadOccupancy() {
  const meta = props.mapMeta || {}
  const url = meta.pgm_url
    || (meta.id ? `/media/maps/${meta.id}_map.pgm` : '')
    || (String(props.manifest?.occupancy_url || '').includes('preview') ? '' : props.manifest?.occupancy_url)
  if (!url) {
    emit('error', '建图回放：该地图没有可用的栅格 PGM，墙体与导航栅格将从回放中省略')
    return
  }
  const response = await fetch(url, { cache: 'force-cache' })
  if (!response.ok) throw new Error(`PGM HTTP ${response.status}`)
  const buffer = await response.arrayBuffer()
  buildOccupancy(parsePgm(buffer))
}

function buildTrajectory(box) {
  const samples = props.mappingTrace?.samples || []
  poses = samples
    .map((sample, index) => {
      const pose = sample.optimized || sample.slam || sample.pose || {}
      const x = Number(pose.x)
      const y = Number(pose.y)
      const yaw = Number(pose.yaw ?? pose.theta ?? 0)
      const stamp = Number(sample.stamp)
      return [x, y, yaw, stamp, index]
    })
    .filter(item => [item[0], item[1]].every(Number.isFinite))
  stats.keyframes = poses.length
  stats.loops = Number(props.mappingTrace?.optimization?.accepted_loop_count) || 0
  if (poses.length < 2) return

  let length = 0
  const linePoints = []
  for (let i = 0; i < poses.length; i++) {
    const [x, y] = poses[i]
    linePoints.push(new THREE.Vector3(x, 0.05, -y))
    if (i) {
      const [px, py] = poses[i - 1]
      length += Math.hypot(x - px, y - py)
    }
  }
  stats.trajM = length
  trajLine = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints(linePoints),
    new THREE.LineBasicMaterial({ color: 0xff7a4d, transparent: true, opacity: 0.9 }),
  )
  trajLine.visible = layers.traj
  trajLine.userData.replayLayer = 'traj'
  root.add(trajLine)

  const controlPoints = linePoints.filter((_, index) => index % Math.max(1, Math.floor(linePoints.length / 400)) === 0)
  if (controlPoints.length > 2) {
    const curve = new THREE.CatmullRomCurve3(controlPoints)
    trajTube = new THREE.Mesh(
      new THREE.TubeGeometry(curve, Math.min(1200, controlPoints.length * 2), Math.max(0.045, mapRadius / 1800), 6, false),
      new THREE.MeshStandardMaterial({ color: 0xff6a3d, emissive: 0x3a1200, roughness: 0.5, metalness: 0.1 }),
    )
    trajTube.visible = layers.traj
    trajTube.userData.replayLayer = 'traj'
    root.add(trajTube)
  }

  const stamps = poses.map(item => item[3])
  if (stamps.every(Number.isFinite) && stamps[stamps.length - 1] > stamps[0]) {
    duration.value = stamps[stamps.length - 1] - stamps[0]
  } else {
    duration.value = poses.length - 1
  }
  time.value = 0
  clock = 0
}

function buildRobot() {
  robot = new THREE.Group()
  const body = new THREE.Mesh(
    new THREE.BoxGeometry(0.78, 0.34, 0.4),
    new THREE.MeshStandardMaterial({ color: 0xe9ecef, roughness: 0.58, metalness: 0.05 }),
  )
  body.position.y = 0.36
  body.castShadow = true
  robot.add(body)
  const back = new THREE.Mesh(
    new THREE.BoxGeometry(0.5, 0.16, 0.34),
    new THREE.MeshStandardMaterial({ color: 0x22d3ee, roughness: 0.4, metalness: 0.2, emissive: 0x0e7490, emissiveIntensity: 0.35 }),
  )
  back.position.set(-0.08, 0.56, 0)
  robot.add(back)
  const legMaterial = new THREE.MeshStandardMaterial({ color: 0xcfd6de, roughness: 0.7 })
  for (const [sx, sz] of [[0.26, 0.16], [0.26, -0.16], [-0.26, 0.16], [-0.26, -0.16]]) {
    const leg = new THREE.Mesh(new THREE.CylinderGeometry(0.045, 0.035, 0.34, 8), legMaterial)
    leg.position.set(sx, 0.17, sz)
    leg.castShadow = true
    robot.add(leg)
  }
  const nose = new THREE.Mesh(new THREE.ConeGeometry(0.11, 0.3, 14), new THREE.MeshStandardMaterial({ color: 0x67e8f9, emissive: 0x155e75, emissiveIntensity: 0.4 }))
  nose.rotation.z = -Math.PI / 2
  nose.position.set(0.52, 0.36, 0)
  robot.add(nose)
  const ring = new THREE.Mesh(new THREE.RingGeometry(0.42, 0.52, 40), new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.55, side: THREE.DoubleSide }))
  ring.rotation.x = -Math.PI / 2
  ring.position.y = 0.02
  robot.add(ring)
  robot.visible = layers.robot
  robot.userData.replayLayer = 'robot'
  root.add(robot)
}

function poseAt(seconds) {
  if (poses.length < 2) return poses[0] || null
  const elapsed = duration.value || 1
  const fraction = Math.max(0, Math.min(1, seconds / elapsed))
  const position = fraction * (poses.length - 1)
  const index = Math.max(0, Math.min(poses.length - 2, Math.floor(position)))
  const alpha = position - index
  const a = poses[index]
  const b = poses[index + 1]
  return [
    a[0] + (b[0] - a[0]) * alpha,
    a[1] + (b[1] - a[1]) * alpha,
    a[2] + wrapAngle(b[2] - a[2]) * alpha,
  ]
}

function applyPose(seconds) {
  if (!robot || poses.length < 2) return
  const pose = poseAt(seconds)
  if (!pose) return
  const [x, y, yaw] = pose
  robot.position.set(x, 0, -y)
  robot.rotation.y = yaw
  if (follow.value) {
    controls.target.set(x, 0.4, -y)
  }
}

function nearestPoseIndex(x, y) {
  let best = -1
  let bestD = Infinity
  for (let i = 0; i < poses.length; i++) {
    const d = (poses[i][0] - x) ** 2 + (poses[i][1] - y) ** 2
    if (d < bestD) { bestD = d; best = i }
  }
  return best
}

function onPointerDown(event) {
  pointerDown = { x: event.clientX, y: event.clientY }
}

function onCanvasPointerUp(event) {
  if (!layers.conf || !confPlane || !poses.length || !renderer || !camera) return
  const down = pointerDown
  pointerDown = null
  if (!down) return
  if (Math.hypot(event.clientX - down.x, event.clientY - down.y) > 5) return   // 拖拽旋转不算点击
  const rect = renderer.domElement.getBoundingClientRect()
  const ndc = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1,
  )
  raycaster.setFromCamera(ndc, camera)
  const hit = raycaster.intersectObject(confPlane, false)[0]
  if (!hit) return
  const grid = confPlane.userData.grid
  if (!grid) return
  const col = Math.floor((hit.point.x - grid.minX) / grid.res)
  const row = grid.mh - 1 - Math.floor((-hit.point.z - grid.minY) / grid.res)
  if (col < 0 || col >= grid.mw || row < 0 || row >= grid.mh) return
  const q = grid.q[row * grid.mw + col]
  if (q <= 0) return
  const index = nearestPoseIndex(hit.point.x, -hit.point.z)
  if (index < 0) return
  const stamps = poses.map(item => item[3])
  if (stamps.every(Number.isFinite) && stamps[stamps.length - 1] > stamps[0]) {
    setTime(stamps[index] - stamps[0])
  } else {
    setTime(index)
  }
}

function setTime(value) {
  time.value = Math.max(0, Math.min(duration.value, Number(value) || 0))
  clock = time.value
  applyPose(time.value)
}

function togglePlay() {
  if (duration.value <= 0) return
  playing.value = !playing.value
  if (playing.value && time.value >= duration.value - 0.001) setTime(0)
}

function formatTime(value) {
  const total = Math.max(0, Math.round(Number(value) || 0))
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

function isTypingTarget(target) {
  if (!target) return false
  const tag = target.tagName
  if (tag === 'INPUT') {
    const type = String(target.type || 'text').toLowerCase()
    return ['text', 'search', 'email', 'password', 'number', 'tel', 'url'].includes(type)
  }
  return tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable
}

function stopWasdLoop() {
  if (wasdRaf) cancelAnimationFrame(wasdRaf)
  wasdRaf = 0
  wasdLast = 0
  wasdKeys.clear()
}

function moveWasd(dt) {
  if (!camera || !controls || !wasdKeys.size) return
  const forward = new THREE.Vector3()
  camera.getWorldDirection(forward)
  forward.y = 0
  if (forward.lengthSq() < 1e-6) forward.set(0, 0, -1)
  forward.normalize()
  const right = new THREE.Vector3().crossVectors(forward, camera.up).normalize()
  const move = new THREE.Vector3()
  if (wasdKeys.has('KeyW')) move.add(forward)
  if (wasdKeys.has('KeyS')) move.sub(forward)
  if (wasdKeys.has('KeyD')) move.add(right)
  if (wasdKeys.has('KeyA')) move.sub(right)
  if (wasdKeys.has('KeyE')) move.y += 1
  if (wasdKeys.has('KeyQ')) move.y -= 1
  if (!move.lengthSq()) return
  const distance = camera.position.distanceTo(controls.target)
  const boost = wasdKeys.has('ShiftLeft') || wasdKeys.has('ShiftRight') ? 2.6 : 1
  const speed = Math.max(3, Math.min(30, mapRadius * 0.22)) * boost
  move.normalize().multiplyScalar(speed * dt)
  camera.position.add(move)
  controls.target.add(move)
  if (controls.target.y < 0.2) {
    const lift = 0.2 - controls.target.y
    controls.target.y += lift
    camera.position.y += lift
  }
  if (camera.position.y < 1.2) camera.position.y = 1.2
  controls.update()
}

function stepWasd(now) {
  if (!wasdMode.value || !wasdKeys.size) {
    wasdRaf = 0
    wasdLast = 0
    return
  }
  const dt = wasdLast ? Math.min(0.1, (now - wasdLast) / 1000) : 0
  wasdLast = now
  moveWasd(dt)
  wasdRaf = requestAnimationFrame(stepWasd)
}

function startWasdLoop() {
  if (wasdRaf) return
  wasdLast = performance.now()
  wasdRaf = requestAnimationFrame(stepWasd)
}

function onWasdKeyDown(event) {
  if (!wasdMode.value || !pointerInsideViewport) return
  if (isTypingTarget(event.target)) return
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (!WASD_CODES.has(event.code)) return
  if (event.code.startsWith('Shift')) {
    wasdKeys.add(event.code)
    return
  }
  if (follow.value) follow.value = false
  wasdKeys.add(event.code)
  event.preventDefault()
  startWasdLoop()
}

function onWasdKeyUp(event) {
  wasdKeys.delete(event.code)
  if (!wasdKeys.size && wasdRaf) {
    cancelAnimationFrame(wasdRaf)
    wasdRaf = 0
    wasdLast = 0
  }
}

function onViewportPointerEnter() {
  pointerInsideViewport = true
}

function onViewportPointerLeave() {
  pointerInsideViewport = false
  wasdKeys.clear()
}

function animate(now) {
  raf = requestAnimationFrame(animate)
  const dt = lastTime ? Math.min(0.2, (now - lastTime) / 1000) : 0
  lastTime = now
  fpsFrames++
  if (now - fpsStarted >= 1000) {
    emit('stats', { fps: Math.round(fpsFrames * 1000 / (now - fpsStarted)), points: stats.points })
    fpsFrames = 0
    fpsStarted = now
  }
  if (playing.value && duration.value > 1 && poses.length > 1) {
    clock += dt * Number(speed.value || 1)
    if (clock >= duration.value) clock = 0
    time.value = clock
    applyPose(clock)
  }
  controls.autoRotate = autoRotate.value
  controls.autoRotateSpeed = 0.6
  controls.update()
  renderer.render(scene, camera)
}

function confidenceColor(q) {
  const t = Math.min(1, Math.max(0, Number(q) || 0))
  const [r, g, b] = hslToRgb((4 + t * 136) / 360, 0.8, 0.52)
  return [r / 255, g / 255, b / 255]
}

function applyWallConfidence() {
  if (!wallsObject) return
  const data = confidenceData
  const runs = wallData?.runs || []
  if (!runs.length) return
  const enabled = Boolean(layers.conf && data && data.mw === wallData.mw && data.mh === wallData.mh)
  const color = new THREE.Color()
  for (let i = 0; i < runs.length; i++) {
    if (!enabled) {
      wallsObject.setColorAt(i, color.setRGB(1, 1, 1))
      continue
    }
    const [start, length, row] = runs[i]
    let sum = 0
    let n = 0
    for (let c = start; c < start + Math.max(1, length); c++) {
      const v = data.q[row * data.mw + c]
      if (v > 0) { sum += v; n++ }
    }
    const [r, g, b] = confidenceColor(n ? sum / n : 0.5)
    // 墙体几何自带灰→白渐变，实例色是相乘关系，这里提亮补偿
    wallsObject.setColorAt(i, color.setRGB(Math.min(1, r * 1.55), Math.min(1, g * 1.55), Math.min(1, b * 1.55)))
  }
  if (wallsObject.instanceColor) wallsObject.instanceColor.needsUpdate = true
}

function applyLayerVisibility() {
  if (pointsObject) pointsObject.visible = layers.points
  if (wallsObject) wallsObject.visible = layers.walls
  if (occupancyPlane) occupancyPlane.visible = layers.ground
  if (confPlane) confPlane.visible = layers.conf
  if (semanticPlane) semanticPlane.visible = layers.semantics
  if (gridHelper) gridHelper.visible = layers.ground
  if (trajLine) trajLine.visible = layers.traj
  if (trajTube) trajTube.visible = layers.traj
  if (robot) robot.visible = layers.robot
}

function applyQuality() {
  if (!renderer) return
  const high = quality.value === 'high'
  renderer.setPixelRatio(high ? Math.min(window.devicePixelRatio || 1, 2) : 1)
  renderer.shadowMap.enabled = high
  if (sun) sun.castShadow = high
  renderer.setSize(host.value?.clientWidth || 1, host.value?.clientHeight || 1)
}

async function rebuild() {
  if (!scene || !props.manifest) return
  building.value = true
  emptyReason.value = ''
  await new Promise(resolve => setTimeout(resolve, 30))
  disposeGroup(root)
  wallsObject = null
  wallData = null
  root = new THREE.Group()
  scene.add(root)
  stats.points = 0
  stats.gridW = 0
  stats.gridH = 0
  stats.trajM = 0
  stats.keyframes = 0
  stats.loops = 0
  poses = []
  duration.value = 0
  time.value = 0
  clock = 0
  confPlane = null
  semanticPlane = null
  confidenceData = null
  semState.loaded = false
  confState.loaded = false
  confState.lowPct = -1
  confState.mean = 0
  const box = bounds()
  configureForMap(box)
  try {
    buildGround(box)
  } catch (error) { emit('error', `建图回放地面绘制失败：${error.message}`) }
  try {
    buildPoints(box)
  } catch (error) { emit('error', `建图回放点云解析失败：${error.message}`) }
  buildTrajectory(box)
  buildRobot()
  applyPose(0)
  applyLayerVisibility()
  try {
    await loadOccupancy()
  } catch (error) {
    emit('error', `建图回放栅格加载失败：${error.message}`)
  }
  try {
    await loadConfidence()
  } catch (error) {
    emit('error', `置信度图层加载失败：${error.message}`)
  }
  try {
    await loadSemantics()
  } catch {
    // ignore optional semantic layer load failure
  }
  applyLayerVisibility()
  resetView()
  if (!stats.points && !stats.keyframes) emptyReason.value = '该地图没有点云或建图轨迹，暂无可回放的内容'
  building.value = false
}

watch(() => [props.manifest, props.cloudBuffer, props.mappingTrace], rebuild)
watch([minComponentCells, tiered], () => rebuildWalls())
watch(layers, applyLayerVisibility, { deep: true })
watch(() => layers.conf, applyWallConfidence)
watch(quality, applyQuality)
watch(follow, value => { if (!value) controls.target.copy(mapCenter) })
watch(wasdMode, value => { if (!value) stopWasdLoop() })

onMounted(() => {
  initRenderer()
  animate(performance.now())
  renderer.domElement.addEventListener('pointerdown', onPointerDown)
  renderer.domElement.addEventListener('pointerup', onCanvasPointerUp)
  host.value.addEventListener('pointerenter', onViewportPointerEnter)
  host.value.addEventListener('pointerleave', onViewportPointerLeave)
  window.addEventListener('keydown', onWasdKeyDown)
  window.addEventListener('keyup', onWasdKeyUp)
  window.addEventListener('blur', stopWasdLoop)
  rebuild()
})

onBeforeUnmount(() => {
  disposed = true
  cancelAnimationFrame(raf)
  resizeObserver?.disconnect()
  disposeGroup(root)
  disposeMaterial(occupancyPlane?.material)
  disposeMaterial(confPlane?.material)
  stopWasdLoop()
  window.removeEventListener('keydown', onWasdKeyDown)
  window.removeEventListener('keyup', onWasdKeyUp)
  window.removeEventListener('blur', stopWasdLoop)
  host.value?.removeEventListener('pointerenter', onViewportPointerEnter)
  host.value?.removeEventListener('pointerleave', onViewportPointerLeave)
  controls?.dispose()
  renderer?.dispose()
  if (renderer?.domElement?.parentElement === host.value) host.value.removeChild(renderer.domElement)
})

defineExpose({ resetView, togglePlay, setTime })
</script>

<template>
  <div class="replay-host" ref="host">
    <div class="replay-hud">
      <div class="hud-brand"><strong>{{ mapName || manifest?.name || '建图回放' }}</strong><span>3D 回放 · MATRIX 风格</span></div>
      <p class="hud-sub">点云高度渐变 · 墙体挤出 · 建图轨迹回放</p>
      <div class="hud-kpis">
        <span>点云 <b>{{ stats.points.toLocaleString() }}</b></span>
        <span>栅格 <b>{{ stats.gridW }}×{{ stats.gridH }}</b></span>
        <span>墙体 <b>{{ stats.wallsShown.toLocaleString() }}/{{ stats.wallsTotal.toLocaleString() }}</b></span>
        <span v-if="stats.wallsHidden">隐藏 <b>{{ Math.round(stats.wallsHidden / Math.max(1, stats.wallsTotal) * 100) }}%</b></span>
        <span>占用率 <b>{{ stats.occupiedPct.toFixed(1) }}%</b></span>
        <span>轨迹 <b>{{ stats.trajM.toFixed(1) }} m</b></span>
        <span>关键帧 <b>{{ stats.keyframes }}</b></span>
        <span>回环 <b>{{ stats.loops }}</b></span>
        <span v-if="confState.loaded">低置信 <b>{{ confState.lowPct.toFixed(1) }}%</b></span>
        <span v-if="confState.loaded">平均置信度 <b>{{ confState.mean.toFixed(2) }}</b></span>
      </div>
      <div class="hud-actions">
        <button type="button" class="wasd-chip" :class="{ on: wasdMode }" :aria-pressed="wasdMode" title="键盘 WASD 平移 · Q/E 升降 · Shift 加速" @click="wasdMode = !wasdMode">
          <span class="dot"></span>WASD 移动 {{ wasdMode ? '开' : '关' }}
        </button>
        <button type="button" class="rename-chip" title="重命名当前地图，方便管理" @click="emit('rename-map')">✎ 重命名地图</button>
      </div>
    </div>

    <div class="replay-layers" :class="{ collapsed: !controlsOpen }">
      <div class="layers-head">
        <strong>图层与显示</strong>
        <button type="button" class="layers-toggle" :aria-expanded="controlsOpen" :title="controlsOpen ? '收起面板' : '展开面板'" @click="controlsOpen = !controlsOpen">
          {{ controlsOpen ? '收起' : '展开' }}
          <i class="chev" :class="controlsOpen ? 'up' : 'down'"></i>
        </button>
      </div>
      <div v-show="controlsOpen" class="layers-body">
        <div class="layer-group">
          <span class="group-title">视角移动</span>
          <label><input type="checkbox" v-model="wasdMode" /> WASD 移动</label>
          <div v-if="wasdMode" class="wasd-hint">WASD 平移 · Q/E 升降 · Shift 加速<br />鼠标移入画面后按键生效</div>
        </div>
        <div class="layer-group">
          <span class="group-title">基础图层</span>
          <label><input type="checkbox" v-model="layers.points" /> 点云</label>
          <label><input type="checkbox" v-model="layers.walls" /> 墙体</label>
        </div>
        <div class="layer-group">
          <span class="group-title">墙体过滤</span>
          <div class="wall-tier-row">
            <span class="wall-tier-label">隐藏 &lt; <b>{{ minComponentCells }}</b> 格连通域</span>
            <input type="range" min="0" max="100" step="1" v-model.number="minComponentCells" aria-label="隐藏小于该格数的墙体连通域" />
            <b class="wall-tier-value">{{ minComponentCells }}</b>
          </div>
          <label><input type="checkbox" v-model="tiered" /> 分级高度</label>
          <div class="wall-legend">
            <span><i class="t1"></i>≥100 格 1.2 m</span>
            <span><i class="t2"></i>20–99 格 0.8 m</span>
            <span><i class="t3"></i>4–19 格 0.35 m</span>
            <span><i class="t4"></i>小于阈值隐藏</span>
          </div>
        </div>
        <div class="layer-group">
          <span class="group-title">叠加显示</span>
          <label><input type="checkbox" v-model="layers.ground" /> 导航栅格</label>
          <label :class="{ dim: !confState.loaded }"><input type="checkbox" v-model="layers.conf" :disabled="!confState.loaded" /> 置信度</label>
          <div v-if="layers.conf && confState.loaded" class="conf-legend">
            <span><i class="low"></i>低置信 &lt;0.5</span>
            <span><i class="mid"></i>0.5–0.8</span>
            <span><i class="high"></i>≥0.8</span>
            <small>点击低置信格跳到最近的建图关键帧</small>
          </div>
          <label :class="{ dim: !semState.loaded }"><input type="checkbox" v-model="layers.semantics" :disabled="!semState.loaded" /> 语义分层</label>
          <div v-if="layers.semantics && semState.loaded" class="sem-legend">
            <span><i style="background:#0072b2"></i>墙体</span>
            <span><i style="background:#e69f00"></i>低矮障碍</span>
            <span><i style="background:#009e73"></i>高结构</span>
            <span><i style="background:#d55e00"></i>低置信</span>
            <span><i style="background:#a0a0a0"></i>噪声</span>
            <span><i style="background:#787880"></i>地面</span>
            <small>离线语义分层（map_semantic_classes.png）</small>
          </div>
          <label><input type="checkbox" v-model="layers.traj" /> 轨迹</label>
          <label><input type="checkbox" v-model="layers.robot" /> 机器狗</label>
          <label><input type="checkbox" v-model="follow" /> 跟随机器狗</label>
        </div>
        <div class="layer-group">
          <span class="group-title">视图</span>
          <label><input type="checkbox" v-model="autoRotate" /> 自动旋转</label>
          <label class="quality-row">画质
            <select v-model="quality"><option value="high">高</option><option value="low">低</option></select>
          </label>
        </div>
      </div>
    </div>

    <div v-if="wasdMode" class="wasd-overlay">WASD 平移 · Q/E 升降 · Shift 加速</div>

    <div v-if="duration > 0" class="replay-bar">
      <button type="button" class="play" :class="{ paused: !playing }" @click="togglePlay">{{ playing ? '暂停' : '播放' }}</button>
      <input type="range" min="0" :max="duration" step="0.1" :value="time" @input="setTime($event.target.value)" />
      <select :value="speed" @change="speed = Number($event.target.value)">
        <option v-for="item in SPEEDS" :key="item" :value="item">{{ item }}×</option>
      </select>
      <button type="button" class="ghost" @click="resetView">重置视角</button>
      <span class="clock">{{ formatTime(time) }} / {{ formatTime(duration) }}</span>
    </div>
    <div v-else class="replay-bar muted">该地图没有可回放的建图轨迹</div>

    <div v-if="building" class="replay-loading">正在生成建图回放…</div>
    <div v-else-if="emptyReason" class="replay-loading">{{ emptyReason }}</div>
  </div>
</template>

<style scoped>
.replay-host { position: absolute; inset: 0; overflow: hidden; background: #0b1118; }
.replay-hud { position: absolute; left: 12px; top: 58px; max-width: calc(100% - 260px); padding: 10px 14px 12px; border-radius: 12px; background: rgba(10, 16, 23, 0.66); border: 1px solid rgba(120, 140, 170, 0.2); backdrop-filter: blur(8px); color: #e8edf3; pointer-events: none; }
.hud-brand { display: flex; align-items: baseline; gap: 8px; }
.hud-brand strong { font-size: 16px; }
.hud-brand span { font-size: 11px; letter-spacing: 0.08em; color: #5eead4; font-weight: 700; }
.hud-sub { margin: 4px 0 0; font-size: 11px; color: #9fb0c4; }
.hud-kpis { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.hud-kpis span { padding: 4px 8px; border-radius: 7px; background: rgba(16, 23, 32, 0.75); border: 1px solid rgba(120, 140, 170, 0.22); font-size: 11px; color: #9fb0c4; }
.hud-kpis b { margin-left: 4px; color: #e8edf3; font-size: 12px; font-variant-numeric: tabular-nums; }
.hud-actions { display: flex; gap: 6px; margin-top: 8px; pointer-events: auto; }
.wasd-chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 8px; border: 1px solid rgba(94, 234, 212, 0.45); background: rgba(16, 23, 32, 0.88); color: #9fe8dd; font-size: 11px; letter-spacing: 0.3px; cursor: pointer; transition: background 0.12s, color 0.12s, border-color 0.12s; }
.wasd-chip:hover { border-color: #5eead4; color: #d9fffa; }
.wasd-chip.on { background: #0f766e; border-color: #5eead4; color: #ffffff; font-weight: 600; }
.wasd-chip .dot { width: 6px; height: 6px; border-radius: 50%; background: #64748b; }
.wasd-chip.on .dot { background: #a7fff2; box-shadow: 0 0 7px #5eead4; }
.rename-chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 8px; border: 1px solid rgba(125, 211, 252, 0.45); background: rgba(16, 23, 32, 0.88); color: #bae6fd; font-size: 11px; letter-spacing: 0.3px; cursor: pointer; transition: background 0.12s, color 0.12s, border-color 0.12s; }
.rename-chip:hover { border-color: #7dd3fc; background: rgba(14, 116, 144, 0.55); color: #ffffff; }
.replay-layers { position: absolute; right: 10px; top: 14px; width: 240px; max-height: calc(100% - 84px); display: flex; flex-direction: column; padding: 11px 13px; border-radius: 12px; background: rgba(10, 16, 23, 0.82); border: 1px solid rgba(120, 140, 170, 0.2); backdrop-filter: blur(8px); color: #c8d3e0; font-size: 12px; }
.replay-layers.collapsed { width: auto; padding: 8px 10px; }
.replay-layers.collapsed .layers-head { padding-bottom: 0; border-bottom: 0; }
.layers-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding-bottom: 10px; border-bottom: 1px solid rgba(120, 140, 170, 0.22); }
.layers-head strong { font-size: 13px; font-weight: 700; letter-spacing: 0.03em; color: #f1f5f9; white-space: nowrap; }
.layers-toggle { display: inline-flex; align-items: center; gap: 5px; padding: 3px 8px; border-radius: 7px; border: 1px solid rgba(120, 140, 170, 0.3); background: #121a24; color: #c8d3e0; font-size: 11px; cursor: pointer; }
.layers-toggle:hover { border-color: #5eead4; color: #5eead4; }
.layers-toggle .chev { width: 0; height: 0; border-left: 3.5px solid transparent; border-right: 3.5px solid transparent; }
.layers-toggle .chev.up { border-bottom: 4.5px solid currentColor; }
.layers-toggle .chev.down { border-top: 4.5px solid currentColor; }
.layers-body { display: flex; flex-direction: column; gap: 9px; padding-top: 8px; min-height: 0; overflow-x: hidden; overflow-y: auto; overscroll-behavior: contain; }
.layer-group { display: flex; flex-direction: column; gap: 9px; }
.layer-group + .layer-group { border-top: 1px solid rgba(120, 140, 170, 0.14); padding-top: 12px; }
.group-title { font-size: 11px; font-weight: 600; letter-spacing: 0.05em; color: #8ea0b6; }
.replay-layers input[type='checkbox'] { appearance: none; -webkit-appearance: none; width: 16px; height: 16px; min-width: 16px !important; min-height: 16px !important; flex: 0 0 16px; margin: 0; padding: 0; border: 1px solid #43536a; border-radius: 6px; background: #0d1620; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; transition: background 0.12s, border-color 0.12s; }
.replay-layers input[type='checkbox']::after { content: ''; width: 4px; height: 8px; margin-top: -2px; border: solid #06251f; border-width: 0 2px 2px 0; transform: rotate(45deg) scale(0); transition: transform 0.12s; }
.replay-layers input[type='checkbox']:checked { background: #2dd4bf; border-color: #2dd4bf; }
.replay-layers input[type='checkbox']:checked::after { transform: rotate(45deg) scale(1); }
.replay-layers input[type='checkbox']:disabled { opacity: 0.45; cursor: not-allowed; }
.replay-layers label { display: flex; align-items: center; gap: 9px; cursor: pointer; font-size: 13px; line-height: 1.35; }
.replay-layers .quality-row { justify-content: space-between; }
.replay-layers label.dim { opacity: 0.45; cursor: not-allowed; }
.wall-tier-control { display: grid; gap: 6px; padding-top: 6px; border-top: 1px solid rgba(120, 140, 170, 0.25); }
.wall-tier-row { display: flex; align-items: center; gap: 7px; min-width: 0; font-size: 12px; color: #d7e1ec; }
.wall-tier-label { white-space: nowrap; }
.wall-tier-label b { color: #e8edf3; font-weight: 600; font-variant-numeric: tabular-nums; }
.wall-tier-row input[type='range'] { flex: 1 1 auto; width: auto; min-width: 0; margin: 0; min-height: 18px !important; accent-color: #2dd4bf; }
.wall-tier-value { flex: 0 0 auto; min-width: 12px; text-align: right; color: #e8edf3; font-weight: 600; font-variant-numeric: tabular-nums; }
.wall-legend { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 8px; padding-left: 12px; font-size: 11px; line-height: 16px; color: #a6b6c8; }
.wall-legend span { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
.wall-legend i { width: 8px; height: 8px; border-radius: 2px; }
.wall-legend .t1 { background: #cdd3da; }
.wall-legend .t2 { background: #a8b0ba; }
.wall-legend .t3 { background: #7d858f; }
.wall-legend .t4 { border: 1px solid #64748b; background: transparent; }
.conf-legend { display: flex; flex-direction: column; gap: 2px; margin: 1px 0 2px 24px; font-size: 10px; color: #9fb0c4; }
.conf-legend span { display: flex; align-items: center; gap: 5px; }
.conf-legend i { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.conf-legend i.low { background: #ef4444; }
.conf-legend i.mid { background: #f59e0b; }
.conf-legend i.high { background: #10b981; }
.conf-legend small { color: #6f7f92; }
.sem-legend { display: flex; flex-wrap: wrap; gap: 3px 8px; margin: 2px 0 3px 24px; font-size: 10px; color: #9fb0c4; }
.sem-legend span { display: inline-flex; align-items: center; gap: 4px; }
.sem-legend i { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.sem-legend small { flex-basis: 100%; color: #6f7f92; }
.replay-layers select { background: #121a24; color: #dfe7f0; border: 1px solid rgba(120, 140, 170, 0.3); border-radius: 6px; padding: 2px 6px; }
.replay-bar { position: absolute; left: 50%; bottom: 14px; transform: translateX(-50%); display: flex; align-items: center; gap: 10px; width: min(760px, calc(100% - 40px)); padding: 9px 12px; border-radius: 12px; background: rgba(10, 16, 23, 0.78); border: 1px solid rgba(120, 140, 170, 0.22); backdrop-filter: blur(8px); color: #c8d3e0; font-size: 12px; }
.replay-bar.muted { justify-content: center; color: #8b98a8; }
.replay-bar input[type='range'] { flex: 1; accent-color: #14b8a6; }
.replay-bar button { border-radius: 8px; border: 1px solid rgba(120, 140, 170, 0.3); background: #121a24; color: #dfe7f0; padding: 5px 10px; cursor: pointer; }
.replay-bar button.play { background: #0f766e; border-color: #5eead4; color: #fff; min-width: 58px; }
.replay-bar button.play.paused { background: #1d4ed8; border-color: #93c5fd; }
.replay-bar select { background: #121a24; color: #dfe7f0; border: 1px solid rgba(120, 140, 170, 0.3); border-radius: 6px; padding: 3px 6px; }
.replay-bar .clock { font-variant-numeric: tabular-nums; white-space: nowrap; color: #9fb0c4; }
.replay-loading { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); padding: 10px 16px; border-radius: 10px; background: rgba(10, 16, 23, 0.8); border: 1px solid rgba(120, 140, 170, 0.22); color: #c8d3e0; font-size: 13px; }
@media (max-width: 900px) {
  .replay-layers { right: 10px; top: 10px; width: min(236px, calc(100% - 20px)); max-height: calc(100% - 20px); }
  .replay-hud { max-width: calc(100% - 24px); }
}
.wasd-hint { font-size: 10px; line-height: 1.5; color: #7f93a8; padding: 2px 0 0 2px; }
.wasd-overlay {
  position: absolute; left: 14px; bottom: 74px; z-index: 6;
  padding: 5px 10px; border-radius: 7px;
  background: rgba(10, 16, 24, 0.72); border: 1px solid rgba(94, 234, 212, 0.35);
  color: #9fe8dd; font-size: 11px; letter-spacing: 0.4px; pointer-events: none;
  backdrop-filter: blur(4px);
}
</style>
