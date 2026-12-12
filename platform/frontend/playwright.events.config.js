import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests/events',
  timeout: 30000,
  workers: 1,
  outputDir: 'test-results/events',
  use: { baseURL: process.env.EVENTS_TEST_BASE_URL || 'http://127.0.0.1:5191', browserName: 'chromium', screenshot: 'only-on-failure' },
  webServer: process.env.EVENTS_TEST_BASE_URL ? undefined : {
    command: 'npm run dev -- --host 127.0.0.1 --port 5191 --strictPort',
    url: 'http://127.0.0.1:5191/login',
    reuseExistingServer: true,
  },
})
