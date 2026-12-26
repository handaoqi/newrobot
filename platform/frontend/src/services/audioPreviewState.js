const TERMINAL_AUDIO_STATES = new Set(['finished', 'failed', 'expired', 'superseded'])

export function audioPreviewResultLabel(command) {
  if (command?.status !== 'finished') {
    throw new Error(
      command?.error_message
      || (command?.status === 'superseded' ? '试播已被新的播报替换' : '试播失败'),
    )
  }
  const payload = command.response_payload || {}
  const labels = { nx: 'NX扩音扬声器', '3588': '3588告警对讲音响', '3588_bluetooth': '3588蓝牙扩音器' }
  const outputs = [...new Set(payload.active_outputs || [])].filter(output => labels[output])
  if (outputs.length === 3) return '三音响试播完成'
  if (outputs.length) {
    const unavailable = Object.keys(payload.unavailable_outputs || {}).filter(output => labels[output])
    const fallback = unavailable.length ? `（${unavailable.map(output => labels[output]).join('、')}不可用）` : ''
    return `${outputs.map(output => labels[output]).join('、')}试播完成${fallback}`
  }
  const mode = payload.playback_mode
  if (mode === 'single_nx') return 'NX扩音扬声器试播完成（3588不可用）'
  if (mode === 'single_3588') return '3588告警对讲音响试播完成（NX扩音不可用）'
  if (mode === 'single_3588_bluetooth') return '3588蓝牙扩音器试播完成'
  if (mode === 'multi') return '三音响试播完成'
  return '可用音响试播完成'
}

export async function waitForAudioPreview({
  initialCommand,
  robotId,
  fetchCommand,
  timeoutMs = 180_000,
  intervalMs = 1000,
  sleep = (milliseconds) => new Promise((resolve) => window.setTimeout(resolve, milliseconds)),
  now = () => Date.now(),
}) {
  let command = initialCommand
  const deadline = now() + timeoutMs
  while (command?.id && !TERMINAL_AUDIO_STATES.has(command.status) && now() < deadline) {
    await sleep(intervalMs)
    command = await fetchCommand(robotId, command.id)
  }
  if (!TERMINAL_AUDIO_STATES.has(command?.status)) {
    throw new Error(`试播已下发，但${Math.round(timeoutMs / 1000)}秒内未收到播放结果`)
  }
  return command
}
