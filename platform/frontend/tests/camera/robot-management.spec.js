import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  test(`restored IMU and RealSense controls at ${viewport.width}px`, async ({ context, page }, info) => {
    await page.setViewportSize(viewport)
    const robot = {
      id: 1, code: 'test-robot', name: '测试机器人',
      camera_settings: { enabled: true, model: 'Video camera', width: 1280, height: 720, fps: 30 },
      realsense_settings: {
        enabled: true, model: 'Intel RealSense D435i',
        depth: true, color: true, infra: true, aligned_depth: true, pointcloud: true,
        emitter: true, width: 848, height: 480, fps: 30,
      },
    }
    const saved = []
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
        status: { imu_cross_check: { status: 'ok' }, raw_rtk: { quality: 'fixed', solution_satellites: 24 } },
      } })
      if (path === '/api/robots/1/realsense-settings/' && route.request().method() === 'POST') {
        const settings = route.request().postDataJSON()
        saved.push(settings)
        robot.realsense_settings = settings
        return route.fulfill({ json: { settings } })
      }
      return route.fulfill({ json: [] })
    })

    await page.goto('/dashboard/robots')
    await expect(page.locator('.status-facts span').filter({ hasText: '3588 IMU' })).toHaveText('3588 IMU 正常')
    const card = page.locator('.management-control-card').filter({ has: page.getByText('RealSense 设置', { exact: true }) })
    await expect(card).toContainText('Intel RealSense D435i')
    await expect(card.locator('select').nth(0)).toHaveValue('848x480')
    await expect(card.locator('select').nth(1)).toHaveValue('30')
    await expect(card.getByRole('switch')).toHaveCount(7)
    const switchTrack = await card.getByRole('switch').first().evaluate(element => {
      const track = getComputedStyle(element, '::before')
      return { width: track.width, height: track.height }
    })
    expect(switchTrack).toEqual({ width: '40px', height: '22px' })

    await card.locator('.switch-field').getByRole('switch').click()
    expect(saved).toHaveLength(0)
    await card.getByRole('button', { name: '保存 RealSense 设置' }).click()
    await expect.poll(() => saved.length).toBe(1)
    expect(saved[0]).toMatchObject({ enabled: false, model: 'Intel RealSense D435i', width: 848, height: 480, fps: 30 })
    await page.reload()
    await expect(card.locator('.switch-field').getByRole('switch')).toHaveAttribute('aria-checked', 'false')

    await card.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`robot-management-${viewport.width}.png`) })
    const geometry = await card.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { left: rect.left, right: rect.right, viewport: innerWidth, width: element.clientWidth, scrollWidth: element.scrollWidth }
    })
    expect(geometry.left).toBeGreaterThanOrEqual(0)
    expect(geometry.right).toBeLessThanOrEqual(geometry.viewport + 1)
    expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.width + 1)

    await card.getByRole('button', { name: '查看 5 视图' }).click()
    await expect(page).toHaveURL(/\/dashboard\/realsense-views\/1$/)
    const frame = page.locator('iframe[title="RealSense 五视图"]')
    await expect(frame).toBeVisible()
    const source = new URL(await frame.getAttribute('src'), page.url())
    expect(new URL(source.searchParams.get('layoutUrl')).pathname).toBe('/layouts/realsense-5views.json')
    expect(new URL(source.searchParams.get('ds.url')).pathname).toBe('/realsense/ws')
  })
}
