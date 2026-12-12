import { defineConfig } from '@playwright/test'

const remoteBaseURL = process.env.AUDIO_TEST_BASE_URL

export default defineConfig({
  testDir: './tests/audio',
  timeout: 30_000,
  workers: 1,
  use: { baseURL: remoteBaseURL || 'http://127.0.0.1:5178', browserName: 'chromium', screenshot: 'only-on-failure' },
  webServer: remoteBaseURL ? undefined : {
    command: 'npm run dev -- --host 127.0.0.1 --port 5178',
    url: 'http://127.0.0.1:5178/login',
    reuseExistingServer: true,
  },
})
