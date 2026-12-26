import { defineConfig } from '@playwright/test'

const remoteBaseURL = process.env.WEBTERM_TEST_BASE_URL

export default defineConfig({
  testDir: './tests/webterm',
  timeout: 30_000,
  use: {
    baseURL: remoteBaseURL || 'http://127.0.0.1:5176', browserName: 'chromium', screenshot: 'only-on-failure',
    launchOptions: { ignoreDefaultArgs: ['--hide-scrollbars'] },
  },
  webServer: remoteBaseURL ? undefined : {
    command: 'npm run dev -- --host 127.0.0.1 --port 5176',
    url: 'http://127.0.0.1:5176/login',
    reuseExistingServer: true,
  },
})
