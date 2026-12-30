import { test } from 'node:test'
import assert from 'node:assert/strict'
import { geographicDescription, geographicPosition, locationStates } from '../src/services/geoLocation.js'

const point = { latitude: 31, longitude: 121, sampled_at: 1000, status: 'valid', coordinate_system: 'WGS84', source: 'slam' }
test('location ages independently of cloud status and preserves original timestamp', () => {
  assert.equal(geographicPosition(point, 1002).status, 'valid')
  assert.equal(geographicPosition(point, 1010).status, 'historical')
  assert.equal(geographicPosition(point, 1010).sampled_at, 1000)
  assert.equal(geographicPosition({ ...point, source: 'cellular' }, 1020).status, 'valid')
})
test('missing, future and incompatible coordinates are never mapped', () => {
  for (const invalid of [null, { ...point, latitude: null }, { ...point, longitude: 200 },
    { ...point, latitude: NaN }, { ...point, coordinate_system: 'GCJ02' }, { ...point, sampled_at: 2000 }]) {
    assert.equal(geographicPosition(invalid, 1000), null)
  }
  assert.equal(geographicPosition({ ...point, latitude: 0, longitude: 0 }, 1000).latitude, 0)
})

test('modem query and provider failures remain explicit without inventing a coordinate', () => {
  for (const status of ['no_coordinates', 'credentials_required', 'authentication_required', 'quota_exceeded',
    'cell_not_found', 'network_error', 'query_timeout']) {
    assert.ok(locationStates[status])
    assert.equal(geographicPosition({ status, source: 'cellular' }, 1000), null)
  }
})

test('administrative description matches its coordinates and preserves country, city and district', () => {
  const value = { status: 'valid', coordinate_key: '31.000,121.000', country: 'China', city: 'Shanghai', district: 'Pudong', provider: 'google' }
  assert.equal(geographicDescription(value, point).text, 'China · Shanghai · Pudong')
  assert.equal(geographicDescription({ ...value, country: 'Shanghai', district: '' }, point).text, 'Shanghai')
  assert.equal(geographicDescription(value, { ...point, latitude: 40 }).status, 'pending')
  assert.equal(geographicDescription(value, null).status, 'unavailable')
  assert.equal(geographicDescription({ status: 'disabled' }, point).status, 'disabled')
  assert.equal(geographicDescription({ ...value, status: 'network_error' }, point).text.includes('China'), false)
  assert.equal(geographicDescription({ ...value, coordinate_key: '1.062,121.000' }, { ...point, latitude: 1.0625 }).status, 'valid')
  assert.equal(geographicDescription({ ...value, coordinate_key: '-0.000,0.000' }, { ...point, latitude: -0, longitude: 0 }).status, 'valid')
  assert.equal(geographicDescription({ ...value, coordinate_key: 'NaN,121.000' }, point).status, 'pending')
})
