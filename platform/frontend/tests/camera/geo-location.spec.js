import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`robot location sources, imagery, historical and unavailable states at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const now = Date.now() / 1000
    const point = { source: 'slam', status: 'valid', latitude: 31.2, longitude: 121.4, sampled_at: now,
      coordinate_system: 'WGS84', accuracy_m: 80 }
    const geo = { enabled: true, selected: point, module: { model: 'Quectel RG255AA-CN', firmware: 'RG255AACNAAR02A01M16' },
      sources: { module_gnss: { source: 'module_gnss', status: 'not_verified' },
        cellular: { ...point, source: 'cellular', accuracy_m: 3000, sampled_at: now - 120, status: 'historical' } },
      cells: [{ radio: 'NR5G-SA', mcc: '460', mnc: '01', cell_id: '064C55101', tac: '63011', band: '78', rsrp: '-114' }] }
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route('**/MapServer/tile/**', async route => {
      const response = await route.fetch().catch(() => null)
      if (response?.ok()) return route.fulfill({ response })
      return route.fulfill({ contentType: 'image/png', body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=', 'base64') })
    })
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      const robot = { id: 1, code: 'geo-test', name: '定位测试机器人', tasks: [] }
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path === '/api/robots/1/status/') return route.fulfill({ json: { connection_status: 'online',
        status: { geo_location: geo, power: { available: true, percent: 80 } } } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const panel = page.getByTestId('robot-geolocation')
    await panel.scrollIntoViewIfNeeded()
    await expect(panel.getByText('31.200000, 121.400000 · WGS84').first()).toBeVisible()
    await expect(panel.getByText('小区 064C55101 · TAC 63011')).toBeVisible()
    const map = page.getByTestId('robot-geolocation-map')
    expect(await panel.getByRole('radio').first().evaluate(element => element.getBoundingClientRect().width)).toBeLessThanOrEqual(18)
    await expect(map.locator('.robot-point')).toBeVisible()
    await expect(map.locator('.accuracy-circle')).toBeVisible()
    await expect.poll(() => map.locator('.satellite-tile').evaluateAll(images => images.some(img => img.complete && img.naturalWidth > 0))).toBe(true)
    await map.getByRole('button', { name: '放大', exact: true }).click()
    await map.getByRole('button', { name: '回到定位位置', exact: true }).click()
    await page.screenshot({ path: info.outputPath(`geo-location-${width}.png`) })
    await panel.getByRole('radio', { name: '基站定位', exact: true }).check()
    await expect(map.locator('.historical-position')).toBeVisible()
    await expect(map).toContainText('历史位置')
    await expect(map.locator('.map-controls > span')).not.toHaveText('18')
    await panel.getByRole('radio', { name: '5G 模组定位', exact: true }).check()
    await expect(map.locator('.satellite-state')).toContainText('能力待验证')
    await expect(map.locator('.robot-point')).toHaveCount(0)
    await expect(map.locator('.satellite-tile')).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`geo-unavailable-${width}.png`) })
    const bounds = await panel.evaluate(element => ({ scroll: element.scrollWidth, width: element.clientWidth,
      right: element.getBoundingClientRect().right, viewport: innerWidth }))
    expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1)
    expect(bounds.right).toBeLessThanOrEqual(bounds.viewport + 1)
    expect(errors).toEqual([])
  })
}
