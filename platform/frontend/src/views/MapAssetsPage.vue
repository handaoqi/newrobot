<script setup>
import { ref } from 'vue'

const frameKey = ref(0)
const loading = ref(true)

function reloadFrame() {
  loading.value = true
  frameKey.value += 1
}
</script>

<template>
  <section class="map-assets-page">
    <div class="map-assets-bar">
      <div class="map-assets-meta">
        <span class="map-assets-pill">离线地图资产 · 全量高清版</span>
        <span class="map-assets-desc">
          5 处北邮西土城实测地图 · 65 万点 WebGL · RTK/NDT 四视图同步 · 支持 .pcd / MP4 / 01–07 阶段长图下载
        </span>
      </div>
      <div class="map-assets-actions">
        <button type="button" class="ghost-btn" @click="reloadFrame">刷新视图</button>
        <a
          class="ghost-btn map-assets-link"
          href="/map-assets/index.html"
          target="_blank"
          rel="noopener"
        >
          新窗口全屏打开
        </a>
      </div>
    </div>

    <div class="map-assets-frame-wrap">
      <div v-if="loading" class="map-assets-loading">正在加载地图资产展示…</div>
      <iframe
        :key="frameKey"
        class="map-assets-iframe"
        src="/map-assets/index.html"
        title="地图资产展示"
        allowfullscreen
        @load="loading = false"
      />
    </div>
  </section>
</template>

<style scoped>
:global(.main-layout:has(.map-assets-page)) {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  height: 100dvh;
  min-height: 0;
  padding-bottom: 16px;
}

.map-assets-page {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  gap: 12px;
}

.map-assets-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 14px;
  border: 1px solid var(--line);
  background: var(--panel);
}

.map-assets-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  min-width: 0;
}

.map-assets-pill {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  color: var(--cyan);
  background: var(--chip-bg);
  border: 1px solid var(--chip-border);
  white-space: nowrap;
}

.map-assets-desc {
  color: var(--muted);
  font-size: 13px;
}

.map-assets-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.map-assets-link {
  text-decoration: none;
  display: inline-flex;
  align-items: center;
}

.map-assets-frame-wrap {
  position: relative;
  flex: 1;
  min-height: 520px;
  border-radius: 16px;
  overflow: hidden;
  border: 1px solid var(--line);
  background: #edf1f8;
  box-shadow: var(--shadow);
}

.map-assets-loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: #4b5c7a;
  font-size: 14px;
  font-weight: 600;
  pointer-events: none;
}

.map-assets-iframe {
  position: relative;
  z-index: 1;
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
  background: transparent;
}
</style>
