import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

if (process.env.VEHICLE_TEST_BASE_URL) {
  test.use({ baseURL: process.env.VEHICLE_TEST_BASE_URL, ignoreHTTPSErrors: true })
}

for (const width of [1440, 390]) {
  test(`monitoring displays six distinct categories at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const robot = { id: 1, code: 'vehicle-test', name: '检测测试', location: '测试区', recent_events: [], play_urls: {} }
    const labels = ['bicycle', 'motorcycle', 'car', 'truck', 'person', 'dog']
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/dashboard/overview/') return route.fulfill({ json: {
        header: { device_code: robot.code, today_alerts: 0, current_location: '测试区' },
        summary: {}, latest_robot: robot,
      } })
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path === '/api/robots/1/status/') return route.fulfill({ json: { connection_status: 'online', status: {} } })
      if (path === '/api/robots/1/person-detections/') return route.fulfill({ json: {
        available: true, frame_width: 1280, frame_height: 720,
        detections: labels.map((label, i) => ({ label, confidence: 0.92, track_id: `target-${i}`,
          bbox: { x: 440 + (i%3)*160, y: 190 + Math.floor(i/3)*170, width: 140, height: 140 } })),
      } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/overview')
    await expect(page.locator('.bicycle-detection-box')).toHaveCount(6)
    for (const [i, label] of labels.entries()) {
      await expect(page.locator(`[data-category="${label}"] span`)).toContainText(['自行车', '摩托车', '汽车', '卡车', '人', '动物'][i])
    }
    await page.screenshot({ path: info.outputPath(`vehicles-${width}.png`), fullPage: true })
    expect(await page.locator('.bicycle-detection-box span').evaluateAll(nodes =>
      nodes.every(node => node.getBoundingClientRect().width <= node.parentElement.getBoundingClientRect().width))).toBe(true)
  })
}
