import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

async function mockSpeakers(context) {
  const robot = { id: 1, code: 'volume-test', name: '测试机器人', tasks: [] }
  const commands = []
  const failures = new Set()
  const volumes = { speaker_3588: 35, speaker_nx: 40, speaker_3588_bluetooth: 45 }
  let complete = false
  const snapshot = () => ({
    bluetooth_3588: { available: true, powered: true, selected_address: '4B:5C:9B:45:47:B0', devices: [] },
    ...Object.fromEntries(Object.entries(volumes).map(([target, volume]) => [target, {
      online: true, volume_percent: volume, device: target === 'speaker_3588_bluetooth' ? 'TG-117' : undefined,
    }])),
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
      return route.fulfill({ status: 202, json: { id: String(commands.length), status: 'created' } })
    }
    const match = path.match(/^\/api\/robots\/1\/commands\/(\d+)\/$/)
    if (match) {
      const command = commands[Number(match[1]) - 1]
      if (command.action === 'audio_bluetooth') return route.fulfill({ json: {
        id: match[1], status: 'succeeded', result_payload: snapshot(),
      } })
      if (!complete) return route.fulfill({ json: { id: match[1], status: 'running' } })
      const { target, volume } = command.payload
      if (failures.has(target)) return route.fulfill({ json: {
        id: match[1], status: 'failed', error_message: '设备音量设置失败，请确认扬声器连接后重试',
      } })
      volumes[target] = volume
      return route.fulfill({ json: { id: match[1], status: 'succeeded', result_payload: {
        target, volume, ...(target === 'speaker_3588_bluetooth' ? snapshot() : {}),
      } } })
    }
    return route.fulfill({ json: [] })
  })
  return { commands, failures, finish: () => { complete = true } }
}

for (const width of [1440, 390]) {
  test(`speaker drafts send once per changed target on save at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const device = await mockSpeakers(context)
    await page.goto('/dashboard/robots')
    const panel = page.getByTestId('speaker-volume-settings')
    const save = panel.getByRole('button', { name: '保存扬声器音量', exact: true })
    await expect(save).toBeDisabled()
    const changes = [
      ['3588 告警音响音量', 'speaker_3588', 55],
      ['NX 扬声器音量', 'speaker_nx', 60],
      ['3588 蓝牙扬声器音量', 'speaker_3588_bluetooth', 65],
    ]
    for (const [name, , volume] of changes) {
      const slider = panel.getByRole('slider', { name, exact: true })
      await slider.fill(String(volume - 10))
      await slider.fill(String(volume))
    }
    await page.waitForTimeout(600)
    expect(device.commands).toHaveLength(0)
    await page.getByRole('button', { name: '刷新蓝牙状态', exact: true }).click()
    await expect(page.getByText('状态已更新', { exact: true })).toBeVisible()
    for (const [name, , volume] of changes) {
      await expect(panel.getByRole('slider', { name, exact: true })).toHaveValue(String(volume))
    }
    await save.click()
    await expect(save).toBeDisabled()
    await save.dispatchEvent('click')
    await expect.poll(() => device.commands.filter(command => command.action === 'audio_volume').length).toBe(3)
    expect(device.commands.filter(command => command.action === 'audio_volume')).toEqual(changes.map(([, target, volume]) => ({
      action: 'audio_volume', payload: { target, volume },
    })))
    for (const [name] of changes) await expect(panel.getByRole('slider', { name, exact: true })).toBeDisabled()
    device.finish()
    await expect(panel.getByText('音量下发成功', { exact: true })).toHaveCount(3)
    await expect(panel.getByRole('slider', { name: changes[0][0], exact: true })).toBeEnabled()
    await expect(save).toBeDisabled()
    await panel.scrollIntoViewIfNeeded()
    await panel.screenshot({ path: info.outputPath(`speaker-save-${width}.png`) })
    expect(await panel.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
  })

  test(`saving again retries only failed speaker at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const device = await mockSpeakers(context)
    device.failures.add('speaker_nx')
    device.finish()
    await page.goto('/dashboard/robots')
    const panel = page.getByTestId('speaker-volume-settings')
    const save = panel.getByRole('button', { name: '保存扬声器音量', exact: true })
    await panel.getByRole('slider', { name: '3588 告警音响音量', exact: true }).fill('25')
    await panel.getByRole('slider', { name: 'NX 扬声器音量', exact: true }).fill('42')
    await save.click()
    await expect(panel.getByText('音量下发成功', { exact: true })).toHaveCount(1)
    await expect(panel.getByText('下发失败：设备音量设置失败，请确认扬声器连接后重试', { exact: true })).toBeVisible()
    await expect(save).toBeEnabled()
    await panel.scrollIntoViewIfNeeded()
    await panel.screenshot({ path: info.outputPath(`speaker-save-failed-${width}.png`) })
    expect(await panel.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    device.failures.clear()
    await save.click()
    await expect(panel.getByText('音量下发成功', { exact: true })).toHaveCount(2)
    await expect(save).toBeDisabled()
    expect(device.commands).toEqual([
      { action: 'audio_volume', payload: { target: 'speaker_3588', volume: 25 } },
      { action: 'audio_volume', payload: { target: 'speaker_nx', volume: 42 } },
      { action: 'audio_volume', payload: { target: 'speaker_nx', volume: 42 } },
    ])
  })
}
