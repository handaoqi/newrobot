function stateText(value, yes, no) {
  return value === true || value === 1 ? yes : value === false || value === 0 ? no : '未知'
}

export function resolveChargingStatus(telemetry, now = Date.now()) {
  const status = telemetry?.status
  const power = status?.power
  const sampledAt = Date.parse(status?.received_at || status?.sampled_at || '')
  const available = Boolean(
    telemetry?.connection_status === 'online' && power?.available
    && Number.isFinite(sampledAt) && Math.abs(now - sampledAt) <= 30000,
  )
  const unknown = {
    available: false, text: '状态未知', dockText: '未知', controllerText: '未知',
    bluetoothText: '未知', chargePinText: '未知', negativeContactText: '未知', positiveContactText: '未知',
    charging: false, thermalProtection: false,
  }
  if (!available) return unknown

  const charging = power.charging === true
  const thermalProtection = power.thermal_protection === true || power.charge_state === 'thermal_protection'
  const legacy = power.charger_controller_mode === 'legacy' && power.charger_controller_active === true
  let connected = charging ? true : null
  if (!charging && legacy) {
    const contacts = [power.charge_pin, power.negative_contact, power.positive_contact]
    if (power.bluetooth_connected === true && contacts.every(value => value === 1)) connected = true
    else if (power.bluetooth_connected === false || contacts.some(value => value === 0)) connected = false
  } else if (!charging && power.arc_platform_active === true && !power.arc_dock_error) {
    if ([1, 2].includes(power.arc_dock_state)) connected = true
    else if ([0, 5].includes(power.arc_dock_state)) connected = false
  }

  // A running controller and cached legacy diagnostics do not establish dock contact.
  const text = thermalProtection ? '过热保护'
    : charging ? '正在充电'
      : power.charge_state === 'waiting' ? '等待充电'
        : connected === true ? '充电桩已连接' : '未充电'
  return {
    available: true, text, charging, thermalProtection,
    dockText: stateText(connected, '已连接', '未连接'),
    controllerText: stateText(power.charger_controller_active, '已启动', '已停止'),
    bluetoothText: stateText(legacy ? power.bluetooth_connected : null, '已连接', '未连接'),
    chargePinText: stateText(legacy ? power.charge_pin : null, '已接触', '未接触'),
    negativeContactText: stateText(legacy ? power.negative_contact : null, '正常', '异常'),
    positiveContactText: stateText(legacy ? power.positive_contact : null, '正常', '异常'),
  }
}
