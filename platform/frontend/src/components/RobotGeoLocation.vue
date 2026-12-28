<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import AmapSatelliteViewport from './scene/AmapSatelliteViewport.vue'
import { geographicPosition, locationSources, locationStates } from '../services/geoLocation.js'

const props = defineProps({ location: { type: Object, default: null }, connectionStatus: { type: String, default: 'unknown' } })
const selection = ref('selected')
const now = ref(Date.now() / 1000)
let timer
onMounted(() => { timer = setInterval(() => { now.value = Date.now() / 1000 }, 1000) })
onBeforeUnmount(() => clearInterval(timer))
const module = computed(() => props.location?.module || {})
const rtkQualities = { fixed: '固定解', float: '浮点解', standalone: '单点解', invalid: '无效解' }
const rows = computed(() => [
  { key: 'selected', label: '当前采用位置', value: props.location?.selected },
  { key: 'rtk', label: 'RTK 定位', value: props.location?.sources?.rtk || { source: 'rtk', status: 'no_fix' } },
  { key: 'module_gnss', label: '5G 模组定位', value: props.location?.sources?.module_gnss || { status: 'not_verified' } },
  { key: 'cellular', label: '基站定位', value: props.location?.sources?.cellular || { status: 'no_free_resolver' } },
].map(row => {
  const point = geographicPosition(row.value, now.value)
  if (point && props.connectionStatus === 'offline') point.status = 'historical'
  return { ...row, point, state: locationStates[point?.status || row.value?.status] || '暂无位置' }
}))
const selected = computed(() => rows.value.find(row => row.key === selection.value))
const cells = computed(() => props.location?.cells || [])
const cellAge = computed(() => props.location?.cells_sampled_at == null ? null : Math.max(0, now.value - Number(props.location.cells_sampled_at)))
function sampleTime(point) { return point ? new Date(Number(point.sampled_at) * 1000).toLocaleString('zh-CN', { hour12: false }) : '' }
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
            <small v-if="row.point">{{ locationSources[row.point.source] || row.point.source }} · {{ row.point.accuracy_m ? `精度约 ${row.point.accuracy_m} 米` : '精度未知' }}</small>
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
      </div>
      <div class="geo-map" data-testid="robot-geolocation-map">
        <div class="geo-map-head"><b>{{ selected.label }} · 卫星地图</b><span>{{ selected.state }}</span></div>
        <AmapSatelliteViewport position-mode :geographic-position="selected.point" :empty-message="selected.state" />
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
.geo-map-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; margin-bottom: 10px; font-size: 12px; }.geo-map-head span { color: #66747c; }
@media (max-width: 760px) { .geo-layout { grid-template-columns: minmax(0, 1fr); }.geo-map { width: 100%; } }
</style>
