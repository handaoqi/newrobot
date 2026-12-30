import { test } from 'node:test'
import assert from 'node:assert/strict'
import { amapConfigured, normalizeAmapPlace, wgs84ToGcj02 } from '../src/services/amap.js'

test('WGS84 display conversion is consistent and leaves non-China coordinates unchanged', () => {
  const original = [116.3520713, 39.9616055]
  const converted = wgs84ToGcj02(...original)
  assert.ok(converted[0] > original[0] && converted[1] > original[1])
  assert.deepEqual(original, [116.3520713, 39.9616055])
  assert.deepEqual(wgs84ToGcj02(-73.98, 40.75), [-73.98, 40.75])
  assert.equal(wgs84ToGcj02(NaN, 40), null)
})

test('AMap requires a JS key and security proxy instead of a browser security secret', () => {
  assert.equal(amapConfigured({ enabled: true, key: 'key', serviceHost: '/api/amap-service' }), true)
  for (const value of [null, {}, { enabled: true, key: 123 }, { enabled: true, key: 'key', securityJsCode: 'secret' }]) {
    assert.equal(amapConfigured(value), false)
  }
})

test('street details handle municipalities and nearby units remain ordered references', () => {
  const result = normalizeAmapPlace({ regeocode: { formattedAddress: 'Example address', addressComponent: {
    province: 'Beijing', city: [], district: 'Haidian', streetNumber: { street: 'Example Road', number: '10' },
  } } }, { poiList: { pois: [
    { id: 'far', name: 'Campus', distance: '350', location: { lng: 116.36, lat: 39.96 } },
    { id: 'near', name: '<script>example</script>', distance: '110', location: { lng: 116.35, lat: 39.96 } },
    { id: 'invalid', name: 'Unknown', location: {} },
  ] } }, { latitude: 39.96, longitude: 116.35 })
  assert.equal(result.city, 'Beijing')
  assert.equal(result.road, 'Example Road')
  assert.equal(result.street_number, '10')
  assert.equal(result.units.length, 2)
  assert.equal(result.units[0].id, 'near')
  assert.equal(result.units[0].name, '<script>example</script>')
  assert.equal(normalizeAmapPlace(null, null, {}).status, 'unavailable')
})

test('real SDK street fields retain the street and building number', () => {
  const result = normalizeAmapPlace({ regeocode: { formattedAddress: 'Campus', addressComponent: {
    country: 'China', street: 'Example Road', streetNumber: '10',
  } } }, null, { latitude: 39.96, longitude: 116.35 })
  assert.equal(result.road, 'Example Road')
  assert.equal(result.street_number, '10')
  assert.equal(result.country, 'China')
})
