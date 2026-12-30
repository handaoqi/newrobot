import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`Bluetooth device and independent volume controls at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const address = '4B:5C:9B:45:47:B0'
    const robot = { id: 1, code: 'audio-test', name: '测试机器人', tasks: [] }
    const commands = []
    let connected = false
    let volume = 100
    let scanned = false
    const snapshot = () => ({
      bluetooth_3588: { available: true, powered: true, selected_address: address, devices: scanned || connected ? [{ address, name: 'TG-117', connected, paired: true }] : [] },
      speaker_3588_bluetooth: { online: connected, address, device: 'TG-117', volume_percent: volume },
    })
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
        connection_status: 'online', status: { audio: snapshot(), power: { available: true, percent: 80 } },
      } })
      if (path === '/api/robots/1/commands/' && route.request().method() === 'POST') {
        const command = route.request().postDataJSON()
        commands.push(command)
        if (command.action === 'audio_bluetooth') {
          if (command.payload.operation === 'scan') scanned = true
          if (command.payload.operation === 'connect') connected = true
          if (command.payload.operation === 'disconnect') connected = false
        } else if (command.action === 'audio_volume') volume = command.payload.volume
        return route.fulfill({ status: 202, json: { id: 'bt-command', status: 'created' } })
      }
      if (path === '/api/robots/1/commands/bt-command/') return route.fulfill({ json: {
        id: 'bt-command', status: 'succeeded', result_payload: snapshot(),
      } })
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const slider = page.getByRole('slider', { name: '3588 蓝牙扬声器音量' })
    await expect(slider).toBeDisabled()
    await page.getByRole('button', { name: '扫描蓝牙音响', exact: true }).click()
    await expect(page.getByRole('status').filter({ hasText: '扫描完成' })).toBeVisible()
    await page.getByRole('combobox', { name: '3588 蓝牙音响设备' }).selectOption(address)
    await page.locator('.bluetooth-connect').click()
    await expect(slider).toBeEnabled()
    await slider.fill('45')
    await slider.fill('72')
    await slider.dispatchEvent('input')
    await page.waitForTimeout(600)
    expect(commands.filter(command => command.action === 'audio_volume')).toHaveLength(0)
    await page.getByRole('button', { name: '保存扬声器音量', exact: true }).click()
    await expect(page.getByText('音量下发成功', { exact: true })).toBeVisible()
    expect(commands.filter(command => command.action === 'audio_volume')).toEqual([{
      action: 'audio_volume', payload: { target: 'speaker_3588_bluetooth', volume: 72 },
    }])
    await expect(page.getByRole('button', { name: '保存扬声器音量', exact: true })).toBeDisabled()
    const panel = page.locator('.bluetooth-control')
    await panel.scrollIntoViewIfNeeded()
    await page.screenshot({ path: info.outputPath(`bluetooth-${width}.png`) })
    const bounds = await panel.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { left: rect.left, right: rect.right, viewport: innerWidth, width: element.clientWidth, scroll: element.scrollWidth }
    })
    expect(bounds.left).toBeGreaterThanOrEqual(0)
    expect(bounds.right).toBeLessThanOrEqual(bounds.viewport + 1)
    expect(bounds.scroll).toBeLessThanOrEqual(bounds.width + 1)
    await page.getByRole('button', { name: '断开蓝牙音响', exact: true }).click()
    await expect(slider).toBeDisabled()
    expect(commands.filter(command => command.action === 'audio_bluetooth').map(command => command.payload.operation)).toEqual(['scan', 'connect', 'disconnect'])
  })
}
