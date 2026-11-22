import assert from 'node:assert/strict'
import test from 'node:test'
import { sshStatusLabel, terminalInputChunks, terminalInputText } from '../src/services/webterm.js'

test('available collection has no error label', () => {
  assert.equal(sshStatusLabel('available'), '')
  assert.equal(sshStatusLabel('stale'), '采集数据已过期')
  assert.equal(sshStatusLabel(undefined), '会话采集未知')
})

test('terminal input preserves raw text and only appends a requested return', () => {
  const text = '中文\n\\n\t\u0003'
  assert.equal(terminalInputText(text, false), text)
  assert.equal(terminalInputText(text, true), `${text}\r`)
  assert.equal(terminalInputText('pwd\n', true), 'pwd\n')
  assert.equal(terminalInputText('pwd\r\n', true), 'pwd\r\n')
})

test('long terminal input fits websocket frames without splitting surrogate pairs', () => {
  const text = `${'a'.repeat(4095)}\u{1f600}${'\u0000中\r\n'.repeat(12000)}`
  const chunks = terminalInputChunks(text)
  assert.equal(chunks.join(''), text)
  for (const data of chunks) {
    assert.ok(Buffer.byteLength(JSON.stringify({ type: 'input', data })) < 65536)
    assert.ok(!/[\uD800-\uDBFF]$/.test(data))
    assert.ok(!/^[\uDC00-\uDFFF]/.test(data))
  }
})
