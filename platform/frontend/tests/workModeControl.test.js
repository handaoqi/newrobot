import test from 'node:test'
import assert from 'node:assert/strict'
import { waitForWorkMode } from '../src/services/workModeControl.js'

function fixture(overrides = {}) {
  let clock = 0
  return {
    initialCommand: { id: 'mode-command', status: 'created' },
    fetchCommand: async () => ({ id: 'mode-command', status: 'succeeded' }),
    fetchStatus: async () => ({ power: { available: true, charging_requested: false }, powerMode: { mode: 'cooling_standby', transition_state: 'ready' } }),
    expectedMode: 'cooling_standby',
    timeoutMs: 10,
    intervalMs: 1,
    sleep: async milliseconds => { clock += milliseconds },
    now: () => clock,
    ...overrides,
  }
}

test('work mode waits for command success as well as matching telemetry', async () => {
  let checks = 0
  const result = await waitForWorkMode(fixture({
    fetchCommand: async () => ({ id: 'mode-command', status: ++checks >= 2 ? 'succeeded' : 'accepted' }),
  }))
  assert.equal(checks, 2)
  assert.equal(result.powerMode.mode, 'cooling_standby')
})

test('work mode never reports success for an old or incomplete mode', async () => {
  await assert.rejects(waitForWorkMode(fixture({
    initialCommand: { status: 'succeeded' },
    fetchStatus: async () => ({ powerMode: { mode: 'normal', transition_state: 'ready' } }),
  })), /尚未确认/)
})

test('failed or rejected mode commands surface the device error', async () => {
  for (const status of ['failed', 'rejected', 'timed_out', 'expired']) {
    await assert.rejects(waitForWorkMode(fixture({ initialCommand: { status, error_message: 'disconnect failed' } })), /disconnect failed/)
  }
})

test('changing the selected robot stops the old polling operation', async () => {
  let current = true
  let fetches = 0
  const result = await waitForWorkMode(fixture({
    isCurrent: () => current,
    sleep: async () => { current = false },
    fetchCommand: async () => { fetches += 1 },
  }))
  assert.equal(result, null)
  assert.equal(fetches, 0)
})

test('disconnect requires available telemetry confirming charging is no longer requested', async () => {
  await assert.rejects(waitForWorkMode(fixture({
    expectedChargeRequested: false,
    fetchStatus: async () => ({ power: { available: true, charging_requested: true }, powerMode: { mode: 'cooling_standby', transition_state: 'ready' } }),
  })), /尚未确认/)
})

test('alignment waits until all reported services match the selected mode', async () => {
  let reports = 0
  const result = await waitForWorkMode(fixture({
    requireServices: true,
    fetchStatus: async () => ({ powerMode: { mode: 'cooling_standby', transition_state: 'ready', services: { audio: { matches_mode: ++reports >= 3 } } } }),
  }))
  assert.equal(reports, 3)
  assert.equal(result.powerMode.services.audio.matches_mode, true)
})

test('charge disconnect waits for normal mode to finish restoring', async () => {
  let reports = 0
  const result = await waitForWorkMode(fixture({
    initialCommand: { status: 'succeeded' },
    expectedMode: 'normal',
    expectedChargeRequested: false,
    fetchStatus: async () => {
      reports += 1
      return {
        power: { available: true, charging_requested: false },
        powerMode: { mode: reports === 1 ? 'cooling_standby' : 'normal', transition_state: reports < 3 ? 'restoring' : 'ready' },
      }
    },
  }))
  assert.equal(reports, 3)
  assert.equal(result.powerMode.mode, 'normal')
})
