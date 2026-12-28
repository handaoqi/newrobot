import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`map display calibration saves and disables independently at ${width}px`, async ({ context, page }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    const map = { id: 201, name: '室内显示标定', robot: 1, resolution: .05, width: 100, height: 100,
      origin: [0, 0, 0], coordinate_mode: 'local_only', created_at: '2026-12-28T00:00:00Z' }
    let saved = { available: false, reference: null }
    const changes = []
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      if (path === '/api/maps/') return route.fulfill({ json: [map] })
      if (path === '/api/maps/201/') return route.fulfill({ json: map })
      if (path.endsWith('/grid-quality/')) return route.fulfill({ status: 404, json: { detail: 'unavailable' } })
      if (path === '/api/maps/201/display-georeference/') {
        if (method === 'PUT') {
          const payload = route.request().postDataJSON()
          changes.push(payload)
          saved = { available: true, reference: { ...payload, max_residual_m: .25, calibration_version: 'cal1' } }
        }
        if (method === 'DELETE') saved = { ...saved, available: false }
        return route.fulfill({ json: saved })
      }
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/tasks/maps')
    const panel = page.locator('.map-georeference')
    await panel.locator('summary').click()
    const positions = [[0, 0, 31, 121], [20, 0, 31, 121.0002], [0, 20, 31.0002, 121]]
    for (let index = 0; index < 3; index++) {
      const inputs = panel.locator('fieldset').nth(index).locator('input')
      for (let column = 0; column < 4; column++) await inputs.nth(column).fill(String(positions[index][column]))
    }
    await panel.getByRole('button', { name: '保存标定', exact: true }).click()
    await expect(panel.getByRole('status')).toHaveText('标定已保存')
    expect(changes).toHaveLength(1)
    expect(changes[0].map_version).toBe('legacy-mapdata-201')
    expect(changes[0].anchors).toHaveLength(3)
    await expect(panel).toContainText('最大拟合残差 0.25 米')
    await panel.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`map-georeference-${width}.png`) })
    expect(await panel.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await panel.getByRole('button', { name: '停用标定', exact: true }).click()
    await expect(panel.getByRole('status')).toHaveText('标定已停用')
  })
}
