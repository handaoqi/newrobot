import { expect, test } from '@playwright/test'
import { installTabletMocks } from './mock-api.js'

test('task localization displays inertial time and travel windows', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'tablet-2000-landscape-chromium', 'Run once in Chromium')
  await installTabletMocks(page, {
    authenticated: true,
    routeExecution: {
      id: 'imu-window', robot: 1, map_data: 20, task_name: 'IMU window',
      route_name: 'Test route', state: 'running', total_waypoints: 1,
      completed_waypoints: 0, current_waypoint_index: 0,
      route_snapshot: { navigation_strategy: 'imu_waypoint_auto', waypoints: [{ x: 1, y: 1 }] },
      events: [],
    },
  })
  await page.route('**/api/robots/1/status/**', route => route.fulfill({
    json: { robot_id: 1, connection_status: 'online', status: {
      localization_status: 'normal', map_id: 20,
      localization_quality: { decision: {
        navigation_strategy: 'imu_waypoint_auto', active_source: 'body_fused',
        phase: 'cruise', ready: true, inertial_active: true,
        inertial_elapsed_seconds: 8.2, inertial_max_seconds: 10,
        inertial_distance_m: 6.25, inertial_max_distance_m: 10,
      } },
    } },
  }))
  await page.goto('/dashboard/task-executions/imu-window')
  const timeRow = page.locator('.debug-row').filter({ hasText: '惯导时间窗口' })
  const distanceRow = page.locator('.debug-row').filter({ hasText: '惯导行驶窗口' })
  await expect(timeRow).toContainText('8.2 / 10.0 s')
  await expect(distanceRow).toContainText('6.25 / 10.0 m')
  for (const viewport of [{ width: 1280, height: 900 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport)
    await timeRow.scrollIntoViewIfNeeded()
    for (const row of [timeRow, distanceRow]) {
      await expect(row).toBeVisible()
      const fits = await row.evaluate(element => {
        const box = element.getBoundingClientRect()
        return [...element.children].every(child => {
          const bounds = child.getBoundingClientRect()
          return bounds.left >= box.left && bounds.right <= box.right + 1
        })
      })
      expect(fits).toBe(true)
    }
    await page.screenshot({ path: testInfo.outputPath(`inertial-window-${viewport.width}.png`) })
  }
})
