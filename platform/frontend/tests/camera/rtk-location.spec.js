import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`independent RTK position, stale sample and no-fix states at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const errors = []
    const mutations = []
    let state = 'valid'
    let quality = 'fixed'
    const originalSample = Date.now() / 1000 - 60
    page.on('pageerror', error => errors.push(error.message))
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route('**/MapServer/tile/**', async route => {
      const response = await route.fetch({ timeout: 5000 }).catch(() => null)
      if (response?.ok()) return route.fulfill({ response })
      return route.fulfill({ contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=', 'base64') })
    })
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      if (route.request().method() !== 'GET') mutations.push(path)
      const robot = { id: 1, code: 'rtk-test', name: 'RTK 测试机器人', tasks: [] }
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path === '/api/robots/1/status/') {
        const point = { source: 'rtk', status: state, quality, latitude: 31.2, longitude: 121.4,
          coordinate_system: 'WGS84', accuracy_m: 0.05, sampled_at: state === 'valid' ? Date.now() / 1000 : originalSample }
        const rtk = state === 'no_fix' ? { source: 'rtk', status: 'no_fix' } : point
        return route.fulfill({ json: { connection_status: 'online', status: { power: { available: true, percent: 80 },
          geo_location: { enabled: true, selected: { ...point, source: 'slam', latitude: 30.2, longitude: 120.4 }, sources: { rtk } } } } })
      }
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const panel = page.getByTestId('robot-geolocation')
    const radio = panel.getByRole('radio', { name: 'RTK 定位', exact: true })
    const row = panel.locator('.geo-result').filter({ hasText: 'RTK 定位' })
    const map = page.getByTestId('robot-geolocation-map')
    await expect(panel.getByRole('radio')).toHaveCount(4)
    await expect(panel.getByRole('radio', { name: '当前采用位置', exact: true })).toBeChecked()
    await radio.check()
    await expect(map).toContainText('RTK 定位 · 卫星地图')
    await expect(row).toContainText('固定解')
    await expect(row).toContainText('31.200000, 121.400000')
    await expect(map.locator('.robot-point')).toBeVisible()
    await expect(map.locator('.map-status')).toContainText('31.200000, 121.400000')
    await panel.scrollIntoViewIfNeeded()
    await panel.screenshot({ path: info.outputPath(`rtk-position-${width}.png`) })
    quality = 'float'
    await expect(row).toContainText('浮点解', { timeout: 8000 })
    state = 'stale'
    await expect(row).toContainText('历史位置', { timeout: 8000 })
    await expect(map.locator('.historical-position')).toBeVisible()
    await expect(row.locator('time')).toContainText(new Date(originalSample * 1000).toLocaleString('zh-CN', { hour12: false }))
    state = 'no_fix'
    await expect(row).toContainText('尚未定位', { timeout: 8000 })
    await expect(row).toContainText('暂无经纬度')
    await expect(map.locator('.robot-point')).toHaveCount(0)
    await expect(map.locator('.satellite-tile')).toHaveCount(0)
    await expect(radio).toBeChecked()
    await panel.screenshot({ path: info.outputPath(`rtk-no-fix-${width}.png`) })
    expect(await panel.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    expect(mutations).toEqual([])
    expect(errors).toEqual([])
  })
}
