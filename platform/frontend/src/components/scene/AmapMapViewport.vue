<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { LocateFixed, Minus, Plus } from '@lucide/vue'
import { gcj02ToWgs84, loadAmap, lookupAmapPlace, wgs84ToGcj02 } from '../../services/amap.js'
import { mapPointToWgs84 } from '../../services/sceneData.js'

const props = defineProps({ config: Object, positionMode: Boolean, geographicPosition: Object,
  geoReference: Object, robotPose: Object, trail: Array, waypoints: Array,
  mode: { type: String, default: 'hybrid' }, initialView: Object,
  placeUnits: { type: Array, default: () => [] }, selectedUnitId: { type: String, default: '' } })
const emit = defineEmits(['provider-state', 'place-details', 'view-change', 'unit-selected'])
const host = ref(null)
const zoom = ref(props.initialView?.zoom || 16)
const following = ref(props.initialView?.following !== false)
const ready = ref(false)
let A, map, marker, circle, route, track, layers, observer, info, unitLayer
let alive = true
let generation = 0
let unitMarkers = []
let units = []
let activeUnitKey = props.selectedUnitId
let placeTimer
let lastPlaceTime
let cancelMapReady

function waitForMapReady() {
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('高德底图加载超时，已切换 Esri')), 15000)
    cancelMapReady = () => { clearTimeout(timeout); resolve() }
    map.on('complete', cancelMapReady)
  })
}

function point() { return props.positionMode ? props.geographicPosition : mapPointToWgs84(props.robotPose || { x: 0, y: 0 }, props.geoReference) }
function coordinate(value) { return value ? wgs84ToGcj02(value.longitude, value.latitude) : null }
function recenter() {
  const center = coordinate(point())
  if (center && map) {
    activeUnitKey = ''; highlightUnits(); info?.close(); emit('unit-selected', '')
    following.value = true; map.setCenter(center); reportView()
  }
}
function reportView() {
  const value = map?.getCenter?.()
  const center = value ? gcj02ToWgs84(value.lng, value.lat) : null
  emit('view-change', { center: center ? { longitude: center[0], latitude: center[1] } : props.initialView?.center || point(),
    zoom: zoom.value, following: following.value })
}
function setMode() {
  if (!map) return
  // Remove a snapshot: the SDK's setLayers skips layers while mutating its live list.
  const owned = Object.values(layers).flat()
  map.remove(map.getLayers().filter(layer => owned.includes(layer)
    || ['AMap.Nebula.LabelsLayer', 'AMap.Inner.LabelsLayer', 'AMap.Buildings'].includes(layer.CLASS_NAME)))
  map.add(layers[props.mode])
  map.setFeatures(['bg', 'road', 'building', 'point'])
  updateUnitVisibility()
  highlightUnits()
  info?.close()
}
function updateUnitVisibility() {
  if (props.mode === 'satellite' && !activeUnitKey) unitLayer?.hide()
  else unitLayer?.show()
}
function highlightUnits() {
  unitMarkers.forEach((item, index) => {
    const selected = String(units[index].id || units[index].name) === activeUnitKey
    item.setRank(selected ? 1000 : 100-index)
    item.setIcon({ size: selected ? [18, 30] : [14, 23] })
    item.setText({ style: { fontSize: selected ? 13 : 12, fillColor: selected ? '#087d68' : '#203b35',
      strokeColor: '#fff', strokeWidth: 3, fontWeight: selected ? 'bold' : 'normal' } })
    if (props.mode === 'satellite' && !selected) item.hide()
    else item.show()
  })
}
function focusUnit(unit) {
  if (!map || !unit) return
  activeUnitKey = String(unit.id || unit.name)
  following.value = false
  map.setCenter([unit.longitude, unit.latitude])
  if (map.getZoom() < 17) map.setZoom(17)
  highlightUnits(); updateUnitVisibility(); showUnit(unit); reportView()
}
function showUnit(unit) {
  const content = document.createElement('div')
  content.className = 'amap-place-info'
  const title = document.createElement('strong')
  title.textContent = unit.name
  content.appendChild(title)
  for (const text of [unit.type, unit.address, unit.distance_m == null ? '' : `距定位点约 ${unit.distance_m} 米`]) {
    if (!text) continue
    const line = document.createElement('div'); line.textContent = text; content.appendChild(line)
  }
  info ||= new A.InfoWindow({ offset: new A.Pixel(0, -12) })
  info.setContent(content)
  info.open(map, [unit.longitude, unit.latitude])
}
async function updatePlace(value) {
  const current = ++generation
  let details
  try { details = await lookupAmapPlace(A, value) }
  catch { details = { status: 'unavailable', latitude: value?.latitude, longitude: value?.longitude } }
  if (!alive || current !== generation) return
  emit('place-details', details)
  if (!map) return
  if (details.queried_at && details.queried_at === lastPlaceTime) return
  lastPlaceTime = details.queried_at
  renderUnits(details.units?.length ? details.units : props.placeUnits.map(unit => {
    const position = coordinate(unit)
    return { ...unit, longitude: position[0], latitude: position[1] }
  }))
}
function renderUnits(values) {
  units = values
  unitLayer.clear()
  unitMarkers = units.map((unit, index) => {
    const item = new A.LabelMarker({ position: [unit.longitude, unit.latitude], name: unit.name, rank: 100-index,
      icon: { image: 'https://webapi.amap.com/theme/v1.3/markers/b/mark_bs.png', size: [14, 23], anchor: 'bottom-center' },
      text: { content: unit.name, direction: 'right', offset: [4, -8],
        style: { fontSize: 12, fillColor: '#203b35', strokeColor: '#fff', strokeWidth: 3 } } })
    item.on('click', () => { focusUnit(unit); emit('unit-selected', activeUnitKey) })
    return item
  })
  unitLayer.add(unitMarkers)
  updateUnitVisibility()
  highlightUnits()
}
function update() {
  if (!map) return
  const value = point(), center = coordinate(value)
  if (!center) { marker?.hide(); circle?.hide(); return }
  marker.setPosition(center); marker.show()
  if (Number(value.accuracy_m) > 0) { circle.setCenter(center); circle.setRadius(value.accuracy_m); circle.show() } else circle.hide()
  if (following.value) map.setCenter(center)
  const path = values => (values || []).map(value => coordinate(mapPointToWgs84(value, props.geoReference))).filter(Boolean)
  track.setPath(path(props.trail)); route.setPath(path(props.waypoints))
}

onMounted(async () => {
  try {
    A = await loadAmap(props.config)
    if (!alive) return
    if (A.Browser?.isWebGL === false) {
      if (props.positionMode) await updatePlace(point())
      throw new Error('当前浏览器不支持 WebGL，高德地图不可用，已切换 Esri')
    }
    const center = coordinate(props.initialView?.center || point())
    if (!center) throw new Error('暂无有效地理位置')
    const service = new URL(props.config.serviceHost, location.origin).href.replace(/\/$/, '')
    // The URL callback preserves HTTP deployments; setTileUrl forces the SDK's HTTPS protocol.
    const tileUrl = kind => (x, y, z) => `${service}/raster/${kind}?x=${x}&y=${y}&z=${z}`
    const satellite = new A.TileLayer.Satellite({ zIndex: 0, getTileUrl: tileUrl('satellite') })
    // Full transparent raster tiles keep road names with linework, including after overzoom.
    const roadnet = new A.TileLayer({ id: 'amap-road-labels', type: 'overlay', zIndex: 10,
      zooms: [3, 20], dataZooms: [3, 18], getTileUrl: tileUrl('roadnet-labels') })
    layers = { standard: [A.createDefaultLayer()], satellite: [satellite],
      hybrid: [satellite, roadnet] }
    map = new A.Map(host.value, { center, zoom: zoom.value, viewMode: '2D', resizeEnable: true,
      isHotspot: true, showLabel: true, showPoi: true, lang: 'zh_cn',
      features: ['bg', 'road', 'building', 'point'], layers: layers[props.mode] })
    const loaded = waitForMapReady()
    map.addControl(new A.Scale())
    marker = new A.Marker({ position: center, title: '当前定位位置', zIndex: 200 })
    circle = new A.Circle({ center, radius: 1, strokeColor: '#168b89', fillColor: '#27b2b0', fillOpacity: .15, strokeWeight: 2 })
    track = new A.Polyline({ path: [], strokeColor: '#c48b08', strokeWeight: 4 })
    route = new A.Polyline({ path: [], strokeColor: '#008aad', strokeWeight: 4 })
    map.add([circle, track, route, marker])
    unitLayer = new A.LabelsLayer({ zIndex: 140, collision: true, allowCollision: false })
    map.add(unitLayer)
    updateUnitVisibility()
    map.on('dragstart', () => { following.value = false; reportView() })
    map.on('moveend', reportView)
    map.on('zoomchange', () => { zoom.value = map.getZoom(); reportView() })
    observer = new ResizeObserver(() => map?.resize())
    observer.observe(host.value)
    update()
    if (props.positionMode) void updatePlace(point())
    if (props.positionMode) placeTimer = setInterval(() => { if (point()) void updatePlace(point()) }, 30000)
    await nextTick(); map.resize()
    await loaded
    if (!alive) return
    ready.value = true
    emit('provider-state', { provider: 'amap', status: 'ready', label: '高德地图' })
  } catch (error) {
    if (alive) emit('provider-state', { provider: 'esri', status: 'fallback', message: error.message })
  }
})
watch(() => props.mode, setMode)
watch(() => props.selectedUnitId, id => {
  activeUnitKey = id
  const unit = units.find(value => String(value.id || value.name) === id)
  if (unit) focusUnit(unit)
  else { highlightUnits(); updateUnitVisibility(); info?.close() }
})
watch(() => [props.geographicPosition?.latitude, props.geographicPosition?.longitude, props.geographicPosition?.accuracy_m,
  props.robotPose, props.geoReference, props.trail, props.waypoints], update, { deep: true })
watch(() => [props.geographicPosition?.latitude, props.geographicPosition?.longitude], () => {
  if (ready.value && props.positionMode && point()) void updatePlace(point())
})
onBeforeUnmount(() => { alive = false; generation++; cancelMapReady?.(); clearInterval(placeTimer); observer?.disconnect(); info?.close(); map?.destroy(); map = null })
</script>

<template>
  <div class="amap-viewport" data-testid="amap-viewport">
    <div ref="host" class="amap-host" />
    <div v-if="ready" class="geo-amap-controls" data-map-control @pointerdown.stop @pointerup.stop @wheel.stop>
      <div class="amap-zoom">
        <button type="button" aria-label="放大" title="放大" @click="map.setZoom(Math.min(20, zoom + 1))"><Plus :size="16" /></button>
        <span>{{ zoom }}</span>
        <button type="button" aria-label="缩小" title="缩小" @click="map.setZoom(Math.max(3, zoom - 1))"><Minus :size="16" /></button>
        <button type="button" aria-label="回到定位位置" title="回到定位位置" :aria-pressed="following" @click="recenter"><LocateFixed :size="16" /></button>
      </div>
    </div>
    <div v-else class="amap-loading" role="status">正在加载高德地图</div>
  </div>
</template>

<style scoped>
.amap-viewport,.amap-host { position: absolute; inset: 0; width: 100%; height: 100%; }
.amap-viewport { z-index: 4; cursor: default; }
.geo-amap-controls { position: absolute; right: 8px; bottom: 48px; max-width: calc(100% - 20px); display: flex; flex-direction: column; align-items: flex-end; gap: 7px; }
.amap-modes,.amap-zoom { display: flex; align-items: center; gap: 2px; padding: 4px; background: #fff; border: 1px solid #dce1e5; border-radius: 6px; box-shadow: 0 1px 6px #0002; }
.geo-amap-controls button { display: inline-flex; align-items: center; justify-content: center; min-height: 32px; padding: 5px 8px; border: 0; border-radius: 4px; background: #fff; color: #304443; font-size: 11px; cursor: pointer; }
.geo-amap-controls button:hover { background: #edf3f2; }.amap-modes button[aria-pressed=true] { background: #def0eb; color: #116c59; }
.amap-zoom button { width: 32px; padding: 0; }.amap-zoom span { min-width: 22px; text-align: center; font-size: 11px; }
.amap-loading { position: absolute; inset: 0; display: grid; place-items: center; background: #e9efed; color: #4b625c; }
</style>
