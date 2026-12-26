import { expect, test } from '@playwright/test'
import { installTabletMocks } from '../tablet/mock-api.js'

for (const width of [1440, 390]) {
  test(`3588 alert preview remains usable with NX offline at ${width}px`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    await installTabletMocks(page, { authenticated: true })
    const previewRequests = []
    let resultPolls = 0
    let bluetooth = { online: true, volume_percent: 100, muted: false, device: 'TG-117' }
    await page.route('**/api/robots/1/status/', route => route.fulfill({ json: { status: {
      audio: {
        speaker_3588: { online: true, volume_percent: 75 },
        speaker_nx: { online: false, volume_percent: null },
        speaker_3588_bluetooth: bluetooth,
      },
    } } }))
    await page.route('**/api/alert-skills/', route => route.fulfill({ json: [{
      skill_key: 'avoidance', display_name: '避障告警', enabled: true, template: { id: 1 },
    }] }))
    await page.route('**/api/alert-skills/avoidance/preview/', route => {
      previewRequests.push(route.request().postDataJSON())
      return route.fulfill({ json: { command: { id: 91, status: 'queued' } } })
    })
    await page.route('**/api/robots/1/commands/91/', route => {
      resultPolls += 1
      return route.fulfill({ json: { id: 91, status: 'finished', response_payload: {
        playback_mode: 'single_3588', active_outputs: ['3588'], unavailable_outputs: { nx: 'USB audio unavailable' },
      } } })
    })

    await page.goto('/dashboard/overview')
    await expect(page.locator('.alert-skill-heading')).toContainText('三音响同步播报')
    await expect(page.locator('.alert-skill-badges')).toContainText('三音响')
    const status = page.locator('.alert-audio-status')
    await expect(status.locator('span').filter({ hasText: 'NX扩音扬声器' })).toHaveClass('offline')
    await expect(status.locator('span').filter({ hasText: '3588告警对讲音响' })).toContainText('75%')
    await expect(page.getByTestId('alert-bluetooth-speaker')).toContainText('已连接 · 100%')
    await expect(page.getByTestId('alert-bluetooth-speaker')).toContainText('TG-117')
    await expect(page.getByTestId('alert-bluetooth-speaker')).toContainText('3588蓝牙扩音器')
    const skill = page.locator('.alert-skill-row').filter({ hasText: '避障告警' })
    await expect(skill.getByRole('button', { name: '试播', exact: true })).toBeEnabled()
    await expect(skill.getByRole('button', { name: '试播', exact: true })).toHaveAttribute('title', '使用在线音响试播')
    await skill.getByRole('button', { name: '试播', exact: true }).click()
    await expect(page.getByText('避障告警：3588告警对讲音响试播完成（NX扩音扬声器不可用）', { exact: true })).toBeVisible()
    expect(previewRequests).toEqual([{ robot_id: 1 }])
    expect(resultPolls).toBeGreaterThan(0)
    await status.scrollIntoViewIfNeeded()
    await status.screenshot({ path: info.outputPath(`alert-speakers-${width}.png`) })
    expect(await status.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    await expect.poll(() => status.locator('span').evaluateAll(elements => elements.every(element => element.scrollWidth <= element.clientWidth + 1))).toBe(true)
    await page.locator('.alert-skill-config').screenshot({ path: info.outputPath(`alert-description-${width}.png`) })

    bluetooth = { ...bluetooth, online: false }
    await page.reload()
    await expect(page.getByTestId('alert-bluetooth-speaker')).toContainText('未连接')
    await expect(page.getByTestId('alert-bluetooth-speaker')).toHaveClass('offline')
    bluetooth = { ...bluetooth, online: true, muted: true }
    await page.reload()
    await expect(page.getByTestId('alert-bluetooth-speaker')).toContainText('已连接 · 静音')
    await expect(page.getByTestId('alert-bluetooth-speaker')).not.toHaveClass('offline')

    await page.goto('/dashboard/robots')
    const volume = page.locator('.management-control-card').filter({ hasText: '扬声器音量' })
    await expect(volume.locator('label').filter({ hasText: '3588 告警音响' }).getByRole('slider')).toBeEnabled()
    await expect(volume.locator('label').filter({ hasText: 'NX 扬声器' }).getByRole('slider')).toBeDisabled()
    await volume.scrollIntoViewIfNeeded()
    await volume.screenshot({ path: info.outputPath(`speaker-volumes-${width}.png`) })
    expect(await volume.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
  })
}
