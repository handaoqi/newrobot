<script setup>
import { computed, ref } from 'vue'

import SceneFrame from '../components/replay/SceneFrame.vue'
import { createLichtblickBridge } from '../services/lichtblickBridge'

const frameRef = ref(null)
const bridge = createLichtblickBridge(() => frameRef.value?.frame)
const wsUrl = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/realsense/ws`
const layoutUrl = new URL('/layouts/realsense-5views.json', location.href).href
const src = computed(() => `/foxglove/?${new URLSearchParams({ ds: 'foxglove-websocket', 'ds.url': wsUrl, layoutUrl })}`)
</script>

<template>
  <section class="page-section realsense-views-page">
    <header class="panel-head"><h3>RealSense 五视图</h3></header>
    <SceneFrame
      ref="frameRef"
      class="realsense-views-stage"
      :bridge="bridge"
      :src="src"
      title="RealSense 五视图"
      show-panel-titles
      :show-legend="false"
    />
  </section>
</template>

<style scoped>
:global(.main-layout:has(.realsense-views-page)) { box-sizing: border-box; display: flex; flex-direction: column; height: 100dvh; min-height: 0; }
.realsense-views-page { box-sizing: border-box; display: flex; flex: 1; flex-direction: column; gap: 12px; padding: 16px; min-height: 0; }
.realsense-views-page .panel-head { margin: 0; flex-shrink: 0; }
.realsense-views-page h3 { margin: 0; font-size: 16px; }
.realsense-views-stage { flex: 1; min-height: 0; }
</style>
