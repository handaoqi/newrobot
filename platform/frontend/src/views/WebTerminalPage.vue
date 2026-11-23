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
import AppToast from '../components/AppToast.vue'
import { useToast } from '../composables/useToast'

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
const contextMenu = ref(null)
const { toastMessage, toastVariant, visible: toastVisible, showToast } = useToast()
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
let terminalDecoder = new TextDecoder('utf-8')
const MOUSE_REPORTING_MODES = new Set(['9', '1000', '1002', '1003', '1005', '1006', '1015'])

function stripMouseReporting(text) {
  return text.replace(/\x1b\[\?([0-9;]*)([hl])/g, (match, modes) => (
    modes.split(';').some(mode => MOUSE_REPORTING_MODES.has(mode)) ? '' : match
  ))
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

function writeTerminal(bytes) {
  const decoded = terminalDecoder.decode(bytes, { stream: true })
  // Strip mouse-reporting mode switches (single or combined DECSET) so the
  // browser always owns text selection: apps such as claude CLI / vim enable
  // mouse reporting, which turns a left drag into mouse events instead of a
  // selection, and a TUI click into an interrupt (Ctrl-C).
  const cleaned = stripMouseReporting(decoded)
  if (cleaned) terminal.write(new TextEncoder().encode(cleaned))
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
  if (sendInput(text)) complete()
}

async function pasteClipboard() {
  if (!connected.value) return
  const version = connectionVersion
  try {
    const text = await navigator.clipboard.readText()
    if (disposed || version !== connectionVersion || !connected.value) return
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
}

function scheduleReconnect() {
  if (!keepAlive.value || disposed || manualClose || fatalError) return
  if (reconnectAttempts >= 3) {
    state.value = 'error'
    error.value = '连接中断，无法自动恢复'
    return
  }
  reconnectAttempts += 1
  state.value = 'connecting'
  error.value = ''
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    connect()
  }, 1000 * reconnectAttempts)
}

function disconnect() {
  manualClose = true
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
  terminal.reset()
  terminalDecoder = new TextDecoder('utf-8')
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
      })
    }
    current.onmessage = (event) => {
      if (socket !== current) return
      if (event.data instanceof ArrayBuffer) {
        writeTerminal(new Uint8Array(event.data))
        return
      }
      const message = JSON.parse(event.data)
      if (message.type === 'ready') {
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
  }
}

async function writeClipboard(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch { /* fall back to the legacy path below */ }
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.top = '0'
  textarea.style.left = '0'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  const selection = document.getSelection()
  const previous = selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null
  textarea.focus()
  textarea.select()
  textarea.setSelectionRange(0, text.length)
  let copied = false
  try { copied = document.execCommand('copy') } catch { copied = false }
  document.body.removeChild(textarea)
  if (previous) {
    selection.removeAllRanges()
    selection.addRange(previous)
  }
  return copied
}

async function copySelection() {
  const text = terminal?.getSelection()
  if (!text) {
    showToast('未选中文本，请按住 Shift 拖动选择')
    return
  }
  if (await writeClipboard(text)) showToast('已复制')
  else showToast('复制失败，请使用 Shift+Ctrl+C', { variant: 'alert' })
}

function openContextMenu(event) {
  event.preventDefault()
  const text = terminal?.getSelection() || ''
  const x = Math.max(0, Math.min(event.clientX, window.innerWidth - 176))
  const y = Math.max(0, Math.min(event.clientY, window.innerHeight - 96))
  contextMenu.value = { x, y, hasSelection: !!text, canPaste: connected.value }
}

function closeContextMenu() {
  contextMenu.value = null
}

function copyFromMenu() {
  closeContextMenu()
  copySelection()
}

function pasteFromMenu() {
  closeContextMenu()
  pasteClipboard()
}

function onWindowMouseDown(event) {
  if (contextMenu.value && !event.target?.closest?.('.webterm-context-menu')) closeContextMenu()
}

function onWindowKeydown(event) {
  if (event.key === 'Escape') closeContextMenu()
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
  terminal.attachCustomKeyEventHandler(event => {
    if (event.type === 'keydown' && event.ctrlKey && event.shiftKey && !event.altKey && event.code === 'KeyC') {
      event.preventDefault()
      copySelection()
      return false
    }
    return true
  })
  container.value.addEventListener('contextmenu', openContextMenu)
  window.addEventListener('mousedown', onWindowMouseDown)
  window.addEventListener('keydown', onWindowKeydown)
  window.addEventListener('resize', closeContextMenu)
  window.addEventListener('blur', closeContextMenu)
  await nextTick()
  observer = new ResizeObserver(resize)
  observer.observe(container.value)
  refreshSessions()
  sessionsTimer = setInterval(refreshSessions, 5000)
  heartbeatTimer = setInterval(() => {
    if (connected.value && keepAlive.value) send({ type: 'keepalive' })
  }, 25000)
  await connect()
})

onBeforeUnmount(() => {
  disposed = true
  disconnect()
  observer?.disconnect()
  container.value?.removeEventListener('contextmenu', openContextMenu)
  window.removeEventListener('mousedown', onWindowMouseDown)
  window.removeEventListener('keydown', onWindowKeydown)
  window.removeEventListener('resize', closeContextMenu)
  window.removeEventListener('blur', closeContextMenu)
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
        <button type="button" title="按住 Shift 选择文本；Shift+Ctrl+C 复制选中纯文本" aria-label="复制选中内容" @mousedown.prevent @click="copySelection"><Copy :size="18" /></button>
        <button type="button" title="Shift+Ctrl+V 粘贴纯文本" aria-label="粘贴" :disabled="!connected" @click="pasteClipboard"><ClipboardPaste :size="18" /></button>
        <button type="button" title="输入" aria-label="输入" :disabled="!connected" @click="inputOpen = true"><Keyboard :size="18" /></button>
        <button type="button" class="keepalive-button" :class="{ active: keepAlive }" :aria-pressed="keepAlive" title="保持连接：空闲时发送心跳，断线自动重连" aria-label="保持连接" @click="toggleKeepAlive"><HeartPulse :size="18" /></button>
        <button type="button" title="重新连接" aria-label="重新连接" :disabled="state === 'connecting'" @click="connect"><RotateCw :size="18" /></button>
        <button type="button" title="断开连接" aria-label="断开连接" :disabled="state === 'closed'" @click="disconnect"><Unplug :size="18" /></button>
      </div>
    </header>
    <div v-if="error" class="webterm-error" role="alert">{{ error }}</div>
    <div ref="container" class="webterm-terminal" aria-label="SSH 交互终端"></div>
    <TerminalInputDialog :open="inputOpen" :connected="connected" @close="closeInput" @send="submitInput" />
    <TerminalSessionsDialog v-if="sessionsOpen" :robot-id="route.params.robotId" @close="sessionsOpen = false" @status="updateSessions" />
    <div v-if="contextMenu" class="webterm-context-menu" role="menu" :style="{ left: `${contextMenu.x}px`, top: `${contextMenu.y}px` }" @mousedown.stop @contextmenu.prevent>
      <button type="button" role="menuitem" :disabled="!contextMenu.hasSelection" @click="copyFromMenu"><Copy :size="16" />复制</button>
      <button type="button" role="menuitem" :disabled="!contextMenu.canPaste" @click="pasteFromMenu"><ClipboardPaste :size="16" />粘贴</button>
    </div>
    <AppToast :show="toastVisible" :message="toastMessage" :variant="toastVariant" />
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
.webterm-context-menu { position: fixed; z-index: 10000; display: grid; min-width: 150px; padding: 4px; border: 1px solid #535b62; border-radius: 6px; background: #202326; box-shadow: 0 8px 24px #0009; }
.webterm-context-menu button { display: flex; align-items: center; gap: 8px; width: 100%; padding: 7px 10px; border: 0; border-radius: 4px; color: #e5e7eb; background: transparent; font-size: 13px; text-align: left; cursor: pointer; }
.webterm-context-menu button:hover:not(:disabled) { background: #2f363d; }
.webterm-context-menu button:disabled { opacity: .4; cursor: default; }
@media (max-width: 540px) {
  .webterm-header { padding: 10px 12px; }
  .webterm-actions { display: grid; width: 100%; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 6px; }
  .webterm-status { grid-column: 1 / 4; grid-row: 1; margin-right: 0; }
  .webterm-actions .sessions-button { grid-column: 4 / 7; grid-row: 1; justify-content: center; width: 100%; box-sizing: border-box; }
  .webterm-actions button:not(.sessions-button) { width: 100%; }
  .webterm-terminal { margin: 8px; }
}
</style>
