import { defineConfig } from '@playwright/test'

const externalBaseURL = process.env.PLAYWRIGHT_BASE_URL

export default defineConfig({
  testDir: './tests/camera',
  timeout: 30000,
  outputDir: 'test-results/camera',
  workers: 1,
  use: { baseURL: externalBaseURL || 'http://127.0.0.1:5176', browserName: 'chromium', screenshot: 'only-on-failure' },
  webServer: externalBaseURL ? undefined : {
    command: 'npm run dev -- --host 127.0.0.1 --port 5176',
    url: 'http://127.0.0.1:5176/login',
    reuseExistingServer: true,
  },
})
