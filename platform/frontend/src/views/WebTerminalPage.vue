<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ClipboardPaste, Copy, HeartPulse, Keyboard, RotateCw, SquareTerminal, Unplug, Users } from '@lucide/vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'

import { fetchDevelopmentTerminal, fetchTerminalSessions } from '../services/api'
import { sshStatusLabel, terminalInputChunks, webtermSocketUrl } from '../services/webterm.js'
import TerminalInputDialog from '../components/TerminalInputDialog.vue'
import TerminalSessionsDialog from '../components/TerminalSessionsDialog.vue'

const route = useRoute()
const container = ref(null)
const target = ref(null)
const state = ref('connecting')
const error = ref('')
const sessions = ref(null)
const sessionsError = ref('')
const sessionsOpen = ref(false)
const inputOpen = ref(false)
const keepAlive = ref(initialKeepAlive())
const selectedText = ref('')
const connected = computed(() => state.value === 'connected')
const sessionCount = computed(() => sessionsError.value || sessions.value?.status !== 'available' ? '未知' : sessions.value.online_count)
const sessionTooltip = computed(() => sessionsError.value || sshStatusLabel(sessions.value?.status) || '查看 SSH 会话详情')
const statusLabel = computed(() => ({
  connecting: '连接中', connected: 'SSH 会话', closed: '已断开', error: '连接失败',
}[state.value]))
let terminal
let fit
let socket
let observer
let disposed = false
let connectionVersion = 0
let originalTitle = ''
let sessionsTimer
let sessionRequestPending = false
let manualClose = false
let fatalError = false
let reconnectAttempts = 0
let reconnectTimer = null
let heartbeatTimer = null
let persistentSession = readSession()

function readSession() {
  try { return sessionStorage.getItem(`webterm_session:${route.params.robotId}`) || '' } catch { return '' }
}

function saveSession(value) {
  persistentSession = value
  try {
    const key = `webterm_session:${route.params.robotId}`
    if (value) sessionStorage.setItem(key, value)
    else sessionStorage.removeItem(key)
  } catch { /* storage can be unavailable */ }
}

function send(message) {
  if (socket?.readyState !== WebSocket.OPEN) return false
  socket.send(JSON.stringify(message))
  return true
}

function sendInput(text) {
  if (!connected.value || socket?.readyState !== WebSocket.OPEN) return false
  for (const data of terminalInputChunks(text)) send({ type: 'input', data })
  return true
}

async function refreshSessions() {
  if (sessionRequestPending) return
  sessionRequestPending = true
  try {
    const result = await fetchTerminalSessions(route.params.robotId)
    if (!disposed) {
      sessions.value = result
      sessionsError.value = ''
    }
  } catch (exc) {
    if (!disposed) sessionsError.value = exc.message
  } finally { sessionRequestPending = false }
}

function updateSessions(result) {
  sessions.value = result
  sessionsError.value = ''
}

function closeInput() {
  inputOpen.value = false
  nextTick(() => terminal?.focus())
}

function submitInput(text, complete) {
  if (sendInput(text)) {
    selectedText.value = ''
    terminal.clearSelection()
    complete()
  }
}

async function pasteClipboard() {
  if (!connected.value) return
  const version = connectionVersion
  try {
    const text = await navigator.clipboard.readText()
    if (disposed || version !== connectionVersion || !connected.value) return
    selectedText.value = ''
    terminal.paste(text)
    terminal.focus()
  } catch {
    if (disposed) return
    error.value = '无法读取剪贴板，请在输入窗口中手动粘贴'
    inputOpen.value = true
  }
}

function resize() {
  if (!terminal || !container.value?.clientWidth || !container.value?.clientHeight) return
  fit.fit()
  if (state.value === 'connected') send({ type: 'resize', cols: terminal.cols, rows: terminal.rows })
}

function initialKeepAlive() {
  try { return localStorage.getItem('webterm_keepalive') !== '0' } catch { return true }
}

function toggleKeepAlive() {
  keepAlive.value = !keepAlive.value
  try { localStorage.setItem('webterm_keepalive', keepAlive.value ? '1' : '0') } catch { /* ignore */ }
  if (!keepAlive.value && reconnectTimer) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
    reconnectAttempts = 0
  }
  if (keepAlive.value && !connected.value) scheduleReconnect()
}

function scheduleReconnect() {
  if (!keepAlive.value || disposed || manualClose || fatalError || reconnectTimer) return
  reconnectAttempts += 1
  state.value = 'connecting'
  error.value = ''
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    connect()
  }, Math.min(30000, 1000 * 2 ** Math.min(reconnectAttempts - 1, 5)))
}

function disconnect() {
  manualClose = true
  clearTimeout(reconnectTimer)
  reconnectTimer = null
  connectionVersion += 1
  const previous = socket
  socket = null
  previous?.close()
  if (terminal) terminal.options.disableStdin = true
  state.value = 'closed'
}

async function connect() {
  disconnect()
  manualClose = false
  fatalError = false
  const version = connectionVersion
  state.value = 'connecting'
  error.value = ''
  selectedText.value = ''
  terminal.reset()
  terminal.options.disableStdin = true
  try {
    const details = await fetchDevelopmentTerminal(route.params.robotId)
    if (disposed || version !== connectionVersion) return
    target.value = details
    document.title = `${details.robot_code} · 远程终端`
    resize()
    const current = new WebSocket(webtermSocketUrl(details.websocket_path))
    current.binaryType = 'arraybuffer'
    socket = current
    current.onopen = () => {
      if (socket !== current) return
      send({
        type: 'auth', token: localStorage.getItem('inspection_token') || '',
        robot_id: details.robot, cols: terminal.cols, rows: terminal.rows,
        session_id: persistentSession || undefined,
      })
    }
    current.onmessage = (event) => {
      if (socket !== current) return
      if (event.data instanceof ArrayBuffer) {
        terminal.write(new Uint8Array(event.data))
        return
      }
      const message = JSON.parse(event.data)
      if (message.type === 'ready') {
        if (message.session_id) saveSession(message.session_id)
        state.value = 'connected'
        reconnectAttempts = 0
        terminal.options.disableStdin = false
        terminal.focus()
      } else if (message.type === 'error') {
        state.value = 'error'
        error.value = message.message
        fatalError = true
        terminal.options.disableStdin = true
      } else if (message.type === 'exit') {
        state.value = 'closed'
        terminal.options.disableStdin = true
        if (message.exit_code === 255) {
          scheduleReconnect()
        } else {
          manualClose = true
          saveSession('')
        }
      }
    }
    current.onerror = () => {
      if (socket !== current) return
      state.value = 'error'
      error.value = '终端服务连接失败'
    }
    current.onclose = () => {
      if (socket !== current) return
      socket = null
      terminal.options.disableStdin = true
      if (state.value !== 'error') state.value = 'closed'
      scheduleReconnect()
    }
  } catch (exc) {
    if (disposed || version !== connectionVersion) return
    state.value = 'error'
    error.value = exc.message
    if (!exc.status || exc.status >= 500) scheduleReconnect()
    else fatalError = true
  }
}

function resumeOnline() {
  if (!keepAlive.value || disposed || manualClose || fatalError) return
  if (!socket || socket.readyState === WebSocket.CLOSED) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
    connect()
  }
}

async function copySelection() {
  const current = readSelection()
  const text = current === null ? '' : current || selectedText.value
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    error.value = '无法访问剪贴板，请使用浏览器复制菜单'
  }
}

function readSelection() {
  const selection = window.getSelection()
  if (selection?.rangeCount && !selection.isCollapsed) {
    const range = selection.getRangeAt(0)
    // xterm's user-select styles can hide range text from Selection.toString().
    const text = range.toString()
    if (text) return container.value?.contains(range.commonAncestorContainer) ? text : null
  }
  return terminal?.getSelection() || ''
}

function updateSelection() {
  const text = readSelection()
  if (text !== '') selectedText.value = text || ''
}

function updateTerminalSelection() {
  // Mouse reporting can clear the highlight before the copy button is reached.
  const text = terminal.getSelection()
  if (text) selectedText.value = text
}

function preserveScrollbar(event) {
  const viewport = container.value?.querySelector('.xterm-viewport')
  if (!viewport || event.target !== viewport) return false
  const gutter = Math.max(14, viewport.offsetWidth - viewport.clientWidth)
  if (event.clientX < viewport.getBoundingClientRect().right - gutter) return false
  // Let the browser drag its scrollbar without xterm consuming the mouse event.
  event.stopPropagation()
  return true
}

function preserveSelection(event) {
  if (preserveScrollbar(event)) return
  const buffer = terminal?.buffer.active
  const readingHistory = buffer && buffer.viewportY < buffer.baseY
  // Mouse-motion reports count as input in xterm and otherwise jump to live output.
  if (event.buttons === 0 && (event.shiftKey || terminal?.hasSelection() || readingHistory)) event.stopPropagation()
}

function terminalKeydown(event) {
  const target = event.target instanceof Element ? event.target : null
  const inTerminal = container.value?.contains(target)
  const copy = event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey && event.code === 'KeyC'
  if (inTerminal && !copy && !['Shift', 'Control', 'Alt', 'Meta'].includes(event.key)) {
    selectedText.value = ''
    terminal.clearSelection()
  }
  if (!copy) return
  if (!inTerminal && target?.closest('dialog, input, textarea, [contenteditable="true"]')) return
  const current = readSelection()
  if (!inTerminal && (current === null || !(current || selectedText.value))) return
  event.preventDefault()
  event.stopPropagation()
  copySelection()
}

onMounted(async () => {
  originalTitle = document.title
  terminal = new Terminal({
    cursorBlink: true, fontSize: 14, scrollback: 10000, disableStdin: true,
    fontFamily: '"DejaVu Sans Mono", Consolas, monospace',
    theme: { background: '#151719', foreground: '#e5e7eb', cursor: '#50d5a1', selectionBackground: '#37554b' },
  })
  fit = new FitAddon()
  terminal.loadAddon(fit)
  terminal.open(container.value)
  terminal.onData(sendInput)
  terminal.onSelectionChange(updateTerminalSelection)
  document.addEventListener('selectionchange', updateSelection)
  document.addEventListener('keydown', terminalKeydown, true)
  window.addEventListener('online', resumeOnline)
  await nextTick()
  observer = new ResizeObserver(resize)
  observer.observe(container.value)
  refreshSessions()
  sessionsTimer = setInterval(refreshSessions, 5000)
  heartbeatTimer = setInterval(() => {
    if (connected.value && keepAlive.value) {
      send({ type: 'keepalive', visibility: document.visibilityState })
    }
  }, 25000)
  await connect()
})

onBeforeUnmount(() => {
  disposed = true
  document.removeEventListener('selectionchange', updateSelection)
  document.removeEventListener('keydown', terminalKeydown, true)
  window.removeEventListener('online', resumeOnline)
  disconnect()
  observer?.disconnect()
  clearInterval(sessionsTimer)
  clearInterval(heartbeatTimer)
  clearTimeout(reconnectTimer)
  terminal?.dispose()
  document.title = originalTitle
})
</script>

<template>
  <main class="webterm-page">
    <header class="webterm-header">
      <div class="webterm-identity">
        <SquareTerminal :size="22" aria-hidden="true" />
        <div>
          <h1>{{ target?.robot_name || '远程终端' }}</h1>
          <p v-if="target">{{ target.robot_code }} · {{ target.address }}</p>
        </div>
      </div>
      <div class="webterm-actions">
        <span class="webterm-status" :class="state" role="status">{{ statusLabel }}</span>
        <button type="button" class="sessions-button" :title="sessionTooltip" aria-label="查看登录终端详情" @click="sessionsOpen = true"><Users :size="18" /><span>登录终端 {{ sessionCount }}</span></button>
        <button type="button" title="按住 Shift 选择文本；Shift+Ctrl+C 复制选中纯文本" aria-label="复制选中内容" :disabled="!selectedText" @pointerdown.prevent @click="copySelection"><Copy :size="18" /></button>
        <button type="button" title="Shift+Ctrl+V 粘贴纯文本" aria-label="粘贴" :disabled="!connected" @pointerdown.prevent @click="pasteClipboard"><ClipboardPaste :size="18" /></button>
        <button type="button" title="输入" aria-label="输入" :disabled="!connected" @click="inputOpen = true"><Keyboard :size="18" /></button>
        <button type="button" class="keepalive-button" :class="{ active: keepAlive }" :aria-pressed="keepAlive" title="保持连接：空闲时发送心跳，断线自动重连" aria-label="保持连接" @click="toggleKeepAlive"><HeartPulse :size="18" /></button>
        <button type="button" title="重新连接" aria-label="重新连接" :disabled="state === 'connecting'" @click="connect"><RotateCw :size="18" /></button>
        <button type="button" title="断开连接" aria-label="断开连接" :disabled="state === 'closed'" @click="disconnect"><Unplug :size="18" /></button>
      </div>
    </header>
    <div v-if="error" class="webterm-error" role="alert">{{ error }}</div>
    <div ref="container" class="webterm-terminal" aria-label="SSH 交互终端" @pointerdown.capture.left="selectedText = ''" @mousedown.capture="preserveScrollbar" @mousemove.capture="preserveSelection"></div>
    <TerminalInputDialog :open="inputOpen" :connected="connected" @close="closeInput" @send="submitInput" />
    <TerminalSessionsDialog v-if="sessionsOpen" :robot-id="route.params.robotId" @close="sessionsOpen = false" @status="updateSessions" />
  </main>
</template>

<style scoped>
.webterm-page { position: fixed; inset: 0; display: flex; flex-direction: column; color: #e5e7eb; background: #151719; }
.webterm-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 12px 18px; border-bottom: 1px solid #383c40; background: #202326; }
.webterm-identity { display: flex; align-items: center; gap: 12px; min-width: 0; }
.webterm-identity > svg { flex-shrink: 0; color: #50d5a1; }
.webterm-identity h1 { margin: 0; font-size: 16px; line-height: 1.5; overflow-wrap: anywhere; }
.webterm-identity p { margin: 2px 0 0; color: #adb5bd; font-size: 12px; overflow-wrap: anywhere; }
.webterm-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.webterm-actions button { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 1px solid #494f55; border-radius: 4px; color: #e5e7eb; background: #2b3035; cursor: pointer; }
.webterm-actions button:hover:not(:disabled) { border-color: #50d5a1; }
.webterm-actions button:disabled { cursor: default; opacity: .4; }
.webterm-actions .sessions-button { display: flex; gap: 8px; width: auto; padding: 0 10px; font-size: 12px; }
.webterm-actions .keepalive-button.active { border-color: #50d5a1; color: #50d5a1; background: #1f3a33; }
.sessions-button svg { flex-shrink: 0; }
.webterm-status { margin-right: 8px; color: #c1c8ce; font-size: 12px; }
.webterm-status.connected { color: #50d5a1; }
.webterm-status.error { color: #ff9a9a; }
.webterm-error { padding: 10px 18px; color: #ffb4b4; background: #41282b; font-size: 13px; overflow-wrap: anywhere; }
.webterm-terminal { flex: 1; min-height: 0; min-width: 0; margin: 12px; }
.webterm-terminal :deep(.xterm) { height: 100%; }
.webterm-terminal :deep(.xterm-viewport) { scrollbar-color: #79858f #202326; }
.webterm-terminal :deep(.xterm-viewport::-webkit-scrollbar) { width: 14px; }
.webterm-terminal :deep(.xterm-viewport::-webkit-scrollbar-track) { background: #202326; }
.webterm-terminal :deep(.xterm-viewport::-webkit-scrollbar-thumb) { min-height: 28px; border: 3px solid #202326; border-radius: 7px; background: #79858f; }
.webterm-terminal :deep(.xterm-viewport::-webkit-scrollbar-thumb:hover) { background: #a8b2bb; }
@media (max-width: 540px) {
  .webterm-header { padding: 10px 12px; }
  .webterm-actions { display: grid; width: 100%; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 6px; }
  .webterm-status { grid-column: 1 / 4; grid-row: 1; margin-right: 0; }
  .webterm-actions .sessions-button { grid-column: 4 / 7; grid-row: 1; justify-content: center; width: 100%; box-sizing: border-box; }
  .webterm-actions button:not(.sessions-button) { width: 100%; }
  .webterm-terminal { margin: 8px; }
}
</style>
