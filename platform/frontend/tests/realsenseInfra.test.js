import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { test } from 'node:test'
import { transformSync } from 'esbuild'

const layout = JSON.parse(readFileSync(new URL('../../../docs/yuwang/realsense_5views_layout.json', import.meta.url), 'utf8'))

function script() {
  const { code } = transformSync(layout.userNodes.infra_stereo.sourceCode, { loader: 'ts', format: 'cjs' })
  const module = { exports: {} }
  runInNewContext(code, { module })
  return module.exports.default
}

function frame(side, { stamp = 1, nsec = 123, encoding = 'mono8', width = 2, height = 2, step = 3, data } = {}) {
  return {
    topic: `/camera/infra${side}/image_rect_raw`,
    message: {
      header: { stamp: { sec: stamp, nsec }, frame_id: `infra${side}` },
      encoding, width, height, step, is_bigendian: false,
      data: Uint8Array.from(data || (side === 1 ? [1, 2, 99, 3, 4, 99] : [11, 12, 99, 13, 14, 99])),
    },
  }
}

test('stereo infrared joins matching left/right rows without source padding', () => {
  const join = script()
  assert.equal(join(frame(1)), undefined)
  const image = join(frame(2))
  assert.equal(image.width, 4)
  assert.equal(image.height, 2)
  assert.equal(image.step, 4)
  assert.equal(image.header.frame_id, 'infra1')
  assert.deepEqual(Array.from(image.data), [1, 2, 11, 12, 3, 4, 13, 14])
  assert.equal(join(frame(2, { stamp: 2 })), undefined)
})

test('stereo infrared waits for the same capture timestamp', () => {
  const join = script()
  join(frame(1))
  assert.equal(join(frame(2, { stamp: 2 })), undefined)
  assert.ok(join(frame(1, { stamp: 2 })))
  join(frame(1, { nsec: 100 }))
  assert.equal(join(frame(2, { nsec: 101 })), undefined)
  assert.ok(join(frame(1, { nsec: 101 })))
})

test('stereo infrared preserves mono16 bytes and encoding', () => {
  const join = script()
  join(frame(2, { encoding: 'mono16', width: 1, height: 1, data: [11, 12, 99] }))
  const image = join(frame(1, { encoding: 'mono16', width: 1, height: 1, data: [1, 2, 99] }))
  assert.equal(image.encoding, 'mono16')
  assert.equal(image.step, 4)
  assert.deepEqual(Array.from(image.data), [1, 2, 11, 12])
})

test('stereo infrared does not combine mismatched image formats', () => {
  const join = script()
  join(frame(1))
  assert.equal(join(frame(2, { width: 1 })), undefined)
  assert.equal(join(frame(2, { encoding: 'mono16' })), undefined)
})
