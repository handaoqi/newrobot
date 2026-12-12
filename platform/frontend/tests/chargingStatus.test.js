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
        ...power,
      },
    },
  }
}

test('controller ready with no contact feedback does not mean dock connected', () => {
  const result = resolveChargingStatus(telemetry(), now)
  assert.equal(result.text, '未充电')
  assert.equal(result.dockText, '未知')
  assert.equal(result.controllerText, '已启动')
  assert.equal(result.bluetoothText, '未知')
})

test('ARC uses its contact state and does not expose cached legacy pole or bluetooth states', () => {
  const sample = telemetry({
    arc_dock_state: 0, bluetooth_connected: true,
    charge_pin: 1, negative_contact: 1, positive_contact: 1,
  })
  let result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '未连接')
  assert.equal(result.text, '未充电')
  assert.equal(result.bluetoothText, '未知')
  assert.equal(result.chargePinText, '未知')
  sample.status.power.arc_dock_state = 2
  result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '已连接')
  assert.equal(result.text, '充电桩已连接')
  sample.status.power.arc_dock_error = 'feedback unavailable'
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
})

test('legacy bluetooth connection requires all pole contacts before showing dock connected', () => {
  const sample = telemetry({
    charger_controller_mode: 'legacy', bluetooth_connected: true,
    charge_pin: 0, negative_contact: 1, positive_contact: 1,
  })
  let result = resolveChargingStatus(sample, now)
  assert.equal(result.bluetoothText, '已连接')
  assert.equal(result.dockText, '未连接')
  assert.equal(result.text, '未充电')
  sample.status.power.charge_pin = 1
  result = resolveChargingStatus(sample, now)
  assert.equal(result.dockText, '已连接')
  assert.equal(result.text, '充电桩已连接')
  sample.status.power.bluetooth_connected = false
  assert.equal(resolveChargingStatus(sample, now).dockText, '未连接')
  sample.status.power.charger_controller_active = false
  assert.equal(resolveChargingStatus(sample, now).dockText, '未知')
})

test('charging current, waiting and thermal protection retain their distinct states', () => {
  const sample = telemetry({ charging: true, charge_state: 'charging' })
  assert.equal(resolveChargingStatus(sample, now).text, '正在充电')
  assert.equal(resolveChargingStatus(sample, now).dockText, '已连接')
  sample.status.power.charging = false
  sample.status.power.charge_state = 'waiting'
  assert.equal(resolveChargingStatus(sample, now).text, '等待充电')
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
