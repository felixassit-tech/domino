// @ts-check
import { defineConfig } from '@playwright/test';

/**
 * Minimal playwright config for testing against an already-running server.
 * Use with: FELIX_BASE_URL=http://127.0.0.1:8520 npx playwright test --config=playwright.standalone.config.js
 */
export default defineConfig({
  testDir: './tests',
  timeout: 30_000,
  // No global setup - assumes server is already running
  expect: {
    timeout: 10_000,
  },
  use: {
    baseURL: process.env.FELIX_BASE_URL || 'http://localhost:8520',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
  },
  reporter: [['list']],
  projects: [
    {
      name: 'chromium',
      use: { browserName: 'chromium' },
    },
  ],
  outputDir: 'test-results',
});
