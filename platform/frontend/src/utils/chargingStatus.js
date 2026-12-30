function stateText(value, yes, no, unknown = '未知') {
  return value === true || value === 1 ? yes : value === false || value === 0 ? no : unknown
}

export function resolveChargingStatus(telemetry, now = Date.now()) {
  const status = telemetry?.status
  const power = status?.power
  const mode = status?.power_mode
  const sampledAt = Date.parse(status?.received_at || status?.sampled_at || '')
  const online = telemetry?.connection_status === 'online' && Number.isFinite(sampledAt)
    && Math.abs(now - sampledAt) <= 30000
  const unknown = {
    available: false, text: '状态未知', dockText: '未知', controllerText: '未知',
    bluetoothText: '未知', chargePinText: '未知', negativeContactText: '未知', positiveContactText: '未知',
    modeText: '未知', feedbackText: '未知', communicationText: '未知', authorizationText: '未知',
    workModeText: '未知', summaryText: '状态未知', expectedModeText: '未知', controllerMatches: null,
    charging: false, thermalProtection: false,
  }
  if (!online || !power) return unknown

  const available = power.available === true
  const charging = available && power.charging === true
  const thermalProtection = available && (power.thermal_protection === true || power.charge_state === 'thermal_protection')
  const active = power.charger_controller_active === true
  const legacy = power.charger_controller_mode === 'legacy' && active
  const arc = power.charger_controller_mode === 'arc_platform' && active && power.arc_platform_active === true
  const feedbackSampledAt = Date.parse(status.sampled_at || status.received_at || '')
  const feedbackAge = power.dock_feedback_age_seconds == null ? NaN
    : Number(power.dock_feedback_age_seconds) + Math.max(0, (now - feedbackSampledAt) / 1000)
  const feedbackFresh = active && power.dock_feedback_valid === true
    && Number.isFinite(feedbackAge) && feedbackAge >= 0 && feedbackAge <= 10
  const legacyContact = legacy && feedbackFresh && power.bluetooth_connected === true
    && [power.charge_pin, power.negative_contact, power.positive_contact].every(value => value === 1)
  const arcContact = arc && feedbackFresh && [1, 2].includes(power.arc_dock_state)
    && power.arc_dock_error_code === 0 && !power.arc_dock_error
  const contact = legacyContact || arcContact
  const contactObserved = feedbackFresh && ((legacy && [power.charge_pin, power.negative_contact, power.positive_contact]
    .every(value => value === 0 || value === 1)) || (arc && Number.isInteger(power.arc_dock_state)))
  const contactError = arc && feedbackFresh && (power.arc_dock_error || power.arc_dock_error_code > 0)
  const workModeText = mode?.mode === 'normal' ? '正常工作'
    : mode?.mode === 'cooling_standby' ? '省电待机' : '未知'
  const stage = mode?.charge_stage
  const requested = !mode?.normal_restore_pending && (mode?.auto_charge_enabled === true
    || ['waiting_for_dock', 'starting_charge', 'waiting_current', 'charging', 'thermal_protection'].includes(stage))
  const expectedModeText = !mode ? '未知' : requested ? 'Legacy / lying'
    : mode.mode === 'cooling_standby' ? 'Legacy / unknown' : 'ARC'
  const modeText = legacy ? `Legacy / ${power.legacy_charge_module || '未知'}`
    : arc ? 'ARC' : power.charger_controller_mode === 'none' ? '未运行' : '未知'
  const text = !available ? '状态未知' : thermalProtection ? '过热保护'
    : charging ? '正在充电' : power.charging === false ? '已停止充电' : '状态未知'
  return {
    available, text, charging, thermalProtection, workModeText,
    summaryText: workModeText === '未知' ? text : `${workModeText} · ${text}`,
    dockText: contactError ? '异常' : contactObserved ? (contact ? '已确认' : '未确认') : '未知',
    controllerText: stateText(power.charger_controller_active, '已启动', '已停止'),
    modeText, expectedModeText,
    controllerMatches: expectedModeText === '未知' || modeText === '未知' ? null : modeText === expectedModeText,
    feedbackText: feedbackFresh ? `${arc ? 'ARC 综合反馈' : 'Legacy 桩端反馈'} · ${feedbackAge.toFixed(1)} 秒前`
      : active ? '等待实时反馈' : '未采集',
    communicationText: !feedbackFresh ? (active ? '等待反馈' : '未采集')
      : legacy ? stateText(power.bluetooth_connected, '在线', '断开') : '反馈在线',
    authorizationText: legacy ? (power.legacy_charge_module === 'lying' ? '允许充电'
      : ['unknown', 'return'].includes(power.legacy_charge_module) ? '未授权充电' : '未知')
      : arc ? 'ARC 托管' : '未知',
    bluetoothText: arc ? '未提供' : stateText(legacy && feedbackFresh ? power.bluetooth_connected : null, '已连接', '未连接'),
    chargePinText: arc ? '未提供' : stateText(legacy && feedbackFresh ? power.charge_pin : null, '已检测', '未确认'),
    negativeContactText: arc ? '未提供' : stateText(legacy && feedbackFresh ? power.negative_contact : null, '已检测', '未确认'),
    positiveContactText: arc ? '未提供' : stateText(legacy && feedbackFresh ? power.positive_contact : null, '已检测', '未确认'),
  }
}
