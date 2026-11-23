import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const [kind, title] of [['camera', '视频摄像头设置'], ['realsense', 'RealSense 设置']]) {
  test(`${kind} selects the measured profile after querying and reopening`, async ({ context, page }) => {
    const settingsKey = `${kind}_settings`
    const robot = { id: 1, code: 'test-robot', name: '测试机器人', [settingsKey]: {
      enabled: true, width: 0, height: 0, fps: 0,
      capabilities: { current: { width: 1024, height: 768, fps: 25 } },
    } }
    let saved = null
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    })
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route(url => url.pathname.startsWith('/api/'), async route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/robots/') return route.fulfill({ json: [robot] })
      if (path === '/api/robots/1/') return route.fulfill({ json: robot })
      if (path.endsWith(`/${kind}-capabilities/`)) return route.fulfill({ json: { command_id: 'query' } })
      if (path.endsWith('/commands/query/')) return route.fulfill({ json: {
        status: 'succeeded', result_payload: {
          resolutions: [{ width: 640, height: 480 }], fps: [15],
          current: { width: 848, height: 480, fps: 30 },
        },
      } })
      if (path.endsWith(`/${kind}-settings/`) && route.request().method() === 'POST') {
        saved = route.request().postDataJSON()
        robot[settingsKey] = saved
        return route.fulfill({ json: { settings: saved } })
      }
      return route.fulfill({ json: [] })
    })
    await page.goto('/dashboard/robots')
    const card = page.locator('.management-control-card').filter({ has: page.getByText(title, { exact: true }) })
    await expect(card.locator('select').nth(0)).toHaveValue('1024x768')
    await expect(card.locator('select').nth(1)).toHaveValue('25')
    await card.getByRole('button', { name: '刷新能力', exact: true }).click()
    await expect(card.locator('select').nth(0)).toHaveValue('848x480')
    await expect(card.locator('select').nth(1)).toHaveValue('30')
    await expect.poll(() => saved).toMatchObject({ width: 848, height: 480, fps: 30 })
    await page.reload()
    await expect(card.locator('select').nth(0)).toHaveValue('848x480')
    await expect(card.locator('select').nth(1)).toHaveValue('30')
  })
}
