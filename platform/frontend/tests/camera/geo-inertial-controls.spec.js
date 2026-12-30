import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390, 320]) {
  test(`stationary IMU reset and heading controls at ${width}px`, async ({ page, context }, info) => {
    test.setTimeout(60000)
    await page.setViewportSize({ width, height: 1000 })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const commands = []
    let online = true
    let observedAge = 0
    let inertial = { status: 'heading_unaligned', can_align: true, can_reanchor: true, can_reset: true,
      heading_reference: 'body', generation: 1, suggested_heading_deg: 90 }
    let pending = false
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route('**/scene-map-config.json', route => route.fulfill({ json: { amap: { enabled: false } } }))
    await context.route(url => url.pathname.startsWith('/api/'), route => {
      const path = new URL(route.request().url()).pathname
      const robot = { id: 1, code: 'imu-test', name: 'IMU测试机器人', tasks: [] }
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path === '/api/robots/1/status/') return route.fulfill({ json: { connection_status: online ? 'online' : 'offline',
        status: { geo_location: { enabled: true, inertial: { ...inertial, observed_at: Date.now() / 1000 - observedAge } },
          power: { available: true, percent: 80 } } } })
      if (path === '/api/robots/1/geo-location/' && route.request().method() === 'POST') {
        const command = route.request().postDataJSON()
        commands.push(command)
        if (command.action === 'reanchor') inertial = { ...inertial, status: 'heading_unaligned',
          can_align: true, align_blocked_reason: null }
        return route.fulfill({ status: 202, json: { command: { id: command.action, status: pending ? 'sent' : 'succeeded' } } })
      }
      if (path === '/api/robots/1/commands/reset_imu/') return route.fulfill({ json: { id: 'reset_imu', status: pending ? 'sent' : 'succeeded' } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const controls = page.locator('.geo-inertial-controls')
    await controls.scrollIntoViewIfNeeded()
    const heading = controls.getByRole('spinbutton')
    const align = controls.getByRole('button', { name: '对齐初始朝向', exact: true })
    const reanchor = controls.getByRole('button', { name: '重新获取 Google 锚点', exact: true })
    const reset = controls.getByRole('button', { name: '静止重置 IMU', exact: true })
    await expect(heading).toHaveValue('90')
    await heading.fill('37')
    inertial.suggested_heading_deg = 180
    await expect.poll(() => page.locator('.geo-inertial-controls').isVisible()).toBe(true)
    await align.click()
    expect(commands).toEqual([{ action: 'align_heading', heading_deg: 37 }])
    await expect(controls.getByRole('status')).toHaveText('朝向对齐已完成')
    await heading.fill('')
    await align.click()
    await expect(controls.getByRole('alert')).toContainText('初始朝向必须')
    expect(commands).toHaveLength(1)

    pending = true
    await reset.click()
    await expect(controls.getByRole('status')).toContainText('IMU 静止重置与校准')
    await expect(reset).toBeDisabled()
    await expect(align).toBeDisabled()
    await expect(heading).toBeDisabled()
    pending = false
    inertial = { status: 'anchor_unpaired', can_align: false, can_reanchor: true, can_reset: false,
      align_blocked_reason: 'anchor_unpaired', reset_blocked_reason: 'not_stationary',
      heading_reference: 'sensor_x', generation: 2, automatic_heading_blocked_reason: 'mounting_uncalibrated' }
    await expect(controls.getByRole('status')).toContainText('IMU 已重新初始化')
    await expect(reset).toHaveAttribute('title', '需要连续静止至少 1 秒', { timeout: 8000 })
    await expect(align).toHaveAttribute('title', '等待配对基站锚点')
    await expect(heading).toHaveValue('')
    await expect(controls).toContainText('BMI088 安装朝向未标定')
    await expect(controls.getByRole('status')).toContainText('基站锚点未配对，重新锚定可用')
    await expect(align).toBeDisabled()
    await expect(reanchor).toBeEnabled()
    const caption = controls.locator('.geo-heading-caption')
    await expect(heading).toHaveAccessibleName('BMI088 X轴朝向（°，北为0）')
    const captionLines = await caption.evaluate(element => {
      const range = document.createRange()
      range.selectNodeContents(element)
      return [...range.getClientRects()].map(rect => ({ top: rect.top, bottom: rect.bottom }))
    })
    expect(captionLines).toHaveLength(1)
    expect(commands).toEqual([{ action: 'align_heading', heading_deg: 37 }, { action: 'reset_imu' }])
    await controls.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`imu-reset-${width}.png`) })
    const dimensions = await controls.evaluate(element => ({ width: element.clientWidth, scroll: element.scrollWidth,
      right: element.getBoundingClientRect().right, viewport: innerWidth,
      buttons: [...element.querySelectorAll('button')].map(button => ({ width: button.offsetWidth, height: button.offsetHeight })) }))
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width + 1)
    expect(dimensions.right).toBeLessThanOrEqual(dimensions.viewport)
    expect(new Set(dimensions.buttons.map(button => `${button.width}x${button.height}`)).size).toBe(1)
    for (const button of dimensions.buttons) {
      expect(button.width).toBe(button.height)
      expect(button.width).toBeGreaterThanOrEqual(34)
    }

    await reanchor.click()
    await expect(controls.getByRole('status')).toHaveText('重新锚定已完成')
    await expect(align).toBeEnabled({ timeout: 8000 })
    await expect(controls).not.toContainText('等待配对基站锚点')
    expect(commands.at(-1)).toEqual({ action: 'reanchor' })
    await heading.fill('37')
    await align.click()
    expect(commands.at(-1)).toEqual({ action: 'align_heading', heading_deg: 37 })
    await expect(controls.getByRole('status')).toHaveText('朝向对齐已完成')

    inertial = { ...inertial, can_reanchor: false, can_align: false,
      align_blocked_reason: 'position_uncertainty', detail_reason: 'position_uncertainty' }
    await expect(reanchor).toHaveAttribute('title', 'IMU 位移误差越限', { timeout: 8000 })
    await expect(reanchor).toBeDisabled()
    await expect(controls.getByRole('status')).toContainText('IMU 位移误差越限')

    inertial = { ...inertial, can_reanchor: true, can_align: true, align_blocked_reason: null, detail_reason: null }
    observedAge = 20
    await expect(reanchor).toHaveAttribute('title', '设备离线或 IMU 状态已过期', { timeout: 8000 })
    await expect(reanchor).toBeDisabled()
    await expect(align).toBeDisabled()
    online = false
    inertial.can_reset = true
    inertial.reset_blocked_reason = null
    await expect(reset).toHaveAttribute('title', '设备离线或 IMU 状态已过期', { timeout: 8000 })
    await expect(reset).toBeDisabled()
    expect(errors).toEqual([])
  })
}
