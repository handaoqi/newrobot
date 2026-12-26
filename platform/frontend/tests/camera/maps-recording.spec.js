import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  test(`map recording starts and stops without starting SLAM at ${viewport.width}px`, async ({ context, page }, info) => {
    await page.setViewportSize(viewport)
    const robot = { id: 1, code: 'recording-test', name: 'Recording Test', connection_status: 'online' }
    const commands = []
    const pageErrors = []
    let running = false
    let bagDir = ''
    page.on('pageerror', error => pageErrors.push(error.message))
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/mapping/status/') return route.fulfill({ json: {
        robot_id: 1,
        robot_code: robot.code,
        connection_status: 'online',
        mapping_state: 'idle',
        result: { state: 'idle', process_alive: false, mapping_type: 'indoor', rosbag: {
          running, bag_dir: bagDir, duration_seconds: 120, size_bytes: 1024,
          topics: ['/front_lidar', '/front_lidar/imu'],
        } },
      } })
      if (path.startsWith('/api/robots/1/mapping/') && route.request().method() === 'POST') {
        commands.push({ path, payload: route.request().postDataJSON() })
        if (path === '/api/robots/1/mapping/rosbag/start/') {
          running = true
          bagDir = '/bags/recording-test'
        } else if (path === '/api/robots/1/mapping/rosbag/stop/') {
          running = false
        }
        return route.fulfill({ status: 202, json: { command_id: `recording-${commands.length}`, status: 'created' } })
      }
      return route.fulfill({ json: [] })
    })

    await page.goto('/dashboard/tasks/maps')
    await expect(page.getByRole('button', { name: '纯录包模式（极速）' })).toHaveClass('active')
    const start = page.getByRole('button', { name: '开始录制 rosbag', exact: true })
    const stop = page.getByRole('button', { name: '停止并保存 rosbag', exact: true })
    await expect(start).toBeEnabled()
    await expect(stop).toBeDisabled()
    await start.click()
    await expect(page.locator('.rosbag-status')).toHaveClass(/is-recording/)
    await expect(stop).toBeEnabled()
    await expect(page.getByRole('button', { name: '正在录制 rosbag…', exact: true })).toBeDisabled()
    await stop.click()
    await expect(start).toBeEnabled()
    await expect(stop).toBeDisabled()
    await expect(page.locator('.rosbag-status')).toContainText('已停止并保存')
    await expect(page.locator('.rosbag-status')).toContainText('/bags/recording-test')
    expect(commands.map(command => command.path)).toEqual([
      '/api/robots/1/mapping/rosbag/start/',
      '/api/robots/1/mapping/rosbag/stop/',
    ])
    expect(commands[0].payload).toEqual({ map_name: '太阳宫园区 V1', label: '太阳宫园区 V1' })
    expect(commands[1].payload).toEqual({ reason: 'operator_stop' })
    expect(pageErrors).toEqual([])
    await page.locator('.mapping-mode-switch').scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`maps-recording-${viewport.width}.png`) })
    const bounds = await page.locator('.mapping-card').evaluate(element => ({
      width: element.clientWidth,
      scrollWidth: element.scrollWidth,
    }))
    expect(bounds.scrollWidth).toBeLessThanOrEqual(bounds.width + 1)
  })
}
