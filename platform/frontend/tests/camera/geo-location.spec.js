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
    const geo = { enabled: true, selected: point,
      description: { status: 'valid', coordinate_key: '31.200,121.400', country: '中国', city: '上海市', district: '浦东新区', provider: 'google',
        formatted_address: '上海市浦东新区示例路10号', road: '示例路', street_number: '10号', units: [] },
      module: { model: 'Quectel RG255AA-CN', firmware: 'RG255AACNAAR02A01M16' },
      sources: { module_gnss: { source: 'module_gnss', status: 'not_verified' },
        cellular: { ...point, source: 'cellular', accuracy_m: 3000, sampled_at: now - 120, status: 'historical' } },
      cells: [{ radio: 'NR5G-SA', mcc: '460', mnc: '01', cell_id: '064C55101', tac: '63011', band: '78', rsrp: '-114' }] }
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route('**/scene-map-config.json', route => route.fulfill({ json: { amap: { enabled: false, key: '' } } }))
    await context.route('**/MapServer/tile/**', async route => {
      const response = await route.fetch({ timeout: 5000 }).catch(() => null)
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
    await expect(map.getByTestId('geo-location-description')).toContainText('中国 · 上海市 · 浦东新区')
    await expect(map.getByTestId('geo-location-description')).toContainText('所在国家：中国 · 所在城市：上海市')
    await expect(map.getByTestId('geo-address-details')).toContainText('上海市浦东新区示例路10号')
    await expect(map.getByTestId('geo-address-details')).toContainText('Google Geocoding')
    await expect(map.getByRole('combobox', { name: '地图引擎' })).toHaveValue('esri')
    await map.getByRole('button', { name: '标准道路图', exact: true }).click()
    await expect(map.locator('[data-layer="streets"]').first()).toBeAttached()
    await expect(map.locator('[data-layer="imagery"]')).toHaveCount(0)
    await map.getByRole('button', { name: '纯卫星图', exact: true }).click()
    await expect(map.locator('[data-layer="imagery"]').first()).toBeAttached()
    await expect(map.locator('[data-layer="transportation"]')).toHaveCount(0)
    await map.getByRole('button', { name: '卫星加路网', exact: true }).click()
    await expect(map.locator('[data-layer="transportation"]').first()).toBeAttached()
    await map.getByRole('combobox', { name: '地图引擎' }).selectOption('amap')
    await expect(map.locator('.map-engine-notice')).toContainText('当前使用 Esri')
    await map.getByRole('combobox', { name: '地图引擎' }).selectOption('esri')
    expect(await panel.getByRole('radio').first().evaluate(element => element.getBoundingClientRect().width)).toBeLessThanOrEqual(18)
    await expect(map.locator('.robot-point')).toBeVisible()
    await expect(map.locator('.accuracy-circle')).toBeVisible()
    await expect.poll(() => map.locator('.satellite-tile').evaluateAll(images => images.some(img => img.complete && img.naturalWidth > 0)), { timeout: 12000 }).toBe(true)
    const zoomBefore = Number(await map.locator('.map-controls > span').textContent())
    await map.getByRole('button', { name: '放大', exact: true }).click()
    await expect(map.locator('.map-controls > span')).toHaveText(String(zoomBefore + 1))
    await map.getByRole('button', { name: '缩小', exact: true }).click()
    await expect(map.locator('.map-controls > span')).toHaveText(String(zoomBefore))
    const viewport = map.locator('.satellite-viewport')
    const boundsBeforeDrag = await viewport.boundingBox()
    const centerBefore = await map.locator('.map-status > span').first().textContent()
    await page.mouse.move(boundsBeforeDrag.x + 60, boundsBeforeDrag.y + 140)
    await page.mouse.down()
    await page.mouse.move(boundsBeforeDrag.x + 120, boundsBeforeDrag.y + 180, { steps: 5 })
    await page.mouse.up()
    await expect(map.locator('.map-status > span').first()).not.toHaveText(centerBefore)
    await map.getByRole('button', { name: '回到定位位置', exact: true }).click()
    await expect(map.locator('.map-status > span').first()).toHaveText('31.200000, 121.400000')
    await expect(map.locator('.provider-label')).toContainText('Esri')
    await page.screenshot({ path: info.outputPath(`geo-location-${width}.png`) })
    await map.getByRole('button', { name: '全屏查看定位地图', exact: true }).click()
    await expect.poll(() => page.evaluate(() => document.fullscreenElement?.getAttribute('data-testid'))).toBe('robot-geolocation-map')
    await expect(map.getByRole('button', { name: '退出全屏', exact: true })).toBeVisible()
    await expect(map.getByTestId('geo-location-description')).toContainText('中国 · 上海市 · 浦东新区')
    await expect(map.locator('.robot-point')).toBeVisible()
    const fullscreenBounds = await map.boundingBox()
    expect(Math.round(fullscreenBounds.width)).toBe(width)
    expect(Math.round(fullscreenBounds.height)).toBe(1000)
    await page.screenshot({ path: info.outputPath(`geo-fullscreen-${width}.png`) })
    await map.getByRole('button', { name: '退出全屏', exact: true }).click()
    await expect.poll(() => page.evaluate(() => document.fullscreenElement === null)).toBe(true)
    await panel.getByRole('radio', { name: '基站定位', exact: true }).check()
    await expect(map.locator('.historical-position')).toBeVisible()
    await expect(map).toContainText('历史位置')
    await expect(map.locator('.map-controls > span')).not.toHaveText('18')
    await panel.getByRole('radio', { name: '5G 模组定位', exact: true }).check()
    await expect(map.locator('.satellite-state')).toContainText('能力待验证')
    await expect(map.locator('.robot-point')).toHaveCount(0)
    await expect(map.locator('.satellite-tile')).toHaveCount(0)
    await expect(map.getByTestId('geo-location-description')).toContainText('暂无位置说明')
    geo.sources.module_gnss = { source: 'module_gnss', status: 'no_coordinates' }
    geo.sources.cellular = { source: 'cellular', status: 'credentials_required', provider: 'opencellid' }
    await expect(map.locator('.satellite-state')).toContainText('模组查询已响应，未返回坐标', { timeout: 8000 })
    await panel.getByRole('radio', { name: '基站定位', exact: true }).check()
    await expect(map.locator('.satellite-state')).toContainText('需要定位服务密钥')
    await expect(panel.getByRole('link', { name: 'OpenCellID', exact: true })).toBeVisible()
    await expect(map.locator('.robot-point')).toHaveCount(0)
    await expect(map.locator('.satellite-tile')).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`geo-unavailable-${width}.png`) })
    const bounds = await panel.evaluate(element => ({ scroll: element.scrollWidth, width: element.clientWidth,
      right: element.getBoundingClientRect().right, viewport: innerWidth }))
    expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1)
    expect(bounds.right).toBeLessThanOrEqual(bounds.viewport + 1)
    expect(errors).toEqual([])
    await map.getByRole('link', { name: '高德地图配置' }).click()
    const guide = page.getByTestId('amap-setup')
    await expect(guide.getByRole('heading', { name: '高德地图接入' })).toBeVisible()
    await expect(guide).toContainText('Web端（JS API）')
    await expect(guide).toContainText('AMAP_SECURITY_JS_CODE_FILE')
    await page.screenshot({ path: info.outputPath(`amap-guide-${width}.png`) })
    expect(await guide.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
    await guide.getByRole('link', { name: '机器人', exact: true }).click()
    await expect(page.getByTestId('robot-geolocation')).toBeVisible()
  })
}
