<script setup>
import { nextTick, ref, watch } from 'vue'
import { Send, X } from '@lucide/vue'
import { terminalInputText } from '../services/webterm.js'

const props = defineProps({ open: Boolean, connected: Boolean })
const emit = defineEmits(['close', 'send'])
const dialog = ref(null)
const textarea = ref(null)
const text = ref('')
const appendReturn = ref(false)

watch(() => props.open, async open => {
  await nextTick()
  if (open) {
    dialog.value.showModal()
    textarea.value.focus()
  } else dialog.value.close()
})

function submit() {
  if (!props.connected || !text.value) return
  emit('send', terminalInputText(text.value, appendReturn.value), () => {
    text.value = ''
    appendReturn.value = false
    emit('close')
  })
}
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="terminal-input-dialog" aria-labelledby="terminal-input-title" @cancel.prevent="emit('close')">
      <form @submit.prevent="submit">
        <header>
          <h2 id="terminal-input-title">输入</h2>
          <button type="button" class="icon-button" aria-label="关闭输入窗口" title="关闭" @click="emit('close')"><X :size="18" /></button>
        </header>
        <textarea ref="textarea" v-model="text" aria-label="发送到终端的内容" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea>
        <p v-if="!connected" role="status">终端已断开，内容已保留</p>
        <footer>
          <label><input v-model="appendReturn" type="checkbox" />发送后回车</label>
          <button type="button" @click="emit('close')">取消</button>
          <button type="submit" class="send-button" :disabled="!connected || !text"><Send :size="16" />发送</button>
        </footer>
      </form>
    </dialog>
  </Teleport>
</template>

<style scoped>
.terminal-input-dialog { box-sizing: border-box; width: min(680px, calc(100% - 24px)); max-height: calc(100dvh - 24px); padding: 20px; border: 1px solid #535b62; border-radius: 6px; color: #e5e7eb; background: #202326; }
.terminal-input-dialog::backdrop { background: #0009; }
header, footer { display: flex; align-items: center; gap: 12px; }
header { justify-content: space-between; margin-bottom: 16px; }
h2 { margin: 0; font-size: 18px; }
textarea { display: block; box-sizing: border-box; width: 100%; height: min(320px, 45dvh); min-height: 100px; resize: vertical; padding: 12px; border: 1px solid #535b62; border-radius: 4px; color: #f0f2f4; background: #151719; font: 14px/1.6 monospace; }
footer { flex-wrap: wrap; margin-top: 16px; }
label { display: flex; align-items: center; gap: 6px; margin-right: auto; font-size: 13px; }
input { accent-color: #50d5a1; }
button { display: inline-flex; justify-content: center; align-items: center; gap: 8px; min-height: 36px; padding: 6px 14px; border: 1px solid #535b62; border-radius: 4px; color: #e5e7eb; background: #2b3035; cursor: pointer; }
.icon-button { width: 36px; padding: 0; }
.send-button { border-color: #50d5a1; }
button:disabled { opacity: .4; cursor: default; }
p { color: #f6c66d; font-size: 13px; }
</style>
