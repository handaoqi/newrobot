import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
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
          if (mode === 'normal') charging = false
        } else if (payload.action === 'charge_start') {
          charging = true
          mode = 'cooling_standby'
        } else if (payload.action === 'charge_stop') {
          charging = false
          mode = 'normal'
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
    const modeCard = page.locator('.metric-card').filter({ hasText: '工作模式' })
    await modeCard.getByRole('button', { name: '省电待机', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '正常工作', exact: true })).toBeEnabled()
    expect(commands[0]).toEqual({ action: 'power_mode', payload: { mode: 'cooling_standby' } })
    await page.getByRole('button', { name: '开始充电', exact: true }).click()
    await expect(page.getByRole('button', { name: '断开充电', exact: true })).toBeEnabled()
    await modeCard.getByRole('button', { name: '正常工作', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '省电待机', exact: true })).toBeEnabled()
    expect(charging).toBe(false)
    await page.getByRole('button', { name: '开始充电', exact: true }).click()
    await expect(page.getByRole('button', { name: '断开充电', exact: true })).toBeEnabled()
    await page.getByRole('button', { name: '断开充电', exact: true }).click()
    await expect(modeCard.getByRole('button', { name: '省电待机', exact: true })).toBeEnabled()
    await expect(page.getByText('充电已断开，已恢复正常工作', { exact: true })).toBeVisible()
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
