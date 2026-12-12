import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  for (const motionAvailable of [false, true]) {
    test(`sensor query and parameters at ${width}px, motion=${motionAvailable}`, async ({ context, page }, info) => {
      await page.setViewportSize({ width, height: 1000 })
      const robot = { id: 1, code: 'sensor-test', name: '传感器测试', realsense_settings: { enabled: true } }
      const writes = []
      const bodyImus = { icm42688p: { model: 'ICM-42688-P', device: '/dev/ttyS1', baud: 921600, reported_hz: 994,
        parameters: { output_topic: '/imu/body', source_topic: 'attitude_data', frame_id: 'base_link' },
        last_calibration_audit: '2026-11-24', last_calibration_audit_valid: true },
        bmi088: { model: 'BMI088', bus: 'SPI3', accel_range_g: 6, gyro_range_dps: 500, accel_odr_hz: 800, gyro_odr_hz: 1000, reported_hz: 795.7,
          parameters: { topic: '/imu/bmi088', frame_id: 'bmi088_link', publish_rate: 800, 'calibration.intrinsics_calibrated': false, 'calibration.temperature_calibrated': false, 'mounting.calibrated': false, 'calibration.source': 'generic_defaults' } } }
      let rejectRealsense = true
      const realsense = {
        model: 'RealSense D435I', serial: 'test-serial', firmware: '5.15.1.55', usb_type: '2.1',
        current: { width: 640, height: 480, fps: 15 },
        parameters: { enable_accel: false, enable_gyro: false, accel_fps: 250, gyro_fps: 400, unite_imu_method: 0, linear_accel_cov: 0.01, angular_velocity_cov: 0.01 },
        imu: { model: 'BMI085', available: motionAvailable, driver_available: motionAvailable,
          accel_rates_hz: motionAvailable ? [100, 250] : [], gyro_rates_hz: motionAvailable ? [200, 400] : [],
          accel_topic: '/camera/accel/sample', gyro_topic: '/camera/gyro/sample', combined_topic: '/camera/imu' },
      }
      const lidar = { model: 'Livox MID-360', ip: '192.168.123.20', driver_available: true,
        parameters_source: 'driver_readback', point_topic: '/front_lidar', frame_id: 'livox_frame',
        parameters: { publish_freq: 10, qos_reliability: 0, lidar_queue_size: 10, imu_queue_size: 100 },
        publish_rates_hz: [5, 10, 20, 50], imu: { model: 'ICM40609', model_source: 'manufacturer_specification', axes: 6, nominal_rate_hz: 200, topic: '/front_lidar/imu' } }
      await context.addInitScript(() => {
        localStorage.setItem('inspection_token', 'test-token')
        localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
      })
      await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
      await context.route(url => url.pathname.startsWith('/api/'), route => {
        const path = new URL(route.request().url()).pathname
        if (path === '/api/robots/') return route.fulfill({ json: [robot] })
        if (path === '/api/robots/1/') return route.fulfill({ json: robot })
        if (path.endsWith('/imu-capabilities/')) return route.fulfill({ json: { command_id: 'imu-query' } })
        if (path.endsWith('/commands/imu-query/')) return route.fulfill({ json: { status: 'succeeded', result_payload: bodyImus } })
        if (path.endsWith('/imu-settings/')) {
          writes.push({ kind: 'imu', ...route.request().postDataJSON() })
          return route.fulfill({ json: { dispatched: false } })
        }
        for (const kind of ['realsense', 'lidar']) {
          if (path.endsWith(`/${kind}-capabilities/`)) return route.fulfill({ json: { command_id: `${kind}-query` } })
          if (path.endsWith(`/commands/${kind}-query/`)) return route.fulfill({ json: { status: 'succeeded', result_payload: kind === 'realsense' ? realsense : lidar } })
          if (path.endsWith(`/${kind}-settings/`) && route.request().method() === 'POST') {
            const body = route.request().postDataJSON()
            writes.push({ kind, ...body })
            return route.fulfill({ json: { dispatched: !body.persist_only, command_id: body.persist_only ? null : `${kind}-apply` } })
          }
        }
        if (path.endsWith('/commands/realsense-apply/')) return route.fulfill({ json: rejectRealsense
          ? { status: 'failed', error_message: 'Driver rejected parameter update' }
          : { status: 'succeeded', result_payload: { applied: true } } })
        if (path.endsWith('/commands/lidar-apply/')) return route.fulfill({ json: { status: 'succeeded', result_payload: { applied: true } } })
        return route.fulfill({ json: [] })
      })
      await page.goto('/dashboard/robots')
      const camera = page.locator('.management-control-card').filter({ has: page.getByText('RealSense 设置', { exact: true }) })
      await camera.getByRole('button', { name: '刷新能力', exact: true }).click()
      await expect(camera).toContainText('BMI085')
      await expect(camera).toContainText('5.15.1.55')
      await expect.poll(() => writes.filter(write => write.kind === 'realsense').length).toBe(1)
      expect(writes[0].persist_only).toBe(true)
      const imu = page.getByTestId('realsense-imu-settings')
      if (motionAvailable) {
        await imu.getByRole('switch').nth(0).click()
        await imu.getByRole('switch').nth(1).click()
        await imu.locator('select').nth(2).selectOption('2')
        await camera.getByRole('button', { name: '保存 RealSense 设置' }).click()
        await expect(camera).toContainText('Driver rejected parameter update')
        rejectRealsense = false
        await camera.getByRole('button', { name: '保存 RealSense 设置' }).click()
        await expect(camera).toContainText('RealSense 配置已执行')
        expect(writes.at(-1).parameters).toMatchObject({ enable_accel: true, enable_gyro: true, gyro_fps: 400, accel_fps: 250, unite_imu_method: 2 })
      } else {
        await expect(imu).toContainText('未枚举')
        await expect(imu.getByRole('switch').first()).toBeDisabled()
        await expect(imu.locator('select').first()).toBeDisabled()
      }
      await imu.screenshot({ path: info.outputPath(`realsense-imu-${width}-${motionAvailable}.png`) })
      const body = page.getByTestId('body-imu-settings')
      await body.getByRole('button', { name: '查询双 IMU 信息' }).click()
      const bmi = page.getByTestId('body-imu-bmi088')
      await expect(bmi).toContainText('800 Hz')
      await expect(bmi).toContainText('1000 Hz')
      await expect(bmi).toContainText('±6 g')
      await expect(bmi).toContainText('未实机标定')
      await expect(page.getByTestId('body-imu-icm42688p')).toContainText('/dev/ttyS1 / 921600 baud')
      await expect.poll(() => writes.filter(write => write.kind === 'imu').length).toBe(1)
      expect(writes.at(-1).persist_only).toBe(true)
      await body.screenshot({ path: info.outputPath(`body-imu-${width}.png`) })
      const radar = page.getByTestId('lidar-settings')
      await radar.getByRole('button', { name: '查询设备信息' }).click()
      await expect(radar).toContainText('Livox MID-360')
      await expect(radar).toContainText('200 Hz（标称）')
      await expect(radar).toContainText('ICM40609（厂商规格）')
      await expect.poll(() => writes.filter(write => write.kind === 'lidar').length).toBe(1)
      expect(writes.at(-1).persist_only).toBe(true)
      await radar.locator('select').nth(0).selectOption('20')
      await radar.locator('input').nth(1).fill('200')
      await radar.getByRole('button', { name: '保存雷达参数' }).click()
      await expect(radar).toContainText('雷达参数已应用并回读确认')
      expect(writes.at(-1).parameters).toMatchObject({ publish_freq: 20, imu_queue_size: 200 })
      await radar.scrollIntoViewIfNeeded()
      await page.screenshot({ path: info.outputPath(`sensors-${width}-${motionAvailable}.png`) })
      for (const element of [radar, imu, body]) {
        const geometry = await element.evaluate(node => ({ right: node.getBoundingClientRect().right, viewport: innerWidth, width: node.clientWidth, scroll: node.scrollWidth }))
        expect(geometry.right).toBeLessThanOrEqual(geometry.viewport + 1)
        expect(geometry.scroll).toBeLessThanOrEqual(geometry.width + 1)
      }
    })
  }
}
