<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Compass, MapPin, RefreshCw, RotateCcw } from '@lucide/vue'
import AmapSatelliteViewport from './scene/AmapSatelliteViewport.vue'
import FullscreenButton from './FullscreenButton.vue'
import { geographicDescription, geographicPosition, locationSources, locationStates } from '../services/geoLocation.js'
import { request } from '../services/api.js'
import { waitForRobotCommand } from '../services/mapActivationFlow.js'
import { gcj02ToWgs84 } from '../services/amap.js'

const props = defineProps({ location: { type: Object, default: null }, connectionStatus: { type: String, default: 'unknown' }, robotId: { type: [String, Number], default: null } })
const selection = ref('selected')
const now = ref(Date.now() / 1000)
const mapStage = ref(null)
const mapError = ref('')
const provider = ref({ provider: 'esri' })
const details = ref(null)
const selectedUnitId = ref('')
const heading = ref('')
const headingEdited = ref(false)
const operation = ref('')
const operationError = ref('')
const operationResult = ref('')
const inertial = computed(() => props.location?.inertial || {})
const controlsUnavailable = computed(() => props.connectionStatus !== 'online'
  || !Number.isFinite(inertial.value.observed_at)
  || now.value - inertial.value.observed_at > 10 || inertial.value.observed_at - now.value > 1)
const alignReason = computed(() => controlsUnavailable.value ? '设备离线或 IMU 状态已过期'
  : locationStates[inertial.value.align_blocked_reason] || (!inertial.value.can_align ? '等待 IMU、锚点和静止状态确认' : ''))
const reanchorReason = computed(() => controlsUnavailable.value ? '设备离线或 IMU 状态已过期'
  : inertial.value.can_reanchor ? '' : locationStates[inertial.value.detail_reason]
    || (inertial.value.stationary_seconds < 1 ? locationStates.not_stationary : '等待 IMU 和静止状态确认'))
const resetReason = computed(() => controlsUnavailable.value ? '设备离线或 IMU 状态已过期'
  : locationStates[inertial.value.reset_blocked_reason] || (!inertial.value.can_reset ? '等待 IMU 静止状态确认' : ''))
const alignmentStatus = computed(() => inertial.value.align_blocked_reason === 'anchor_unpaired'
  && !controlsUnavailable.value && inertial.value.can_reanchor
  ? '基站锚点未配对，重新锚定可用' : alignReason.value)
const operationNames = { align_heading: '朝向对齐', reanchor: '重新锚定', reset_imu: 'IMU 静止重置与校准' }
watch([() => props.robotId, () => inertial.value.generation, () => inertial.value.heading_reference], () => {
  headingEdited.value = false
  heading.value = ''
}, { flush: 'sync' })
watch([() => inertial.value.aligned_heading_deg, () => inertial.value.suggested_heading_deg,
  () => inertial.value.generation, () => props.robotId, () => operation.value], () => {
  if (!headingEdited.value && !operation.value) {
    const value = inertial.value.aligned_heading_deg ?? inertial.value.suggested_heading_deg
    heading.value = typeof value === 'number' && Number.isFinite(value) ? Math.round(value * 10) / 10 % 360 : ''
  }
}, { immediate: true })
let alive = true
let timer
onMounted(() => { timer = setInterval(() => { now.value = Date.now() / 1000 }, 1000) })
onBeforeUnmount(() => { alive = false; clearInterval(timer) })
const module = computed(() => props.location?.module || {})
const rtkQualities = { fixed: '固定解', float: '浮点解', standalone: '单点解', invalid: '无效解' }
const providers = { opencellid: { name: 'OpenCellID', url: 'https://docs.opencellid.org/docs/attribution' },
  google: { name: 'Google Geolocation', url: 'https://developers.google.com/maps/documentation/geolocation' } }
const rows = computed(() => [
  { key: 'selected', label: '当前采用位置', value: props.location?.selected },
  { key: 'rtk', label: 'RTK 定位', value: props.location?.sources?.rtk || { source: 'rtk', status: 'no_fix' } },
  { key: 'module_gnss', label: '5G 模组定位', value: props.location?.sources?.module_gnss || { status: 'not_verified' } },
  { key: 'cellular_imu', label: 'BMI088 估计定位', value: props.location?.sources?.cellular_imu || { status: 'disabled' } },
  { key: 'cellular', label: '基站定位', value: props.location?.sources?.cellular || { status: 'no_free_resolver' } },
].map(row => {
  const point = geographicPosition(row.value, now.value)
  if (point && props.connectionStatus === 'offline') point.status = 'historical'
  const state = point?.estimated && point.status === 'valid' ? 'IMU 推算' : locationStates[point?.status || row.value?.status] || '暂无位置'
  return { ...row, point, state }
}))
const selected = computed(() => rows.value.find(row => row.key === selection.value))
const place = computed(() => geographicDescription(props.location?.description, selected.value?.point))
const cells = computed(() => props.location?.cells || [])
const cellAge = computed(() => props.location?.cells_sampled_at == null ? null : Math.max(0, now.value - Number(props.location.cells_sampled_at)))
const matchedDetails = computed(() => details.value && selected.value?.point
  && Math.abs(details.value.latitude - selected.value.point.latitude) <= .001
  && Math.abs(details.value.longitude - selected.value.point.longitude) <= .001 ? details.value : null)
const address = computed(() => matchedDetails.value?.status === 'valid' ? matchedDetails.value
  : place.value.status === 'valid' ? place.value : null)
const placeUnits = computed(() => (address.value?.units || []).filter(unit => unit.longitude != null && unit.latitude != null).map(unit => {
  const coordinate = address.value.provider === 'amap'
    ? gcj02ToWgs84(unit.longitude, unit.latitude) : [Number(unit.longitude), Number(unit.latitude)]
  return { ...unit, id: String(unit.id || unit.name), longitude: coordinate?.[0], latitude: coordinate?.[1] }
}).filter(unit => Number.isFinite(unit.longitude) && Number.isFinite(unit.latitude)))
watch(placeUnits, units => {
  if (!units.some(unit => unit.id === selectedUnitId.value)) selectedUnitId.value = ''
})
function sampleTime(point) { return point ? new Date(Number(point.sampled_at) * 1000).toLocaleString('zh-CN', { hour12: false }) : '' }
function when(value) { return value ? new Date(Number(value) * 1000).toLocaleString('zh-CN', { hour12: false }) : '未知' }
async function geographicCommand(action) {
  if (!props.robotId || operation.value) return
  if (action === 'align_heading' && (heading.value === '' || !Number.isFinite(Number(heading.value)) || heading.value < 0 || heading.value >= 360)) {
    operationError.value = '初始朝向必须为 0 到 360 度之间的数值'; return
  }
  operation.value = action; operationError.value = ''; operationResult.value = ''
  try {
    const response = await request(`/robots/${encodeURIComponent(props.robotId)}/geo-location/`, {
      method: 'POST', body: JSON.stringify({ action, ...(action === 'align_heading' ? { heading_deg: Number(heading.value) } : {}) }),
    })
    await waitForRobotCommand(props.robotId, response.command, { timeoutMs: 125000 })
    if (alive) operationResult.value = action === 'reset_imu' ? 'IMU 已重新初始化，等待重新锚定和朝向对齐' : `${operationNames[action]}已完成`
  } catch (error) { if (alive) operationError.value = error.message }
  finally { if (alive) operation.value = '' }
}
</script>

<template>
  <section v-if="location?.enabled !== false" class="robot-geolocation" data-testid="robot-geolocation">
    <header><strong>定位位置</strong><span>{{ module.model || 'Quectel RG255AA-CN' }}<template v-if="module.firmware"> · {{ module.firmware }}</template></span></header>
    <div class="geo-layout">
      <div class="geo-results">
        <label v-for="row in rows" :key="row.key" class="geo-result" :class="{ selected: selection === row.key }">
          <input v-model="selection" type="radio" :value="row.key" name="geo-source" :aria-label="row.label" />
          <div>
            <div class="geo-result-title"><b>{{ row.label }}</b><span :class="{ current: row.point?.status === 'valid' }">{{ row.state }}</span></div>
            <p v-if="row.point" class="coordinates">{{ row.point.latitude.toFixed(6) }}, {{ row.point.longitude.toFixed(6) }} · WGS84</p>
            <p v-else>暂无经纬度</p>
            <small v-if="row.key === 'rtk' && rtkQualities[row.value?.quality]">{{ rtkQualities[row.value.quality] }}</small>
            <small v-if="providers[row.value?.provider]">来源：<a :href="providers[row.value.provider].url" target="_blank" rel="noopener noreferrer">{{ providers[row.value.provider].name }}</a></small>
            <small v-if="row.point">{{ locationSources[row.point.source] || row.point.source }} · {{ row.point.accuracy_m ? `精度约 ${row.point.accuracy_m} 米` : '精度未知' }}</small>
            <small v-if="row.point?.estimated">锚点参考精度 {{ row.point.anchor_accuracy_m ?? '未知' }} 米 · 相对不确定度 {{ row.point.relative_uncertainty_m?.toFixed(2) ?? '未知' }} 米</small>
            <small v-if="row.value?.lookup_at">Google 查询：{{ when(row.value.lookup_at) }}<template v-if="row.value.next_lookup_at"> · 下次：{{ when(row.value.next_lookup_at) }}</template></small>
            <time v-if="row.point">{{ sampleTime(row.point) }} · {{ Math.floor(row.point.age_seconds) }} 秒前</time>
          </div>
        </label>
        <div class="geo-cell-details">
          <strong>服务基站</strong>
          <small v-if="cells.length">{{ cellAge == null ? '采样时间未知' : `${Math.floor(cellAge)} 秒前${cellAge > 30 ? ' · 历史基站信息' : ''}` }}</small>
          <p v-if="!cells.length">暂无基站数据</p>
          <dl v-for="(cell, index) in cells" :key="index">
            <dt>{{ cell.radio }} · {{ cell.mcc || '?' }} / {{ cell.mnc || '?' }}</dt>
            <dd>小区 {{ cell.cell_id || '未上报' }} · TAC {{ cell.tac || '未上报' }}</dd>
            <dd v-if="cell.band || cell.rsrp">频段 {{ cell.band || '未知' }} · RSRP {{ cell.rsrp || '未知' }}</dd>
          </dl>
        </div>
        <div v-if="robotId" class="geo-inertial-controls">
          <strong>地理位置推算</strong><small>{{ locationStates[inertial.status] || (inertial.status === 'ready' ? 'IMU 推算已就绪' : '等待 IMU 状态') }}<template v-if="inertial.alignment_source"> · {{ { manual: '人工朝向', rtk: 'RTK 航向', map: '地图方位' }[inertial.alignment_source] }}</template></small>
          <small v-if="inertial.detail_reason">{{ locationStates[inertial.detail_reason] || inertial.detail_reason }}<template v-if="inertial.position_stddev_m != null"> · 位移标准差 {{ inertial.position_stddev_m.toFixed(2) }} 米</template></small>
          <div class="geo-heading-controls">
            <label><span class="geo-heading-caption">{{ inertial.heading_reference === 'sensor_x' ? 'BMI088 X轴朝向（°，北为0）' : '初始朝向（°，正北为0）' }}</span><input v-model.number="heading" type="number" min="0" max="359.9" step="0.1" :disabled="Boolean(operation)" @input="headingEdited = true" /></label>
            <button type="button" :title="operation ? '正在' + operationNames[operation] : alignReason || '对齐初始朝向'" aria-label="对齐初始朝向" :disabled="Boolean(alignReason) || Boolean(operation)" @click="geographicCommand('align_heading')"><Compass :size="18" /></button>
            <button type="button" :title="operation ? '正在' + operationNames[operation] : reanchorReason || '重新获取 Google 锚点，会额外调用一次定位'" aria-label="重新获取 Google 锚点" :disabled="Boolean(reanchorReason) || Boolean(operation)" @click="geographicCommand('reanchor')"><RefreshCw :size="18" :class="{ spinning: operation === 'reanchor' }" /></button>
            <button type="button" :title="operation ? '正在' + operationNames[operation] : resetReason || '静止重置 IMU，重新校准零偏与推算原点'" aria-label="静止重置 IMU" :disabled="Boolean(resetReason) || Boolean(operation)" @click="geographicCommand('reset_imu')"><RotateCcw :size="18" :class="{ spinning: operation === 'reset_imu' }" /></button>
          </div>
          <small v-if="operation" role="status">等待机器狗完成{{ operationNames[operation] }}</small>
          <small v-else role="status"><template v-if="operationResult">{{ operationResult }}<template v-if="alignmentStatus"> · </template></template>{{ alignmentStatus }}</small>
          <small v-if="inertial.automatic_heading_blocked_reason">{{ locationStates[inertial.automatic_heading_blocked_reason] }}</small>
          <p v-if="operationError" class="geo-map-error" role="alert">{{ operationError }}</p>
        </div>
      </div>
      <div ref="mapStage" class="geo-map" data-testid="robot-geolocation-map">
        <div class="geo-map-head">
          <b>{{ selected.label }} · {{ provider.provider === 'amap' ? '高德地图' : 'Esri 地图' }}</b>
          <div class="geo-map-actions"><span>{{ selected.state }}</span><FullscreenButton :target="mapStage" fallback label="全屏查看定位地图" @error="mapError = $event" /></div>
        </div>
        <div class="geo-map-location" data-testid="geo-location-description" aria-live="polite">
          <MapPin :size="18" aria-hidden="true" />
          <div><strong>{{ place.text }}</strong><small v-if="place.status === 'valid'">所在国家：{{ place.country }} · 所在城市：{{ place.city }}<template v-if="selected.point?.status === 'historical'"> · 历史位置</template></small></div>
          <a v-if="place.provider === 'google' && place.status === 'valid'" class="geo-place-provider" href="https://developers.google.com/maps/documentation/geocoding" target="_blank" rel="noopener noreferrer">Google Geocoding</a>
        </div>
        <p v-if="mapError" class="geo-map-error" role="alert">{{ mapError }}</p>
        <AmapSatelliteViewport position-mode :geographic-position="selected.point" :empty-message="selected.state"
          :place-units="placeUnits" :selected-unit-id="selectedUnitId"
          @provider-state="provider = $event" @place-details="details = $event" @unit-selected="selectedUnitId = $event" />
        <div v-if="selected.point" class="geo-address-details" data-testid="geo-address-details">
          <strong>附近参考地址</strong>
          <p>{{ address?.formatted_address || '详细街道地址暂不可用' }}</p>
          <small v-if="address?.road">{{ address.road }} {{ address.street_number }}</small>
          <small v-if="address?.formatted_address">地址来源：{{ address.provider === 'amap' ? '高德逆地理编码' : 'Google Geocoding' }}<template v-if="selected.point.accuracy_m"> · 定位参考精度约 {{ selected.point.accuracy_m }} 米</template></small>
          <small v-if="address?.stale">缓存地址 · 更新暂不可用</small>
          <div class="geo-units-heading"><strong>附近单位和建筑 · 500 米内</strong>
            <select v-if="placeUnits.length" v-model="selectedUnitId" aria-label="附近单位">
              <option value="">未选择单位</option><option v-for="unit in placeUnits" :key="unit.id" :value="unit.id">{{ unit.name }}</option>
            </select>
          </div>
          <ul v-if="address?.units?.length"><li v-for="unit in address.units" :key="unit.id || unit.name" :class="{ 'selected-unit': selectedUnitId === String(unit.id || unit.name) }">
            <button type="button" class="geo-unit-select" :aria-label="`查看 ${unit.name} 地图位置`" :aria-pressed="selectedUnitId === String(unit.id || unit.name)"
              :disabled="!placeUnits.some(value => value.id === String(unit.id || unit.name))" @click="selectedUnitId = String(unit.id || unit.name)">
              <MapPin :size="14" /><b>{{ unit.name }}</b><span v-if="unit.distance_m != null">约 {{ unit.distance_m }} 米</span>
            </button><small>{{ unit.type }}</small><p>{{ unit.address }}</p>
          </li></ul>
          <p v-else>本次地址服务未返回附近单位</p>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.robot-geolocation { padding: 18px 0; margin: 12px 0; border-top: 1px solid #dce1e5; border-bottom: 1px solid #dce1e5; min-width: 0; }
header { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 12px; }
header strong { font-size: 16px; } header span { font-size: 12px; color: #627078; overflow-wrap: anywhere; }
.geo-layout { display: grid; grid-template-columns: minmax(240px, .8fr) minmax(0, 1.2fr); gap: 18px; }
.geo-results, .geo-map { min-width: 0; }
.geo-result { display: grid; grid-template-columns: 18px minmax(0, 1fr); gap: 8px; padding: 12px 8px; border-bottom: 1px solid #e5e8ea; cursor: pointer; }
.geo-result.selected { background: #edf7f5; }
.geo-result input { width: 16px; height: 16px; min-width: 16px; min-height: 16px; max-width: 16px; max-height: 16px; padding: 0; margin: 3px 0 0; accent-color: #127c70; align-self: start; }
.geo-result-title { display: flex; gap: 6px 12px; flex-wrap: wrap; font-size: 13px; }
.geo-result-title span { color: #727b80; font-size: 12px; }.geo-result-title .current { color: #147963; }
p { margin: 6px 0; font-size: 12px; color: #626d76; overflow-wrap: anywhere; }
.coordinates { color: #263d40; font-variant-numeric: tabular-nums; }
small, time { display: block; color: #66747c; font-size: 11px; line-height: 1.8; overflow-wrap: anywhere; }
.geo-cell-details { padding: 12px 8px 0; font-size: 12px; }.geo-cell-details strong { font-size: 12px; }
dl { margin: 8px 0; line-height: 1.7; }dd { margin: 0; color: #66747c; overflow-wrap: anywhere; }
.geo-map-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px; font-size: 12px; }.geo-map-head span { color: #66747c; }
.geo-map-head b { min-width: 0; overflow-wrap: anywhere; }.geo-map-actions { display: flex; align-items: center; flex-shrink: 0; gap: 10px; }
.geo-map-location { display: flex; align-items: flex-start; gap: 9px; min-width: 0; padding: 0 0 12px; color: #28544c; }
.geo-map-location > svg { flex-shrink: 0; margin-top: 2px; }.geo-map-location > div { min-width: 0; flex: 1; }
.geo-map-location strong { display: block; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.geo-map-location small { font-size: 11px; }.geo-place-provider { align-self: center; color: #66747c; font-size: 10px; white-space: nowrap; }
.geo-map-error { color: #b42318; }
.geo-map:is(:fullscreen,.fullscreen-fallback) { display: flex; flex-direction: column; width: 100vw; height: 100vh; height: 100dvh; padding: 16px; box-sizing: border-box; background: var(--panel, #fff); }
.geo-map.fullscreen-fallback { position: fixed; inset: 0; z-index: 10000; }
.geo-map:is(:fullscreen,.fullscreen-fallback) .geo-map-head,.geo-map:is(:fullscreen,.fullscreen-fallback) .geo-map-location { flex-shrink: 0; }
.geo-map:is(:fullscreen,.fullscreen-fallback) :deep(.satellite-viewport.position-mode) { flex: 1; height: auto; min-height: 180px; border-radius: 4px; }
.geo-map:is(:fullscreen,.fullscreen-fallback) .geo-address-details { max-height: 24vh; overflow-y: auto; flex-shrink: 0; }
.geo-address-details { padding: 12px 0 0; font-size: 12px; }.geo-address-details > strong { display: block; font-size: 12px; margin-top: 6px; }.geo-address-details ul { list-style: none; padding: 0; margin: 6px 0; }.geo-address-details li { padding: 8px 0; border-top: 1px solid #e2e9e6; }.geo-address-details li > div { display: flex; gap: 12px; justify-content: space-between; }.geo-address-details li span { white-space: nowrap; color: #64756e; font-size: 11px; }
.geo-units-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-top: 12px; }
.geo-units-heading strong { font-size: 12px; }.geo-units-heading select { box-sizing: border-box; min-width: 0; width: 200px; max-width: 100%; height: 30px; padding: 3px 6px; border: 1px solid #cbd8d2; border-radius: 4px; color: #304443; background: #fff; font-size: 12px; }
.geo-unit-select { display: flex; align-items: center; gap: 6px; width: 100%; min-width: 0; padding: 0; border: 0; background: transparent; color: inherit; text-align: left; cursor: pointer; }
.geo-unit-select svg,.geo-unit-select span { flex-shrink: 0; }.geo-unit-select b { flex: 1; min-width: 0; overflow-wrap: anywhere; }.geo-unit-select:disabled { cursor: default; }.selected-unit { border-left: 3px solid #087d68; padding-left: 8px !important; background: #eff8f5; }.selected-unit .geo-unit-select { color: #087d68; }
.geo-inertial-controls { border-top: 1px solid #e0e7e5; margin-top: 14px; padding: 12px 8px; font-size: 12px; }
.geo-heading-controls { display: grid; grid-template-columns: minmax(0, 1fr) repeat(3, 34px); align-items: end; gap: 5px 7px; margin-top: 8px; }
.geo-heading-controls label { display: contents; font-size: 11px; color: #64756e; }
.geo-heading-caption { grid-column: 1 / -1; white-space: nowrap; line-height: 1.5; }
.geo-heading-controls input { display: block; box-sizing: border-box; min-width: 0; width: 100%; height: 34px; min-height: 34px !important; border: 1px solid #cbd8d2; border-radius: 4px; padding: 4px 7px; }
.geo-heading-controls button { display: grid; place-items: center; box-sizing: border-box; width: 34px; min-width: 34px; max-width: 34px; height: 34px; min-height: 34px !important; padding: 0; border: 1px solid #cbd8d2; border-radius: 4px; background: #fff; color: #286356; cursor: pointer; }
.geo-heading-controls button:disabled { opacity: .4; cursor: default; }.spinning { animation: geo-spin 1s linear infinite; }@keyframes geo-spin { to { transform: rotate(360deg); } }
@media (max-width: 760px) { .geo-layout { grid-template-columns: minmax(0, 1fr); }.geo-map { width: 100%; } }
@media (max-width: 420px) { .geo-map-location { flex-wrap: wrap; }.geo-map-location > div { flex-basis: calc(100% - 27px); }.geo-place-provider { margin-left: 27px; }.geo-map-actions { gap: 6px; } }
</style>
