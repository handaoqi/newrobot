import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`event location, separate satellite and blank missing evidence at ${width}px`, async ({ context, page }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    const description = '东区地图；外围巡检线；距东门 B 点 8.0 米；南门 A 点至东门 B 点航段，沿线已行 12.0 米 / 20.0 米，距航线 1.0 米；附近参考地址：北京市海淀区西土城路31-13号；周边参考地点：示例研究院（约169米）；基站参考位置，参考精度约104.5米'
    const records = [
      { id: 1, title: '发现障碍物，已停车', event_type: 'navigation_obstacle', robot_name: '巡检一号', status: 'pending', risk_label: '中', status_label: '待处理',
        detected_at: '2026-12-12T08:00:00Z', location_description: description, satellite_map_url: '/test-satellite.png',
        navigation_context: { rtk: { latitude: 39.9, longitude: 116.4 }, satellite_map: { status: 'ready', provider: 'amap', mode: 'hybrid' } } },
      { id: 2, title: '历史事件', robot_name: '巡检一号', location: '当前区域不能冒充事件位置', status: 'pending', status_label: '待处理', detected_at: '2026-12-12T07:00:00Z',
        location_description: '', satellite_map_url: '', navigation_context: {} },
      { id: 3, title: '卫星图生成中', robot_name: '巡检一号', status: 'pending', location_description: description,
        satellite_map_url: '', navigation_context: { satellite_map: { status: 'pending', preferred_provider: 'amap', mode: 'hybrid' } } },
    ]
    const satelliteFixture = process.env.EVENT_SATELLITE_TEST_IMAGE
      ? readFileSync(process.env.EVENT_SATELLITE_TEST_IMAGE)
      : Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=', 'base64')
    await context.route('**/test-satellite.png', route => route.fulfill({ contentType: 'image/png', body: satelliteFixture }))
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/events/') return route.fulfill({ json: { results: records, has_next: false } })
      if (path === '/api/events/3/') return route.fulfill({ json: { ...records[2], location_description: '高德更新地址：北京市海淀区西土城路10号', satellite_map_url: '/test-satellite.png', navigation_context: { satellite_map: { status: 'ready', provider: 'amap', mode: 'hybrid' } } } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/events')
    await expect(page.getByTestId('event-location-1')).toHaveText(description)
    await expect(page.getByTestId('event-location-detail')).toContainText(description)
    const satellite = page.getByTestId('event-satellite-detail')
    await expect(satellite.locator('img')).toBeVisible()
    await expect.poll(() => satellite.locator('img').evaluate(img => img.complete && img.naturalWidth > 0)).toBe(true)
    await expect(satellite.locator('strong')).toHaveText('高德卫星＋路网')
    await satellite.getByRole('button', { name: '全屏查看高德卫星＋路网', exact: true }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`event-location-${width}.png`), fullPage: true })
    await page.getByText('历史事件', { exact: true }).click()
    await expect(page.getByTestId('event-location-2')).toBeEmpty()
    await expect(page.getByTestId('event-location-detail').locator('p')).toBeEmpty()
    await expect(satellite.locator('img')).toHaveCount(0)
    await expect(page.getByTestId('event-satellite-empty-2')).toBeVisible()
    await expect(page.locator('img[src*="event-"]')).toHaveCount(0)
    await expect(page.getByText('当前区域不能冒充事件位置')).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`event-location-empty-${width}.png`), fullPage: true })
    await page.getByText('卫星图生成中', { exact: true }).click()
    await page.locator('.archive-field textarea').fill('正在复核的备注')
    await expect(satellite.locator('img')).toBeVisible({ timeout: 12000 })
    await expect(page.getByTestId('event-location-detail')).toContainText('高德更新地址：北京市海淀区西土城路10号')
    await expect(page.locator('.archive-field textarea')).toHaveValue('正在复核的备注')
    const geometry = await page.evaluate(() => ({ width: innerWidth, content: document.documentElement.scrollWidth }))
    expect(geometry.content).toBeLessThanOrEqual(geometry.width + 1)
    expect(errors).toEqual([])
  })
}
