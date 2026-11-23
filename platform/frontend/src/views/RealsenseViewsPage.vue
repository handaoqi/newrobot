<script setup>
import { computed, ref } from 'vue'

import SceneFrame from '../components/replay/SceneFrame.vue'
import { createLichtblickBridge } from '../services/lichtblickBridge'

const frameRef = ref(null)
const bridge = createLichtblickBridge(() => frameRef.value?.frame)
const wsUrl = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/realsense/ws`
const src = computed(() => `/foxglove/?ds=foxglove-websocket&ds.url=${encodeURIComponent(wsUrl)}`)
</script>

<template>
  <section class="page-section realsense-views-page">
    <div class="panel realsense-views-panel">
      <div class="panel-head">
        <div>
          <h3>RealSense 视图</h3>
          <p>深度 / 彩色 / 红外 / 对齐深度 / 点云</p>
        </div>
      </div>
      <div class="realsense-views-stage">
        <SceneFrame ref="frameRef" :bridge="bridge" :src="src" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.realsense-views-page { padding: 16px; height: 100%; }
.realsense-views-panel { display: flex; flex-direction: column; height: 100%; }
.realsense-views-stage { position: relative; flex: 1; min-height: 0; }
.realsense-views-stage :deep(.scene-frame) { position: absolute; inset: 0; height: 100%; }
</style>
