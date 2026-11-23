<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import LiveVideoPlayer from '../components/LiveVideoPlayer.vue'
import { fetchRobotDetail } from '../services/api'

const route = useRoute()
const robot = ref(null)
const livePlayUrls = computed(() => robot.value?.play_urls || {})
const hasLiveStream = computed(() => Boolean(livePlayUrls.value?.flv || livePlayUrls.value?.hls))

onMounted(async () => {
  try {
    robot.value = await fetchRobotDetail(route.params.robotId)
  } catch (_error) {
    robot.value = null
  }
})
</script>

<template>
  <section class="page-section camera-view-page">
    <div class="panel camera-view-panel">
      <div class="panel-head">
        <div>
          <h3>{{ robot?.name || '摄像头视图' }}</h3>
          <p>{{ robot?.code || '' }} · 现场视频</p>
        </div>
      </div>
      <div class="camera-view-stage">
        <LiveVideoPlayer
          :play-urls="livePlayUrls"
          :robot-id="robot?.id"
          :available="hasLiveStream"
        >
          <template #empty>
            <div class="camera-no-signal">
              <strong>无视频流</strong>
              <span>{{ robot?.stream_id || '当前设备未上报 FLV/HLS 播放地址' }}</span>
            </div>
          </template>
        </LiveVideoPlayer>
      </div>
    </div>
  </section>
</template>

<style scoped>
.camera-view-page { padding: 16px; height: 100%; }
.camera-view-panel { display: flex; flex-direction: column; height: 100%; }
.camera-view-stage { position: relative; flex: 1; min-height: 0; overflow: hidden; border-radius: var(--radius-lg, 12px); background: #000; }
.camera-no-signal { display: grid; gap: 6px; justify-items: center; padding: 24px; color: var(--muted, #adb5bd); }
</style>
