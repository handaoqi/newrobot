<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Activity, Bluetooth, Leaf, Link2, RefreshCw, Save, Search, Unplug, Zap } from '@lucide/vue'
import { cacheRobotImuSettings, refreshRobotImuCapabilities, refreshRobotLidarCapabilities, saveRobotLidarSettings } from '../services/api'

import { fetchMapSummaries, fetchRobotCommand, fetchRobotDetail, fetchRobots, fetchRobotSessions, fetchRobotStatus, fetchRoutes, fetchTaskExecution, refreshRobotCameraCapabilities, refreshRobotRealsenseCapabilities, saveRobotCameraSettings, saveRobotRealsenseSettings, sendRobotCommand, startRobotChargingDock } from '../services/api'
import ToggleSwitch from '../components/ToggleSwitch.vue'
import RobotGeoLocation from '../components/RobotGeoLocation.vue'
import { resolveChargingStatus } from '../utils/chargingStatus.js'
import { waitForWorkMode } from '../services/workModeControl.js'

const router = useRouter()
const robots = ref([])
const selectedRobot = ref(null)
const liveStatus = ref(null)
const sessions = ref([])
const commandBusy = ref('')
const commandMessage = ref('')
const chargeCommandMessage = ref('')
const modeAlignMessage = ref('')
const chargeFeedbackMode = ref(null)
const modeFeedbackMode = ref(null)
const speaker3588Volume = ref(100)
const speakerNxVolume = ref(50)
const speakerBluetoothVolume = ref(100)
const speakerVolumeControls = {
  speaker_3588: speaker3588Volume,
  speaker_nx: speakerNxVolume,
  speaker_3588_bluetooth: speakerBluetoothVolume,
}
const defaultSpeakerVolumes = { speaker_3588: 100, speaker_nx: 50, speaker_3588_bluetooth: 100 }
const savedSpeakerVolumes = ref({ ...defaultSpeakerVolumes })
const volumeSaving = ref(false)
const selectedBluetoothAddress = ref('')
const bluetoothScanDevices = ref([])
const bluetoothBusy = ref('')
const bluetoothFeedback = ref('')
const volumeFeedback = ref({ speaker_3588: '', speaker_nx: '', speaker_3588_bluetooth: '' })
const refreshing = ref(false)
const refreshingRobotId = ref(null)
const chargeTogglePending = ref(false)
const modeAlignPending = ref(false)
const modeTogglePending = ref(false)
let controlVersion = 0
const dockDialogOpen = ref(false)
const dockRobot = ref(null)
const dockMaps = ref([])
const dockRoutes = ref([])
const dockMapId = ref('')
const dockRouteId = ref('')
const dockSubmitting = ref(false)
const dockMessage = ref('')
const dockExecution = ref(null)
const dockRunning = ref(false)
const batterySamples = ref([])
const chargeStatusNow = ref(Date.now())
let chargeRefreshTimer = null
let dockProgressTimer = null
const volumeRequestVersions = { speaker_3588: 0, speaker_nx: 0, speaker_3588_bluetooth: 0 }
let volumeSaveVersion = 0
let bluetoothRequestVersion = 0

const CAMERA_SETTINGS_DEFAULTS = { enabled: true, source_rtsp: '', width: 0, height: 0, fps: 0, model: '' }
const REALSENSE_SETTINGS_DEFAULTS = { enabled: true, depth: true, color: true, infra: true, aligned_depth: true, pointcloud: true, width: 0, height: 0, fps: 0, emitter: true, model: '', parameters: {} }
const cameraSettings = ref({ ...CAMERA_SETTINGS_DEFAULTS })
const realsenseSettings = ref({ ...REALSENSE_SETTINGS_DEFAULTS })
const cameraFeedback = ref('')
const realsenseFeedback = ref('')
const cameraSaving = ref(false)
const realsenseSaving = ref(false)
const realsenseQuerying = ref(false)
const lidarSettings = ref({ parameters: {} })
const lidarSaving = ref(false)
const lidarQuerying = ref(false)
const lidarFeedback = ref('')
const bodyImuSettings = ref({ capabilities: {} })
const bodyImuQuerying = ref(false)
const bodyImuFeedback = ref('')
const bodyImuRows = computed(() => [
  { id: 'icm42688p', model: 'ICM-42688-P', ...(bodyImuSettings.value.capabilities?.icm42688p || {}) },
  { id: 'bmi088', model: 'BMI088', ...(bodyImuSettings.value.capabilities?.bmi088 || {}) },
])
const lidarCapabilities = computed(() => lidarSettings.value.capabilities || {})
const realsenseImu = computed(() => realsenseCapabilities.value.imu || {})
const imuParameters = ['enable_accel', 'enable_gyro', 'accel_fps', 'gyro_fps', 'unite_imu_method', 'linear_accel_cov', 'angular_velocity_cov', 'hold_back_imu_for_frames']

function normalizeSettings(defaults, value) {
  const settings = { ...defaults, ...(value && typeof value === 'object' ? value : {}) }
  if (defaults.parameters) settings.parameters = { ...(settings.parameters || {}) }
  const current = settings.capabilities?.current
  if (current) {
    if (!settings.width || !settings.height) {
      settings.width = current.width || 0
      settings.height = current.height || 0
    }
    if (!settings.fps) settings.fps = current.fps || 0
  }
  return settings
}

const status = computed(() => liveStatus.value?.status || null)
const power = computed(() => status.value?.power || null)
const network = computed(() => status.value?.network || null)
const audio = computed(() => status.value?.audio || null)
const bluetooth = computed(() => audio.value?.bluetooth_3588 || {})
const bluetoothSpeaker = computed(() => audio.value?.speaker_3588_bluetooth || {})
const changedSpeakerTargets = computed(() => Object.keys(speakerVolumeControls).filter(target => (
  speakerVolumeControls[target].value !== savedSpeakerVolumes.value[target]
)))
const volumeSaveDisabled = computed(() => (
  volumeSaving.value || Boolean(commandBusy.value) || Boolean(bluetoothBusy.value)
  || !changedSpeakerTargets.value.length
  || changedSpeakerTargets.value.some(target => !audio.value?.[target]?.online)
))
const bluetoothDevices = computed(() => {
  const devices = new Map()
  for (const device of [...bluetoothScanDevices.value, ...(bluetooth.value.devices || [])]) {
    devices.set(device.address, device)
  }
  return [...devices.values()]
})
watch(bluetooth, value => {
  if (!selectedBluetoothAddress.value) selectedBluetoothAddress.value = value.selected_address || ''
})
watch(audio, syncSpeakerVolumes)
const powerMode = computed(() => status.value?.power_mode || null)
const navigation = computed(() => status.value?.navigation || null)
const sensors = computed(() => status.value?.sensors || {})
const chargeControlMode = computed(() => (
  power.value?.charging || (power.value?.charger_controller_mode === 'legacy' && power.value?.charging_requested) || powerMode.value?.auto_charge_enabled
    || ['waiting_for_dock', 'starting_charge', 'waiting_current', 'charging', 'thermal_protection', 'stopping_charge'].includes(powerMode.value?.charge_stage)
    ? 'stop' : 'start'
))
const powerControlPending = computed(() => (
  Boolean(commandBusy.value) || chargeTogglePending.value || modeAlignPending.value || modeTogglePending.value
  || ['entering', 'restoring'].includes(powerMode.value?.transition_state)
))
const motionControlService = computed(() => {
  const services = powerMode.value?.services || {}
  const motion = services.controller_egg_motion_control
  const task = services.controller_egg_dog_task
  if (!motion && !task) return null
  return {
    available: Boolean(motion?.available && task?.available),
    active: Boolean(motion?.active && task?.active),
    expected_active: Boolean(motion?.expected_active && task?.expected_active),
  }
})
const motionControlText = computed(() => {
  if (!motionControlService.value?.available) return '状态未知'
  return motionControlService.value.active ? '已启动' : '已停止'
})
const chargeStageText = computed(() => ({
  idle: '未请求充电',
  waiting_for_dock: '正在检测充电桩接触',
  starting_charge: '接触已确认，正在启动充电',
  waiting_current: '等待充电电流',
  charging: '正在充电',
  thermal_protection: '温度保护',
  stopping_charge: '正在断开充电',
  error: '充电流程异常',
})[powerMode.value?.charge_stage] || '状态未知')
const activeTask = computed(() => (
  selectedRobot.value?.tasks?.find((task) => (
    ['dispatching', 'accepted', 'running', 'pausing', 'paused', 'resuming'].includes(task.latest_execution?.state)
  )) || null
))
const availableDockRoutes = computed(() => dockRoutes.value.filter((route) => (
  String(route.map_data) === String(dockMapId.value) && (route.waypoints || []).length === 2
)))

const batteryText = computed(() => (
  power.value?.available && power.value?.percent != null ? `${power.value.percent}%` : '未知'
))

const batteryEnergyText = computed(() => {
  if (!power.value?.available) return '剩余电量未知'
  const reported = Number(power.value?.remaining_energy_wh)
  const percent = Number(power.value?.percent)
  const remainingWh = Number.isFinite(reported)
    ? reported
    : (Number.isFinite(percent) && Number.isFinite(Number(power.value?.rated_capacity_wh))
      ? Number(power.value.rated_capacity_wh) * Math.max(0, Math.min(100, percent)) / 100
      : null)
  return Number.isFinite(remainingWh) ? '约 ' + remainingWh.toFixed(1) + ' Wh' : '剩余电量未知'
})

const chargeStatus = computed(() => resolveChargingStatus(liveStatus.value, chargeStatusNow.value))
const chargeText = computed(() => chargeStatus.value.text)

watch(chargeCommandMessage, message => {
  chargeFeedbackMode.value = message ? powerMode.value : null
}, { flush: 'sync' })
watch(modeAlignMessage, message => {
  modeFeedbackMode.value = message ? powerMode.value : null
}, { flush: 'sync' })

function powerControlProgressed(previous, current) {
  if (!previous || !current) return false
  const previousTime = Date.parse(previous.updated_at || '')
  const currentTime = Date.parse(current.updated_at || '')
  if (Number.isFinite(previousTime) && Number.isFinite(currentTime) && currentTime < previousTime) return false
  return ['mode', 'transition_state', 'charge_stage', 'charge_stage_detail', 'last_error', 'auto_charge_enabled', 'normal_restore_pending']
    .some(key => previous[key] !== current[key])
}

// Retire request feedback only after fresh telemetry reports a different state.
watch([powerMode, () => chargeStatus.value.available, chargeFeedbackMode, modeFeedbackMode,
  chargeTogglePending, modeTogglePending, modeAlignPending], ([current, available]) => {
  if (!available || !current) return
  const fault = current.last_error || (current.charge_stage === 'error' ? current.charge_stage_detail : '')
  const recovered = current.transition_state === 'ready' && current.charge_stage !== 'error' && !current.normal_restore_pending
  if (!fault && !recovered) return
  for (const [message, baseline, pending] of [
    [chargeCommandMessage, chargeFeedbackMode, chargeTogglePending.value],
    [modeAlignMessage, modeFeedbackMode, modeTogglePending.value || modeAlignPending.value],
  ]) {
    if (!pending && message.value && powerControlProgressed(baseline.value, current)) {
      message.value = fault || ''
    }
  }
})

const chargingEtaText = computed(() => {
  if (!power.value?.charging || power.value?.thermal_protection) return ''
  const percent = Number(power.value?.percent)
  if (!Number.isFinite(percent)) return '预计时间未知'
  if (percent > 95) return '已达到停充阈值'
  const samples = batterySamples.value
  if (samples.length < 2) return '充电速率采集中'
  const first = samples[0]
  const latest = samples[samples.length - 1]
  const elapsedMinutes = (latest.timestamp - first.timestamp) / 60000
  const growth = latest.percent - first.percent
  if (elapsedMinutes < 1 || growth <= 0) return '充电速率采集中'
  const growthPerMinute = growth / elapsedMinutes
  const remainingMinutes = Math.ceil((96 - percent) / growthPerMinute)
  return `预计 ${Math.max(1, remainingMinutes)} 分钟到 95% 以上（+${growthPerMinute.toFixed(2)}%/分钟）`
})

const chargingEtaShortText = computed(() => chargingEtaText.value.replace(/\s*（.*$/, ''))
const chargingDetailText = computed(() => (
  power.value?.charging && !power.value?.thermal_protection
    ? `充电状态 · ${chargingEtaShortText.value}`
    : '充电状态'
))

const batteryCurrentText = computed(() => {
  const current = Number(power.value?.current_a)
  if (!Number.isFinite(current)) {
    return power.value?.thermal_protection ? '充电已暂停 · BMS 未上报电流' : 'BMS 未上报电流'
  }
  if (power.value?.thermal_protection) return `保护中 · ${Math.abs(current).toFixed(2)} A`
  if (current > 0.05) return `充电 ${current.toFixed(2)} A`
  if (current < -0.05) return `放电 ${Math.abs(current).toFixed(2)} A`
  return '电流 0.00 A'
})

const powerModeText = computed(() => {
  if (powerMode.value?.mode === 'cooling_standby') return '省电待机'
  if (powerMode.value?.mode === 'normal') return '正常工作'
  return '状态未知'
})

const powerModeStateText = computed(() => ({
  entering: '正在进入省电待机',
  restoring: '正在恢复所有服务',
  ready: '模式切换完成',
  error: '模式切换异常',
})[powerMode.value?.transition_state] || '等待设备上报')

const chargingParametersText = computed(() => {
  const overheat = power.value?.charging_overheat_threshold_c
  const full = power.value?.full_battery_percent
  const low = power.value?.low_battery_start_percent
  return `温度保护 ${overheat != null ? `${overheat} °C` : '未知'} · 目标 ${full != null ? `${full}%` : '未知'} · 自动开始 ${low != null ? `${low}%` : '未知'}`
})

const modeServices = computed(() => Object.entries(powerMode.value?.services || {}).map(([key, service]) => ({
  key,
  ...service,
  currentText: service.active ? '运行' : '停止',
  expectedText: service.expected_active ? '应运行' : '应停止',
})))

const modeServicesMatched = computed(() => (
  modeServices.value.length > 0 && modeServices.value.every((service) => service.matches_mode)
))

const speakerTotalVolume = computed(() => (
  Number(speaker3588Volume.value || 0) + Number(speakerNxVolume.value || 0)
))

const signalText = computed(() => (
  network.value?.available && network.value?.signal_percent != null
    ? `${network.value.signal_percent}%`
    : '未知'
))

const networkTypeText = computed(() => (
  network.value?.available ? (network.value.type || '蜂窝网络') : '未知'
))

const statusSampleTime = computed(() => {
  const value = status.value?.sampled_at
  if (!value) return '暂无实时数据'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return `更新于 ${date.toLocaleTimeString('zh-CN', { hour12: false })}`
})

function recordBatterySample(powerSnapshot, sampledAt) {
  const percent = Number(powerSnapshot?.percent)
  if (!powerSnapshot?.available || !powerSnapshot?.charging || !Number.isFinite(percent)) {
    if (!powerSnapshot?.charging) batterySamples.value = []
    return
  }
  const timestamp = new Date(sampledAt || Date.now()).getTime()
  if (!Number.isFinite(timestamp)) return
  const samples = batterySamples.value.filter((sample) => sample.timestamp < timestamp)
  samples.push({ timestamp, percent })
  const cutoff = timestamp - 15 * 60 * 1000
  batterySamples.value = samples.filter((sample) => sample.timestamp >= cutoff)
}

async function chooseRobot(robotId) {
  controlVersion += 1
  bluetoothRequestVersion += 1
  bluetoothBusy.value = bluetoothFeedback.value = ''
  selectedBluetoothAddress.value = ''
  bluetoothScanDevices.value = []
  if (String(selectedRobot.value?.id || '') !== String(robotId || '')) {
    volumeSaveVersion += 1
    volumeSaving.value = false
    savedSpeakerVolumes.value = { ...defaultSpeakerVolumes }
    for (const target of Object.keys(volumeRequestVersions)) {
      volumeRequestVersions[target] += 1
      volumeFeedback.value[target] = ''
      speakerVolumeControls[target].value = defaultSpeakerVolumes[target]
    }
  }
  chargeTogglePending.value = modeAlignPending.value = modeTogglePending.value = false
  chargeCommandMessage.value = modeAlignMessage.value = ''
  if (String(selectedRobot.value?.id || '') !== String(robotId || '')) batterySamples.value = []
  selectedRobot.value = await fetchRobotDetail(robotId)
  cameraSettings.value = normalizeSettings(CAMERA_SETTINGS_DEFAULTS, selectedRobot.value?.camera_settings)
  realsenseSettings.value = normalizeSettings(REALSENSE_SETTINGS_DEFAULTS, selectedRobot.value?.realsense_settings)
  lidarSettings.value = normalizeSettings({ parameters: {} }, selectedRobot.value?.lidar_settings)
  bodyImuSettings.value = selectedRobot.value?.imu_settings || { capabilities: {} }
  bodyImuFeedback.value = ''
  realsenseFeedback.value = ''
  lidarFeedback.value = ''
  ;[liveStatus.value, sessions.value] = await Promise.all([
    fetchRobotStatus(robotId),
    fetchRobotSessions(robotId),
  ])
  recordBatterySample(liveStatus.value?.status?.power, liveStatus.value?.status?.sampled_at)
  const liveAudio = liveStatus.value?.status?.audio
  syncSpeakerVolumes(liveAudio)
  selectedBluetoothAddress.value = liveAudio?.bluetooth_3588?.selected_address || ''
}

async function refreshRobotCard(robotId) {
  if (!robotId || refreshingRobotId.value) return
  refreshingRobotId.value = robotId
  try {
    const detail = await fetchRobotDetail(robotId)
    const index = robots.value.findIndex((robot) => robot.id === robotId)
    if (index >= 0) robots.value[index] = { ...robots.value[index], ...detail }
    if (selectedRobot.value?.id === robotId) {
      selectedRobot.value = detail
      ;[liveStatus.value, sessions.value] = await Promise.all([
        fetchRobotStatus(robotId),
        fetchRobotSessions(robotId),
      ])
      recordBatterySample(liveStatus.value?.status?.power, liveStatus.value?.status?.sampled_at)
    }
  } finally {
    refreshingRobotId.value = null
  }
}

async function refreshChargeStatus() {
  chargeStatusNow.value = Date.now()
  const robotId = selectedRobot.value?.id
  if (!robotId) return
  try {
    const latest = await fetchRobotStatus(robotId)
    if (selectedRobot.value?.id !== robotId || !latest?.status) return null
    liveStatus.value = {
      ...(liveStatus.value || {}),
      connection_status: latest.connection_status,
      status: {
        ...(liveStatus.value?.status || {}),
        sampled_at: latest.status.sampled_at,
        received_at: latest.status.received_at,
        power: latest.status.power,
        power_mode: latest.status.power_mode,
        network: latest.status.network,
        geo_location: latest.status.geo_location,
      },
    }
    recordBatterySample(latest.status.power, latest.status.sampled_at)
    return { power: latest.status.power, powerMode: latest.status.power_mode }
  } catch (_error) {
    // Keep the last valid sample; the freshness timestamp exposes stale data.
    return null
  }
}

function formatTime(value) {
  if (!value) return '暂无'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

function taskStateLabel(state) {
  return ({
    dispatching: '下发中', accepted: '已接受', running: '执行中', pausing: '暂停中',
    paused: '已暂停', resuming: '恢复中', succeeded: '已完成', failed: '失败',
    cancelled: '已取消', timed_out: '超时',
  })[state] || state || '未执行'
}

async function sendManagementCommand(action, payload = {}) {
  if (!selectedRobot.value?.id || commandBusy.value) return
  commandBusy.value = action
  commandMessage.value = ''
  try {
    await sendRobotCommand(selectedRobot.value.id, { action, payload })
    commandMessage.value = '命令已下发，等待设备状态更新'
    return true
  } catch (error) {
    commandMessage.value = error.message || '命令执行失败'
    return false
  } finally {
    commandBusy.value = ''
  }
}

async function toggleChargeControl() {
  if (powerControlPending.value) return
  const version = controlVersion
  const robotId = selectedRobot.value?.id
  if (!robotId) return
  const action = chargeControlMode.value === 'start' ? 'charge_start' : 'charge_stop'
  const expectedChargeRequested = action === 'charge_start'
  const initialMode = powerMode.value
  chargeTogglePending.value = true
  chargeCommandMessage.value = ''
  modeAlignMessage.value = ''
  try {
    const command = await sendRobotCommand(robotId, { action, payload: {} })
    if (version !== controlVersion) return
    chargeCommandMessage.value = action === 'charge_start'
      ? '正在上报充电准备状态并检查蓝牙、极片和正负极'
      : '正在断开充电，保持当前工作模式'
    const latest = await waitForWorkMode({
      initialCommand: command,
      fetchCommand: id => fetchRobotCommand(robotId, id),
      fetchStatus: refreshChargeStatus,
      expectedMode: initialMode?.mode,
      expectedChargeRequested,
      isCurrent: () => version === controlVersion,
    })
    if (latest) chargeCommandMessage.value = action === 'charge_stop'
      ? '充电已断开，工作模式保持不变'
      : latest.powerMode.charge_stage === 'waiting_for_dock' ? '充电请求已接受，等待充电桩接触' : '充电状态已确认'
  } catch (error) {
    if (version === controlVersion) {
      chargeCommandMessage.value = error.message || '充电控制失败'
      chargeFeedbackMode.value = initialMode
    }
  } finally {
    if (version === controlVersion) chargeTogglePending.value = false
  }
}

async function setWorkMode(expectedMode, align = false) {
  if (powerControlPending.value || !selectedRobot.value?.id) return
  const robotId = selectedRobot.value.id
  const version = controlVersion
  const initialMode = powerMode.value
  const pending = align ? modeAlignPending : modeTogglePending
  pending.value = true
  modeAlignMessage.value = expectedMode === 'normal' ? '正在恢复正常工作，保持充电状态' : '正在进入省电待机，保持充电状态'
  try {
    const command = await sendRobotCommand(robotId, { action: 'power_mode', payload: { mode: expectedMode } })
    const latest = await waitForWorkMode({
      initialCommand: command,
      fetchCommand: id => fetchRobotCommand(robotId, id),
      fetchStatus: refreshChargeStatus,
      expectedMode,
      requireServices: align,
      isCurrent: () => version === controlVersion,
    })
    if (latest) modeAlignMessage.value = expectedMode === 'normal' ? '正常工作模式已恢复' : '已进入省电待机'
  } catch (error) {
    if (version === controlVersion) {
      modeAlignMessage.value = error.message || '工作模式切换失败'
      modeFeedbackMode.value = initialMode
    }
  } finally {
    if (version === controlVersion) pending.value = false
  }
}

async function forceModeAlignment() {
  return setWorkMode(powerMode.value?.mode, true)
}

function syncSpeakerVolumes(snapshot) {
  if (volumeSaving.value) return
  for (const [target, control] of Object.entries(speakerVolumeControls)) {
    const volume = snapshot?.[target]?.volume_percent
    if (volume == null || changedSpeakerTargets.value.includes(target)) continue
    savedSpeakerVolumes.value[target] = volume
    control.value = volume
  }
}

function editSpeakerVolume(target) {
  volumeFeedback.value[target] = changedSpeakerTargets.value.includes(target) ? '未保存' : ''
}

async function saveSpeakerVolumes() {
  const robotId = selectedRobot.value?.id
  if (!robotId || volumeSaveDisabled.value) return
  const version = ++volumeSaveVersion
  const changes = changedSpeakerTargets.value.map(target => ({ target, volume: Number(speakerVolumeControls[target].value) }))
  volumeSaving.value = true
  try {
    await Promise.all(changes.map(({ target, volume }) => {
      volumeFeedback.value[target] = '音量下发中'
      return setSpeakerVolume(target, volume, ++volumeRequestVersions[target], robotId)
    }))
  } finally {
    if (version === volumeSaveVersion) volumeSaving.value = false
  }
}

async function setSpeakerVolume(target, volume, version, robotId) {
  if (!robotId || selectedRobot.value?.id !== robotId || version !== volumeRequestVersions[target]) return
  try {
    const command = await sendRobotCommand(robotId, {
      action: 'audio_volume',
      payload: { target, volume },
    })
    const terminalStates = new Set(['succeeded', 'failed', 'rejected', 'cancelled', 'timed_out', 'expired'])
    let result = command
    for (let attempt = 0; attempt < 24 && !terminalStates.has(result.status); attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 400))
      if (version !== volumeRequestVersions[target] || selectedRobot.value?.id !== robotId) return
      result = await fetchRobotCommand(robotId, command.id)
    }
    if (version !== volumeRequestVersions[target]) return
    if (result.status === 'succeeded') {
      if (target === 'speaker_3588_bluetooth') applyBluetoothStatus(result.result_payload || result.result || {})
      savedSpeakerVolumes.value[target] = volume
      volumeFeedback.value = { ...volumeFeedback.value, [target]: '音量下发成功' }
      return
    }
    throw new Error(result.error_message || result.ack_reason_message || '设备未确认音量设置')
  } catch (error) {
    if (version !== volumeRequestVersions[target]) return
    volumeFeedback.value = {
      ...volumeFeedback.value,
      [target]: `下发失败：${error.message || '未知错误'}`,
    }
  }
}

function applyBluetoothStatus(payload) {
  if (!payload.bluetooth_3588) return
  const snapshot = liveStatus.value || {}
  liveStatus.value = {
    ...snapshot,
    status: { ...(snapshot.status || {}), audio: { ...(snapshot.status?.audio || {}), ...payload } },
  }
  const devices = new Map(bluetoothScanDevices.value.map(device => [device.address, device]))
  for (const device of payload.bluetooth_3588.devices || []) devices.set(device.address, device)
  bluetoothScanDevices.value = [...devices.values()]
  if (!selectedBluetoothAddress.value) selectedBluetoothAddress.value = payload.bluetooth_3588.selected_address || ''
  syncSpeakerVolumes(payload)
}

async function controlBluetooth(operation) {
  const robotId = selectedRobot.value?.id
  if (!robotId || bluetoothBusy.value || volumeSaving.value) return
  const version = ++bluetoothRequestVersion
  bluetoothBusy.value = operation
  bluetoothFeedback.value = { status: '正在读取状态', scan: '正在扫描', connect: '正在连接', disconnect: '正在断开' }[operation]
  try {
    let command = await sendRobotCommand(robotId, {
      action: 'audio_bluetooth',
      payload: {
        operation,
        ...(['connect', 'disconnect'].includes(operation) ? {
          address: operation === 'disconnect' ? bluetoothSpeaker.value.address : selectedBluetoothAddress.value,
        } : {}),
      },
    })
    const terminal = new Set(['succeeded', 'failed', 'rejected', 'cancelled', 'timed_out', 'expired'])
    const deadline = Date.now() + 90_000
    while (!terminal.has(command.status) && Date.now() < deadline) {
      await new Promise(resolve => window.setTimeout(resolve, 600))
      if (version !== bluetoothRequestVersion || selectedRobot.value?.id !== robotId) return
      command = await fetchRobotCommand(robotId, command.id)
    }
    if (version !== bluetoothRequestVersion || selectedRobot.value?.id !== robotId) return
    if (command.status !== 'succeeded') throw new Error(command.error_message || command.ack_reason_message || '设备未确认蓝牙操作')
    applyBluetoothStatus(command.result_payload || command.result || {})
    bluetoothFeedback.value = { status: '状态已更新', scan: '扫描完成', connect: '音响已连接', disconnect: '音响已断开' }[operation]
  } catch (error) {
    if (version === bluetoothRequestVersion) bluetoothFeedback.value = `操作失败：${error.message || '未知错误'}`
  } finally {
    if (version === bluetoothRequestVersion) bluetoothBusy.value = ''
  }
}

async function saveCameraSettings() {
  const robotId = selectedRobot.value?.id
  if (!robotId || cameraSaving.value) return
  cameraSaving.value = true
  cameraFeedback.value = ''
  try {
    await saveRobotCameraSettings(robotId, cameraSettings.value)
    cameraFeedback.value = cameraSettings.value.enabled ? '已启用视频摄像头' : '已停用视频摄像头'
  } catch (error) {
    cameraFeedback.value = `保存失败：${error.message || '未知错误'}`
  } finally {
    cameraSaving.value = false
  }
}

async function saveRealsenseSettings() {
  const robotId = selectedRobot.value?.id
  if (!robotId || realsenseSaving.value) return
  realsenseSaving.value = true
  realsenseFeedback.value = ''
  try {
    const result = await saveRobotRealsenseSettings(robotId, realsenseSettings.value)
    if (result.command_id) await pollCapabilities(robotId, result.command_id)
    realsenseFeedback.value = result.dispatched === false ? '配置已保存，设备离线未下发' : 'RealSense 配置已执行'
  } catch (error) {
    realsenseFeedback.value = `保存失败：${error.message || '未知错误'}`
  } finally {
    realsenseSaving.value = false
  }
}

function openCameraView() {
  const robotId = selectedRobot.value?.id
  if (robotId) router.push(`/dashboard/camera-view/${robotId}`)
}

function openRealsenseViews() {
  const robotId = selectedRobot.value?.id
  if (robotId) router.push(`/dashboard/realsense-views/${robotId}`)
}

const DEFAULT_CAMERA_CAPABILITIES = {
  resolutions: [{ width: 1280, height: 720 }],
  fps: [30],
}
const DEFAULT_REALSENSE_CAPABILITIES = {
  resolutions: [
    { width: 256, height: 144 }, { width: 424, height: 240 }, { width: 480, height: 270 },
    { width: 640, height: 360 }, { width: 640, height: 480 }, { width: 848, height: 480 },
    { width: 1280, height: 720 }, { width: 1920, height: 1080 },
  ],
  fps: [6, 8, 10, 15, 30, 60, 90],
}

function effectiveCapabilities(settings, defaults) {
  const caps = settings.capabilities || {}
  const resolutions = [...(caps.resolutions?.length ? caps.resolutions : defaults.resolutions)]
  const fps = [...(caps.fps?.length ? caps.fps : defaults.fps)]
  const current = caps.current
  if (current?.width > 0 && current?.height > 0 && !resolutions.some(item => item.width === current.width && item.height === current.height)) {
    resolutions.push({ width: current.width, height: current.height })
  }
  if (current?.fps > 0 && !fps.includes(current.fps)) fps.push(current.fps)
  return { ...caps, resolutions, fps }
}

const cameraCapabilities = computed(() => effectiveCapabilities(cameraSettings.value, DEFAULT_CAMERA_CAPABILITIES))
const realsenseCapabilities = computed(() => {
  const settings = realsenseSettings.value
  const capabilities = effectiveCapabilities(settings, DEFAULT_REALSENSE_CAPABILITIES)
  if (!capabilities.profiles?.length) return capabilities
  const streams = [['color', 'Color'], ['depth', 'Depth'], ['infra', 'Infrared 1']]
    .filter(([key]) => settings[key]).map(([, stream]) => stream)
  if (!streams.length) return capabilities
  const common = capabilities.profiles.filter(profile => profile.stream === streams[0] && streams.every(stream =>
    capabilities.profiles.some(item => item.stream === stream && item.width === profile.width && item.height === profile.height && item.fps === profile.fps)))
  const resolutions = [...new Map(common.map(profile => [`${profile.width}x${profile.height}`, { width: profile.width, height: profile.height }])).values()]
  const rates = common.filter(profile => !settings.width || (profile.width === settings.width && profile.height === settings.height))
  return { ...capabilities, resolutions, fps: [...new Set(rates.map(profile => profile.fps))].sort((a, b) => a - b) }
})

const rtkStatus = computed(() => status.value?.raw_rtk || status.value?.sensors?.rtk || {})
const rtkQualityText = computed(() => ({
  fixed: '固定解', float: '浮点解', standalone: '单点', invalid: '无解',
}[rtkStatus.value.quality] || rtkStatus.value.quality || '未知'))
const rtkFixedText = computed(() => (rtkStatus.value.quality === 'fixed' ? '是' : '否'))
const rtkSatellitesText = computed(() => (rtkStatus.value.solution_satellites != null ? `${rtkStatus.value.solution_satellites} 颗` : '未知'))
const imuStatusText = computed(() => ({
  ok: '正常', mismatch: '不一致', body_stream_absent: '离线',
}[status.value?.imu_cross_check?.status] || '未知'))
const localizationCommand = computed(() => liveStatus.value?.localization_command || null)
const localizationInitText = computed(() => {
  const command = localizationCommand.value
  if (!command) return '暂无'
  const started = command.started_at || command.issued_at
  const finished = command.finished_at
  const time = started ? formatTime(started) : '未知'
  let duration = '—'
  if (started && finished) {
    const seconds = Math.max(0, Math.round((new Date(finished) - new Date(started)) / 1000))
    duration = `${seconds}s`
  }
  return `${time}（${duration}）`
})

function applyResolution(settings, value) {
  const [width, height] = String(value || '').split('x').map(Number)
  settings.width = width || 0
  settings.height = height || 0
}

async function pollCapabilities(robotId, commandId) {
  const terminal = new Set(['succeeded', 'failed', 'rejected', 'cancelled', 'timed_out', 'expired'])
  for (let attempt = 0; attempt < 120; attempt += 1) {
    const command = await fetchRobotCommand(robotId, commandId)
    if (terminal.has(command.status)) {
      if (command.status === 'succeeded') {
        // result_payload holds the capability dict directly
        // ({resolutions, fps}), not a nested .result envelope.
        return command.result_payload || {}
      }
      throw new Error(command.error_message || '设备命令失败')
    }
    await new Promise((resolve) => window.setTimeout(resolve, 1000))
  }
  throw new Error('能力查询超时')
}

async function refreshCameraCapabilities() {
  const robotId = selectedRobot.value?.id
  if (!robotId) return
  cameraFeedback.value = '正在查询能力…'
  try {
    const { command_id } = await refreshRobotCameraCapabilities(robotId)
    const capabilities = await pollCapabilities(robotId, command_id)
    cameraSettings.value.capabilities = capabilities
    if (capabilities.current) {
      cameraSettings.value.width = capabilities.current.width
      cameraSettings.value.height = capabilities.current.height
      cameraSettings.value.fps = capabilities.current.fps
    }
    if (capabilities.source_rtsp) cameraSettings.value.source_rtsp = capabilities.source_rtsp
    if (capabilities.sensor_model) cameraSettings.value.model = capabilities.sensor_model
    await saveRobotCameraSettings(robotId, { ...cameraSettings.value, persist_only: true })
    cameraFeedback.value = capabilities.current ? '能力已刷新' : '能力已刷新，未获取到当前配置'
  } catch (error) {
    cameraFeedback.value = `刷新失败：${error.message || '未知错误'}`
  }
}

async function refreshRealsenseCapabilities() {
  const robotId = selectedRobot.value?.id
  if (!robotId || realsenseQuerying.value) return
  realsenseQuerying.value = true
  realsenseFeedback.value = '正在查询设备与 IMU…'
  try {
    const { command_id } = await refreshRobotRealsenseCapabilities(robotId)
    const capabilities = await pollCapabilities(robotId, command_id)
    realsenseSettings.value.capabilities = capabilities
    if (capabilities.current) {
      realsenseSettings.value.width = capabilities.current.width
      realsenseSettings.value.height = capabilities.current.height
      realsenseSettings.value.fps = capabilities.current.fps
    }
    if (capabilities.model) realsenseSettings.value.model = capabilities.model
    const actual = capabilities.parameters || {}
    for (const name of imuParameters) {
      if (name in actual) realsenseSettings.value.parameters[name] = actual[name]
    }
    for (const [key, name] of Object.entries({ depth: 'enable_depth', color: 'enable_color', infra: 'enable_infra1', aligned_depth: 'align_depth.enable', pointcloud: 'pointcloud__neon_.enable' })) {
      if (name in actual) realsenseSettings.value[key] = actual[name]
    }
    if ('depth_module.emitter_enabled' in actual) realsenseSettings.value.emitter = Boolean(actual['depth_module.emitter_enabled'])
    await saveRobotRealsenseSettings(robotId, { ...realsenseSettings.value, persist_only: true })
    realsenseFeedback.value = capabilities.imu?.available === false ? '设备信息已更新；IMU 运动模块未枚举' : '设备信息已更新'
  } catch (error) {
    realsenseFeedback.value = `刷新失败：${error.message || '未知错误'}`
  } finally {
    realsenseQuerying.value = false
  }
}

async function refreshLidarCapabilities() {
  const robotId = selectedRobot.value?.id
  if (!robotId || lidarQuerying.value) return
  lidarQuerying.value = true
  lidarFeedback.value = '正在查询雷达与 IMU…'
  try {
    const { command_id } = await refreshRobotLidarCapabilities(robotId)
    const capabilities = await pollCapabilities(robotId, command_id)
    lidarSettings.value = { capabilities, parameters: Object.fromEntries(
      ['publish_freq', 'qos_reliability', 'lidar_queue_size', 'imu_queue_size']
        .filter(name => name in (capabilities.parameters || {})).map(name => [name, capabilities.parameters[name]])
    ) }
    await saveRobotLidarSettings(robotId, { ...lidarSettings.value, persist_only: true })
    lidarFeedback.value = capabilities.driver_available ? '已读取当前驱动参数' : '驱动未运行，已读取启动配置'
  } catch (error) {
    lidarFeedback.value = `查询失败：${error.message || '未知错误'}`
  } finally {
    lidarQuerying.value = false
  }
}

async function refreshBodyImuCapabilities() {
  const robotId = selectedRobot.value?.id
  if (!robotId || bodyImuQuerying.value) return
  bodyImuQuerying.value = true
  bodyImuFeedback.value = '正在读取 3588 双 IMU 信息…'
  try {
    const { command_id } = await refreshRobotImuCapabilities(robotId)
    const capabilities = await pollCapabilities(robotId, command_id)
    await cacheRobotImuSettings(robotId, capabilities)
    bodyImuSettings.value = { capabilities }
    bodyImuFeedback.value = '本体双 IMU 信息已更新'
  } catch (error) {
    bodyImuFeedback.value = `查询失败：${error.message || '未知错误'}`
  } finally {
    bodyImuQuerying.value = false
  }
}

async function saveLidarSettings() {
  const robotId = selectedRobot.value?.id
  if (!robotId || lidarSaving.value) return
  lidarSaving.value = true
  lidarFeedback.value = '正在保存雷达参数…'
  try {
    const result = await saveRobotLidarSettings(robotId, lidarSettings.value)
    const outcome = result.command_id ? await pollCapabilities(robotId, result.command_id) : null
    lidarFeedback.value = result.dispatched === false ? '配置已保存，设备离线未下发' : outcome?.pending_start ? '配置已保存，下次启动雷达生效' : '雷达参数已应用并回读确认'
  } catch (error) {
    lidarFeedback.value = `保存失败：${error.message || '未知错误'}`
  } finally {
    lidarSaving.value = false
  }
}

async function refreshRobots() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    robots.value = await fetchRobots()
    const selectedRobotId = selectedRobot.value?.id || robots.value[0]?.id
    if (selectedRobotId) {
      await chooseRobot(selectedRobotId)
    }
  } finally {
    refreshing.value = false
  }
}

async function openDockDialog(robot) {
  dockRobot.value = robot
  dockMessage.value = ''
  dockExecution.value = null
  dockRunning.value = false
  dockDialogOpen.value = true
  try {
    const [maps, routes] = await Promise.all([fetchMapSummaries(), fetchRoutes()])
    dockRoutes.value = routes.filter((route) => Number(route.robot) === Number(robot.id))
    const routeMapIds = new Set(dockRoutes.value.map((route) => Number(route.map_data)))
    dockMaps.value = maps.filter((map) => routeMapIds.has(Number(map.id)))
    dockMapId.value = String(robot.charging_config?.map_id || dockMaps.value[0]?.id || '')
    const preferredRoute = robot.charging_config?.route_id
    dockRouteId.value = availableDockRoutes.value.some((route) => Number(route.id) === Number(preferredRoute))
      ? String(preferredRoute)
      : String(availableDockRoutes.value[0]?.id || '')
  } catch (error) {
    dockMessage.value = error.message || '加载回充配置失败'
  }
}

function onDockMapChanged() {
  dockRouteId.value = String(availableDockRoutes.value[0]?.id || '')
}

async function confirmDock() {
  if (!dockRobot.value || !dockMapId.value || !dockRouteId.value || dockSubmitting.value) return
  dockSubmitting.value = true
  dockMessage.value = ''
  try {
    const result = await startRobotChargingDock(dockRobot.value.id, {
      map_id: Number(dockMapId.value),
      route_id: Number(dockRouteId.value),
    })
    dockExecution.value = result.execution
    dockRunning.value = true
    dockMessage.value = '回充任务已下发'
    await refreshRobotCard(dockRobot.value.id)
    await refreshDockProgress()
    dockProgressTimer = window.setInterval(refreshDockProgress, 2000)
  } catch (error) {
    dockMessage.value = error.message || '一键回充启动失败'
  } finally {
    dockSubmitting.value = false
  }
}

async function refreshDockProgress() {
  if (!dockRobot.value?.id || !dockExecution.value?.id) return
  try {
    dockExecution.value = await fetchTaskExecution(dockExecution.value.id)
    await refreshRobotCard(dockRobot.value.id)
    const state = dockExecution.value.state
    const stage = liveStatus.value?.status?.power_mode?.charge_stage
    if (['failed', 'cancelled', 'timed_out', 'completed'].includes(state) || ['charging', 'thermal_protection', 'error'].includes(stage)) {
      dockRunning.value = false
      window.clearInterval(dockProgressTimer)
    }
  } catch (error) { dockMessage.value = error.message || '回充状态刷新失败' }
}

function dockStepState(index) {
  const execution = dockExecution.value || {}
  const events = execution.events || []
  const types = new Set(events.map((item) => item.event_type))
  const failed = ['failed', 'cancelled', 'timed_out'].includes(execution.state) || types.has('task.docking_charge_failed')
  const waypoint = Number(execution.current_waypoint_index ?? -1)
  const stage = liveStatus.value?.status?.power_mode?.charge_stage
  if (failed && index >= 5) return 'failed'
  if (index === 0) return execution.id ? 'done' : 'waiting'
  if (index === 1) return types.has('task.started') || ['accepted', 'running', 'completed'].includes(execution.state) ? 'done' : 'waiting'
  if (index === 2) return waypoint >= 1 || execution.completed_waypoints >= 1 ? 'done' : execution.state === 'running' ? 'active' : 'waiting'
  if (index === 3) return waypoint >= 1 || execution.completed_waypoints >= 1 ? 'active' : 'waiting'
  if (index === 4) return types.has('task.docking_final_approach') ? 'done' : 'waiting'
  if (index === 5) return types.has('task.docking_contact_checking') ? 'active' : 'waiting'
  return types.has('task.docking_charge_started') || stage === 'charging' ? 'done' : stage === 'thermal_protection' || stage === 'error' ? 'failed' : 'waiting'
}

const dockSteps = [
  '回充任务已创建并下发', 'Edge Agent 已接收，导航准备完成', '正在前往第 1 点',
  '已到第 1 点，正在前往充电桩', '已进入末段微速直连', '正在检查蓝牙、极片、正负极', '已开始充电',
]

onMounted(async () => {
  await refreshRobots()
  chargeRefreshTimer = window.setInterval(refreshChargeStatus, 3000)
})

onBeforeUnmount(() => window.clearInterval(dockProgressTimer))

onBeforeUnmount(() => {
  bluetoothRequestVersion += 1
  volumeSaveVersion += 1
  for (const target of Object.keys(volumeRequestVersions)) volumeRequestVersions[target] += 1
  controlVersion += 1
  if (chargeRefreshTimer) window.clearInterval(chargeRefreshTimer)
})
</script>

<template>
  <section class="page-section">
    <div class="data-grid robot-management-grid">
      <section class="panel list-panel robot-management-list-panel">
        <div class="panel-head robot-list-head">
          <div>
            <h3>机器人</h3>
            <p>选择设备查看实时状态</p>
          </div>
        </div>
        <article
          v-for="robot in robots"
          :key="robot.id"
          class="table-card robot-table-card"
          :class="{ selected: selectedRobot?.id === robot.id }"
          @click="chooseRobot(robot.id)"
        >
          <div class="robot-card-main">
            <div class="robot-card-identity">
              <strong>{{ robot.name }}</strong>
              <span>{{ robot.code }}</span>
              <small>{{ robot.location }}</small>
            </div>
            <div class="robot-card-dock-config">
              <button
                type="button"
                class="primary-btn compact-command robot-dock-button"
                :disabled="robot.connection_status !== 'online'"
                @click.stop="openDockDialog(robot)"
              >一键回充</button>
              <span :title="robot.charging_config?.map_name || '未配置'">{{ robot.charging_config?.map_name || '未配置' }}</span>
              <span :title="robot.charging_config?.route_name || '未配置'">{{ robot.charging_config?.route_name || '未配置' }}</span>
            </div>
          </div>
          <div class="table-side robot-card-side">
            <span :class="['robot-status', robot.status]">{{ robot.status_label }}</span>
            <small>{{ selectedRobot?.id === robot.id ? batteryText : `${robot.battery_level}%` }}</small>
            <button
              type="button"
              class="robot-card-refresh"
              :class="{ active: refreshingRobotId === robot.id }"
              :disabled="Boolean(refreshingRobotId)"
              title="刷新该机器人"
              aria-label="刷新该机器人"
              @click.stop="refreshRobotCard(robot.id)"
            >↻</button>
          </div>
        </article>
      </section>

      <section class="panel detail-panel" v-if="selectedRobot">
        <div class="panel-head">
          <div>
            <h3>{{ selectedRobot.name }}</h3>
            <p>{{ selectedRobot.code }} / {{ selectedRobot.area }}</p>
          </div>
          <span class="panel-badge">{{ selectedRobot.mode_label }}</span>
        </div>

        <div class="metrics-grid">
          <div class="metric-card battery-metric-card" :class="{ 'metric-card-active': power?.charging }">
            <div class="battery-metric-copy">
              <strong>{{ batteryText }}</strong>
              <span>电池电量</span>
              <small v-if="power?.available">
                {{ batteryEnergyText }} · {{ power.voltage_v != null ? power.voltage_v + ' V' : '电压未知' }}
              </small>
            </div>
            <div class="battery-charge-actions">
              <button
                type="button"
                :class="[chargeControlMode === 'start' ? 'primary-btn' : 'ghost-btn', 'compact-command', { 'danger-command': chargeControlMode === 'stop' }]"
                :disabled="powerControlPending || !power?.available"
                @click="toggleChargeControl"
              ><Zap v-if="chargeControlMode === 'start'" :size="16" aria-hidden="true" /><Unplug v-else :size="16" aria-hidden="true" />{{ chargeTogglePending ? '状态刷新中' : chargeControlMode === 'start' ? '开始充电' : '断开充电' }}</button>
              <small v-if="chargeCommandMessage" class="charge-command-feedback">
                {{ chargeCommandMessage }}
              </small>
            </div>
          </div>
          <div class="metric-card" :class="{ 'metric-card-warning': power?.thermal_protection }">
            <strong>{{ chargeText }}</strong>
            <span>{{ chargingDetailText }}</span>
            <small v-if="power?.available">
              {{ batteryCurrentText }} · 电池 {{ power.temperature_c != null ? `${power.temperature_c} °C` : '温度未知' }}
            </small>
            <small>{{ chargingParametersText }}</small>
          </div>
          <div class="metric-card">
            <strong>{{ networkTypeText }}</strong>
            <span>网络制式</span>
            <small>{{ network?.modem || '通信模组未知' }}</small>
          </div>
          <div class="metric-card">
            <strong>{{ signalText }}</strong>
            <span>网络信号</span>
            <small>{{ network?.csq != null ? `CSQ ${network.csq}/31` : '信号数据未知' }}</small>
          </div>
          <div class="metric-card">
            <strong>{{ speakerTotalVolume }}%</strong>
            <span>扬声器总音量</span>
            <small>3588 {{ speaker3588Volume }}% + NX {{ speakerNxVolume }}%</small>
          </div>
          <div class="metric-card">
            <strong>{{ selectedRobot.firmware_version }}</strong>
            <span>固件版本</span>
          </div>
          <div class="metric-card battery-metric-card work-mode-metric-card" :class="{ 'metric-card-active': powerMode?.mode === 'cooling_standby', 'metric-card-warning': powerMode?.transition_state === 'error' }">
            <div class="battery-metric-copy">
              <strong>{{ powerModeText }}</strong>
              <span>工作模式</span>
              <small class="work-mode-feedback" role="status">{{ modeAlignMessage || powerModeStateText }}</small>
            </div>
            <div class="battery-charge-actions">
              <div class="work-mode-segments" role="group" aria-label="工作模式">
                <button v-for="option in [{ mode: 'normal', label: '正常工作' }, { mode: 'cooling_standby', label: '省电待机' }]"
                  :key="option.mode" type="button" :aria-pressed="powerMode?.mode === option.mode"
                  :disabled="powerControlPending || powerMode?.mode === option.mode || liveStatus?.connection_status !== 'online'"
                  @click="setWorkMode(option.mode)"
                ><Activity v-if="option.mode === 'normal'" :size="15" aria-hidden="true" /><Leaf v-else :size="15" aria-hidden="true" />{{ option.label }}</button>
              </div>
            </div>
          </div>
        </div>

        <p class="telemetry-freshness" :class="{ stale: !power?.available || !network?.available }">
          {{ statusSampleTime }} · 数据源：机器狗实时遥测
        </p>

        <RobotGeoLocation :key="selectedRobot.id" :robot-id="selectedRobot.id" :location="status?.geo_location" :connection-status="liveStatus?.connection_status" />

          <div class="detail-card management-control-card charge-state-panel">
          <div class="detail-card-head">
            <strong>充电与充电桩</strong>
            <span :class="['state-chip', { ok: chargeStatus.charging, warning: chargeStatus.thermalProtection }]">{{ chargeStatus.summaryText }}</span>
          </div>
          <div class="status-facts charging-state-facts">
            <span>实际充电 <b>{{ chargeText }}</b></span>
            <span>桩端通信 <b>{{ chargeStatus.communicationText }}</b></span>
            <span>停靠接触 <b>{{ chargeStatus.dockText }}</b></span>
            <span>充电控制器 <b>{{ chargeStatus.controllerText }}</b></span>
            <span>控制模式 <b :class="{ 'controller-mismatch': chargeStatus.controllerMatches === false }">{{ chargeStatus.modeText }}</b></span>
            <span>目标控制器 <b>{{ chargeStatus.expectedModeText }}</b></span>
            <span>充电授权 <b>{{ chargeStatus.authorizationText }}</b></span>
            <span class="charging-wide">停靠反馈 <b>{{ chargeStatus.feedbackText }}</b></span>
            <span>蓝牙 <b>{{ chargeStatus.bluetoothText }}</b></span>
            <span :title="power?.charge_pin == null ? '' : `charge_pin=${power.charge_pin}`">极片检测 <b>{{ chargeStatus.chargePinText }}</b></span>
            <span :title="power?.negative_contact == null ? '' : `cmin_status=${power.negative_contact}`">负极检测 <b>{{ chargeStatus.negativeContactText }}</b></span>
            <span :title="power?.positive_contact == null ? '' : `cplus_status=${power.positive_contact}`">正极检测 <b>{{ chargeStatus.positiveContactText }}</b></span>
            <span>电池电流 <b>{{ power?.available && power.current_a != null ? `${power.current_a} A` : '未知' }}</b></span>
            <span>电池温度 <b>{{ power?.temperature_c != null ? `${power.temperature_c} °C` : '未知' }}</b></span>
            <span>温度保护 <b>{{ power?.thermal_protection ? `已触发（阈值 ${power.charging_overheat_threshold_c ?? '未知'} °C）` : `未触发（阈值 ${power?.charging_overheat_threshold_c != null ? `${power.charging_overheat_threshold_c} °C` : '未知'}）` }}</b></span>
            <span>BMS 状态码 <b>{{ power?.error_code ?? '未知' }}</b></span>
            <span>工作模式 <b>{{ powerModeText }}</b></span>
            <span>模式状态 <b>{{ powerModeStateText }}</b></span>
            <span>3588 运控 <b>{{ motionControlText }}（{{ motionControlService?.expected_active ? '应启动' : '应停止' }}）</b></span>
            <span>充电流程 <b>{{ chargeStageText }}</b></span>
            <span v-if="powerMode?.charge_stage_detail" class="charging-wide">充电条件 <b>{{ powerMode.charge_stage_detail }}</b></span>
            <span>充电管理 <b>{{ powerMode?.auto_charge_enabled ? '已启用' : '未启用' }}</b></span>
            <span v-if="powerMode?.last_warning">模式告警 <b>{{ powerMode.last_warning }}</b></span>
          </div>
          <div class="service-state-head">
            <b>{{ powerModeText }}模式服务</b>
            <div class="service-state-actions">
              <span :class="['state-chip', { ok: modeServicesMatched, warning: modeServices.length && !modeServicesMatched }]">
                {{ !modeServices.length ? '等待上报' : modeServicesMatched ? '全部符合' : '存在不一致' }}
              </span>
              <button
                type="button"
                class="primary-btn compact-command service-align-button"
                :disabled="powerControlPending || !['cooling_standby', 'normal'].includes(powerMode?.mode)"
                @click="forceModeAlignment"
              >{{ modeAlignPending ? '状态对齐中' : '强制对齐' }}</button>
            </div>
          </div>
          <div v-if="modeServices.length" class="service-state-list">
            <div v-for="service in modeServices" :key="service.key" :class="['service-state-row', { mismatch: !service.matches_mode }]">
              <strong>{{ service.name }}</strong>
              <span>{{ service.currentText }}</span>
              <small>{{ service.expectedText }}</small>
              <b>{{ service.matches_mode ? '一致' : '不一致' }}</b>
            </div>
          </div>
          <p v-else class="service-state-empty">等待服务状态</p>
        </div>

        <div class="detail-card management-control-card speaker-volume-settings" data-testid="speaker-volume-settings">
          <div class="detail-card-head">
            <strong>扬声器音量</strong>
            <button type="button" class="primary-btn compact-command icon-command volume-save-button" aria-label="保存扬声器音量" title="保存扬声器音量" :disabled="volumeSaveDisabled" @click="saveSpeakerVolumes"><Save :size="16" aria-hidden="true" />{{ volumeSaving ? '保存中' : '保存' }}</button>
          </div>
          <label class="volume-control">
            <span><b>3588 告警音响</b><small>{{ audio?.speaker_3588?.online ? '在线' : '离线' }}</small></span>
            <input
              v-model.number="speaker3588Volume"
              type="range"
              min="0"
              max="100"
              aria-label="3588 告警音响音量"
              :disabled="volumeSaving || Boolean(commandBusy) || !audio?.speaker_3588?.online"
              @input="editSpeakerVolume('speaker_3588')"
            >
            <span class="volume-result">
              <output>{{ speaker3588Volume }}%</output>
              <small :class="{ success: volumeFeedback.speaker_3588 === '音量下发成功', error: volumeFeedback.speaker_3588.startsWith('下发失败') }">
                {{ volumeFeedback.speaker_3588 }}
              </small>
            </span>
          </label>
          <label class="volume-control">
            <span><b>NX 扬声器</b><small>{{ audio?.speaker_nx?.online ? '在线' : '离线' }}</small></span>
            <input
              v-model.number="speakerNxVolume"
              type="range"
              min="0"
              max="100"
              aria-label="NX 扬声器音量"
              :disabled="volumeSaving || Boolean(commandBusy) || !audio?.speaker_nx?.online"
              @input="editSpeakerVolume('speaker_nx')"
            >
            <span class="volume-result">
              <output>{{ speakerNxVolume }}%</output>
              <small :class="{ success: volumeFeedback.speaker_nx === '音量下发成功', error: volumeFeedback.speaker_nx.startsWith('下发失败') }">
                {{ volumeFeedback.speaker_nx }}
              </small>
            </span>
          </label>
          <label class="volume-control">
            <span><b>3588 蓝牙扬声器</b><small>{{ bluetoothSpeaker.online ? bluetoothSpeaker.device : '未连接' }}</small></span>
            <input
              v-model.number="speakerBluetoothVolume"
              type="range"
              min="0"
              max="100"
              aria-label="3588 蓝牙扬声器音量"
              :disabled="volumeSaving || Boolean(commandBusy) || Boolean(bluetoothBusy) || !bluetoothSpeaker.online"
              @input="editSpeakerVolume('speaker_3588_bluetooth')"
            >
            <span class="volume-result">
              <output>{{ speakerBluetoothVolume }}%</output>
              <small :class="{ success: volumeFeedback.speaker_3588_bluetooth === '音量下发成功', error: volumeFeedback.speaker_3588_bluetooth.startsWith('下发失败') }">
                {{ volumeFeedback.speaker_3588_bluetooth }}
              </small>
            </span>
          </label>
        </div>

        <div class="detail-card management-control-card bluetooth-control">
          <div class="bluetooth-heading">
            <strong><Bluetooth :size="16" aria-hidden="true" />3588 蓝牙音响</strong>
            <span class="state-chip" :class="{ ok: bluetoothSpeaker.online }">{{ bluetoothSpeaker.online ? '已连接' : bluetooth.available ? '未连接' : '未就绪' }}</span>
            <button type="button" class="bluetooth-icon-button" title="刷新蓝牙状态" aria-label="刷新蓝牙状态" :disabled="volumeSaving || Boolean(bluetoothBusy)" @click="controlBluetooth('status')"><RefreshCw :size="16" /></button>
          </div>
          <div class="bluetooth-toolbar">
            <select v-model="selectedBluetoothAddress" aria-label="3588 蓝牙音响设备" :disabled="volumeSaving || Boolean(bluetoothBusy)">
              <option value="">选择蓝牙音响</option>
              <option v-for="device in bluetoothDevices" :key="device.address" :value="device.address">{{ device.name }} · {{ device.address }}{{ device.connected ? ' · 已连接' : '' }}</option>
            </select>
            <button type="button" class="bluetooth-icon-button" title="扫描蓝牙音响" aria-label="扫描蓝牙音响" :disabled="volumeSaving || Boolean(bluetoothBusy)" @click="controlBluetooth('scan')"><Search :size="16" /></button>
            <button type="button" class="primary-btn compact-command bluetooth-connect" :disabled="volumeSaving || Boolean(bluetoothBusy) || !selectedBluetoothAddress" @click="controlBluetooth('connect')"><Link2 :size="16" />{{ bluetoothBusy === 'connect' ? '连接中' : '连接' }}</button>
            <button type="button" class="bluetooth-icon-button" title="断开蓝牙音响" aria-label="断开蓝牙音响" :disabled="volumeSaving || Boolean(bluetoothBusy) || !bluetoothSpeaker.online" @click="controlBluetooth('disconnect')"><Unplug :size="16" /></button>
          </div>
          <p v-if="bluetoothFeedback" class="command-feedback" :class="{ error: bluetoothFeedback.startsWith('操作失败') }" role="status">{{ bluetoothFeedback }}</p>
        </div>

        <p v-if="commandMessage" class="command-feedback">{{ commandMessage }}</p>

        <div class="detail-card">
          <strong>当前执行任务</strong>
          <div class="status-facts task-facts">
            <span>任务 <b>{{ activeTask?.name || '暂无执行中的任务' }}</b></span>
            <span>路线 <b>{{ activeTask?.route_name_display || '暂无' }}</b></span>
            <span>执行状态 <b>{{ taskStateLabel(activeTask?.latest_execution?.state) }}</b></span>
            <span>完成率 <b>{{ activeTask?.completion_rate ?? 0 }}%</b></span>
          </div>
        </div>

        <div class="detail-card">
          <strong>Edge Agent 状态</strong>
          <div class="status-facts">
            <span>云端连接 <b>{{ liveStatus?.connection_status || 'unknown' }}</b></span>
            <span>Agent 版本 <b>{{ selectedRobot.agent_version || '未知' }}</b></span>
            <span>控制模式 <b>{{ status?.control_mode || 'unknown' }}</b></span>
            <span>当前会话 <b>{{ sessions.length }}</b></span>
            <span>最后上报 <b>{{ formatTime(status?.received_at) }}</b></span>
            <span>ROS <b>{{ status?.ros_ready ? 'ready' : 'not ready' }}</b></span>
          </div>
        </div>

        <div class="detail-card">
          <strong>定位、导航与避障</strong>
          <div class="status-facts">
            <span>定位 <b>{{ status?.localization_status || 'unknown' }}</b></span>
            <span>NDT <b>{{ status?.localization_quality?.has_converged ? '已收敛' : '未收敛' }}</b></span>
            <span>Nav2 <b>{{ status?.nav_ready ? 'ready' : 'not ready' }}</b></span>
            <span>激光雷达 <b>{{ sensors?.lidar?.online ? '在线' : '离线' }}</b></span>
            <span>避障扫描 <b>{{ sensors?.laser_scan?.online ? '在线' : '离线' }}</b></span>
            <span>前方障碍 <b>{{ navigation?.front_obstacle_distance_m != null ? `${navigation.front_obstacle_distance_m.toFixed(2)} m` : '未检测到' }}</b></span>
            <span>规划速度 <b>{{ navigation?.requested_planar_speed_mps != null ? `${navigation.requested_planar_speed_mps.toFixed(2)} m/s` : '0.00 m/s' }}</b></span>
            <span>实际速度 <b>{{ navigation?.actual_planar_speed_mps != null ? `${navigation.actual_planar_speed_mps.toFixed(2)} m/s` : '0.00 m/s' }}</b></span>
            <span>3588 IMU <b>{{ imuStatusText }}</b></span>
            <span>RTK <b>{{ rtkQualityText }}</b></span>
            <span>RTK 卫星 <b>{{ rtkSatellitesText }}</b></span>
            <span>RTK 固定解 <b>{{ rtkFixedText }}</b></span>
            <span>初始化定位 <b>{{ localizationInitText }}</b></span>
          </div>
        </div>

        <div class="detail-card management-control-card">
          <div class="detail-card-head">
            <strong>视频摄像头设置</strong>
            <div class="switch-field">
              <ToggleSwitch v-model="cameraSettings.enabled" :disabled="cameraSaving" />
              <span class="switch-label">{{ cameraSaving ? '切换中' : cameraSettings.enabled ? '已启用' : '已停用' }}</span>
            </div>
          </div>
          <label class="setting-field">
            <span>RTSP 视频源</span>
            <input v-model="cameraSettings.source_rtsp" type="text" placeholder="rtsp://192.168.234.1:8554/test">
          </label>
          <div class="status-facts">
            <span>摄像头型号 <b>{{ cameraSettings.model || '未知' }}</b></span>
          </div>
          <div class="setting-row">
            <label class="setting-field">分辨率
              <select :value="cameraSettings.width && cameraSettings.height ? `${cameraSettings.width}x${cameraSettings.height}` : ''" @change="applyResolution(cameraSettings, $event.target.value)">
                <option value="" disabled>选择分辨率</option>
                <option v-for="r in cameraCapabilities.resolutions" :key="`${r.width}x${r.height}`" :value="`${r.width}x${r.height}`">{{ r.width }}×{{ r.height }}</option>
              </select>
            </label>
            <label class="setting-field">帧率
              <select :value="cameraSettings.fps || ''" @change="cameraSettings.fps = Number($event.target.value)">
                <option value="" disabled>选择帧率</option>
                <option v-for="f in cameraCapabilities.fps" :key="f" :value="f">{{ f }} fps</option>
              </select>
            </label>
          </div>
          <div class="setting-actions">
            <button type="button" class="primary-btn compact-command" :disabled="cameraSaving" @click="saveCameraSettings">保存视频摄像头设置</button>
            <button type="button" class="ghost-btn compact-command" @click="openCameraView">查看摄像头视图</button>
            <button type="button" class="ghost-btn compact-command" @click="refreshCameraCapabilities">刷新能力</button>
          </div>
          <p v-if="cameraFeedback" class="command-feedback">{{ cameraFeedback }}</p>
        </div>

        <div class="detail-card management-control-card">
          <div class="detail-card-head">
            <strong>RealSense 设置</strong>
            <div class="switch-field">
              <ToggleSwitch v-model="realsenseSettings.enabled" :disabled="realsenseSaving" />
              <span class="switch-label">{{ realsenseSaving ? '切换中' : realsenseSettings.enabled ? '已启用' : '已停用' }}</span>
            </div>
          </div>
          <div class="stream-toggles">
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.depth" /><span>深度</span></label>
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.color" /><span>彩色</span></label>
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.infra" /><span>红外</span></label>
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.aligned_depth" /><span>对齐深度</span></label>
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.pointcloud" /><span>点云</span></label>
            <label class="stream-switch"><ToggleSwitch v-model="realsenseSettings.emitter" /><span>红外发射器</span></label>
          </div>
          <div class="status-facts">
            <span>设备型号 <b>{{ realsenseSettings.model || '未知' }}</b></span>
            <span>序列号 <b>{{ realsenseCapabilities.serial || '未查询' }}</b></span>
            <span>固件 <b>{{ realsenseCapabilities.firmware || '未查询' }}</b></span>
            <span>USB <b>{{ realsenseCapabilities.usb_type || '未查询' }}</b></span>
          </div>
          <div class="setting-row">
            <label class="setting-field">分辨率
              <select :value="realsenseSettings.width && realsenseSettings.height ? `${realsenseSettings.width}x${realsenseSettings.height}` : ''" @change="applyResolution(realsenseSettings, $event.target.value)">
                <option value="" disabled>选择分辨率</option>
                <option v-for="r in realsenseCapabilities.resolutions" :key="`${r.width}x${r.height}`" :value="`${r.width}x${r.height}`">{{ r.width }}×{{ r.height }}</option>
              </select>
            </label>
            <label class="setting-field">帧率
              <select :value="realsenseSettings.fps || ''" @change="realsenseSettings.fps = Number($event.target.value)">
                <option value="" disabled>选择帧率</option>
                <option v-for="f in realsenseCapabilities.fps" :key="f" :value="f">{{ f }} fps</option>
              </select>
            </label>
          </div>
          <div class="sensor-settings-group" data-testid="realsense-imu-settings">
            <strong>内置 IMU</strong>
            <div class="status-facts">
              <span>型号 <b>{{ realsenseImu.model || '未查询' }}</b></span>
              <span>运动模块 <b>{{ !realsenseCapabilities.imu ? '未查询' : realsenseImu.available && realsenseImu.driver_available ? '可用' : '未枚举' }}</b></span>
              <span>加速度主题 <b>{{ realsenseImu.accel_topic || '—' }}</b></span>
              <span>角速度主题 <b>{{ realsenseImu.gyro_topic || '—' }}</b></span>
              <span>合并主题 <b>{{ realsenseImu.combined_topic || '—' }}</b></span>
            </div>
            <div class="stream-toggles">
              <label class="stream-switch"><ToggleSwitch :model-value="Boolean(realsenseSettings.parameters.enable_accel)" :disabled="!realsenseImu.driver_available || realsenseSaving" @update:model-value="realsenseSettings.parameters.enable_accel = $event" /><span>加速度计</span></label>
              <label class="stream-switch"><ToggleSwitch :model-value="Boolean(realsenseSettings.parameters.enable_gyro)" :disabled="!realsenseImu.driver_available || realsenseSaving" @update:model-value="realsenseSettings.parameters.enable_gyro = $event" /><span>陀螺仪</span></label>
            </div>
            <fieldset class="setting-row sensor-parameter-fields" :disabled="!realsenseImu.driver_available || realsenseSaving">
              <label class="setting-field">加速度采样率
                <select v-model.number="realsenseSettings.parameters.accel_fps"><option :value="0">自动</option><option v-for="rate in realsenseImu.accel_rates_hz || []" :key="rate" :value="rate">{{ rate }} Hz</option></select>
              </label>
              <label class="setting-field">角速度采样率
                <select v-model.number="realsenseSettings.parameters.gyro_fps"><option :value="0">自动</option><option v-for="rate in realsenseImu.gyro_rates_hz || []" :key="rate" :value="rate">{{ rate }} Hz</option></select>
              </label>
              <label class="setting-field">IMU 合并
                <select v-model.number="realsenseSettings.parameters.unite_imu_method"><option :value="0">分开发布</option><option :value="1">复制加速度</option><option :value="2">线性插值</option></select>
              </label>
              <label class="setting-field">加速度协方差 (m/s²)²<input v-model.number="realsenseSettings.parameters.linear_accel_cov" type="number" min="0" step="0.001"></label>
              <label class="setting-field">角速度协方差 (rad/s)²<input v-model.number="realsenseSettings.parameters.angular_velocity_cov" type="number" min="0" step="0.001"></label>
            </fieldset>
          </div>
          <div class="setting-actions">
            <button type="button" class="primary-btn compact-command icon-command" :disabled="realsenseSaving || realsenseQuerying" @click="saveRealsenseSettings"><Save :size="16" aria-hidden="true" />保存 RealSense 设置</button>
            <button type="button" class="ghost-btn compact-command" @click="openRealsenseViews">查看 5 视图</button>
            <button type="button" class="ghost-btn compact-command icon-command" :disabled="realsenseQuerying || realsenseSaving" @click="refreshRealsenseCapabilities"><RefreshCw :size="16" aria-hidden="true" />{{ realsenseQuerying ? '查询中' : '刷新能力' }}</button>
          </div>
          <p v-if="realsenseFeedback" class="command-feedback">{{ realsenseFeedback }}</p>
        </div>

        <div class="detail-card management-control-card" data-testid="body-imu-settings">
          <div class="detail-card-head"><strong>本体 IMU 设置</strong><button type="button" class="ghost-btn compact-command icon-command" :disabled="bodyImuQuerying" @click="refreshBodyImuCapabilities"><RefreshCw :size="16" aria-hidden="true" />{{ bodyImuQuerying ? '查询中' : '查询双 IMU 信息' }}</button></div>
          <section v-for="device in bodyImuRows" :key="device.id" class="sensor-settings-group" :data-testid="`body-imu-${device.id}`">
            <strong>{{ device.model }}</strong>
            <div class="status-facts">
              <span>服务 <b>{{ device.service_active === true ? '运行中' : device.service_active === false ? '已停止' : '未查询' }}</b></span>
              <span>通信 <b>{{ device.bus || (device.device ? `${device.device} / ${device.baud} baud` : '未查询') }}</b></span>
              <span>ROS2 主题 <b>{{ device.parameters?.topic || device.parameters?.output_topic || device.topic || '未查询' }}</b></span>
              <span>坐标系 <b>{{ device.parameters?.frame_id || '未查询' }}</b></span>
              <span>服务记录频率 <b>{{ device.reported_hz != null ? `${device.reported_hz} Hz` : '未读回' }}</b></span>
              <span>加速度量程 <b>{{ device.accel_range_g != null ? `±${device.accel_range_g} g` : '未读回' }}</b></span>
              <span>陀螺仪量程 <b>{{ device.gyro_range_dps != null ? `±${device.gyro_range_dps} °/s` : '未读回' }}</b></span>
              <template v-if="device.id === 'bmi088'">
                <span>加速度采样率 <b>{{ device.accel_odr_hz != null ? `${device.accel_odr_hz} Hz` : '未读回' }}</b></span>
                <span>陀螺仪采样率 <b>{{ device.gyro_odr_hz != null ? `${device.gyro_odr_hz} Hz` : '未读回' }}</b></span>
                <span>ROS2 配置频率 <b>{{ device.parameters?.publish_rate != null ? `${device.parameters.publish_rate} Hz` : '未读回' }}</b></span>
                <span>内参标定 <b>{{ device.parameters?.['calibration.intrinsics_calibrated'] === true ? '已标定' : device.parameters?.['calibration.intrinsics_calibrated'] === false ? '未实机标定' : '未读回' }}</b></span>
                <span>温度标定 <b>{{ device.parameters?.['calibration.temperature_calibrated'] === true ? '已标定' : device.parameters?.['calibration.temperature_calibrated'] === false ? '未标定' : '未读回' }}</b></span>
                <span>安装外参 <b>{{ device.parameters?.['mounting.calibrated'] === true ? '已标定' : device.parameters?.['mounting.calibrated'] === false ? '未标定' : '未读回' }}</b></span>
                <span>参数来源 <b>{{ device.parameters?.['calibration.source'] === 'generic_defaults' ? '通用参数' : device.parameters?.['calibration.source'] || '未读回' }}</b></span>
              </template>
              <template v-else>
                <span>数据源 <b>{{ device.parameters?.source_topic || device.source_topic || '未查询' }}</b></span>
                <span>标定参数来源 <b>{{ device.calibration_source || '未查询' }}</b></span>
                <span>最近标定核查 <b>{{ device.last_calibration_audit ? `${device.last_calibration_audit}：${device.last_calibration_audit_valid ? '有效' : '无效'}` : '未查询' }}</b></span>
                <span>可选加速度量程 <b>{{ device.supported_accel_ranges_g ? `${device.supported_accel_ranges_g.join(' / ')} g（规格）` : '未查询' }}</b></span>
              </template>
            </div>
            <details v-if="device.id === 'bmi088' && device.parameters?.['calibration.accel_bias']" class="imu-calibration-details"><summary>校正参数</summary><div class="status-facts"><span>加速度零偏 (m/s²)<b>{{ device.parameters['calibration.accel_bias'].join(', ') }}</b></span><span>角速度零偏 (rad/s)<b>{{ device.parameters['calibration.gyro_bias']?.join(', ') }}</b></span><span>加速度标准差 (m/s²)<b>{{ device.parameters['covariance.accel_stddev']?.join(', ') }}</b></span><span>角速度标准差 (rad/s)<b>{{ device.parameters['covariance.gyro_stddev']?.join(', ') }}</b></span></div></details>
          </section>
          <p v-if="bodyImuFeedback" class="command-feedback" role="status">{{ bodyImuFeedback }}</p>
        </div>

        <div class="detail-card management-control-card" data-testid="lidar-settings">
          <div class="detail-card-head"><strong>激光雷达与内置 IMU</strong><span>{{ lidarCapabilities.driver_available === true ? '驱动运行中' : lidarCapabilities.driver_available === false ? '驱动未运行' : '未查询' }}</span></div>
          <div class="status-facts">
            <span>雷达型号 <b>{{ lidarCapabilities.model || '未查询' }}</b></span>
            <span>设备地址 <b>{{ lidarCapabilities.ip || '未查询' }}</b></span>
            <span>点云主题 <b>{{ lidarCapabilities.point_topic || '—' }}</b></span>
            <span>坐标系 <b>{{ lidarCapabilities.frame_id || '—' }}</b></span>
            <span>内置 IMU <b>{{ lidarCapabilities.imu?.axes ? `${lidarCapabilities.imu.axes} 轴` : '未查询' }}</b></span>
            <span>IMU 芯片 <b>{{ lidarCapabilities.imu?.model ? `${lidarCapabilities.imu.model}${lidarCapabilities.imu.model_source === 'manufacturer_specification' ? '（厂商规格）' : ''}` : (lidarCapabilities.imu ? '未上报' : '未查询') }}</b></span>
            <span>IMU 采样率 <b>{{ lidarCapabilities.imu?.nominal_rate_hz ? `${lidarCapabilities.imu.nominal_rate_hz} Hz（标称）` : '未查询' }}</b></span>
            <span>IMU 主题 <b>{{ lidarCapabilities.imu?.topic || '—' }}</b></span>
            <span>参数来源 <b>{{ lidarCapabilities.parameters_source === 'driver_readback' ? '驱动读回' : lidarCapabilities.parameters_source === 'startup_config' ? '启动配置' : '未查询' }}</b></span>
          </div>
          <fieldset class="setting-row sensor-parameter-fields" :disabled="!lidarCapabilities.parameters || lidarSaving || lidarQuerying">
            <label class="setting-field">点云发布频率<select v-model.number="lidarSettings.parameters.publish_freq"><option v-for="rate in lidarCapabilities.publish_rates_hz || []" :key="rate" :value="rate">{{ rate }} Hz</option></select></label>
            <label class="setting-field">传输可靠性<select v-model.number="lidarSettings.parameters.qos_reliability"><option :value="0">尽力传输</option><option :value="1">可靠传输</option></select></label>
            <label class="setting-field">点云队列<input v-model.number="lidarSettings.parameters.lidar_queue_size" type="number" min="1" max="10000" step="1"></label>
            <label class="setting-field">IMU 队列<input v-model.number="lidarSettings.parameters.imu_queue_size" type="number" min="1" max="10000" step="1"></label>
          </fieldset>
          <div class="setting-actions">
            <button type="button" class="primary-btn compact-command icon-command" :disabled="!lidarCapabilities.parameters || lidarSaving || lidarQuerying" @click="saveLidarSettings"><Save :size="16" aria-hidden="true" />保存雷达参数</button>
            <button type="button" class="ghost-btn compact-command icon-command" :disabled="lidarSaving || lidarQuerying" @click="refreshLidarCapabilities"><RefreshCw :size="16" aria-hidden="true" />{{ lidarQuerying ? '查询中' : '查询设备信息' }}</button>
          </div>
          <p v-if="lidarFeedback" class="command-feedback" role="status">{{ lidarFeedback }}</p>
        </div>

        <div class="detail-card">
          <strong>近期识别事件</strong>
          <div v-if="selectedRobot.recent_events?.length" class="robot-event-list">
            <article v-for="event in selectedRobot.recent_events" :key="event.id" class="robot-event-row">
              <img v-if="event.annotated_snapshot_url || event.snapshot_url" :src="event.annotated_snapshot_url || event.snapshot_url" alt="告警截图">
              <div>
                <b>{{ event.title }}</b>
                <span>{{ event.status_label }} · 置信度 {{ event.confidence }}%</span>
                <small>{{ formatTime(event.detected_at) }} · {{ event.location }}</small>
              </div>
            </article>
          </div>
          <p v-else>暂无识别事件</p>
        </div>
      </section>
    </div>

    <div v-if="dockDialogOpen" class="dock-dialog-backdrop" @click.self="dockDialogOpen = false">
      <section class="dock-dialog" role="dialog" aria-modal="true" aria-label="一键回充">
        <div class="detail-card-head"><strong>一键回充</strong><button type="button" class="ghost-btn compact-command" @click="dockDialogOpen = false">关闭</button></div>
        <p>{{ dockRobot?.name }}：第 1 点正常避障，第 2 点微速直连充电桩。</p>
        <template v-if="!dockExecution">
        <label>充电地图
          <select v-model="dockMapId" @change="onDockMapChanged">
            <option value="">选择地图</option>
            <option v-for="map in dockMaps" :key="map.id" :value="String(map.id)">{{ map.name }}</option>
          </select>
        </label>
        <label>两点回充路线
          <select v-model="dockRouteId">
            <option value="">选择路线</option>
            <option v-for="route in availableDockRoutes" :key="route.id" :value="String(route.id)">{{ route.name }}</option>
          </select>
        </label>
        <small>确认后将保存为该机器人的默认回充配置。</small>
        <p v-if="dockMessage" class="command-feedback">{{ dockMessage }}</p>
        <button type="button" class="primary-btn" :disabled="dockSubmitting || !dockMapId || !dockRouteId" @click="confirmDock">{{ dockSubmitting ? '下发中' : '确认一键回充' }}</button>
        </template>
        <div v-else class="dock-progress">
          <p>{{ dockExecution.map_name }} · {{ dockExecution.route_name }} · {{ dockExecution.state }}</p>
          <div v-for="(label, index) in dockSteps" :key="label" :class="['dock-step', dockStepState(index)]"><b>{{ index + 1 }}</b><span>{{ label }}</span></div>
          <p v-if="dockMessage" class="command-feedback">{{ dockMessage }}</p>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.switch-field { display: flex; align-items: center; gap: 8px; }
.switch-label { font-size: 12px; color: var(--muted, #adb5bd); }
.stream-toggles { display: flex; flex-wrap: wrap; gap: 12px; margin: 8px 0; }
.stream-switch { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted, #adb5bd); cursor: pointer; }
.setting-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted, #adb5bd); }
.setting-field input, .setting-field select { padding: 6px 8px; border: 1px solid var(--line, #494f55); border-radius: 6px; background: var(--stage-bg, #151719); color: var(--text, #e5e7eb); font-size: 13px; }
.setting-row { display: flex; flex-wrap: wrap; gap: 10px; margin: 8px 0; }
.setting-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.sensor-settings-group { display: grid; gap: 12px; border-top: 1px solid var(--line); padding-top: 14px; min-width: 0; }
.sensor-parameter-fields { margin: 0; padding: 0; border: 0; min-width: 0; }
.sensor-parameter-fields .setting-field { min-width: 0; flex: 1 1 150px; }
.sensor-parameter-fields input, .sensor-parameter-fields select { width: 100%; min-width: 0; box-sizing: border-box; }
.sensor-settings-group .status-facts b, [data-testid="lidar-settings"] .status-facts b { overflow-wrap: anywhere; }
.icon-command { display: inline-flex; align-items: center; justify-content: center; gap: 6px; }
.volume-save-button { width: 96px; min-width: 96px; flex: 0 0 96px; }
.speaker-volume-settings .detail-card-head strong { white-space: nowrap; }
.speaker-volume-settings .volume-result small { white-space: normal; overflow-wrap: anywhere; }
.bluetooth-control { min-width: 0; }
.bluetooth-heading { display: flex; align-items: center; gap: 8px; }
.bluetooth-heading strong { display: inline-flex; align-items: center; gap: 6px; margin-right: auto; }
.bluetooth-toolbar { display: grid; grid-template-columns: minmax(0, 1fr) 36px auto 36px; align-items: center; gap: 8px; margin-top: 12px; }
.bluetooth-toolbar select { min-width: 0; width: 100%; height: 36px; padding: 0 8px; border: 1px solid var(--line); border-radius: 6px; color: var(--text); background: var(--stage-bg); font-size: 12px; }
.bluetooth-icon-button { display: inline-flex; align-items: center; justify-content: center; width: 36px; height: 36px; flex: 0 0 36px; padding: 0; border: 1px solid var(--line); border-radius: 6px; background: transparent; color: var(--text); cursor: pointer; }
.bluetooth-icon-button:disabled { opacity: .45; cursor: default; }
.bluetooth-connect { display: inline-flex; justify-content: center; align-items: center; gap: 6px; min-width: 72px; height: 36px; white-space: nowrap; }
@media (max-width: 480px) {
  .bluetooth-toolbar { grid-template-columns: minmax(0, 1fr) 36px 36px; }
  .bluetooth-toolbar select { grid-column: 1 / -1; }
  .bluetooth-connect { grid-row: 2; grid-column: 1; }
  .volume-control > span:first-child { min-width: 0; overflow-wrap: anywhere; }
}
@media (max-width: 900px) {
  :global(.dashboard-shell:has(.robot-management-grid)) { grid-template-columns: minmax(0, 1fr); }
  :global(.main-layout:has(.robot-management-grid)), .page-section, .detail-panel, .list-panel { min-width: 0; }
  .robot-management-grid { grid-template-columns: minmax(0, 1fr); min-width: 0; }
}
@media (max-width: 680px) {
  .metrics-grid, .status-facts { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 380px) {
  .battery-metric-card { grid-template-columns: minmax(0, 1fr); }
  .battery-charge-actions { align-items: stretch; }
  .battery-charge-actions button { width: 100%; }
  .charge-command-feedback { width: auto; }
}
.imu-calibration-details { font-size: 12px; color: var(--muted); }
.battery-charge-actions > button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-width: 112px; min-height: 40px; font-size: 14px; line-height: 20px; }
.work-mode-metric-card { grid-template-columns: minmax(0, 1fr); }
.work-mode-metric-card .battery-charge-actions { align-items: stretch; }
.work-mode-feedback { min-height: 18px; line-height: 18px; overflow-wrap: anywhere; }
.work-mode-segments { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; padding: 3px; border: 1px solid var(--line); border-radius: 6px; }
.work-mode-segments button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-width: 0; width: 100%; min-height: 36px; padding: 6px; border: 0; border-radius: 4px; color: var(--muted); background: transparent; font-size: 13px; line-height: 20px; }
.work-mode-segments button[aria-pressed="true"] { color: var(--text); background: var(--stage-bg); opacity: 1; }
.management-control-card > .detail-card-head { flex-wrap: wrap; }
.management-control-card .state-chip { white-space: normal; overflow-wrap: anywhere; }
.management-control-card .charging-state-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.charging-state-facts .charging-wide { grid-column: 1 / -1; }
.charging-state-facts .controller-mismatch { color: var(--warning); }
@media (orientation: portrait) {
  .charge-state-panel > .detail-card-head { padding-right: 48px; }
}
.imu-calibration-details summary { cursor: pointer; margin-bottom: 10px; }
[data-testid="body-imu-settings"] .detail-card-head { flex-wrap: wrap; }
</style>
