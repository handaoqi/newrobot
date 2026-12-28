import { test } from 'node:test'
import assert from 'node:assert/strict'
import { geographicPosition } from '../src/services/geoLocation.js'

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
