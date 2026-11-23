import { expect, test } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

const python = process.env.PYTHON || 'python3'
const panels = {
  'Image!color': '/camera/color/image_raw',
  'Image!depth': '/camera/depth/image_rect_raw',
  'Image!ir': '/camera/infra1/image_rect_raw',
  'Image!aligned': '/camera/aligned_depth_to_color/image_raw',
  '3D!points': '/camera/depth/color/points',
}

test.beforeEach(async ({ context }) => {
  await context.addInitScript(() => {
    localStorage.setItem('inspection_token', 'test-token')
    localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
  })
  await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
  await context.route(url => url.pathname.startsWith('/api/'), route => route.fulfill({ json: [] }))
})

for (const viewport of [{ width: 1600, height: 1000 }, { width: 390, height: 844 }]) {
  test(`five RealSense panels replace the shared map layout at ${viewport.width}px`, async ({ page, request }, info) => {
    await page.setViewportSize(viewport)
    const host = await request.get('/foxglove/')
    expect(await host.text()).toContain('3D!scene')
    const layout = await (await request.get('/layouts/realsense-5views.json')).json()
    expect(Object.keys(layout.configById).sort()).toEqual(Object.keys(panels).sort())

    await page.goto('/dashboard/realsense-views/1')
    const iframe = page.locator('iframe[title="RealSense 五视图"]')
    await expect(iframe).toBeVisible()
    const source = new URL(await iframe.getAttribute('src'), page.url())
    expect(new URL(source.searchParams.get('layoutUrl')).pathname).toBe('/layouts/realsense-5views.json')
    expect(new URL(source.searchParams.get('ds.url')).pathname).toBe('/realsense/ws')
    const frame = page.frameLocator('iframe[title="RealSense 五视图"]')
    for (const [id, topic] of Object.entries(panels)) {
      const panel = frame.getByTestId(`panel-mouseenter-container ${id}`)
      await expect(panel).toBeVisible()
      await expect(panel.locator('header')).toBeVisible()
      if (id.startsWith('Image!')) await expect(panel).toContainText(topic)
    }
    await expect(frame.getByTestId('panel-mouseenter-container 3D!scene')).toHaveCount(0)
    await expect(frame.getByTestId('AppMenuButton')).not.toBeVisible()
    await expect(page.locator('.scene-legend')).toHaveCount(0)
    await expect(frame.getByText('This panel encountered an unexpected error')).toHaveCount(0)

    const geometry = await iframe.evaluate(element => {
      const rect = element.getBoundingClientRect()
      return { top: rect.top, bottom: rect.bottom, right: rect.right, height: rect.height, width: innerWidth, viewportHeight: innerHeight }
    })
    expect(geometry.height).toBeGreaterThan(300)
    expect(geometry.right).toBeLessThanOrEqual(geometry.width)
    expect(geometry.bottom).toBeLessThanOrEqual(geometry.viewportHeight + 1)
    const canvas = frame.getByTestId('panel-mouseenter-container 3D!points').locator('canvas').first()
    await expect(canvas).toBeVisible()
    const target = info.outputPath(`pointcloud-${viewport.width}.png`)
    await canvas.screenshot({ path: target })
    const pixels = JSON.parse(execFileSync(python, ['-c', [
      'from PIL import Image, ImageChops',
      'import sys,json',
      'im=Image.open(sys.argv[1]).convert("RGB")',
      'background=Image.new("RGB",im.size,im.getpixel((0,0)))',
      'print(json.dumps({"bounds":ImageChops.difference(im,background).getbbox(),"size":im.size}))',
    ].join('\n'), target], { encoding: 'utf8' }))
    expect(pixels.bounds, 'point-cloud canvas must contain rendered pixels').not.toBeNull()
    const session = await page.context().newCDPSession(page)
    const screenshot = await session.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false })
    writeFileSync(info.outputPath(`realsense-${viewport.width}.png`), Buffer.from(screenshot.data, 'base64'))
    await session.detach()
  })
}
