<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Maximize, Minimize } from '@lucide/vue'

const props = defineProps({
  target: { type: Object, default: null },
  label: { type: String, default: '全屏' },
})
const emit = defineEmits(['error'])
const active = ref(false)
const available = computed(() => typeof props.target?.requestFullscreen === 'function')
const title = computed(() => active.value ? '退出全屏' : props.label)
let owner = null

function sync() {
  active.value = Boolean(props.target && owner?.fullscreenElement === props.target)
}

watch(() => props.target, target => {
  owner?.removeEventListener('fullscreenchange', sync)
  owner = target?.ownerDocument || null
  owner?.addEventListener('fullscreenchange', sync)
  sync()
}, { immediate: true })

async function toggle() {
  try {
    if (active.value) await owner.exitFullscreen()
    else await props.target.requestFullscreen()
  } catch (error) {
    emit('error', error.message || '无法切换全屏')
  }
}

onBeforeUnmount(() => owner?.removeEventListener('fullscreenchange', sync))
</script>

<template>
  <button type="button" class="fullscreen-button" :title="title" :aria-label="title" :aria-pressed="active" :disabled="!available" @click="toggle">
    <component :is="active ? Minimize : Maximize" :size="18" aria-hidden="true" />
  </button>
</template>

<style scoped>
.fullscreen-button { display: inline-grid; place-items: center; flex-shrink: 0; width: 36px; height: 36px; padding: 0; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); color: var(--text); cursor: pointer; }
.fullscreen-button:hover { background: var(--ghost-bg); }
.fullscreen-button:focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
.fullscreen-button:disabled { opacity: 0.45; cursor: default; }
</style>
