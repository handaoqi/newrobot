import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests/camera',
  timeout: 30000,
  outputDir: 'test-results/camera',
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:5176', browserName: 'chromium', screenshot: 'only-on-failure' },
  webServer: {
    command: 'npm run dev -- --host 127.0.0.1 --port 5176',
    url: 'http://127.0.0.1:5176/login',
    reuseExistingServer: true,
  },
})
