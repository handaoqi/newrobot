import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveChargingStatus } from '../src/utils/chargingStatus.js'

const now = Date.parse('2026-12-12T08:00:00Z')
function telemetry(power = {}) {
  return {
    connection_status: 'online',
    status: {
      received_at: new Date(now).toISOString(),
      power: {
        available: true, charging: false, charge_state: 'ready',
        charger_controller_active: true, charger_controller_mode: 'arc_platform',
        arc_platform_active: true, arc_dock_state: null,
        arc_dock_error_code: 0, dock_feedback_valid: true, dock_feedback_age_seconds: 0,
        legacy_charge_module: 'lying',
        ...power,
      },
    },
  }
}

test('controller ready with no contact feedback does not mean dock connected', () => {
  const result = resolveChargingStatus(telemetry(), now)
  assert.equal(result.text, '已停止充电')
  assert.equal(result.dockText, '未知')
  assert.equal(result.controllerText, '已启动')
  assert.equal(result.modeText, 'ARC')
  assert.equal(result.bluetoothText, '未提供')
})

test('ARC uses its contact state and does not expose cached legacy pole or bluetooth states', () => {
  const sample = telemetry({
    arc_dock_state: 0, bluetooth_connected: true,
    charge_pin: 1, negative_contact: 1, positive_contact: 1,
  })
  let result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '未确认')
  assert.equal(result.text, '已停止充电')
  assert.equal(result.bluetoothText, '未提供')
  assert.equal(result.chargePinText, '未提供')
  sample.status.power.arc_dock_state = 2
  result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '已确认')
  assert.equal(result.text, '已停止充电')
  sample.status.power.arc_dock_error = 'feedback unavailable'
  assert.equal(resolveChargingStatus(sample, now).dockText, '异常')
})

test('legacy bluetooth connection requires all pole contacts before showing dock connected', () => {
  const sample = telemetry({
    charger_controller_mode: 'legacy', bluetooth_connected: true,
    charge_pin: 0, negative_contact: 1, positive_contact: 1,
  })
  let result = resolveChargingStatus(sample, now)
  assert.equal(result.bluetoothText, '已连接')
  assert.equal(result.dockText, '未确认')
  assert.equal(result.text, '已停止充电')
  sample.status.power.charge_pin = 1
  result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '已确认')
  assert.equal(result.text, '已停止充电')
  sample.status.power.bluetooth_connected = false
  assert.equal(resolveChargingStatus(sample, now).dockText, '未确认')
  sample.status.power.charger_controller_active = false
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
})

test('charging current, waiting and thermal protection retain their distinct states', () => {
  const sample = telemetry({ charging: true, charge_state: 'charging' })
  assert.equal(resolveChargingStatus(sample, now).text, '正在充电')
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
  sample.status.power.charging = false
  sample.status.power.charge_state = 'waiting'
  assert.equal(resolveChargingStatus(sample, now).text, '已停止充电')
  sample.status.power.charge_state = 'thermal_protection'
  assert.equal(resolveChargingStatus(sample, now).text, '过热保护')
})

test('offline, missing, unavailable and expired telemetry cannot display an old connection', () => {
  const sample = telemetry({ charging: true })
  sample.connection_status = 'offline'
  assert.equal(resolveChargingStatus(sample, now).text, '状态未知')
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
  sample.connection_status = 'online'
  assert.equal(resolveChargingStatus(sample, now + 31000).text, '状态未知')
  sample.status.power.available = false
  assert.equal(resolveChargingStatus(sample, now).text, '状态未知')
  assert.equal(resolveChargingStatus(null, now).text, '状态未知')
})

test('legacy mode and individual contacts require independently fresh dock feedback', () => {
  const sample = telemetry({
    charger_controller_mode: 'legacy', bluetooth_connected: true,
    charge_pin: 1, negative_contact: 1, positive_contact: 1,
  })
  assert.equal(resolveChargingStatus(sample, now).modeText, 'Legacy / lying')
  assert.equal(resolveChargingStatus(sample, now).dockText, '已确认')
  sample.status.power.dock_feedback_age_seconds = 12
  let result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '未知')
  assert.equal(result.bluetoothText, '未知')
  assert.equal(result.positiveContactText, '未知')
  sample.status.power.dock_feedback_age_seconds = 0
  result = resolveChargingStatus(sample, now + 11000)
  assert.equal(result.available, true)
  assert.equal(result.dockText, '未知')
  sample.status.power.dock_feedback_valid = false
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
})

test('no running UART owner is displayed as stopped rather than ARC', () => {
  const sample = telemetry({
    charger_controller_active: false, charger_controller_mode: 'none', arc_platform_active: false,
    bluetooth_connected: true, charge_pin: 1, negative_contact: 1, positive_contact: 1,
  })
  const result = resolveChargingStatus(sample, now)
  assert.equal(result.modeText, '未运行')
  assert.equal(result.controllerText, '已停止')
  assert.equal(result.dockText, '未知')
  assert.equal(result.bluetoothText, '未知')
})

test('ARC contact cannot be reused after feedback expires or with a nonzero error code', () => {
  const sample = telemetry({ arc_dock_state: 1, dock_feedback_age_seconds: 11 })
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
  sample.status.power.dock_feedback_age_seconds = 0
  sample.status.power.arc_dock_error_code = 1
  assert.equal(resolveChargingStatus(sample, now).dockText, '异常')
})

for (const mode of ['normal', 'cooling_standby']) {
  for (const charging of [false, true]) {
    test(`${mode} and charging=${charging} are displayed independently`, () => {
      const sample = telemetry({
        charging, charger_controller_mode: charging || mode === 'cooling_standby' ? 'legacy' : 'arc_platform',
        arc_platform_active: !charging && mode === 'normal', legacy_charge_module: charging ? 'lying' : 'unknown',
        bluetooth_connected: true, charge_pin: charging ? 1 : 0, negative_contact: 1, positive_contact: charging ? 1 : 0,
      })
      sample.status.power_mode = { mode, auto_charge_enabled: charging, charge_stage: charging ? 'charging' : 'idle' }
      const result = resolveChargingStatus(sample, now)
      assert.equal(result.summaryText, `${mode === 'normal' ? '正常工作' : '省电待机'} · ${charging ? '正在充电' : '已停止充电'}`)
      assert.equal(result.controllerMatches, true)
      if (!charging && mode === 'cooling_standby') {
        assert.equal(result.dockText, '未确认')
        assert.equal(result.communicationText, '在线')
        assert.equal(result.chargePinText, '未确认')
        assert.equal(result.positiveContactText, '未确认')
        assert.equal(result.authorizationText, '未授权充电')
      }
    })
  }
}

test('charging does not invent missing contact feedback and stopped BMS does not imply undocked', () => {
  const sample = telemetry({ charging: true, dock_feedback_valid: false })
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
  sample.status.power = { ...sample.status.power, charging: false, arc_dock_state: 0, dock_feedback_valid: true }
  assert.equal(resolveChargingStatus(sample, now).dockText, '未确认')
})

test('live controller ownership remains visible when battery readings are unavailable', () => {
  const sample = telemetry({ available: false, charger_controller_mode: 'legacy', legacy_charge_module: 'unknown' })
  const result = resolveChargingStatus(sample, now)
  assert.equal(result.available, false)
  assert.equal(result.text, '状态未知')
  assert.equal(result.modeText, 'Legacy / unknown')
})
