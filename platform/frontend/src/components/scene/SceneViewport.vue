<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js'
import { PCDLoader } from 'three/examples/jsm/loaders/PCDLoader.js'

import {
  assetForClass, filterStaticSceneAssets, isDynamicSceneObject, nextSemanticZoom,
  normalizeSceneAssetCatalog, normalizeSceneAssetInstance, sceneAssetIdForClass,
  SCENE_ASSET_CATALOG_URL, semanticZoomMode,
} from '../../services/sceneData'

const props = defineProps({
  manifest: { type: Object, default: null },
  cloudBuffer: { type: ArrayBuffer, default: null },
  liveCloud: { type: Object, default: null },
  obstacles: { type: Object, default: null },
  trail: { type: Array, default: () => [] },
  correction: { type: Object, default: null },
  robotPose: { type: Object, default: null },
  waypoints: { type: Array, default: () => [] },
  staticAssets: { type: Array, default: () => [] },
  dynamicObjects: { type: Array, default: () => [] },
  layers: { type: Object, required: true },
  mode: { type: String, default: '2d' },
  mapMode: { type: String, default: 'scene' },
  cameraPreset: { type: String, default: 'overview' },
})
const emit = defineEmits(['mode-change', 'camera-preset-change', 'stats', 'error', 'asset-inference', 'cloud-height'])

const host = ref(null)
const zoom = ref(props.mode === '3d' ? 0.75 : 0.25)
let renderer
let scene
let perspective
let orthographic
let activeCamera
let controls
let resizeObserver
let animationFrame
let lastStatsAt = performance.now()
let lastFrameAt = performance.now()
let renderedFrames = 0
let grid = null
const pressedKeys = new Set()
const groups = {}
const assetLoader = new GLTFLoader()
const assetModelCache = new Map()
const assetModelRequests = new Map()
let assetCatalog = normalizeSceneAssetCatalog(null)
let assetCatalogUrl = ''
let assetCatalogRequest = null
let staticRenderToken = 0
let dynamicRenderToken = 0
let streetBlockRenderToken = 0
let mounted = false

function bounds() {
  const value = props.manifest?.bounds || {}
  return {
    minX: Number.isFinite(Number(value.min_x)) ? Number(value.min_x) : -10,
    maxX: Number.isFinite(Number(value.max_x)) ? Number(value.max_x) : 10,
    minY: Number.isFinite(Number(value.min_y)) ? Number(value.min_y) : -10,
    maxY: Number.isFinite(Number(value.max_y)) ? Number(value.max_y) : 10,
  }
}

function centerAndRadius() {
  const box = bounds()
  const center = new THREE.Vector3((box.minX + box.maxX) / 2, (box.minY + box.maxY) / 2, 0)
  return { center, radius: Math.max(5, Math.hypot(box.maxX - box.minX, box.maxY - box.minY) / 2) }
}

function gridSpec() {
  const box = bounds()
  const span = Math.max(10, box.maxX - box.minX, box.maxY - box.minY)
  const spacing = span <= 60 ? 1 : span <= 160 ? 2 : span <= 400 ? 5 : 10
  const size = Math.ceil(span / spacing) * spacing
  return {
    size,
    divisions: Math.max(1, Math.round(size / spacing)),
    centerX: (box.minX + box.maxX) / 2,
    centerY: (box.minY + box.maxY) / 2,
  }
}

function updateGrid() {
  if (!scene) return
  if (grid) {
    scene.remove(grid)
    grid.traverse(disposeNode)
  }
  const spec = gridSpec()
  grid = new THREE.GridHelper(spec.size, spec.divisions, '#284c68', '#173044')
  grid.name = 'map-grid'
  grid.rotation.x = Math.PI / 2
  // Keep the reference grid just below the occupancy texture, so it covers
  // the complete map without flickering through the map plane.
  grid.position.set(spec.centerX, spec.centerY, -0.06)
  scene.add(grid)
}

function disposeNode(node) {
  node.geometry?.dispose?.()
  const materials = Array.isArray(node.material) ? node.material : node.material ? [node.material] : []
  materials.forEach(material => {
    material.map?.dispose?.()
    material.dispose?.()
  })
}

function clearGroup(name) {
  const group = groups[name]
  if (!group) return
  while (group.children.length) {
    const child = group.children.pop()
    // GLB instances share geometry and materials with the cache. Dispose
    // procedural fallbacks here, but keep cached model resources alive.
    if (!child.userData.sceneAssetInstance) child.traverse(disposeNode)
  }
}

function catalogUrl() {
  return props.manifest?.asset_catalog?.url || props.manifest?.asset_catalog_url || SCENE_ASSET_CATALOG_URL
}

async function loadAssetCatalog() {
  const url = catalogUrl()
  if (assetCatalogUrl === url && assetCatalog.assets.length) return assetCatalog
  if (assetCatalogRequest && assetCatalogUrl === url) return assetCatalogRequest
  assetCatalogUrl = url
  assetCatalogRequest = fetch(url, { cache: 'no-store', headers: { Accept: 'application/json' } })
    .then(response => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      return response.json()
    })
    .then(value => {
      const normalized = normalizeSceneAssetCatalog(value)
      if (!normalized.assets.length) throw new Error('目录为空或 schema 不匹配')
      assetCatalog = normalized
      return normalized
    })
    .catch(error => {
      assetCatalog = normalizeSceneAssetCatalog(null)
      emit('error', `场景资产目录加载失败：${error.message}`)
      return assetCatalog
    })
    .finally(() => { assetCatalogRequest = null })
  await assetCatalogRequest
  if (mounted) { await updateStaticAssets(); await updateDynamicAssets() }
  return assetCatalog
}

function applyInstanceTransform(node, item) {
  node.position.set(item.position.x, item.position.y, item.position.z)
  node.quaternion.set(item.orientation.x, item.orientation.y, item.orientation.z, item.orientation.w)
  const scale = item.scale
  if (Number.isFinite(Number(scale))) node.scale.setScalar(Math.max(.05, Number(scale)))
  else if (Array.isArray(scale) && scale.length >= 3) node.scale.set(Math.max(.05, Number(scale[0]) || 1), Math.max(.05, Number(scale[1]) || 1), Math.max(.05, Number(scale[2]) || 1))
  else if (scale && typeof scale === 'object') node.scale.set(Math.max(.05, Number(scale.x) || 1), Math.max(.05, Number(scale.y) || 1), Math.max(.05, Number(scale.z) || 1))
  node.userData = { ...node.userData, id: item.id, className: item.className, confidence: item.confidence, assetId: item.assetId }
}

async function loadAssetModel(assetId) {
  const entry = assetCatalog.byId.get(assetId)
  if (!entry) return null
  if (assetModelCache.has(assetId)) return assetModelCache.get(assetId).clone(true)
  if (!assetModelRequests.has(assetId)) {
    const request = assetLoader.loadAsync(entry.url)
      .then(result => {
        assetModelCache.set(assetId, result.scene)
        return result.scene
      })
      .catch(error => {
        emit('error', `场景资产 ${assetId} 加载失败：${error.message}`)
        return null
      })
      .finally(() => assetModelRequests.delete(assetId))
    assetModelRequests.set(assetId, request)
  }
  const model = await assetModelRequests.get(assetId)
  return model?.clone(true) || null
}

function pointMaterial(size = 0.07, opacity = 1) {
  return new THREE.PointsMaterial({ size, vertexColors: true, transparent: opacity < 1, opacity, sizeAttenuation: true })
}

function updateCloudBuffer() {
  clearGroup('globalCloud')
  if (!props.cloudBuffer) {
    emit('cloud-height', { minZ: null, maxZ: null, count: 0 })
    emit('asset-inference', { assets: [], pointCount: 0, source: 'semantic_artifact', status: props.manifest?.semantic_build?.status || 'no_cloud' })
    return
  }
  try {
    const points = new PCDLoader().parse(props.cloudBuffer, '')
    points.material.size = 0.07
    const position = points.geometry.getAttribute('position')
    const count = position?.count || 0
    let minZ = Infinity
    let maxZ = -Infinity
    for (let index = 0; index < count; index += 1) {
      const z = position.getZ(index)
      if (Number.isFinite(z)) { minZ = Math.min(minZ, z); maxZ = Math.max(maxZ, z) }
    }
    if (count > 0 && Number.isFinite(minZ) && Number.isFinite(maxZ)) {
      const colors = new Float32Array(count * 3)
      const cLow = new THREE.Color(0x4c86ff)
      const cMid = new THREE.Color(0x35d0c0)
      const cHigh = new THREE.Color(0xffb347)
      const tmp = new THREE.Color()
      const span = Math.max(0.01, maxZ - minZ)
      for (let index = 0; index < count; index += 1) {
        const z = position.getZ(index)
        const t = Number.isFinite(z) ? Math.max(0, Math.min(1, (z - minZ) / span)) : 0
        if (t < 0.5) tmp.copy(cLow).lerp(cMid, t * 2)
        else tmp.copy(cMid).lerp(cHigh, (t - 0.5) * 2)
        colors[index * 3] = tmp.r
        colors[index * 3 + 1] = tmp.g
        colors[index * 3 + 2] = tmp.b
      }
      points.geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3))
      points.material.vertexColors = true
      points.material.color.set('#ffffff')
      points.material.needsUpdate = true
    } else {
      points.material.vertexColors = false
      points.material.color.set('#5bb8ff')
    }
    groups.globalCloud.add(points)
    emit('cloud-height', {
      minZ: Number.isFinite(minZ) ? minZ : null,
      maxZ: Number.isFinite(maxZ) ? maxZ : null,
      count,
    })
    const semanticAssets = filterStaticSceneAssets(props.staticAssets)
    emit('asset-inference', {
      assets: semanticAssets,
      pointCount: count,
      source: 'semantic_artifact',
      status: props.manifest?.semantic_build?.status || 'unavailable',
    })
  } catch (error) {
    emit('cloud-height', { minZ: null, maxZ: null, count: 0 })
    emit('asset-inference', { assets: [], pointCount: 0, source: 'semantic_artifact', status: 'parse_error' })
    emit('error', `三维地图解析失败：${error.message}`)
  }
}

function updateLiveCloud() {
  clearGroup('localCloud')
  if (!props.liveCloud?.count) return
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.BufferAttribute(props.liveCloud.positions, 3))
  geometry.setAttribute('color', new THREE.BufferAttribute(props.liveCloud.colors, 3))
  groups.localCloud.add(new THREE.Points(geometry, pointMaterial(0.09, 0.92)))
}

function updateObstacles() {
  clearGroup('obstacles')
  if (!props.obstacles?.count) return
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.BufferAttribute(props.obstacles.positions, 3))
  geometry.setAttribute('color', new THREE.BufferAttribute(props.obstacles.colors, 3))
  groups.obstacles.add(new THREE.Points(geometry, pointMaterial(.12, .95)))
}

function updateTrail() {
  clearGroup('trail')
  const points = props.trail.map(point => new THREE.Vector3(Number(point.x), Number(point.y), .05)).filter(point => [point.x, point.y].every(Number.isFinite))
  if (points.length > 1) groups.trail.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(points), new THREE.LineBasicMaterial({ color: '#fbbf24', transparent: true, opacity: .75 })))
}

function updateCorrection() {
  clearGroup('corrections')
  const from = props.correction?.from
  const to = props.correction?.to
  if (!from || !to) return
  const points = [new THREE.Vector3(Number(from.x), Number(from.y), .16), new THREE.Vector3(Number(to.x), Number(to.y), .16)]
  if (!points.every(point => [point.x, point.y].every(Number.isFinite))) return
  groups.corrections.add(new THREE.Line(points.length ? new THREE.BufferGeometry().setFromPoints(points) : undefined, new THREE.LineDashedMaterial({ color: '#f472b6', dashSize: .2, gapSize: .1 })))
  groups.corrections.children[0].computeLineDistances()
}

function updateBoundary() {
  clearGroup('boundary')
  const boundary = props.manifest?.boundary || []
  const addPolygon = (polygon, color, z = .12) => {
    const points = (polygon || []).map(point => new THREE.Vector3(Number(point.x ?? point[0]), Number(point.y ?? point[1]), z)).filter(point => [point.x, point.y].every(Number.isFinite))
    if (points.length < 3) return
    points.push(points[0].clone())
    groups.boundary.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(points), new THREE.LineBasicMaterial({ color })))
  }
  addPolygon(boundary.points || boundary, '#fb7185')
  const zoneColors = { forbidden: '#ef4444', restricted: '#a78bfa', warning: '#f59e0b' }
  for (const zone of boundary.zones || []) addPolygon(zone.polygon, zoneColors[zone.zone_type] || '#f59e0b', .14)
}

function updateOccupancy() {
  clearGroup('occupancy')
  if (!props.manifest?.occupancy_url) return
  const box = bounds()
  const width = Math.max(1, box.maxX - box.minX)
  const height = Math.max(1, box.maxY - box.minY)
  const material = new THREE.MeshBasicMaterial({ color: '#26374c', transparent: true, opacity: 0.58, side: THREE.DoubleSide })
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(width, height), material)
  plane.position.set((box.minX + box.maxX) / 2, (box.minY + box.maxY) / 2, -0.04)
  groups.occupancy.add(plane)
  new THREE.TextureLoader().load(props.manifest.occupancy_url, texture => {
    texture.colorSpace = THREE.SRGBColorSpace
    material.map = texture
    material.color.set('#ffffff')
    material.needsUpdate = true
  }, undefined, () => {})
}

function updateRoute() {
  clearGroup('route')
  const points = props.waypoints.map(point => new THREE.Vector3(Number(point.x), Number(point.y), 0.08)).filter(point => [point.x, point.y].every(Number.isFinite))
  if (points.length > 1) {
    const geometry = new THREE.BufferGeometry().setFromPoints(points)
    groups.route.add(new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: '#38bdf8', linewidth: 2 })))
  }
  points.forEach((point, index) => {
    const marker = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.16, 0.08, 18), new THREE.MeshStandardMaterial({ color: index ? '#22c55e' : '#f59e0b' }))
    marker.rotation.x = Math.PI / 2
    marker.position.copy(point)
    groups.route.add(marker)
  })
}

function updateRobot() {
  clearGroup('robot')
  if (!props.robotPose || !Number.isFinite(Number(props.robotPose.x))) return
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.75, 0.38, 0.34), new THREE.MeshStandardMaterial({ color: '#22d3ee', roughness: 0.55 }))
  body.position.set(Number(props.robotPose.x), Number(props.robotPose.y), Number(props.robotPose.z || 0) + 0.32)
  body.rotation.z = Number(props.robotPose.yaw || 0)
  groups.robot.add(body)
  const cone = new THREE.Mesh(new THREE.ConeGeometry(0.18, 0.65, 16), new THREE.MeshBasicMaterial({ color: '#67e8f9', transparent: true, opacity: 0.28 }))
  cone.rotation.z = -Math.PI / 2
  cone.position.set(0.55, 0, 0)
  body.add(cone)
}

function primitiveFor(item) {
  const asset = assetForClass(item.className)
  const d = item.dimensions || { x: .6, y: .6, z: 1 }
  let geometry
  if (asset.kind === 'person') geometry = new THREE.CapsuleGeometry(Math.min(d.x, d.y) * .3, Math.max(.2, d.z * .65), 5, 10)
  else if (asset.kind === 'bicycle') geometry = new THREE.TorusGeometry(Math.max(.18, d.z * .25), .045, 8, 18)
  else geometry = new THREE.BoxGeometry(d.x, d.y, d.z)
  const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color: asset.color, transparent: true, opacity: item.dynamic ? .88 : .72 }))
  mesh.position.set(item.position.x, item.position.y, item.position.z + d.z / 2)
  if (asset.kind === 'bicycle') mesh.rotation.x = Math.PI / 2
  const q = item.orientation
  if (q && [q.x, q.y, q.z, q.w].every(value => Number.isFinite(Number(value)))) mesh.quaternion.set(q.x, q.y, q.z, q.w)
  mesh.userData = { id: item.id, className: item.className, confidence: item.confidence }
  return mesh
}

async function renderAssets(name, items, dynamic, token) {
  clearGroup(name)
  for (const [index, item] of items.entries()) {
    const normalized = normalizeSceneAssetInstance({ ...item, dynamic }, index)
    const assetId = sceneAssetIdForClass(normalized.assetId, assetCatalog) || sceneAssetIdForClass(normalized.className, assetCatalog)
    const model = await loadAssetModel(assetId)
    const current = dynamic ? dynamicRenderToken : staticRenderToken
    if (!mounted || token !== current) return
    if (model) {
      model.userData.sceneAssetInstance = true
      applyInstanceTransform(model, { ...normalized, assetId })
      groups[name].add(model)
    } else groups[name].add(primitiveFor(normalized))
  }
  updateVisibility()
}

function updateStaticAssets() {
  const token = ++staticRenderToken
  return renderAssets('staticAssets', filterStaticSceneAssets(props.staticAssets), false, token)
}

function updateDynamicAssets() {
  const token = ++dynamicRenderToken
  return renderAssets('dynamicObjects', props.dynamicObjects.filter(isDynamicSceneObject), true, token)
}

async function updateStreetBlock() {
  const token = ++streetBlockRenderToken
  clearGroup('streetBlock')
  const url = props.manifest?.street_block?.available ? props.manifest.street_block.url : ''
  if (!url) { updateVisibility(); return }
  try {
    const authToken = localStorage.getItem('inspection_token')
    const response = await fetch(url, { headers: authToken ? { Authorization: `Token ${authToken}` } : {} })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const buffer = await response.arrayBuffer()
    const gltf = await new Promise((resolve, reject) => assetLoader.parse(buffer, '', resolve, reject))
    if (!mounted || token !== streetBlockRenderToken) return
    gltf.scene.userData.streetBlock = true
    groups.streetBlock.add(gltf.scene)
    updateVisibility()
  } catch (cause) {
    if (token === streetBlockRenderToken) emit('error', `街区模型加载失败：${cause.message}`)
  }
}

function updateVisibility() {
  for (const [name, group] of Object.entries(groups)) {
    const streetBlock = props.mapMode === 'street-block'
    const modeVisible = name === 'globalCloud'
      ? !streetBlock
      : ['staticAssets', 'streetBlock', 'dynamicObjects'].includes(name)
        ? streetBlock
        : true
    group.visible = props.layers[name === 'streetBlock' ? 'staticAssets' : name] !== false && modeVisible
  }
}

function setCamera(mode = props.mode) {
  if (!renderer || !controls) return
  const { center, radius } = centerAndRadius()
  const previous = activeCamera
  activeCamera = mode === '2d' ? orthographic : perspective
  if (mode === '2d') {
    orthographic.position.set(center.x, center.y, radius * 2.4)
    orthographic.up.set(0, 1, 0)
    orthographic.lookAt(center)
  } else if (props.cameraPreset === 'dog' && props.robotPose) {
    const yaw = Number(props.robotPose.yaw || 0)
    perspective.position.set(Number(props.robotPose.x), Number(props.robotPose.y), Number(props.robotPose.z || 0) + .65)
    controls.target.set(perspective.position.x + Math.cos(yaw) * 4, perspective.position.y + Math.sin(yaw) * 4, .5)
  } else if (props.cameraPreset === 'follow' && props.robotPose) {
    const yaw = Number(props.robotPose.yaw || 0)
    const x = Number(props.robotPose.x)
    const y = Number(props.robotPose.y)
    perspective.position.set(x - Math.cos(yaw) * 4, y - Math.sin(yaw) * 4, Number(props.robotPose.z || 0) + 2.6)
    controls.target.set(x + Math.cos(yaw) * 1.2, y + Math.sin(yaw) * 1.2, .35)
  } else {
    perspective.position.set(center.x + radius * .9, center.y - radius * 1.1, radius * .8)
    perspective.up.set(0, 0, 1)
    perspective.lookAt(center)
  }
  controls.object = activeCamera
  if (!(['dog', 'follow'].includes(props.cameraPreset) && props.robotPose)) controls.target.copy(center)
  controls.enableRotate = mode === '3d'
  controls.update()
  if (previous !== activeCamera) resize()
}

function resize() {
  if (!renderer || !host.value) return
  const width = Math.max(1, host.value.clientWidth)
  const height = Math.max(1, host.value.clientHeight)
  renderer.setSize(width, height, false)
  perspective.aspect = width / height
  perspective.updateProjectionMatrix()
  const { radius } = centerAndRadius()
  const halfHeight = radius * 1.18
  orthographic.left = -halfHeight * width / height
  orthographic.right = halfHeight * width / height
  orthographic.top = halfHeight
  orthographic.bottom = -halfHeight
  orthographic.updateProjectionMatrix()
}

function viewportHasKeyboardFocus() {
  return document.activeElement === host.value
}

function editableTarget(target) {
  return target instanceof HTMLElement && (
    ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(target.tagName)
    || target.isContentEditable
  )
}

function onKeyDown(event) {
  if (!viewportHasKeyboardFocus() || editableTarget(event.target)) return
  const key = event.key.toLowerCase()
  const supported = props.mode === '3d'
    ? ['w', 'a', 's', 'd', 'q', 'e', 'shift', 'arrowup', 'arrowdown', 'arrowleft', 'arrowright']
    : ['arrowup', 'arrowdown', 'arrowleft', 'arrowright', 'shift']
  if (!supported.includes(key)) return
  pressedKeys.add(key)
  event.preventDefault()
}

function onKeyUp(event) {
  pressedKeys.delete(event.key.toLowerCase())
}

function clearPressedKeys() {
  pressedKeys.clear()
}

function moveCamera(deltaSeconds) {
  if (!activeCamera || !pressedKeys.size) return
  const direction = new THREE.Vector3()
  let rotating = false
  if (props.mode === '3d') {
    const forward = new THREE.Vector3()
    activeCamera.getWorldDirection(forward)
    forward.z = 0
    if (forward.lengthSq() < 1e-6) forward.set(1, 0, 0)
    else forward.normalize()
    const right = new THREE.Vector3().crossVectors(forward, new THREE.Vector3(0, 0, 1)).normalize()
    if (pressedKeys.has('w')) direction.add(forward)
    if (pressedKeys.has('s')) direction.sub(forward)
    if (pressedKeys.has('d')) direction.add(right)
    if (pressedKeys.has('a')) direction.sub(right)
    if (pressedKeys.has('e')) direction.z += 1
    if (pressedKeys.has('q')) direction.z -= 1
    const yaw = (pressedKeys.has('arrowleft') ? 1 : 0) - (pressedKeys.has('arrowright') ? 1 : 0)
    const pitch = (pressedKeys.has('arrowdown') ? 1 : 0) - (pressedKeys.has('arrowup') ? 1 : 0)
    if (yaw || pitch) {
      const orbit = new THREE.Spherical().setFromVector3(activeCamera.position.clone().sub(controls.target))
      const rotationSpeed = 1.15 * (pressedKeys.has('shift') ? 1.8 : 1)
      orbit.theta += yaw * rotationSpeed * Math.min(deltaSeconds, 0.08)
      orbit.phi = Math.max(0.08, Math.min(Math.PI - 0.08, orbit.phi + pitch * rotationSpeed * Math.min(deltaSeconds, 0.08)))
      activeCamera.position.copy(controls.target).add(new THREE.Vector3().setFromSpherical(orbit))
      activeCamera.lookAt(controls.target)
      rotating = true
    }
  } else {
    if (pressedKeys.has('arrowright')) direction.x += 1
    if (pressedKeys.has('arrowleft')) direction.x -= 1
    if (pressedKeys.has('arrowup')) direction.y += 1
    if (pressedKeys.has('arrowdown')) direction.y -= 1
  }
  if (direction.lengthSq() < 1e-6 && !rotating) return
  if (props.mode === '3d' && props.cameraPreset !== 'overview') emit('camera-preset-change', 'overview')
  if (direction.lengthSq() > 1e-6) {
    direction.normalize()
    const { radius } = centerAndRadius()
    const speed = Math.max(1.5, radius * 0.32) * (pressedKeys.has('shift') ? 3 : 1)
    const offset = direction.multiplyScalar(speed * Math.min(deltaSeconds, 0.08))
    activeCamera.position.add(offset)
    controls.target.add(offset)
  }
  controls.update()
}

function focusViewport() {
  host.value?.focus({ preventScroll: true })
}

function updateMouseControls() {
  if (!controls) return
  controls.mouseButtons.LEFT = props.mode === '3d' ? THREE.MOUSE.ROTATE : THREE.MOUSE.PAN
  controls.mouseButtons.MIDDLE = THREE.MOUSE.DOLLY
  controls.mouseButtons.RIGHT = THREE.MOUSE.PAN
}

function onWheel(event) {
  zoom.value = nextSemanticZoom(zoom.value, event.deltaY)
  const next = semanticZoomMode(props.mode, zoom.value)
  if (next !== props.mode) emit('mode-change', next)
}

function animate(now) {
  animationFrame = requestAnimationFrame(animate)
  moveCamera((now - lastFrameAt) / 1000)
  lastFrameAt = now
  controls?.update()
  renderer?.render(scene, activeCamera)
  renderedFrames += 1
  if (now - lastStatsAt >= 1000) {
    emit('stats', { fps: Math.round(renderedFrames * 1000 / (now - lastStatsAt)), calls: renderer.info.render.calls, points: renderer.info.render.points })
    lastStatsAt = now
    renderedFrames = 0
  }
}

onMounted(() => {
  mounted = true
  scene = new THREE.Scene()
  scene.background = new THREE.Color('#07111f')
  scene.fog = new THREE.FogExp2('#07111f', 0.006)
  perspective = new THREE.PerspectiveCamera(55, 1, .05, 5000)
  orthographic = new THREE.OrthographicCamera(-10, 10, 10, -10, .05, 5000)
  activeCamera = props.mode === '2d' ? orthographic : perspective
  renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75))
  renderer.outputColorSpace = THREE.SRGBColorSpace
  host.value.appendChild(renderer.domElement)
  controls = new OrbitControls(activeCamera, renderer.domElement)
  updateMouseControls()
  controls.enableKeys = false
  controls.enableDamping = true
  controls.dampingFactor = .12
  controls.screenSpacePanning = true
  scene.add(new THREE.HemisphereLight('#d8f1ff', '#132238', 2.5))
  const directional = new THREE.DirectionalLight('#ffffff', 2.2)
  directional.position.set(6, -4, 10)
  scene.add(directional)
  for (const name of ['occupancy', 'globalCloud', 'localCloud', 'obstacles', 'route', 'trail', 'corrections', 'boundary', 'robot', 'staticAssets', 'streetBlock', 'dynamicObjects']) {
    groups[name] = new THREE.Group(); groups[name].name = name; scene.add(groups[name])
  }
  resizeObserver = new ResizeObserver(resize)
  resizeObserver.observe(host.value)
  host.value.addEventListener('wheel', onWheel, { passive: true })
  host.value.addEventListener('pointerdown', focusViewport)
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('keyup', onKeyUp)
  window.addEventListener('blur', clearPressedKeys)
  updateGrid(); updateOccupancy(); updateCloudBuffer(); updateLiveCloud(); updateObstacles(); updateRoute(); updateTrail(); updateCorrection(); updateBoundary(); void updateStaticAssets(); void updateDynamicAssets(); void updateStreetBlock(); void loadAssetCatalog(); updateVisibility(); setCamera(); resize()
  animationFrame = requestAnimationFrame(animate)
})

watch(() => props.manifest, () => { updateGrid(); updateOccupancy(); void updateStaticAssets(); void updateStreetBlock(); void loadAssetCatalog(); updateBoundary(); setCamera(); resize() }, { deep: true })
watch(() => props.cloudBuffer, updateCloudBuffer)
watch(() => props.liveCloud, updateLiveCloud)
watch(() => props.obstacles, updateObstacles)
watch(() => props.trail, updateTrail, { deep: true })
watch(() => props.correction, updateCorrection, { deep: true })
watch(() => props.robotPose, () => { updateRobot(); if (['dog', 'follow'].includes(props.cameraPreset)) setCamera() }, { deep: true })
watch(() => props.waypoints, updateRoute, { deep: true })
watch(() => props.staticAssets, () => { void updateStaticAssets() }, { deep: true })
watch(() => props.dynamicObjects, () => { void updateDynamicAssets() }, { deep: true })
watch(() => props.mapMode, updateVisibility)
watch(() => props.layers, updateVisibility, { deep: true })
watch(() => [props.mode, props.cameraPreset], () => {
  zoom.value = props.mode === '3d' ? Math.max(zoom.value, .56) : Math.min(zoom.value, .44)
  updateMouseControls()
  setCamera()
})

onBeforeUnmount(() => {
  mounted = false
  staticRenderToken += 1
  dynamicRenderToken += 1
  streetBlockRenderToken += 1
  clearPressedKeys()
  cancelAnimationFrame(animationFrame)
  resizeObserver?.disconnect()
  host.value?.removeEventListener('wheel', onWheel)
  host.value?.removeEventListener('pointerdown', focusViewport)
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('keyup', onKeyUp)
  window.removeEventListener('blur', clearPressedKeys)
  controls?.dispose()
  scene?.traverse(disposeNode)
  renderer?.dispose()
  renderer?.forceContextLoss()
  renderer?.domElement?.remove()
})
</script>

<template>
  <div ref="host" class="scene-viewport" role="application" tabindex="0" aria-label="机器狗二维三维场景视图；3D模式可使用鼠标和键盘漫游"></div>
</template>

<style scoped>
.scene-viewport { position: relative; width: 100%; height: 100%; min-height: 520px; overflow: hidden; border-radius: 14px; background: #07111f; touch-action: none; }
.scene-viewport :deep(canvas) { display: block; width: 100%; height: 100%; }
@media (max-width: 900px) { .scene-viewport { min-height: 420px; } }
</style>
