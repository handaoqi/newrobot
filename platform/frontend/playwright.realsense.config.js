import { defineConfig } from '@playwright/test'
import { fileURLToPath } from 'node:url'
import sceneConfig from './playwright.foxglove.config.js'

const serve = fileURLToPath(new URL('../../robot/script/robot/foxglove_web_serve.py', import.meta.url))
const layout = fileURLToPath(new URL('../../docs/yuwang/embedded_scene_layout.json', import.meta.url))

// Integration suite: requires the vendored renderer and a camera bridge on 8765.
export default defineConfig({
  testDir: './tests/realsense',
  timeout: 360_000,
  expect: { timeout: 45_000 },
  workers: 1,
  reporter: 'line',
  outputDir: 'test-results/realsense',
  use: { ...sceneConfig.use, trace: 'off', baseURL: 'http://127.0.0.1:5177' },
  webServer: [
    { command: 'npm run dev -- --host 127.0.0.1 --port 5177', url: 'http://127.0.0.1:5177/login', timeout: 60_000 },
    { command: `python3 ${serve} --port 8094 --default-layout ${layout}`, url: 'http://127.0.0.1:8094/', timeout: 60_000 },
  ],
})
