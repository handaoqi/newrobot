import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  test(`charging status requires contact evidence at ${viewport.width}px`, async ({ context, page }, info) => {
    await page.setViewportSize(viewport)
    const robot = { id: 1, code: 'test-robot', name: 'Test Robot' }
    let connectionStatus = 'online'
    let workMode
    const power = {
      available: true, percent: 87, current_a: -1.82, charging: false,
      charge_state: 'ready', charger_controller_active: true,
      charger_controller_mode: 'arc_platform', arc_platform_active: true,
      arc_dock_state: null, bluetooth_connected: null,
      arc_dock_error_code: 0, dock_feedback_valid: true, dock_feedback_age_seconds: 0,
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
      if (path === '/api/robots/1/status/') return route.fulfill({ json: {
        connection_status: connectionStatus,
        status: { received_at: new Date().toISOString(), power, power_mode: workMode },
      } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const card = page.locator('.management-control-card').filter({ has: page.getByText('充电与充电桩', { exact: true }) })
    await expect(card.locator('.detail-card-head .state-chip')).toHaveText('已停止充电')
    await expect(card.locator('.status-facts span').filter({ hasText: '停靠接触' })).toHaveText('停靠接触 未知')
    await expect(card.locator('.status-facts span').filter({ hasText: '充电控制器' })).toHaveText('充电控制器 已启动')
    await expect(card.locator('.status-facts span').filter({ hasText: '蓝牙' })).toHaveText('蓝牙 未提供')
    await card.screenshot({ path: info.outputPath(`charging-status-${viewport.width}.png`) })
    const geometry = await card.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { left: rect.left, right: rect.right, viewport: innerWidth, width: element.clientWidth, scrollWidth: element.scrollWidth }
    })
    expect(geometry.left).toBeGreaterThanOrEqual(0)
    expect(geometry.right).toBeLessThanOrEqual(geometry.viewport + 1)
    expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.width + 1)

    Object.assign(power, {
      charger_controller_mode: 'legacy', bluetooth_connected: true,
      legacy_charge_module: 'lying', arc_platform_active: false,
      charge_pin: 1, negative_contact: 1, positive_contact: 1,
    })
    await page.reload()
    await expect(card.locator('.detail-card-head .state-chip')).toHaveText('已停止充电')
    await expect(card.locator('.status-facts span').filter({ hasText: '停靠接触' })).toHaveText('停靠接触 已确认')
    await expect(card.locator('.status-facts span').filter({ hasText: '控制模式' })).toHaveText('控制模式 Legacy / lying')
    await expect(card.locator('.status-facts span').filter({ hasText: '负极检测' })).toHaveText('负极检测 已检测')
    await expect(card.locator('.status-facts span').filter({ hasText: '正极检测' })).toHaveText('正极检测 已检测')
    await card.screenshot({ path: info.outputPath(`legacy-connected-${viewport.width}.png`) })
    power.dock_feedback_age_seconds = 20
    await page.reload()
    await expect(card.locator('.status-facts span').filter({ hasText: '停靠接触' })).toHaveText('停靠接触 未知')
    await expect(card.locator('.status-facts span').filter({ hasText: '正极检测' })).toHaveText('正极检测 未知')
    power.dock_feedback_age_seconds = 0
    power.charge_pin = 0
    await page.reload()
    await expect(card.locator('.detail-card-head .state-chip')).toHaveText('已停止充电')
    await expect(card.locator('.status-facts span').filter({ hasText: '停靠接触' })).toHaveText('停靠接触 未确认')
    for (const mode of ['normal', 'cooling_standby']) {
      for (const charging of [false, true]) {
        workMode = { mode, transition_state: 'ready', auto_charge_enabled: charging, charge_stage: charging ? 'charging' : 'idle' }
        Object.assign(power, {
          charging, current_a: charging ? 3.3 : -1.8,
          charger_controller_mode: charging || mode === 'cooling_standby' ? 'legacy' : 'arc_platform',
          arc_platform_active: !charging && mode === 'normal', arc_dock_state: 0,
          legacy_charge_module: charging ? 'lying' : 'unknown', charge_pin: charging ? 1 : 0,
          positive_contact: charging ? 1 : 0,
        })
        await page.reload()
        await expect(card.locator('.detail-card-head .state-chip')).toHaveText(`${mode === 'normal' ? '正常工作' : '省电待机'} · ${charging ? '正在充电' : '已停止充电'}`)
        await expect(card.locator('.controller-mismatch')).toHaveCount(0)
        const overflow = await card.evaluate(element => element.scrollWidth > element.clientWidth + 1)
        expect(overflow).toBe(false)
        await card.screenshot({ path: info.outputPath(`${mode}-${charging ? 'charging' : 'stopped'}-${viewport.width}.png`) })
      }
    }
    connectionStatus = 'offline'
    await page.reload()
    await expect(card.locator('.detail-card-head .state-chip')).toHaveText('状态未知')
    await expect(card.locator('.status-facts span').filter({ hasText: '蓝牙' })).toHaveText('蓝牙 未知')
  })
}
