import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

for (const width of [1440, 390]) {
  test(`AMap configuration saves credentials without reading back the security code at ${width}px`, async ({ context, page }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    await context.addInitScript(() => {
      localStorage.setItem('inspection_token', 'test-token')
      localStorage.setItem('inspection_user', JSON.stringify({ username: 'administrator', is_staff: true }))
    })
    let current = { enabled: false, key: '', security_code_configured: false, can_edit: true }
    const writes = []
    await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
    await context.route('**/scene-map-config.json', route => route.fulfill({ json: { amap: { enabled: current.enabled, key: current.key } } }))
    await context.route('**/api/map-services/amap/', route => {
      if (route.request().method() === 'PUT') {
        const body = route.request().postDataJSON()
        writes.push(body)
        current = { ...current, enabled: body.enabled, key: body.key, security_code_configured: current.security_code_configured || Boolean(body.security_code) }
      }
      return route.fulfill({ json: current })
    })
    await page.goto('/dashboard/map-services/amap')
    const form = page.getByTestId('amap-configuration')
    await expect(form.getByRole('button', { name: '保存配置' })).toBeEnabled()
    await form.getByRole('textbox', { name: '高德 JS Key', exact: true }).fill('a'.repeat(32))
    await form.getByLabel('高德安全密钥', { exact: true }).fill('b'.repeat(32))
    await form.getByRole('switch', { name: '启用高德' }).check()
    await form.getByRole('button', { name: '保存配置' }).click()
    await expect(form.getByRole('status')).toHaveText('配置已保存')
    expect(writes[0]).toEqual({ enabled: true, key: 'a'.repeat(32), security_code: 'b'.repeat(32) })
    await expect(form.getByLabel('高德安全密钥', { exact: true })).toHaveValue('')
    await expect(page.getByText('服务端安全码：已配置')).toBeVisible()
    await page.reload()
    await expect(form.getByRole('textbox', { name: '高德 JS Key', exact: true })).toHaveValue('a'.repeat(32))
    await expect(form.getByLabel('高德安全密钥', { exact: true })).toHaveValue('')
    await expect(form.getByRole('switch', { name: '启用高德' })).toBeChecked()
    await form.getByRole('switch', { name: '启用高德' }).uncheck()
    await form.getByRole('button', { name: '保存配置' }).click()
    expect(writes[1].security_code).toBe('')
    await expect(page.getByText('服务端安全码：已配置')).toBeVisible()
    await page.screenshot({ path: info.outputPath(`amap-configuration-${width}.png`) })
    expect(await page.getByTestId('amap-setup').evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
  })
}
