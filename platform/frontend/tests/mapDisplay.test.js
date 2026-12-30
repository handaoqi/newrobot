import { test } from 'node:test'
import assert from 'node:assert/strict'
import { esriLayers, readMapPreference } from '../src/services/mapDisplay.js'

test('Esri modes use real roads, pure imagery and transparent road/place overlays', () => {
  assert.deepEqual(esriLayers('standard').map(layer => layer.name), ['streets'])
  assert.deepEqual(esriLayers('satellite').map(layer => layer.name), ['imagery'])
  assert.deepEqual(esriLayers('hybrid').map(layer => [layer.name, layer.overlay]), [
    ['imagery', false], ['transportation', true],
  ])
  assert.equal(esriLayers('satellite', { imagery: '/custom/{z}/{y}/{x}' })[0].url, '/custom/{z}/{y}/{x}')
  assert.match(esriLayers('standard', { streets: '/invalid' })[0].url, /streets/)
  assert.equal(esriLayers('standard')[0].maxNativeZoom, 16)
})

test('engine preference defaults to Esri when browser storage is unavailable', () => {
  assert.equal(readMapPreference('engine', { esri: true, amap: true }, 'esri'), 'esri')
})
