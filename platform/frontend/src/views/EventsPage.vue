<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Expand } from '@lucide/vue'

import { createBicycleDetectionTest, fetchBicycleDetectionTest, fetchEventDetail, fetchEvents, fetchRobots, handleEvent } from '../services/api'
import { locationSources } from '../services/geoLocation.js'

const route = useRoute()

const filters = [
  { label: '全部记录', value: '' },
  { label: '待处理', value: 'pending' },
  { label: '已处理', value: 'resolved' },
]

const reviewOptions = [
  { label: '确认违规', value: 'confirmed' },
  { label: '怀疑', value: 'suspected' },
  { label: '误报', value: 'false_alarm' },
]

const sortOptions = [
  { label: '最新优先', value: 'detected_desc' },
  { label: '最早优先', value: 'detected_asc' },
  { label: '高风险优先', value: 'risk_desc' },
  { label: '置信度优先', value: 'confidence_desc' },
]

const eventStatusValues = new Set(['', 'pending', 'resolved'])
const requestedStatus = String(route.query.status ?? 'pending')
const activeFilter = ref(eventStatusValues.has(requestedStatus) ? requestedStatus : 'pending')
const events = ref([])
const selectedEvent = ref(null)
const loading = ref(true)
const loadingMore = ref(false)
const archiving = ref(false)
const page = ref(1)
const hasNextPage = ref(false)
const archiveNotes = ref('')
const reviewResult = ref('confirmed')
const searchDraft = ref('')
const searchKeyword = ref('')
const ordering = ref('detected_desc')
const dateDraft = ref('')
const startTimeDraft = ref('00:00')
const endTimeDraft = ref('23:59')
const detectedFrom = ref('')
const detectedTo = ref('')
const timeFilterError = ref('')
const calendarMonth = ref(new Date(new Date().getFullYear(), new Date().getMonth(), 1))
const fullscreenImage = ref(null)
const failedSatelliteUrls = ref(new Set())
const testRobots = ref([])
const testRobotId = ref('')
const testFiles = ref([])
const testRun = ref(null)
const testSubmitting = ref(false)
const testError = ref('')
let testPollTimer = null
let satellitePollTimer = null
let refreshingSatellites = false
let disposed = false
const pageSize = 8
let previousBodyOverflow = ''

const activeFilterIndex = computed(() => {
  const index = filters.findIndex((filter) => filter.value === activeFilter.value)
  return index === -1 ? 0 : index
})

const segmentStyle = computed(() => ({
  width: `${100 / filters.length}%`,
  transform: `translateX(${activeFilterIndex.value * 100}%)`,
}))

const reviewResultIndex = computed(() => {
  const index = reviewOptions.findIndex((option) => option.value === reviewResult.value)
  return index === -1 ? 0 : index
})

const reviewSliderStyle = computed(() => ({
  width: `${100 / reviewOptions.length}%`,
  transform: `translateX(${reviewResultIndex.value * 100}%)`,
}))

const hasEvents = computed(() => events.value.length > 0)
const canArchiveSelectedEvent = computed(() => selectedEvent.value?.status === 'pending')
const hasTimeFilter = computed(() => Boolean(detectedFrom.value || detectedTo.value))
const hasSecondaryFilter = computed(() => Boolean(hasTimeFilter.value || searchKeyword.value || searchDraft.value.trim()))
const timeRangeInvalid = computed(() => {
  if (!dateDraft.value || !startTimeDraft.value || !endTimeDraft.value) return false
  return startTimeDraft.value > endTimeDraft.value
})
const timeFilterLabel = computed(() => {
  if (!hasTimeFilter.value) return '未限定时间'
  const start = startTimeDraft.value || '00:00'
  const end = endTimeDraft.value || '23:59'
  return `${dateDraft.value} ${start}-${end}`
})
const filterSummary = computed(() => {
  const parts = []
  const statusLabel = filters.find((filter) => filter.value === activeFilter.value)?.label || '全部记录'
  parts.push(statusLabel)
  if (searchKeyword.value) parts.push(`关键词: ${searchKeyword.value}`)
  if (hasTimeFilter.value) parts.push(timeFilterLabel.value)
  return parts.join(' / ')
})
const calendarMonthTitle = computed(() => {
  const year = calendarMonth.value.getFullYear()
  const month = calendarMonth.value.getMonth() + 1
  return `${year}年${String(month).padStart(2, '0')}月`
})
const calendarDays = computed(() => {
  const year = calendarMonth.value.getFullYear()
  const month = calendarMonth.value.getMonth()
  const firstDay = new Date(year, month, 1)
  const startOffset = firstDay.getDay()
  const gridStart = new Date(year, month, 1 - startOffset)
  const todayValue = formatDateValue(new Date())

  return Array.from({ length: 42 }, (_, index) => {
    const day = new Date(gridStart)
    day.setDate(gridStart.getDate() + index)
    const value = formatDateValue(day)
    return {
      value,
      label: day.getDate(),
      inMonth: day.getMonth() === month,
      selected: value === dateDraft.value,
      today: value === todayValue,
    }
  })
})

function getEventImage(event) {
  if (event?.annotated_snapshot_url) return event.annotated_snapshot_url
  if (event?.snapshot_url) return event.snapshot_url
  return ''
}

function getSatelliteImage(event) {
  const url = event?.satellite_map_url || ''
  return failedSatelliteUrls.value.has(url) ? '' : url
}

function eventMapLabel(event) {
  const map = event?.navigation_context?.satellite_map || {}
  if ((map.provider || map.preferred_provider) === 'amap') return '高德卫星＋路网'
  if (['esri', 'Esri World Imagery'].includes(map.provider)) return 'Esri 卫星图'
  return '卫星地图'
}

function satelliteImageFailed(event) {
  failedSatelliteUrls.value.add(event.satellite_map_url)
}

function eventThumbStyle(event) {
  return {
    backgroundImage: getEventImage(event) ? `url(${getEventImage(event)})` : 'none',
  }
}

function formatEventTime(value) {
  if (!value) return '--'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatDateValue(date) {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function toLocalIso(dateValue, timeValue, fallbackTime, includeFullMinute = false) {
  if (!dateValue) return ''
  const [year, month, day] = dateValue.split('-').map(Number)
  const [hour, minute] = (timeValue || fallbackTime).split(':').map(Number)
  const date = new Date(year, month - 1, day, hour, minute, includeFullMinute ? 59 : 0, includeFullMinute ? 999 : 0)
  return date.toISOString()
}

function shiftCalendarMonth(offset) {
  calendarMonth.value = new Date(
    calendarMonth.value.getFullYear(),
    calendarMonth.value.getMonth() + offset,
    1,
  )
}

function selectCalendarDate(value) {
  dateDraft.value = value
  timeFilterError.value = ''
}

function eventQueryParams(pageValue) {
  return {
    status: activeFilter.value,
    page: pageValue,
    pageSize,
    search: searchKeyword.value,
    ordering: ordering.value,
    detectedFrom: detectedFrom.value,
    detectedTo: detectedTo.value,
  }
}

function syncSelectedEvent() {
  if (!events.value.length) {
    selectedEvent.value = null
    return
  }

  const matched = selectedEvent.value
    ? events.value.find((event) => event.id === selectedEvent.value.id)
    : null

  selectedEvent.value = matched || events.value[0]
}

async function loadEvents() {
  loading.value = true
  try {
    page.value = 1
    const payload = await fetchEvents(eventQueryParams(page.value))
    events.value = payload.results || payload
    hasNextPage.value = Boolean(payload.has_next)
    syncSelectedEvent()
  } finally {
    loading.value = false
  }
}

async function loadMoreEvents() {
  if (loading.value || loadingMore.value || !hasNextPage.value) return
  loadingMore.value = true
  try {
    const nextPage = page.value + 1
    const payload = await fetchEvents(eventQueryParams(nextPage))
    events.value = [...events.value, ...(payload.results || payload)]
    hasNextPage.value = Boolean(payload.has_next)
    page.value = nextPage
    syncSelectedEvent()
  } finally {
    loadingMore.value = false
  }
}

function handleListScroll(event) {
  const { scrollTop, clientHeight, scrollHeight } = event.target
  if (scrollTop + clientHeight >= scrollHeight - 24) {
    loadMoreEvents()
  }
}

function changeFilter(value) {
  activeFilter.value = value
  selectedEvent.value = null
  archiveNotes.value = ''
  reviewResult.value = 'confirmed'
  loadEvents()
}

function applyFilters() {
  timeFilterError.value = ''
  if (dateDraft.value && timeRangeInvalid.value) {
    timeFilterError.value = '结束时间不能早于开始时间'
    return
  }

  searchKeyword.value = searchDraft.value.trim()
  if (dateDraft.value) {
    detectedFrom.value = toLocalIso(dateDraft.value, startTimeDraft.value, '00:00')
    detectedTo.value = toLocalIso(dateDraft.value, endTimeDraft.value, '23:59', true)
  }
  selectedEvent.value = null
  loadEvents()
}

function handleSearchInput() {
  if (searchDraft.value.trim() || !searchKeyword.value) return
  searchKeyword.value = ''
  selectedEvent.value = null
  loadEvents()
}

function changeOrdering() {
  selectedEvent.value = null
  loadEvents()
}

function applyTimeFilter() {
  applyFilters()
}

function clearTimeFilter() {
  dateDraft.value = ''
  startTimeDraft.value = '00:00'
  endTimeDraft.value = '23:59'
  detectedFrom.value = ''
  detectedTo.value = ''
  searchDraft.value = ''
  searchKeyword.value = ''
  timeFilterError.value = ''
  selectedEvent.value = null
  loadEvents()
}

function selectEvent(event) {
  selectedEvent.value = event
  archiveNotes.value = ''
  reviewResult.value = event.review_result || 'confirmed'
}

function openFullscreenImage(event, satellite = false) {
  const src = satellite ? getSatelliteImage(event) : getEventImage(event)
  if (!src) return
  fullscreenImage.value = {
    src,
    alt: `${event?.title || '事件'}${satellite ? eventMapLabel(event) : '图片'}`,
  }
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
}

async function refreshPendingSatellites() {
  if (refreshingSatellites || loading.value || document.hidden) return
  const pending = events.value.filter(event => event.navigation_context?.satellite_map?.status === 'pending')
  if (!pending.length) return
  refreshingSatellites = true
  try {
    const updates = await Promise.allSettled(pending.map(event => fetchEventDetail(event.id)))
    if (disposed) return
    for (const update of updates) {
      if (update.status !== 'fulfilled') continue
      const index = events.value.findIndex(event => event.id === update.value.id)
      if (index !== -1) {
        // Refresh the attachment while preserving operator input.
        const attachment = { navigation_context: update.value.navigation_context, satellite_map_url: update.value.satellite_map_url,
          location_description: update.value.location_description }
        events.value[index] = { ...events.value[index], ...attachment }
        if (selectedEvent.value?.id === update.value.id) selectedEvent.value = { ...selectedEvent.value, ...attachment }
      }
    }
  } finally {
    refreshingSatellites = false
  }
}

function closeFullscreenImage() {
  if (!fullscreenImage.value) return
  fullscreenImage.value = null
  document.body.style.overflow = previousBodyOverflow
}

function formatDiagnosticConfidence(value) {
  const number = Number(value)
  return Number.isFinite(number) ? `${(number * 100).toFixed(1)}%` : '--'
}

function diagnosticClassLabel(value) {
  const labels = {
    bicycle: '自行车',
    car: '汽车',
    motorcycle: '摩托车',
  }
  return labels[value] || value || '--'
}

function diagnosticClasses(item) {
  const detections = item?.diagnostics?.detections
  if (Array.isArray(detections) && detections.length) {
    return detections.map((detection) => diagnosticClassLabel(detection.detected_class)).join('、')
  }
  return diagnosticClassLabel(item?.detected_class)
}

function diagnosticResultLabel(item) {
  const labels = {
    passed_single_frame: '通过当前单帧门限',
    below_confidence: '置信度不足',
    below_min_box_area: '检测框面积不足',
    not_detected: '未检出告警业务组目标',
    failed: '识别失败',
  }
  return labels[item?.result_code] || item?.status_label || item?.status || '等待处理'
}

function stopDiagnosticPolling() {
  if (testPollTimer) window.clearInterval(testPollTimer)
  testPollTimer = null
}

async function refreshDiagnosticRun() {
  if (!testRun.value?.id) return
  try {
    const next = await fetchBicycleDetectionTest(testRun.value.id)
    testRun.value = next
    if (['finished', 'failed', 'expired'].includes(next.status)) stopDiagnosticPolling()
  } catch (error) {
    testError.value = error.message || '照片测试状态获取失败'
    stopDiagnosticPolling()
  }
}

function handleDiagnosticFiles(event) {
  testError.value = ''
  testFiles.value = Array.from(event.target.files || [])
}

async function submitDiagnosticTest() {
  if (testSubmitting.value) return
  if (!testRobotId.value) {
    testError.value = '请选择用于测试的机器狗'
    return
  }
  if (!testFiles.value.length) {
    testError.value = '请选择 JPG、PNG 或 WebP 图片'
    return
  }
  testSubmitting.value = true
  testError.value = ''
  stopDiagnosticPolling()
  try {
    testRun.value = await createBicycleDetectionTest(testRobotId.value, testFiles.value)
    testPollTimer = window.setInterval(refreshDiagnosticRun, 1000)
  } catch (error) {
    testError.value = error.message || '照片测试任务创建失败'
  } finally {
    testSubmitting.value = false
  }
}

function handleFullscreenKeydown(event) {
  if (event.key === 'Escape' && fullscreenImage.value) {
    closeFullscreenImage()
  }
}

async function markResolved() {
  if (!selectedEvent.value || archiving.value) return
  archiving.value = true
  const notes = archiveNotes.value.trim() || '值班员已通过平台完成复核与处置。'
  try {
    selectedEvent.value = await handleEvent(selectedEvent.value.id, {
      status: 'resolved',
      handling_notes: notes,
      review_result: reviewResult.value,
    })
    archiveNotes.value = ''
    await loadEvents()
  } finally {
    archiving.value = false
  }
}

watch(() => route.query.status, (value) => {
  const requested = String(value ?? 'pending')
  const nextFilter = eventStatusValues.has(requested) ? requested : 'pending'
  if (nextFilter === activeFilter.value) return
  activeFilter.value = nextFilter
  selectedEvent.value = null
  loadEvents()
})

onMounted(() => {
  document.addEventListener('keydown', handleFullscreenKeydown)
  loadEvents()
  satellitePollTimer = window.setInterval(refreshPendingSatellites, 5000)
  fetchRobots().then((robots) => {
    testRobots.value = robots || []
    testRobotId.value = String(testRobots.value.find((robot) => robot.status === 'online')?.id || testRobots.value[0]?.id || '')
  }).catch(() => { testError.value = '机器狗列表加载失败' })
})

onBeforeUnmount(() => {
  disposed = true
  window.clearInterval(satellitePollTimer)
  document.removeEventListener('keydown', handleFullscreenKeydown)
  stopDiagnosticPolling()
  if (fullscreenImage.value) document.body.style.overflow = previousBodyOverflow
})
</script>

<template>
  <section class="page-section">
    <section class="bicycle-diagnostic-panel" aria-label="自行车照片识别测试">
      <div>
        <strong>自行车照片识别测试</strong>
        <p>按所选机器狗当前部署的模型与阈值测试；同图全部目标均标框。通过门限的上传图片会创建一条正式照片告警；不触发现场语音或机器狗动作。</p>
      </div>
      <div class="bicycle-diagnostic-controls">
        <select v-model="testRobotId" aria-label="测试机器狗">
          <option value="" disabled>选择机器狗</option>
          <option v-for="robot in testRobots" :key="robot.id" :value="String(robot.id)">{{ robot.name }}（{{ robot.code }}）</option>
        </select>
        <input type="file" multiple accept="image/jpeg,image/png,image/webp" @change="handleDiagnosticFiles" />
        <button type="button" class="event-search-btn" :disabled="testSubmitting" @click="submitDiagnosticTest">
          {{ testSubmitting ? '创建中...' : `测试${testFiles.length ? `（${testFiles.length}张）` : ''}` }}
        </button>
      </div>
      <small v-if="testError" class="bicycle-diagnostic-error">{{ testError }}</small>
      <div v-if="testRun" class="bicycle-diagnostic-results">
        <span>任务 {{ testRun.status_label }} · {{ testRun.robot_name }}</span>
        <article v-for="item in testRun.images" :key="item.id" class="bicycle-diagnostic-item">
          <img v-if="item.annotated_url || item.source_url" :src="item.annotated_url || item.source_url" :alt="item.original_name" />
          <div>
            <strong>{{ item.original_name }}</strong>
            <p>{{ diagnosticResultLabel(item) }} · 识别种类：{{ diagnosticClasses(item) }} · {{ formatDiagnosticConfidence(item.confidence) }}</p>
            <small v-if="item.diagnostics?.detections?.length > 1">共标识 {{ item.diagnostics.detections.length }} 个目标框</small>
            <small v-if="item.alert_event_id" class="bicycle-diagnostic-alert">已创建正式告警 #{{ item.alert_event_id }}</small>
            <small v-if="item.bbox_area">面积 {{ item.bbox_area }} px² / 门限 {{ item.diagnostics?.min_box_area }} px²</small>
            <small v-else-if="item.error_message">{{ item.error_message }}</small>
          </div>
        </article>
      </div>
    </section>

    <div class="filter-row">
      <div class="segmented-control" role="tablist" aria-label="事件状态筛选">
        <div class="segmented-thumb" :style="segmentStyle"></div>
        <button
          v-for="filter in filters"
          :key="filter.value || 'all'"
          class="segment-btn"
          :class="{ active: activeFilter === filter.value }"
          :aria-pressed="activeFilter === filter.value"
          @click="changeFilter(filter.value)"
        >
          {{ filter.label }}
        </button>
      </div>
    </div>

    <div class="event-time-filter" aria-label="事件时间筛选">
      <div class="time-filter-title">
        <span>时间筛选</span>
        <small :class="{ error: timeFilterError }">{{ timeFilterError || timeFilterLabel }}</small>
      </div>
      <div class="time-filter-controls">
        <div class="calendar-filter">
          <div class="calendar-head">
            <button type="button" aria-label="上个月" @click="shiftCalendarMonth(-1)">‹</button>
            <strong>{{ calendarMonthTitle }}</strong>
            <button type="button" aria-label="下个月" @click="shiftCalendarMonth(1)">›</button>
          </div>
          <div class="calendar-weekdays" aria-hidden="true">
            <span>日</span>
            <span>一</span>
            <span>二</span>
            <span>三</span>
            <span>四</span>
            <span>五</span>
            <span>六</span>
          </div>
          <div class="calendar-grid">
            <button
              v-for="day in calendarDays"
              :key="day.value"
              type="button"
              class="calendar-day"
              :class="{ muted: !day.inMonth, selected: day.selected, today: day.today }"
              @click="selectCalendarDate(day.value)"
            >
              {{ day.label }}
            </button>
          </div>
        </div>
        <div class="time-range-panel">
          <div class="selected-date-label">
            <span>当前日期</span>
            <strong>{{ dateDraft || '请选择日期' }}</strong>
          </div>
          <div class="time-range-fields">
            <label>
              <span>开始</span>
              <input v-model="startTimeDraft" type="time" @change="timeFilterError = ''" />
            </label>
            <label>
              <span>结束</span>
              <input v-model="endTimeDraft" type="time" @change="timeFilterError = ''" />
            </label>
          </div>
          <div class="filter-search-row" aria-label="事件搜索与排序">
            <label class="event-search">
              <span>关键词</span>
              <input
                v-model="searchDraft"
                type="search"
                placeholder="标题、地点、机器人"
                @input="handleSearchInput"
                @keyup.enter="applyFilters"
              />
            </label>
            <label class="event-sort">
              <span>排序</span>
              <select v-model="ordering" @change="changeOrdering">
                <option v-for="option in sortOptions" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
            <div class="filter-summary">
              <span>范围</span>
              <strong>{{ filterSummary }}</strong>
            </div>
          </div>
          <div class="time-filter-actions">
            <button type="button" class="event-search-btn" :disabled="timeRangeInvalid" @click="applyTimeFilter">
              筛选
            </button>
            <button type="button" class="event-clear-btn" :disabled="!hasSecondaryFilter" @click="clearTimeFilter">
              清除
            </button>
          </div>
        </div>
      </div>
    </div>

    <div class="data-grid">
      <section class="panel list-panel" @scroll.passive="handleListScroll">
        <div v-if="loading" class="empty-state">正在加载事件列表...</div>
        <template v-else-if="hasEvents">
          <article
            v-for="event in events"
            :key="event.id"
            class="table-card"
            :class="{ selected: selectedEvent?.id === event.id }"
            @click="selectEvent(event)"
          >
            <button
              type="button"
              class="event-thumb table-thumb event-image-trigger"
              v-if="getEventImage(event)"
              :style="eventThumbStyle(event)"
              :aria-label="`全屏查看 ${event.title} 图片`"
              title="点击全屏查看"
              @click.stop="openFullscreenImage(event)"
            ></button>
            <div v-else class="event-thumb table-thumb event-camera-empty"></div>
            <div class="table-main">
              <strong>{{ event.title }}</strong>
              <span>{{ event.robot_name }}</span>
            </div>
            <div class="table-side">
              <span :class="['risk-chip', event.status === 'pending' ? event.status : 'review-chip']">
                {{ event.status === 'pending' ? event.status_label : event.review_result_label || '确认违规' }}
              </span>
              <small>{{ formatEventTime(event.detected_at) }}</small>
            </div>
            <div class="event-location-summary">
              <div>
                <small>位置说明</small>
                <p :data-testid="`event-location-${event.id}`">{{ event.location_description || '' }}</p>
              </div>
              <button
                v-if="getSatelliteImage(event)"
                type="button"
                class="event-satellite-thumb"
                :aria-label="`全屏查看 ${event.title} ${eventMapLabel(event)}`"
                :title="eventMapLabel(event)"
                @click.stop="openFullscreenImage(event, true)"
              ><img :src="getSatelliteImage(event)" :alt="eventMapLabel(event)" @error="satelliteImageFailed(event)" /></button>
              <div v-else class="event-satellite-thumb event-satellite-empty" :data-testid="`event-satellite-empty-${event.id}`"></div>
            </div>
          </article>
          <button v-if="hasNextPage" class="load-more-btn" type="button" :disabled="loadingMore" @click="loadMoreEvents">
            {{ loadingMore ? '正在加载更多...' : '加载更多事件' }}
          </button>
          <div v-else class="list-end">已显示当前筛选下全部事件</div>
        </template>
        <div v-else class="empty-state">当前筛选条件下暂无事件记录</div>
      </section>

      <section class="panel detail-panel" v-if="selectedEvent">
        <div class="panel-head">
          <div>
            <h3>{{ selectedEvent.title }}</h3>
            <p>{{ selectedEvent.robot_name }}</p>
          </div>
          <span class="panel-badge">{{ selectedEvent.risk_label }}风险</span>
        </div>
        <div class="detail-stack">
          <button
            type="button"
            class="event-image-frame event-image-trigger"
            v-if="getEventImage(selectedEvent)"
            :aria-label="`全屏查看 ${selectedEvent.title} 图片`"
            title="点击全屏查看"
            @click="openFullscreenImage(selectedEvent)"
          >
            <img class="event-detail-image" :src="getEventImage(selectedEvent)" :alt="selectedEvent.title" />
            <span class="event-image-expand" aria-hidden="true">全屏查看</span>
          </button>
          <div class="detail-card" v-if="selectedEvent.confidence != null && !['navigation_obstacle', 'low_battery_alert', 'low_battery_return_charge'].includes(selectedEvent.event_type)">
            <strong>识别置信度</strong>
            <p>{{ selectedEvent.confidence }}%</p>
          </div>
          <div class="detail-card" v-if="selectedEvent.object_class">
            <strong>识别种类</strong>
            <p>{{ diagnosticClassLabel(selectedEvent.object_class) }}</p>
          </div>
          <div class="detail-card" v-if="selectedEvent.stream_id">
            <strong>关联视频流</strong>
            <p>{{ selectedEvent.stream_id }} / {{ selectedEvent.camera_id || 'front' }}</p>
          </div>
          <div class="detail-card" v-if="selectedEvent.bbox_width">
            <strong>检测框</strong>
            <p>
              x={{ selectedEvent.bbox_x }},
              y={{ selectedEvent.bbox_y }},
              w={{ selectedEvent.bbox_width }},
              h={{ selectedEvent.bbox_height }}
            </p>
          </div>
          <div class="event-location-detail" data-testid="event-location-detail">
            <strong>位置说明</strong>
            <p>{{ selectedEvent.location_description || '' }}</p>
          </div>
          <div class="event-satellite-detail" data-testid="event-satellite-detail">
            <strong>{{ eventMapLabel(selectedEvent) }}</strong>
            <button
              v-if="getSatelliteImage(selectedEvent)"
              type="button"
              class="event-satellite-image event-image-trigger"
              :aria-label="`全屏查看${eventMapLabel(selectedEvent)}`"
              :title="eventMapLabel(selectedEvent)"
              @click="openFullscreenImage(selectedEvent, true)"
            >
              <img :src="getSatelliteImage(selectedEvent)" :alt="`事件发生位置的${eventMapLabel(selectedEvent)}`" @error="satelliteImageFailed(selectedEvent)" />
              <Expand :size="18" class="satellite-expand" aria-hidden="true" />
            </button>
            <div v-else class="event-satellite-image event-satellite-empty"><span v-if="selectedEvent.navigation_context?.satellite_map?.status === 'pending'" role="status">正在生成{{ eventMapLabel(selectedEvent) }}</span></div>
            <p v-if="selectedEvent.navigation_context?.geo_location" class="event-rtk-coordinate">
              WGS84 · {{ selectedEvent.navigation_context.geo_location.latitude }}，{{ selectedEvent.navigation_context.geo_location.longitude }}
              · {{ locationSources[selectedEvent.navigation_context.geo_location.source] || selectedEvent.navigation_context.geo_location.source }}
              · {{ selectedEvent.navigation_context.geo_location.status === 'historical' ? '历史位置' : '告警发生时位置' }}
              <template v-if="selectedEvent.navigation_context.geo_location.accuracy_m"> · 精度约 {{ selectedEvent.navigation_context.geo_location.accuracy_m }} 米</template>
            </p>
            <p v-else-if="getSatelliteImage(selectedEvent) && selectedEvent.navigation_context?.rtk" class="event-rtk-coordinate">
              WGS84 · {{ selectedEvent.navigation_context.rtk.latitude }}，{{ selectedEvent.navigation_context.rtk.longitude }}
            </p>
          </div>
          <div class="detail-card">
            <strong>处置备注</strong>
            <p>{{ selectedEvent.handling_notes || '当前尚未填写处置说明' }}</p>
          </div>
          <div class="detail-card" v-if="selectedEvent.review_result_label && !canArchiveSelectedEvent">
            <strong>复核结论</strong>
            <p>{{ selectedEvent.review_result_label }}</p>
          </div>
          <label v-if="canArchiveSelectedEvent" class="archive-field">
            <span>复核结论</span>
            <div class="review-slider" role="radiogroup" aria-label="复核结论">
              <div class="review-slider-thumb" :style="reviewSliderStyle"></div>
              <button
                v-for="option in reviewOptions"
                :key="option.value"
                type="button"
                class="review-option"
                :class="{ active: reviewResult === option.value }"
                :aria-pressed="reviewResult === option.value"
                @click="reviewResult = option.value"
              >
                {{ option.label }}
              </button>
            </div>
            <span>归档评论</span>
            <textarea v-model="archiveNotes" placeholder="请输入复核意见或现场处置说明"></textarea>
          </label>
          <button
            class="primary-btn"
            :disabled="!canArchiveSelectedEvent || archiving"
            @click="markResolved"
          >
            {{ archiving ? '正在归档...' : canArchiveSelectedEvent ? '完成复核并归档' : '已处理' }}
          </button>
        </div>
      </section>

      <section v-else class="panel detail-panel detail-empty">
        <div class="panel-head">
          <div>
            <h3>事件详情</h3>
            <p>当前筛选结果为空，暂未选中任何事件</p>
          </div>
        </div>
        <div class="empty-state detail-empty-card">
          请选择一个事件开始处理。
        </div>
      </section>
    </div>

    <Teleport to="body">
      <Transition name="event-lightbox">
        <div
          v-if="fullscreenImage"
          class="event-image-lightbox"
          role="dialog"
          aria-modal="true"
          :aria-label="`${fullscreenImage.alt}全屏预览`"
          @click.self="closeFullscreenImage"
        >
          <button
            type="button"
            class="event-lightbox-close"
            aria-label="退出全屏查看"
            title="退出全屏 (Esc)"
            @click="closeFullscreenImage"
          >
            ×
          </button>
          <img :src="fullscreenImage.src" :alt="fullscreenImage.alt" />
          <span class="event-lightbox-hint">ESC 退出全屏</span>
        </div>
      </Transition>
    </Teleport>
  </section>
</template>

<style scoped>
.event-location-summary { grid-column: 1 / -1; display: grid; grid-template-columns: minmax(0, 1fr) 96px; align-items: start; gap: 12px; border-top: 1px solid var(--line); padding-top: 10px; min-width: 0; }
.event-location-summary small { color: var(--muted); font-size: 12px; }
.event-location-summary p, .event-location-detail p { margin: 5px 0 0; min-height: 20px; font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; white-space: normal; }
.event-satellite-thumb { display: block; width: 96px; height: 64px; padding: 0; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; background: transparent; cursor: pointer; }
.event-satellite-thumb img { display: block; width: 100%; height: 100%; object-fit: cover; }
.event-satellite-empty { background: transparent; cursor: default; }
.event-satellite-image.event-satellite-empty { display: grid; place-items: center; font-size: 12px; color: var(--muted); }
.event-camera-empty { border: 1px solid var(--line); background: transparent; }
.event-location-detail, .event-satellite-detail { min-width: 0; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
.event-location-detail strong, .event-satellite-detail strong { display: block; font-size: 13px; margin-bottom: 8px; }
.event-satellite-image { position: relative; display: block; width: 100%; aspect-ratio: 5 / 3; padding: 0; overflow: hidden; border: 1px solid var(--line); border-radius: 6px; }
.event-satellite-image img { display: block; width: 100%; height: 100%; object-fit: contain; }
.satellite-expand { position: absolute; top: 10px; right: 10px; color: white; filter: drop-shadow(0 1px 2px #111); }
.event-rtk-coordinate { font-size: 12px; color: var(--muted); overflow-wrap: anywhere; margin-bottom: 0; }
.bicycle-diagnostic-panel { display: grid; gap: 12px; margin-bottom: 16px; padding: 16px; border: 1px solid var(--line, #cbd8de); border-radius: 12px; background: var(--panel, #fff); }
.bicycle-diagnostic-panel p { margin: 5px 0 0; color: var(--muted, #6c7a85); font-size: 13px; }
.bicycle-diagnostic-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.bicycle-diagnostic-controls select, .bicycle-diagnostic-controls input { min-height: 36px; max-width: 100%; }
.bicycle-diagnostic-error { color: var(--danger, #b8322c); }
.bicycle-diagnostic-results { display: grid; gap: 8px; border-top: 1px solid var(--line, #d9e2e7); padding-top: 10px; }
.bicycle-diagnostic-item { display: grid; grid-template-columns: 110px minmax(0, 1fr); align-items: center; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line, #edf1f3); }
.bicycle-diagnostic-item img { width: 110px; height: 72px; object-fit: cover; border-radius: 5px; background: #172b37; }
.bicycle-diagnostic-item p, .bicycle-diagnostic-item small { display: block; margin: 4px 0 0; color: var(--muted, #6c7a85); font-size: 12px; }
.bicycle-diagnostic-item .bicycle-diagnostic-alert { color: #087d47; font-weight: 700; }
@media (max-width: 640px) { .bicycle-diagnostic-item { grid-template-columns: 84px minmax(0, 1fr); } .bicycle-diagnostic-item img { width: 84px; height: 58px; } }
</style>
