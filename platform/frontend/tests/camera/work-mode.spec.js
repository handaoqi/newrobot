import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  for (const action of ['power_mode', 'charge_start']) {
    test(`recovered telemetry clears old ${action} errors at ${viewport.width}px`, async ({ context, page }, info) => {
      await page.setViewportSize(viewport)
      const robot = { id: 1, code: 'mode-test', name: '测试机器人', tasks: [] }
      const error = '恢复充电基础平台失败：充电桩串口蓝牙模块无 AT 响应，请检查模块供电及串口连接'
      let connection = 'online'
      let mode = {
        mode: 'cooling_standby', transition_state: 'error', charge_stage: 'error',
        last_error: error, charge_stage_detail: error, auto_charge_enabled: false,
      }
      await context.addInitScript(() => {
        localStorage.setItem('inspection_token', 'test-token')
        localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
      })
      await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
      await context.route(url => url.pathname.startsWith('/api/'), route => {
        const path = new URL(route.request().url()).pathname
        if (path === '/api/robots/') return route.fulfill({ json: [robot] })
        if (path === '/api/robots/1/') return route.fulfill({ json: robot })
        if (path === '/api/robots/1/commands/' && route.request().method() === 'POST') {
          expect(route.request().postDataJSON().action).toBe(action)
          return route.fulfill({ status: 202, json: { id: 'failed-command', status: 'failed', error_message: error } })
        }
        if (path === '/api/robots/1/status/') return route.fulfill({ json: {
          connection_status: connection,
          status: {
            sampled_at: new Date().toISOString(), received_at: new Date().toISOString(),
            power: { available: true, percent: 96, charging: false, charging_requested: false },
            power_mode: mode,
          },
        } })
        return route.fulfill({ json: [] })
      })
      await page.goto('/dashboard/robots')
      const modeCard = page.locator('.work-mode-metric-card')
      await (action === 'power_mode'
        ? modeCard.getByRole('button', { name: '正常工作', exact: true })
        : page.getByRole('button', { name: '开始充电', exact: true })).click()
      const feedback = (action === 'power_mode'
        ? modeCard.locator('.battery-metric-copy .work-mode-feedback')
        : page.locator('.charge-command-feedback')).filter({ hasText: error })
      await expect(feedback.first()).toBeVisible()
      await expect(modeCard.locator('.battery-charge-actions .charge-command-feedback')).toHaveCount(0)
      await expect(page.locator('.mode-align-feedback')).toHaveCount(0)
      await page.waitForTimeout(3200)
      await expect(feedback.first()).toBeVisible()

      connection = 'offline'
      mode = { mode: 'normal', transition_state: 'ready', charge_stage: 'idle', last_error: '', charge_stage_detail: '已充满并恢复正常工作', auto_charge_enabled: false }
      await expect(modeCard.locator('.battery-metric-copy strong')).toHaveText('正常工作', { timeout: 8000 })
      await expect(feedback.first()).toBeVisible()

      connection = 'online'
      await expect(feedback).toHaveCount(0, { timeout: 8000 })
      await modeCard.scrollIntoViewIfNeeded()
      await page.screenshot({ path: info.outputPath(`recovered-${action}-${viewport.width}.png`) })
    })
  }

  test(`work mode and charge controls are independent at ${viewport.width}px`, async ({ context, page }, info) => {
    await page.setViewportSize(viewport)
    const robot = { id: 1, code: 'mode-test', name: '测试机器人', tasks: [] }
    const commands = []
    let mode = 'normal'
    let charging = false
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path === '/api/robots/1/commands/' && route.request().method() === 'POST') {
        const payload = route.request().postDataJSON()
        commands.push(payload)
        if (payload.action === 'power_mode') {
          mode = payload.payload.mode
        } else if (payload.action === 'charge_start') {
          charging = true
        } else if (payload.action === 'charge_stop') {
          charging = false
        }
        return route.fulfill({ status: 202, json: { id: 'mode-command', status: 'succeeded' } })
      }
      if (path === '/api/robots/1/status/') return route.fulfill({ json: {
        connection_status: 'online', status: {
          sampled_at: new Date().toISOString(), received_at: new Date().toISOString(),
          power: { available: true, percent: 80, charging, charging_requested: charging },
          power_mode: { mode, transition_state: 'ready', auto_charge_enabled: charging, charge_stage: charging ? 'charging' : 'idle', services: { audio: { matches_mode: true } } },
        },
      } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const modeCard = page.locator('.work-mode-metric-card')
    await modeCard.getByRole('button', { name: '省电待机', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '正常工作', exact: true })).toBeEnabled()
    await expect(modeCard.locator('.battery-metric-copy .work-mode-feedback')).toHaveText('已进入省电待机')
    await expect(modeCard.locator('.battery-charge-actions .charge-command-feedback')).toHaveCount(0)
    await expect(page.locator('.mode-align-feedback')).toHaveCount(0)
    expect(commands[0]).toEqual({ action: 'power_mode', payload: { mode: 'cooling_standby' } })
    await page.getByRole('button', { name: '开始充电', exact: true }).click()
    await expect(page.getByRole('button', { name: '断开充电', exact: true })).toBeEnabled()
    await modeCard.getByRole('button', { name: '正常工作', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '省电待机', exact: true })).toBeEnabled()
    await expect(modeCard.locator('.battery-metric-copy .work-mode-feedback')).toHaveText('正常工作模式已恢复')
    expect(charging).toBe(true)
    await page.getByRole('button', { name: '断开充电', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '省电待机', exact: true })).toBeEnabled()
    await expect(page.getByText('充电已断开，工作模式保持不变', { exact: true })).toBeVisible()
    expect(mode).toBe('normal')
    await modeCard.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`work-mode-${viewport.width}.png`) })
    const bounds = await modeCard.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { left: rect.left, right: rect.right, viewport: innerWidth, width: element.clientWidth, scrollWidth: element.scrollWidth }
    })
    expect(bounds.left).toBeGreaterThanOrEqual(0)
    expect(bounds.right).toBeLessThanOrEqual(bounds.viewport + 1)
    expect(bounds.scrollWidth).toBeLessThanOrEqual(bounds.width + 1)
  })
}
