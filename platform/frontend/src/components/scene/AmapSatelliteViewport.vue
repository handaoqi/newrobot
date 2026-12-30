<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { Settings2, LocateFixed, Map as MapIcon, MapPin, Satellite, Layers, Minus, Plus } from '@lucide/vue'
import AmapMapViewport from './AmapMapViewport.vue'
import { amapConfigured } from '../../services/amap.js'
import { esriLayers, mapEngines, mapModes, readMapPreference, saveMapPreference } from '../../services/mapDisplay.js'

import { mapPointToWgs84 } from '../../services/sceneData'

const TILE_SIZE = 256
const DEFAULT_ZOOM = 18
const MIN_ZOOM = 3
const MAX_ZOOM = 20

const props = defineProps({
  geoReference: { type: Object, default: null },
  robotPose: { type: Object, default: null },
  trail: { type: Array, default: () => [] },
  waypoints: { type: Array, default: () => [] },
  positionMode: { type: Boolean, default: false },
  geographicPosition: { type: Object, default: null },
  emptyMessage: { type: String, default: '暂无有效经纬度' },
  placeUnits: { type: Array, default: () => [] },
  selectedUnitId: { type: String, default: '' },
})
const modeIcons = { standard: MapIcon, satellite: Satellite, hybrid: Layers }

const host = ref(null)
const state = ref('idle')
const message = ref('')
const zoom = ref(DEFAULT_ZOOM)
const centerPixels = ref(null)
const esriConfig = ref({})
const engine = ref(readMapPreference('engine', mapEngines, 'esri'))
const mode = ref(readMapPreference('mode', mapModes, 'hybrid'))
const tileError = ref(false)
const viewport = reactive({ width: 1, height: 1 })
const drag = reactive({ active: false, x: 0, y: 0 })
let mounted = false
let resizeObserver
let configPromise
const following = ref(true)
const amapConfig = ref(null)
const amapFailed = ref(false)
const providerMessage = ref('')
const emit = defineEmits(['provider-state', 'place-details', 'unit-selected'])
const amapActive = computed(() => engine.value === 'amap' && amapConfigured(amapConfig.value) && !amapFailed.value)
const currentLayers = computed(() => esriLayers(mode.value, esriConfig.value))

function reportProvider() {
  if (amapActive.value) return
  const reason = engine.value === 'amap' ? (providerMessage.value || '高德未配置，当前使用 Esri') : ''
  emit('provider-state', { provider: 'esri', status: reason ? 'fallback' : 'ready', mode: mode.value, message: reason })
}

function providerState(value) {
  if (value.status === 'fallback') { amapFailed.value = true; providerMessage.value = value.message || '高德暂不可用' }
  emit('provider-state', value)
}

function updateAmapView(value) {
  zoom.value = value.zoom
  following.value = value.following
  const center = project(value.center, value.zoom)
  if (center) centerPixels.value = normalizedCenter(center, value.zoom)
}

function worldSize(level = zoom.value) {
  return TILE_SIZE * (2 ** level)
}

function project(point, level = zoom.value) {
  const latitude = Math.max(-85.05112878, Math.min(85.05112878, Number(point?.latitude)))
  const longitude = Number(point?.longitude)
  if (![latitude, longitude].every(Number.isFinite)) return null
  const size = worldSize(level)
  const sine = Math.sin(latitude * Math.PI / 180)
  return {
    x: (longitude + 180) / 360 * size,
    y: (0.5 - Math.log((1 + sine) / (1 - sine)) / (4 * Math.PI)) * size,
  }
}

function unproject(pixel, level = zoom.value) {
  if (!pixel) return null
  const size = worldSize(level)
  return {
    longitude: pixel.x / size * 360 - 180,
    latitude: 180 / Math.PI * Math.atan(Math.sinh(Math.PI * (1 - 2 * pixel.y / size))),
  }
}

function normalizedCenter(pixel, level = zoom.value) {
  const size = worldSize(level)
  return {
    x: ((pixel.x % size) + size) % size,
    y: Math.max(0, Math.min(size, pixel.y)),
  }
}

const topLeft = computed(() => centerPixels.value ? {
  x: centerPixels.value.x - viewport.width / 2,
  y: centerPixels.value.y - viewport.height / 2,
} : { x: 0, y: 0 })

const tiles = computed(() => {
  if (!centerPixels.value || amapActive.value) return []
  const result = []
  for (const layer of currentLayers.value) {
    const nativeZoom = Math.min(zoom.value, layer.maxNativeZoom)
    const tileCount = 2 ** nativeZoom
    const tileSize = TILE_SIZE * 2 ** (zoom.value - nativeZoom)
    const margin = layer.overlay ? 0 : 1
    const firstX = Math.floor(topLeft.value.x / tileSize) - margin
    const lastX = Math.floor((topLeft.value.x + viewport.width) / tileSize) + margin
    const firstY = Math.max(0, Math.floor(topLeft.value.y / tileSize) - margin)
    const lastY = Math.min(tileCount - 1, Math.floor((topLeft.value.y + viewport.height) / tileSize) + margin)
    for (let x = firstX; x <= lastX; x += 1) {
      for (let y = firstY; y <= lastY; y += 1) {
        result.push({
          key: `${layer.name}:${nativeZoom}:${x}:${y}`, layer: layer.name, size: tileSize,
          x: x * tileSize - topLeft.value.x, y: y * tileSize - topLeft.value.y,
          src: layer.url.replaceAll('{z}', String(nativeZoom))
            .replaceAll('{x}', String(((x % tileCount) + tileCount) % tileCount)).replaceAll('{y}', String(y)),
        })
      }
    }
  }
  return result
})

function screenPoint(point) {
  const pixel = project(mapPointToWgs84(point, props.geoReference))
  return pixel ? { x: pixel.x - topLeft.value.x, y: pixel.y - topLeft.value.y } : null
}

const routePoints = computed(() => props.waypoints.map(screenPoint).filter(Boolean))
const trailPoints = computed(() => props.trail.map(screenPoint).filter(Boolean))
const robotPoint = computed(() => {
  if (!props.positionMode) return screenPoint(props.robotPose)
  const pixel = project(props.geographicPosition)
  return pixel && topLeft.value ? { x: pixel.x - topLeft.value.x, y: pixel.y - topLeft.value.y } : null
})
const accuracyRadius = computed(() => {
  const accuracy = Number(props.geographicPosition?.accuracy_m)
  return props.positionMode && accuracy > 0
    ? Math.min(10000, accuracy / (156543.03392 * Math.cos(Number(props.geographicPosition.latitude) * Math.PI / 180) / 2 ** zoom.value))
    : 0
})
const pointsString = points => points.map(point => `${point.x.toFixed(1)},${point.y.toFixed(1)}`).join(' ')
const routePath = computed(() => pointsString(routePoints.value))
const trailPath = computed(() => pointsString(trailPoints.value))
const centerGeo = computed(() => unproject(centerPixels.value))
const placePoints = computed(() => props.placeUnits.map(unit => {
  const pixel = project(unit)
  return pixel ? { ...unit, x: pixel.x - topLeft.value.x, y: pixel.y - topLeft.value.y } : null
}).filter(unit => unit && (mode.value !== 'satellite' || unit.id === props.selectedUnitId)))
function focusPlace(unit, notify = true) {
  following.value = false
  if (zoom.value < 17) zoomTo(17)
  const pixel = project(unit)
  if (pixel) centerPixels.value = normalizedCenter(pixel)
  if (notify) emit('unit-selected', unit.id)
}

function loadConfig() {
  configPromise ||= fetchConfig()
  return configPromise
}

async function fetchConfig() {
  try {
    const response = await fetch('/scene-map-config.json', { cache: 'no-store' })
    if (!response.ok) return
    const value = await response.json()
    amapConfig.value = value?.amap || null
    esriConfig.value = value?.esri || {}
    const configured = value?.satellite?.tileUrl
    if (typeof configured === 'string' && configured.includes('{z}') && configured.includes('{x}') && configured.includes('{y}')) {
      esriConfig.value = { imagery: configured, ...esriConfig.value }
    }
  } catch {
    // The built-in endpoint keeps the MVP usable without runtime configuration.
  }
  reportProvider()
}

function resize() {
  if (!host.value) return
  const bounds = host.value.getBoundingClientRect()
  viewport.width = Math.max(1, bounds.width)
  viewport.height = Math.max(1, bounds.height)
}

function recenter() {
  emit('unit-selected', '')
  following.value = true
  const pixel = project(props.positionMode ? props.geographicPosition : mapPointToWgs84({ x: 0, y: 0 }, props.geoReference))
  if (pixel) centerPixels.value = normalizedCenter(pixel)
}

function zoomTo(nextZoom, anchorX = viewport.width / 2, anchorY = viewport.height / 2) {
  if (!centerPixels.value) return
  const targetZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(nextZoom)))
  if (targetZoom === zoom.value) return
  const anchor = {
    x: centerPixels.value.x - viewport.width / 2 + anchorX,
    y: centerPixels.value.y - viewport.height / 2 + anchorY,
  }
  const geo = unproject(anchor)
  const nextAnchor = project(geo, targetZoom)
  zoom.value = targetZoom
  centerPixels.value = normalizedCenter({
    x: nextAnchor.x - anchorX + viewport.width / 2,
    y: nextAnchor.y - anchorY + viewport.height / 2,
  }, targetZoom)
}

function pointerDown(event) {
  if (amapActive.value || state.value !== 'ready' || event.button > 0 || event.target.closest?.('[data-map-control],button,input,select,a')) return
  host.value?.focus({ preventScroll: true })
  following.value = false
  drag.active = true
  drag.x = event.clientX
  drag.y = event.clientY
  host.value?.setPointerCapture?.(event.pointerId)
}

function pointerMove(event) {
  if (amapActive.value) return
  if (!drag.active || !centerPixels.value) return
  centerPixels.value = normalizedCenter({
    x: centerPixels.value.x - (event.clientX - drag.x),
    y: centerPixels.value.y - (event.clientY - drag.y),
  })
  drag.x = event.clientX
  drag.y = event.clientY
}

function pointerUp(event) {
  drag.active = false
  if (host.value?.hasPointerCapture?.(event.pointerId)) host.value.releasePointerCapture(event.pointerId)
}

function wheel(event) {
  if (amapActive.value || state.value !== 'ready') return
  event.preventDefault()
  const bounds = host.value.getBoundingClientRect()
  zoomTo(zoom.value + (event.deltaY < 0 ? 1 : -1), event.clientX - bounds.left, event.clientY - bounds.top)
}

function panByKeyboard(key) {
  if (state.value !== 'ready' || !centerPixels.value) return
  const distance = Math.max(80, Math.min(viewport.width, viewport.height) * 0.18)
  const offset = { x: 0, y: 0 }
  if (key === 'arrowleft') offset.x = -distance
  else if (key === 'arrowright') offset.x = distance
  else if (key === 'arrowup') offset.y = -distance
  else if (key === 'arrowdown') offset.y = distance
  else return
  centerPixels.value = normalizedCenter({
    x: centerPixels.value.x + offset.x,
    y: centerPixels.value.y + offset.y,
  })
}

function keyDown(event) {
  if (amapActive.value || event.target.closest?.('[data-map-control]')) return
  const key = event.key.toLowerCase()
  if (!['arrowleft', 'arrowright', 'arrowup', 'arrowdown'].includes(key)) return
  following.value = false
  panByKeyboard(key)
  event.preventDefault()
}

function initialize() {
  state.value = 'loading'
  message.value = ''
  tileError.value = false
  if (props.positionMode && !props.geographicPosition) {
    state.value = 'unavailable'
    message.value = props.emptyMessage
    return
  }
  if (!props.positionMode && !props.geoReference?.available) {
    state.value = 'unavailable'
    message.value = '地图缺少锁定的 GNSS 原点'
    return
  }
  if (props.positionMode) {
    const accuracy = Number(props.geographicPosition?.accuracy_m)
    zoom.value = accuracy > 0
      ? Math.max(MIN_ZOOM, Math.min(DEFAULT_ZOOM, Math.floor(Math.log2(156543.03392 * Math.cos(Number(props.geographicPosition.latitude) * Math.PI / 180) / (accuracy * 2.5 / 280)))))
      : props.geographicPosition?.source === 'cellular' ? 12 : DEFAULT_ZOOM
  }
  const pixel = project(props.positionMode ? props.geographicPosition : mapPointToWgs84({ x: 0, y: 0 }, props.geoReference))
  if (!pixel) {
    state.value = 'unavailable'
    message.value = '保存地图没有有效经纬度'
    return
  }
  centerPixels.value = normalizedCenter(pixel)
  void loadConfig().finally(() => {
    if (mounted) state.value = 'ready'
  })
}

function reset() {
  centerPixels.value = null
  initialize()
}

onMounted(() => {
  mounted = true
  resizeObserver = new ResizeObserver(resize)
  resizeObserver.observe(host.value)
  resize()
  initialize()
})

watch(() => props.geoReference, reset, { deep: true })
watch(() => props.geographicPosition, (next, previous) => {
  if (!props.positionMode) return
  if (!next || !previous || next.source !== previous.source) reset()
  else if (following.value) recenter()
}, { deep: true })
watch(() => props.emptyMessage, () => { if (props.positionMode && !props.geographicPosition) reset() })
watch(engine, () => {
  saveMapPreference('engine', engine.value)
  amapFailed.value = false
  providerMessage.value = ''
  tileError.value = false
  reportProvider()
})
watch(mode, () => { saveMapPreference('mode', mode.value); tileError.value = false; reportProvider() })
watch(() => [props.selectedUnitId, amapActive.value], () => {
  if (amapActive.value) return
  const unit = props.placeUnits.find(value => value.id === props.selectedUnitId)
  if (unit) focusPlace(unit, false)
})

onBeforeUnmount(() => {
  mounted = false
  resizeObserver?.disconnect()
  resizeObserver = null
})
</script>

<template>
  <div
    ref="host"
    class="satellite-viewport"
    :class="{ 'position-mode': positionMode, 'historical-position': geographicPosition?.status === 'historical' }"
    role="application"
    tabindex="0"
    aria-label="卫星地图"
    @pointerdown="pointerDown"
    @pointermove="pointerMove"
    @pointerup="pointerUp"
    @pointercancel="pointerUp"
    @wheel="wheel"
    @keydown="keyDown"
    @contextmenu.prevent
  >
    <div class="map-display-toolbar" data-map-control @pointerdown.stop @pointerup.stop @wheel.stop @keydown.stop>
      <div class="map-engine-control">
        <select v-model="engine" aria-label="地图引擎" title="地图引擎"><option v-for="(label, key) in mapEngines" :key="key" :value="key">{{ label }}</option></select>
      </div>
      <div class="map-mode-control" role="group" aria-label="地图显示模式">
        <button v-for="(label, key) in mapModes" :key="key" type="button" :aria-label="label" :title="label" :aria-pressed="mode === key" @click="mode = key"><component :is="modeIcons[key]" :size="16" /></button>
      </div>
      <RouterLink to="/dashboard/map-services/amap" class="map-key-guide" title="高德地图配置与申请说明" aria-label="高德地图配置"><Settings2 :size="16" /></RouterLink>
    </div>
    <span v-if="engine === 'amap' && !amapActive" class="map-engine-notice">{{ providerMessage || '高德未配置，当前使用 Esri' }}</span>
    <div class="tile-layer" :class="{ dragging: drag.active }">
      <img
        v-for="tile in tiles"
        :key="tile.key"
        class="satellite-tile"
        :class="{ 'road-overlay': tile.layer === 'transportation' }"
        :data-layer="tile.layer"
        :src="tile.src"
        :style="{ left: `${tile.x}px`, top: `${tile.y}px`, width: `${tile.size}px`, height: `${tile.size}px` }"
        alt=""
        draggable="false"
        @error="tileError = true; $event.target.style.visibility = 'hidden'"
        @load="$event.target.style.visibility = ''"
      />
    </div>
    <AmapMapViewport v-if="state === 'ready' && amapActive" :config="amapConfig" :position-mode="positionMode"
      :geographic-position="geographicPosition" :geo-reference="geoReference" :robot-pose="robotPose" :trail="trail" :waypoints="waypoints"
      :mode="mode" :initial-view="{ center: centerGeo, zoom, following }" :place-units="placeUnits" :selected-unit-id="selectedUnitId"
      @view-change="updateAmapView" @provider-state="providerState" @place-details="emit('place-details', $event)" @unit-selected="emit('unit-selected', $event)" />
    <svg v-if="state === 'ready' && !amapActive" class="map-overlay" :viewBox="`0 0 ${viewport.width} ${viewport.height}`" aria-hidden="true">
      <polyline v-if="trailPath" :points="trailPath" class="trail-path" />
      <polyline v-if="routePath" :points="routePath" class="route-path" />
      <circle v-if="robotPoint && accuracyRadius" :cx="robotPoint.x" :cy="robotPoint.y" :r="accuracyRadius" class="accuracy-circle" />
      <circle v-if="robotPoint" :cx="robotPoint.x" :cy="robotPoint.y" r="9" class="robot-point" />
      <circle v-if="robotPoint" :cx="robotPoint.x" :cy="robotPoint.y" r="3" class="robot-core" />
    </svg>
    <div v-if="state === 'ready' && !amapActive" class="map-place-markers">
      <button v-for="unit in placePoints" :key="unit.id" type="button" class="map-place-marker" :class="{ selected: unit.id === selectedUnitId }"
        :style="{ left: `${unit.x}px`, top: `${unit.y}px` }" :aria-label="unit.name" :aria-pressed="unit.id === selectedUnitId" :title="unit.name" @click.stop="focusPlace(unit)">
        <MapPin :size="22" /><span v-if="unit.id === selectedUnitId">{{ unit.name }}</span>
      </button>
    </div>
    <div v-if="state !== 'ready'" class="satellite-state">
      <strong>{{ state === 'loading' ? '正在加载卫星图…' : '无可用来源' }}</strong>
      <span>{{ state === 'loading' ? '定位到已保存地图的经纬度' : message }}</span>
    </div>
    <div v-if="state === 'ready' && !amapActive" class="provider-label">Esri · {{ mapModes[mode] }}</div>
    <div v-if="state === 'ready' && !amapActive" class="map-controls" data-map-control @pointerdown.stop @pointerup.stop @pointercancel.stop @wheel.stop @dblclick.stop>
      <button type="button" title="放大" aria-label="放大" @click.stop="zoomTo(zoom + 1)"><Plus :size="16" /></button>
      <span>{{ zoom }}</span>
      <button type="button" title="缩小" aria-label="缩小" @click.stop="zoomTo(zoom - 1)"><Minus :size="16" /></button>
      <button type="button" :title="positionMode ? '回到定位位置' : '回到保存地图位置'" :aria-label="positionMode ? '回到定位位置' : '回到保存地图位置'" @click.stop="recenter"><LocateFixed :size="16" /></button>
    </div>
    <div v-if="state === 'ready' && !amapActive" class="map-status" data-map-control @pointerdown.stop @pointerup.stop>
      <span>{{ centerGeo ? `${centerGeo.latitude.toFixed(6)}, ${centerGeo.longitude.toFixed(6)}` : '—' }}</span>
      <span v-if="tileError" class="tile-error">部分瓦片加载失败</span>
      <span>{{ mode === 'standard' ? 'Map data © Esri' : 'Imagery © Esri' }}</span>
    </div>
  </div>
</template>

<style scoped>
.satellite-viewport { position: relative; width: 100%; height: 100%; min-height: 520px; overflow: hidden; border-radius: 14px; background: #d8e0e4; cursor: grab; touch-action: none; user-select: none; }
.satellite-viewport:active { cursor: grabbing; }
.satellite-viewport.position-mode { min-height: 320px; height: 360px; border-radius: 4px; }
.accuracy-circle { fill: rgba(39, 178, 176, .15); stroke: #168b89; stroke-width: 2; }
.historical-position .robot-point { fill: #666; stroke-dasharray: 3 2; }
.tile-layer { position: absolute; inset: 0; overflow: hidden; isolation: isolate; }
.tile-layer.dragging { cursor: grabbing; }
.satellite-tile { position: absolute; width: 256px; height: 256px; max-width: none; pointer-events: none; }
/* Esri light-gray linework provides local road labels above the imagery. */
.satellite-tile.road-overlay { filter: grayscale(1) invert(1) brightness(1.5) contrast(4); mix-blend-mode: screen; }
.map-overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; overflow: visible; }
.route-path { fill: none; stroke: #38bdf8; stroke-width: 5; stroke-linecap: round; stroke-linejoin: round; filter: drop-shadow(0 1px 2px rgba(0, 0, 0, .75)); }
.trail-path { fill: none; stroke: #fbbf24; stroke-width: 4; stroke-linecap: round; stroke-linejoin: round; opacity: .85; filter: drop-shadow(0 1px 2px rgba(0, 0, 0, .75)); }
.robot-point { fill: #0f172a; stroke: #f8fafc; stroke-width: 3; filter: drop-shadow(0 1px 2px rgba(0, 0, 0, .8)); }
.robot-core { fill: #22c55e; }
.satellite-state { position: absolute; inset: 0; z-index: 2; display: grid; place-content: center; gap: 8px; text-align: center; color: #dbeafe; background: linear-gradient(135deg, #111827, #1e293b); }
.satellite-state strong { font-size: 18px; }.satellite-state span { color: #94a3b8; font-size: 12px; }
.map-controls, .map-status { position: absolute; z-index: 3; display: flex; align-items: center; gap: 6px; padding: 7px 9px; border: 1px solid rgba(15, 23, 42, .18); border-radius: 8px; background: rgba(255, 255, 255, .88); color: #334155; box-shadow: 0 2px 10px rgba(15, 23, 42, .16); backdrop-filter: blur(8px); font: 11px ui-monospace, monospace; }
.map-controls { bottom: 76px; right: 8px; }
.map-controls button { width: 25px; height: 25px; padding: 0; border: 0; border-radius: 5px; background: #e2e8f0; color: #0f172a; font-size: 17px; line-height: 1; cursor: pointer; }
.map-controls button:hover { background: #cbd5e1; }
.map-controls span { min-width: 18px; text-align: center; }
.map-status { left: 8px; right: 8px; bottom: 8px; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px 8px; max-width: calc(100% - 16px); box-sizing: border-box; font-size: 10px; }
.map-status > span:first-child { overflow-wrap: anywhere; }.map-status > span:last-child { grid-column: 2; grid-row: 1; }.map-status .tile-error { grid-column: 1 / -1; grid-row: 2; }
.tile-error { color: #b45309; }
.provider-label { position: absolute; z-index: 3; top: 54px; left: 8px; max-width: calc(100% - 24px); padding: 5px 7px; background: #ffffffed; color: #52645f; border-radius: 4px; font-size: 10px; pointer-events: none; }
.map-display-toolbar { position: absolute; z-index: 6; left: 8px; top: 8px; display: inline-flex; align-items: center; gap: 4px; width: max-content; max-width: calc(100% - 16px); height: 38px; padding: 4px; box-sizing: border-box; border: 1px solid #dce1e5; border-radius: 6px; background: #fffffff5; color: #304443; cursor: default; }
.map-engine-control { display: flex; align-items: center; min-width: 0; }
.map-engine-control select { box-sizing: border-box; width: 88px; height: 28px; min-height: 28px !important; min-width: 0; padding: 3px 5px; border: 1px solid #cbd8d2; border-radius: 4px; color: #304443; background: #fff; font-size: 12px; }
.map-key-guide { display: grid; place-items: center; width: 28px; height: 28px; color: #286356; flex-shrink: 0; }
.map-mode-control { display: flex; align-items: center; gap: 2px; }
.map-mode-control button { display: grid; place-items: center; box-sizing: border-box; flex: 0 0 28px; width: 28px; min-width: 28px; max-width: 28px; height: 28px; min-height: 28px !important; padding: 0; border: 0; border-radius: 4px; background: #f2f5f4; color: #304443; cursor: pointer; }
.map-mode-control button[aria-pressed=true] { color: #116c59; background: #def0eb; }
.map-engine-notice { position: absolute; z-index: 6; top: 50px; left: 8px; max-width: calc(100% - 32px); padding: 4px 6px; border-radius: 4px; background: #fffffff5; font-size: 10px; color: #876019; overflow-wrap: anywhere; }
.map-place-markers { position: absolute; z-index: 3; inset: 0; pointer-events: none; }.map-place-marker { position: absolute; display: grid; place-items: center; width: 30px; height: 30px; padding: 0; transform: translate(-50%, -100%); border: 0; background: transparent; color: #216faf; pointer-events: auto; cursor: pointer; }.map-place-marker.selected { color: #087d68; }.map-place-marker span { position: absolute; left: 27px; top: 3px; width: max-content; max-width: 170px; padding: 3px 5px; border: 1px solid #cbd8d2; border-radius: 3px; background: #fff; color: #203b35; font-size: 11px; text-align: left; overflow-wrap: anywhere; }
@media (max-width: 900px) { .satellite-viewport { min-height: 420px; } }
</style>
