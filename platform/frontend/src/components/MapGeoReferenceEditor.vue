<script setup>
import { computed, ref, watch } from 'vue'
import { Plus, Save, Trash2, X } from '@lucide/vue'
import { disableMapDisplayGeoreference, fetchMapDisplayGeoreference, saveMapDisplayGeoreference } from '../services/api.js'

const props = defineProps({ mapId: { type: [String, Number], required: true } })
const version = computed(() => `legacy-mapdata-${props.mapId}`)
const open = ref(false)
const anchors = ref([])
const saved = ref(null)
const busy = ref(false)
const feedback = ref('')
const blank = () => ({ x: '', y: '', latitude: '', longitude: '' })
function errorText(error) {
  const detail = error.payload?.anchors || error.payload?.map_version
  return Array.isArray(detail) ? detail.join('；') : detail || error.message
}
let requestVersion = 0
watch(() => props.mapId, async () => {
  const request = ++requestVersion
  saved.value = null
  anchors.value = [blank(), blank(), blank()]
  feedback.value = ''
  busy.value = false
  try {
    const data = await fetchMapDisplayGeoreference(props.mapId, version.value)
    if (request !== requestVersion) return
    saved.value = data
    anchors.value = data.reference?.anchors?.map(point => ({ ...point })) || [blank(), blank(), blank()]
  } catch (error) { if (request === requestVersion) feedback.value = errorText(error) }
}, { immediate: true })

async function save() {
  if (busy.value) return
  const request = requestVersion
  busy.value = true
  feedback.value = ''
  try {
    if (anchors.value.some(point => Object.values(point).some(value => value === '' || value == null))) throw new Error('控制点坐标未填写完整')
    const data = await saveMapDisplayGeoreference(props.mapId, { map_version: version.value, anchors: anchors.value })
    if (request === requestVersion) { saved.value = data; feedback.value = '标定已保存' }
  } catch (error) { if (request === requestVersion) feedback.value = errorText(error) }
  finally { if (request === requestVersion) busy.value = false }
}
async function disable() {
  if (busy.value) return
  const request = requestVersion
  busy.value = true
  try {
    await disableMapDisplayGeoreference(props.mapId, version.value)
    if (request === requestVersion) { saved.value = { ...saved.value, available: false }; feedback.value = '标定已停用' }
  } catch (error) { if (request === requestVersion) feedback.value = errorText(error) }
  finally { if (request === requestVersion) busy.value = false }
}
</script>

<template>
  <details class="map-georeference" :open="open" @toggle="open = $event.target.open">
    <summary>卫星地图显示标定 <span>{{ saved?.available ? '已标定' : '未启用' }}</span></summary>
    <div v-if="open" class="georef-editor">
      <div class="georef-version">{{ version }} · WGS84<template v-if="saved?.available"> · 最大拟合残差 {{ saved.reference.max_residual_m.toFixed(2) }} 米</template></div>
      <fieldset v-for="(point, index) in anchors" :key="index" :disabled="busy">
        <legend>控制点 {{ index + 1 }}</legend>
        <label v-for="(label, key) in { x: '地图 X（米）', y: '地图 Y（米）', latitude: 'WGS84 纬度', longitude: 'WGS84 经度' }" :key="key">
          <span>{{ label }}</span><input v-model.number="point[key]" type="number" step="any" :aria-label="`控制点 ${index + 1} ${label}`" />
        </label>
        <button type="button" :disabled="anchors.length <= 3" :aria-label="`删除控制点 ${index + 1}`" title="删除控制点" @click="anchors.splice(index, 1)"><X :size="16" /></button>
      </fieldset>
      <div class="georef-actions">
        <button type="button" :disabled="busy || anchors.length >= 100" title="增加控制点" aria-label="增加控制点" @click="anchors.push(blank())"><Plus :size="16" /></button>
        <button type="button" :disabled="busy" @click="save"><Save :size="16" />保存标定</button>
        <button type="button" :disabled="busy || !saved?.available" @click="disable"><Trash2 :size="16" />停用标定</button>
      </div>
      <p v-if="feedback" role="status">{{ feedback }}</p>
    </div>
  </details>
</template>

<style scoped>
.map-georeference { border-top: 1px solid #e1e5e8; padding: 12px 0; margin-top: 12px; min-width: 0; }summary { cursor: pointer; font-size: 13px; font-weight: 600; }summary span { color: #66747c; margin-left: 12px; font-weight: 400; }
.georef-version { margin: 12px 0; font-size: 12px; color: #66747c; overflow-wrap: anywhere; }
fieldset { border: 0; border-bottom: 1px solid #e5e8ea; padding: 8px 0 12px; margin: 0 0 8px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; min-width: 0; }legend { font-size: 12px; }label span { display: block; font-size: 11px; margin-bottom: 4px; color: #66747c; }input { width: 100%; box-sizing: border-box; padding: 6px; border: 1px solid #cdd5db; border-radius: 4px; min-width: 0; }
button { display: inline-flex; justify-content: center; align-items: center; gap: 6px; padding: 7px; border: 1px solid #cdd5db; border-radius: 4px; background: white; cursor: pointer; font-size: 12px; }button:disabled { opacity: .5; cursor: default; }fieldset button { width: 30px; }.georef-actions { display: flex; gap: 8px; flex-wrap: wrap; }p { font-size: 12px; color: #346b61; }
</style>
