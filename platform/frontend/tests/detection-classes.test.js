import assert from 'node:assert/strict'
import test from 'node:test'
import { detectionCategory, detectionLabel } from '../src/utils/detectionClasses.js'

test('six visible groups retain independent vehicle labels', () => {
  assert.deepEqual(['bicycle', 'motorcycle', 'car', 'truck', 'person', 'dog'].map(label => detectionLabel({ label })),
    ['自行车', '摩托车', '汽车', '卡车', '人', '动物'])
  assert.equal(detectionCategory({ label: 'cat' }), 'animal')
  assert.equal(detectionLabel({ label: 'unknown' }), '')
  assert.equal(detectionLabel({ label: '自行车' }), '自行车')
  assert.equal(detectionCategory({ label: 'pedestrian' }), 'person')
})
