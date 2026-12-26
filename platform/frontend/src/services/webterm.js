export function webtermUrl(robotId) {
  return `/webterm/${encodeURIComponent(robotId)}`
}

export { webtermUrl as webtermPageUrl }

export function webtermSocketUrl(path, baseUrl = window.location.href) {
  const url = new URL(path, baseUrl)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.href
}

export function terminalInputChunks(text) {
  const chunks = []
  let chunk = ''
  for (const character of text) {
    if (chunk.length + character.length > 4096) {
      chunks.push(chunk)
      chunk = ''
    }
    chunk += character
  }
  if (chunk) chunks.push(chunk)
  return chunks
}

export function terminalInputText(text, appendReturn) {
  return appendReturn && !/[\r\n]$/.test(text) ? `${text}\r` : text
}

export function sshStatusLabel(status) {
  return ({ available: '', stale: '采集数据已过期', not_installed: '未安装会话采集', unavailable: '会话采集不可用' })[status] ?? '会话采集未知'
}
