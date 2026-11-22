<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowLeft, ChevronLeft, ChevronRight, RefreshCw, X } from '@lucide/vue'
import { fetchTerminalCommands, fetchTerminalSessions } from '../services/api.js'
import { sshStatusLabel } from '../services/webterm.js'

const props = defineProps({ robotId: { type: [String, Number], required: true } })
const emit = defineEmits(['close', 'status'])
const dialog = ref(null)
const view = ref('online')
const page = ref(1)
const list = ref(null)
const selected = ref(null)
const commands = ref(null)
const commandPage = ref(1)
const error = ref('')
const commandError = ref('')
const loading = ref(false)
const commandLoading = ref(false)
const clock = ref(Date.now())
const clockOffset = ref(0)
let listVersion = 0
let commandVersion = 0
let disposed = false
let refreshTimer
let clockTimer
const captureLabels = { enabled: '已启用', not_enabled: '未启用或不支持的 shell' }
const statusText = computed(() => sshStatusLabel(list.value?.status))

function date(value) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '未知'
}

function duration(session) {
  const end = session.ended_at ? Date.parse(session.ended_at) : clock.value + clockOffset.value
  const seconds = Math.max(0, session.sampled_at && Number.isFinite(session.duration_seconds)
    ? session.duration_seconds + (session.ended_at ? 0 : Math.max(0, Math.floor((clock.value + clockOffset.value - Date.parse(session.sampled_at)) / 1000)))
    : Math.floor((end - Date.parse(session.started_at)) / 1000))
  return `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds / 60) % 60).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
}

function client(session) {
  if (!session.client_ip) return '未知'
  const ip = session.client_ip.includes(':') ? `[${session.client_ip}]` : session.client_ip
  return session.client_port ? `${ip}:${session.client_port}` : `${ip} · 端口未知`
}

function source(session) {
  if (!session.source_ip) return '未知'
  const ip = session.source_ip.includes(':') ? `[${session.source_ip}]` : session.source_ip
  return session.source_port ? `${ip}:${session.source_port}` : ip
}

async function loadList() {
  const version = ++listVersion
  loading.value = true
  try {
    const result = await fetchTerminalSessions(props.robotId, { view: view.value, page: page.value })
    if (disposed || version !== listVersion) return
    list.value = result
    if (result.server_time) clockOffset.value = Date.parse(result.server_time) - Date.now()
    error.value = ''
    emit('status', result)
    if (selected.value) {
      const fresh = result.results.find(item => item.id === selected.value.id)
      if (fresh) selected.value = fresh
    }
  } catch (exc) {
    if (!disposed && version === listVersion) error.value = exc.message
  } finally {
    if (!disposed && version === listVersion) loading.value = false
  }
}

async function loadCommands() {
  if (!selected.value) return
  const version = ++commandVersion
  const sessionId = selected.value.id
  commandLoading.value = true
  try {
    const result = await fetchTerminalCommands(props.robotId, sessionId, commandPage.value)
    if (disposed || version !== commandVersion) return
    commands.value = result
    selected.value = result.session
    commandError.value = ''
  } catch (exc) {
    if (!disposed && version === commandVersion) commandError.value = exc.message
  } finally {
    if (!disposed && version === commandVersion) commandLoading.value = false
  }
}

function select(session) {
  commandVersion += 1
  selected.value = session
  commands.value = null
  commandError.value = ''
  commandPage.value = 1
  loadCommands()
}

function changeView(value) {
  view.value = value
  page.value = 1
  selected.value = null
  commandVersion += 1
  list.value = null
  loadList()
}

function changePage(delta) {
  page.value += delta
  loadList()
}

function changeCommandPage(delta) {
  commandPage.value += delta
  loadCommands()
}

onMounted(() => {
  dialog.value.showModal()
  loadList()
  refreshTimer = setInterval(() => {
    if (!loading.value) loadList()
    if (selected.value && commandPage.value === 1 && !commandLoading.value) loadCommands()
  }, 5000)
  clockTimer = setInterval(() => { clock.value = Date.now() }, 1000)
})

onBeforeUnmount(() => {
  disposed = true
  clearInterval(refreshTimer)
  clearInterval(clockTimer)
  dialog.value?.close()
})
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="ssh-dialog" aria-labelledby="ssh-dialog-title" @cancel.prevent="emit('close')">
      <header class="dialog-header">
        <h2 id="ssh-dialog-title">SSH 会话</h2>
        <button class="icon-button" title="关闭" aria-label="关闭会话详情" @click="emit('close')"><X :size="18" /></button>
      </header>
      <div class="session-toolbar">
        <div class="tabs" role="tablist" aria-label="会话范围">
          <button role="tab" :aria-selected="view === 'online'" @click="changeView('online')">在线会话</button>
          <button role="tab" :aria-selected="view === 'history'" @click="changeView('history')">最近 7 天</button>
        </div>
        <button class="icon-button" aria-label="刷新会话" title="刷新" :disabled="loading" @click="loadList"><RefreshCw :size="16" /></button>
      </div>
      <p v-if="statusText" class="notice">{{ statusText }}</p>
      <p v-if="list?.observed_at" class="updated-at">更新于 {{ date(list.observed_at) }}</p>
      <div v-if="error" class="notice" role="alert">{{ error }} <button @click="loadList">重试</button></div>
      <div class="session-layout" :class="{ 'has-selection': selected }">
        <section class="session-list" aria-label="会话列表">
          <p v-if="loading && !list" class="empty">加载中</p>
          <p v-else-if="list && !list.results.length" class="empty">{{ list.status !== 'available' && view === 'online' ? '暂无可用的在线会话数据' : view === 'online' ? '暂无在线会话' : '最近 7 天暂无会话' }}</p>
          <button v-for="session in list?.results || []" :key="session.id" class="session-row" :class="{ selected: selected?.id === session.id }" @click="select(session)">
            <span class="session-user">{{ session.username }} <span class="session-state" :class="{ ended: session.ended_at }">{{ session.ended_at ? '已结束' : '在线' }}</span></span>
            <span>源头 {{ source(session) }}</span>
            <span class="muted">{{ session.client_program || '未知客户端' }}</span>
            <span class="muted">{{ session.tty || '无 TTY' }} · {{ date(session.started_at) }}</span>
            <span class="muted">时长 {{ duration(session) }}</span>
          </button>
          <nav v-if="list && list.count > 50" class="pagination" aria-label="会话分页">
            <button class="icon-button" aria-label="上一页会话" title="上一页" :disabled="page <= 1 || loading" @click="changePage(-1)"><ChevronLeft :size="18" /></button>
            <span>{{ page }} / {{ Math.ceil(list.count / 50) }}</span>
            <button class="icon-button" aria-label="下一页会话" title="下一页" :disabled="!list.has_next || loading" @click="changePage(1)"><ChevronRight :size="18" /></button>
          </nav>
        </section>
        <section class="session-detail" aria-label="会话命令详情">
          <template v-if="selected">
            <button class="mobile-back" @click="selected = null; commandVersion += 1"><ArrowLeft :size="16" />返回会话列表</button>
            <h3>{{ selected.username }} · {{ selected.tty || '无 TTY' }}</h3>
            <dl>
              <dt>源头 IP</dt><dd>{{ source(selected) }}</dd>
              <dt>客户端程序</dt><dd>{{ selected.client_program || '未知' }}</dd>
              <dt>SSH 对端</dt><dd>{{ client(selected) }}</dd>
              <dt>开始时间</dt><dd>{{ date(selected.started_at) }}</dd>
              <dt v-if="selected.ended_at">结束时间</dt><dd v-if="selected.ended_at">{{ date(selected.ended_at) }}</dd>
              <dt>时长</dt><dd>{{ duration(selected) }}</dd>
              <dt>命令采集</dt><dd>{{ captureLabels[selected.command_capture] || '未知' }}</dd>
            </dl>
            <h3>命令列表</h3>
            <div v-if="commandError" class="notice" role="alert">{{ commandError }} <button @click="loadCommands">重试</button></div>
            <p v-if="commandLoading && !commands" class="empty">加载中</p>
            <p v-else-if="commands && !commands.results.length" class="empty">暂无命令记录</p>
            <ol class="command-list">
              <li v-for="command in commands?.results || []" :key="command.id">
                <time>{{ date(command.occurred_at) }}</time>
                <pre>{{ command.text }}</pre>
              </li>
            </ol>
            <nav v-if="commands && commands.count > 50" class="pagination" aria-label="命令分页">
              <button class="icon-button" aria-label="上一页命令" title="上一页" :disabled="commandPage <= 1 || commandLoading" @click="changeCommandPage(-1)"><ChevronLeft :size="18" /></button>
              <span>{{ commandPage }} / {{ Math.ceil(commands.count / 50) }}</span>
              <button class="icon-button" aria-label="下一页命令" title="下一页" :disabled="!commands.has_next || commandLoading" @click="changeCommandPage(1)"><ChevronRight :size="18" /></button>
            </nav>
          </template>
          <p v-else class="empty">未选择会话</p>
        </section>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.ssh-dialog { box-sizing: border-box; width: min(1080px, calc(100% - 24px)); height: min(780px, calc(100dvh - 32px)); max-height: calc(100dvh - 32px); padding: 0; overflow: hidden; border: 1px solid #535b62; border-radius: 6px; color: #e5e7eb; background: #202326; }
.ssh-dialog[open] { display: flex; flex-direction: column; }
.ssh-dialog::backdrop { background: #0009; }
.dialog-header { display: flex; align-items: center; justify-content: space-between; padding: 12px 20px; border-bottom: 1px solid #454c52; }
h2 { margin: 0; font-size: 18px; }
h3 { margin: 0 0 12px; font-size: 15px; overflow-wrap: anywhere; }
button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-height: 36px; padding: 6px 12px; border: 1px solid #535b62; border-radius: 4px; color: inherit; background: #2b3035; cursor: pointer; font-size: 13px; }
button:disabled { opacity: .4; cursor: default; }
.icon-button { width: 36px; height: 36px; padding: 0; flex-shrink: 0; }
.session-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 20px 0; }
.tabs { display: flex; gap: 8px; }
.tabs [aria-selected=true] { border-color: #50d5a1; color: #50d5a1; }
.notice { margin: 8px 20px; color: #f6c66d; font-size: 13px; overflow-wrap: anywhere; }
.updated-at { margin: 8px 20px 12px; font-size: 12px; color: #adb5bd; }
.session-layout { display: grid; grid-template-columns: 340px minmax(0, 1fr); flex: 1; min-height: 0; border-top: 1px solid #454c52; margin-top: 12px; }
.session-list, .session-detail { overflow: auto; min-width: 0; }
.session-list { border-right: 1px solid #454c52; }
.session-row { display: flex; flex-direction: column; align-items: stretch; gap: 6px; width: 100%; padding: 14px 16px; text-align: left; border: 0; border-bottom: 1px solid #454c52; border-radius: 0; background: transparent; overflow-wrap: anywhere; }
.session-row.selected { box-shadow: inset 3px 0 #50d5a1; background: #2b3934; }
.session-user { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-weight: 600; }
.session-state { flex-shrink: 0; color: #50d5a1; font-size: 12px; font-weight: 400; }
.session-state.ended, .muted { color: #adb5bd; }
.session-detail { padding: 20px; }
dl { display: grid; grid-template-columns: 80px minmax(0, 1fr); gap: 8px 12px; margin: 0 0 24px; font-size: 13px; }
dt { color: #adb5bd; }
dd { margin: 0; overflow-wrap: anywhere; }
.empty { padding: 20px 0; color: #adb5bd; text-align: center; font-size: 13px; }
.command-list { list-style: none; padding: 0; margin: 0; }
.command-list li { padding: 12px 0; border-bottom: 1px solid #454c52; }
time { color: #adb5bd; font-size: 12px; }
pre { margin: 8px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; font: 13px/1.6 monospace; }
.pagination { display: flex; align-items: center; justify-content: center; gap: 12px; padding: 16px 0; font-size: 12px; }
.mobile-back { display: none; }
@media (max-width: 640px) {
  .session-layout { grid-template-columns: minmax(0, 1fr); }
  .session-detail { display: none; padding: 16px; }
  .has-selection .session-detail { display: block; }
  .has-selection .session-list { display: none; }
  .mobile-back { display: inline-flex; margin-bottom: 20px; }
  .dialog-header, .session-toolbar { padding-left: 16px; padding-right: 16px; }
}
</style>
