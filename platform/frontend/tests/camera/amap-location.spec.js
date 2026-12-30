import { expect, test } from '@playwright/test'
import { defaultRuntimeConfig } from '../../src/services/runtimeConfig.js'

async function prepare(context, { sdk = true, fullscreen = false, webgl = true } = {}) {
  await context.addInitScript(({ sdk, fullscreen, webgl }) => {
    localStorage.setItem('inspection_token', 'test-token')
    localStorage.setItem('inspection_user', JSON.stringify({ username: 'operator' }))
    if (fullscreen) Element.prototype.requestFullscreen = undefined
    if (!sdk) return
    const state = window.__amap = { maps: [], markers: [], unitLayers: [], addresses: [], searches: [], destroyed: 0 }
    class Overlay {
      constructor(options = {}) { this.options = options; this.events = {}; state.markers.push(this) }
      on(name, callback) { this.events[name] = callback }
      setPosition(value) { this.position = value }
      setCenter(value) { this.center = value }
      setRadius(value) { this.radius = value }
      setPath(value) { this.path = value }
      setRank(value) { this.options.rank = value }
      setIcon(value) { this.options.icon = { ...this.options.icon, ...value } }
      setText(value) { this.options.text = { ...this.options.text, ...value } }
      show() { this.visible = true }
      hide() { this.visible = false }
    }
    class Map {
      constructor(host, options) { this.host = host; this.options = options; this.zoom = options.zoom; this.events = {}; this.setLayers(options.layers); state.maps.push(this) }
      setLayers(layers) { this.rawLayers = [...layers]; this.layers = layers.map(layer => layer.type).filter(Boolean) }
      getLayers() { return this.rawLayers }
      setFeatures(features) { this.features = features }
      addControl() {}
      add(values) { this.setLayers([...this.rawLayers, ...(Array.isArray(values) ? values : [values])]) }
      remove(values) { this.setLayers(this.rawLayers.filter(layer => !values.includes(layer))) }
      resize() {}
      on(name, callback) { this.events[name] = callback; if (name === 'complete') queueMicrotask(callback) }
      setCenter(value) { this.center = value; this.centerChanges = (this.centerChanges || 0) + 1 }
      setZoom(value) { this.zoom = value; this.events.zoomchange?.() }
      getZoom() { return this.zoom }
      destroy() { state.destroyed++ }
    }
    class TileLayer {
      constructor(options = {}) { this.type = options.id === 'amap-road-labels' ? 'roadnet' : 'standard'; this.options = options }
      setTileUrl(value) { this.tileUrl = value }
    }
    TileLayer.Satellite = class extends TileLayer { constructor(options) { super(options); this.type = 'satellite' } }
    TileLayer.RoadNet = class extends TileLayer { constructor(options) { super(options); this.type = 'roadnet' } }
    class LabelsLayer {
      constructor(options) { this.options = options; state.unitLayers.push(this) }
      add(items) { this.items = items }
      clear() { this.items = [] }
      show() { this.visible = true }
      hide() { this.visible = false }
    }
    window.AMap = {
      Browser: { isWebGL: webgl },
      Map, TileLayer, LabelsLayer, LabelMarker: Overlay, createDefaultLayer: () => new TileLayer(), Marker: Overlay, Circle: Overlay, Polyline: Overlay, Scale: class {}, Pixel: class {},
      plugin: (_names, callback) => callback(),
      Geocoder: class {
        getAddress(center, callback) {
          state.addresses.push(center)
          callback('complete', { regeocode: { formattedAddress: '北京市海淀区中关村南大街10号',
            addressComponent: { province: '北京市', city: [], district: '海淀区', streetNumber: { street: '中关村南大街', number: '10号' } } } })
        }
      },
      PlaceSearch: class {
        searchNearBy(_keyword, center, radius, callback) {
          state.searches.push({ center, radius })
          callback('complete', { poiList: { pois: [{ id: 'unit-1', name: '示例研究院', type: '科教文化服务;科研机构',
            address: '中关村南大街10号', distance: 120, location: { lng: center[0] + .001, lat: center[1] } },
          { id: 'unit-2', name: '示例图书馆', type: '科教文化服务;图书馆', address: '中关村南大街12号', distance: 160,
            location: { lng: center[0] - .001, lat: center[1] + .001 } }] } })
        }
      },
      InfoWindow: class {
        setContent(content) { state.popup = content.textContent }
        open() {}
        close() {}
      },
    }
  }, { sdk, fullscreen, webgl })
  await context.route('**/modules.json', route => route.fulfill({ json: defaultRuntimeConfig() }))
  await context.route('**/scene-map-config.json', route => route.fulfill({ json: {
    amap: { enabled: true, key: 'mock-public-key', serviceHost: '/api/amap-service' },
  } }))
  const state = { commands: [], commandDone: false, available: true }
  await context.route(url => url.pathname.startsWith('/api/'), route => {
    const path = new URL(route.request().url()).pathname
    const robot = { id: 1, code: 'geo-test', name: '定位测试机器人', tasks: [] }
    if (path === '/api/robots/') return route.fulfill({ json: [robot] })
    if (path === '/api/robots/1/') return route.fulfill({ json: robot })
    if (path === '/api/robots/1/geo-location/' && route.request().method() === 'POST') {
      state.commands.push(route.request().postDataJSON())
      state.commandDone = false
      return route.fulfill({ status: 202, json: { command: { id: 'geo-command', status: 'pending' } } })
    }
    if (path === '/api/robots/1/commands/geo-command/') return route.fulfill({ json: {
      id: 'geo-command', status: state.commandDone ? 'failed' : 'accepted', error_message: state.commandDone ? 'Google 请求冷却中' : '',
    } })
    if (path === '/api/robots/1/status/') {
      const point = { source: 'cellular_imu', status: 'valid', estimated: true, latitude: 39.9616055, longitude: 116.3520713,
        coordinate_system: 'WGS84', sampled_at: Date.now() / 1000, accuracy_m: null, anchor_accuracy_m: 104.499, relative_uncertainty_m: .3 }
      return route.fulfill({ json: { connection_status: 'online', status: { geo_location: {
        enabled: true, selected: state.available ? point : { status: 'unavailable' }, sources: { cellular_imu: point },
        inertial: { status: 'ready', can_align: true, can_reanchor: true, alignment_source: 'manual' },
      } } } })
    }
    return route.fulfill({ json: [] })
  })
  return state
}

test('unsupported WebGL falls back to Esri while retaining actual AMap place details', async ({ context, page }) => {
  await prepare(context, { webgl: false })
  await page.goto('/dashboard/robots')
  const panel = page.getByTestId('robot-geolocation')
  await panel.getByRole('combobox', { name: '地图引擎' }).selectOption('amap')
  await expect(panel.getByTestId('amap-viewport')).toHaveCount(0)
  await expect(panel.getByText(/当前浏览器不支持 WebGL/)).toBeVisible()
  await expect(panel.getByTestId('geo-address-details')).toContainText('示例研究院')
  expect(await page.evaluate(() => window.__amap.maps.length)).toBe(0)
})

for (const width of [1440, 390]) {
  test(`AMap modes, units and manual command feedback at ${width}px`, async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: 1000 })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const state = await prepare(context, { fullscreen: true })
    await page.goto('/dashboard/robots')
    const panel = page.getByTestId('robot-geolocation')
    await panel.getByRole('combobox', { name: '地图引擎' }).selectOption('amap')
    const map = panel.getByTestId('amap-viewport')
    await expect(panel.getByRole('button', { name: '卫星加路网', exact: true })).toHaveAttribute('aria-pressed', 'true')
    expect(await page.evaluate(() => window.__amap.maps[0].layers)).toEqual(['satellite', 'roadnet'])
    expect(await page.evaluate(() => window.__amap.maps[0].options.showLabel)).toBe(true)
    expect(await page.evaluate(() => window.__amap.maps[0].options.showPoi)).toBe(true)
    expect(await page.evaluate(() => window.__amap.maps[0].options.layers.map(layer => ({
      zIndex: layer.options.zIndex, url: layer.options.getTileUrl(2, 1, 3),
    })))).toEqual([
      { zIndex: 0, url: 'http://127.0.0.1:5176/api/amap-service/raster/satellite?x=2&y=1&z=3' },
      { zIndex: 10, url: 'http://127.0.0.1:5176/api/amap-service/raster/roadnet-labels?x=2&y=1&z=3' },
    ].map(layer => ({ ...layer, url: layer.url.replace('http://127.0.0.1:5176', new URL(page.url()).origin) })))
    expect(await page.evaluate(() => window.__amap.maps[0].options.layers[1].options)).toMatchObject({
      id: 'amap-road-labels', type: 'overlay', zooms: [3, 20], dataZooms: [3, 18],
    })
    await expect.poll(() => page.evaluate(() => window.__amap.markers.find(marker => marker.options.name === '示例研究院')?.options.text.content)).toContain('示例研究院')
    expect(await page.evaluate(() => window.__amap.unitLayers[0].options)).toEqual({ zIndex: 140, collision: true, allowCollision: false })
    expect(await page.evaluate(() => window.__amap.unitLayers[0].visible)).toBe(true)
    const toolbar = panel.locator('.map-display-toolbar')
    const toolbarBounds = await toolbar.boundingBox()
    expect(toolbarBounds.height).toBeLessThanOrEqual(40)
    expect(toolbarBounds.width).toBeLessThanOrEqual(248)
    const engineBounds = await toolbar.getByRole('combobox', { name: '地图引擎' }).boundingBox()
    const modeBounds = await toolbar.getByRole('button', { name: '卫星加路网', exact: true }).boundingBox()
    expect(Math.abs(engineBounds.y - modeBounds.y)).toBeLessThanOrEqual(1)
    await panel.getByRole('button', { name: '标准道路图', exact: true }).click()
    expect(await page.evaluate(() => window.__amap.maps[0].layers)).toEqual(['standard'])
    await panel.getByRole('button', { name: '纯卫星图', exact: true }).click()
    expect(await page.evaluate(() => window.__amap.maps[0].layers)).toEqual(['satellite'])
    expect(await page.evaluate(() => window.__amap.unitLayers[0].visible)).toBe(false)
    await panel.getByRole('button', { name: '卫星加路网', exact: true }).click()
    expect(await page.evaluate(() => window.__amap.unitLayers[0].visible)).toBe(true)
    const initialZoom = Number(await map.locator('.amap-zoom > span').textContent())
    await map.getByRole('button', { name: '放大', exact: true }).click()
    await expect(map.locator('.amap-zoom > span')).toHaveText(String(initialZoom + 1))
    await map.getByRole('button', { name: '缩小', exact: true }).click()
    await expect(map.locator('.amap-zoom > span')).toHaveText(String(initialZoom))
    await page.evaluate(() => window.__amap.maps[0].events.dragstart())
    await expect(map.getByRole('button', { name: '回到定位位置' })).toHaveAttribute('aria-pressed', 'false')
    await map.getByRole('button', { name: '回到定位位置' }).click()
    await expect(map.getByRole('button', { name: '回到定位位置' })).toHaveAttribute('aria-pressed', 'true')
    const center = await page.evaluate(() => window.__amap.maps[0].center)
    expect(center[0]).toBeGreaterThan(116.3520713)
    expect(center[1]).toBeGreaterThan(39.9616055)
    await expect(panel.getByTestId('geo-address-details')).toContainText('北京市海淀区中关村南大街10号')
    await expect(panel.getByTestId('geo-address-details')).toContainText('示例研究院')
    expect(await page.evaluate(() => window.__amap.searches[0].radius)).toBe(500)
    await page.evaluate(() => window.__amap.markers.find(marker => marker.options.name === '示例研究院').events.click())
    expect(await page.evaluate(() => window.__amap.popup)).toContain('示例研究院')
    await expect(panel.getByRole('combobox', { name: '附近单位' })).toHaveValue('unit-1')
    await expect(panel.getByRole('button', { name: '查看 示例研究院 地图位置' })).toHaveAttribute('aria-pressed', 'true')
    await panel.getByRole('combobox', { name: '附近单位' }).selectOption('unit-2')
    expect(await page.evaluate(() => window.__amap.popup)).toContain('示例图书馆')
    expect(await page.evaluate(() => window.__amap.markers.find(marker => marker.options.name === '示例图书馆').options.rank)).toBe(1000)
    expect(await page.evaluate(() => window.__amap.maps[0].center)).toEqual(await page.evaluate(() => window.__amap.markers.find(marker => marker.options.name === '示例图书馆').options.position))
    await panel.getByRole('combobox', { name: '地图引擎' }).selectOption('esri')
    await expect(panel.locator('.map-place-marker.selected')).toHaveAttribute('aria-label', '示例图书馆')
    await panel.getByRole('button', { name: '示例研究院', exact: true }).click()
    await expect(panel.getByRole('combobox', { name: '附近单位' })).toHaveValue('unit-1')
    await panel.getByRole('combobox', { name: '地图引擎' }).selectOption('amap')
    const stage = panel.getByTestId('robot-geolocation-map')
    await stage.getByRole('button', { name: '全屏查看定位地图' }).click()
    await expect(stage).toHaveClass(/fullscreen-fallback/)
    expect(await page.evaluate(() => document.body.style.overflow)).toBe('hidden')
    await page.screenshot({ path: info.outputPath(`amap-fullscreen-${width}.png`) })
    await page.keyboard.press('Escape')
    await expect(stage).not.toHaveClass(/fullscreen-fallback/)
    expect(await page.evaluate(() => document.body.style.overflow)).not.toBe('hidden')
    await panel.getByRole('spinbutton').fill('90')
    await panel.getByRole('button', { name: '对齐初始朝向' }).click()
    await expect(panel.getByText('等待机器狗完成朝向对齐')).toBeVisible()
    await expect(panel.getByRole('button', { name: '对齐初始朝向' })).toBeDisabled()
    expect(state.commands).toEqual([{ action: 'align_heading', heading_deg: 90 }])
    state.commandDone = true
    await expect(panel.getByRole('alert')).toContainText('Google 请求冷却中')
    await expect(panel.getByRole('button', { name: '重新获取 Google 锚点' })).toBeEnabled()
    await panel.getByRole('button', { name: '重新获取 Google 锚点' }).click()
    expect(state.commands[1]).toEqual({ action: 'reanchor' })
    state.commandDone = true
    await expect(panel.getByRole('alert')).toContainText('Google 请求冷却中')
    state.available = false
    await expect(map).toHaveCount(0, { timeout: 8000 })
    expect(await page.evaluate(() => window.__amap.destroyed)).toBe(2)
    expect(errors).toEqual([])
  })
}
