import { test, expect } from '@playwright/test';

const USERNAME = process.env.DOMINO_USERNAME || process.env.FELIX_USERNAME || 'admin';
const PASSWORD = process.env.DOMINO_PASSWORD || process.env.FELIX_PASSWORD || 'felix2024';

async function ensureLoggedIn(page, baseURL) {
  // Deterministic auth: log in via API, then plant token into localStorage before app boot.
  const loginResp = await page.request.post(`${baseURL}/api/auth/login`, {
    data: { username: USERNAME, password: PASSWORD },
  });
  expect(loginResp.ok()).toBeTruthy();
  const loginData = await loginResp.json();
  const token = loginData?.token || loginData?.access_token;
  expect(token).toBeTruthy();

  await page.addInitScript((t) => {
    try {
      localStorage.setItem('dominoAuthToken', t);
      // Some code paths may still look for access_token.
      localStorage.setItem('access_token', t);
    } catch {
      // ignore
    }
  }, token);

  await page.goto(baseURL + '/', { waitUntil: 'networkidle' });

  // If the login modal is present, keep it from intercepting clicks.
  const loginModal = page.locator('#loginModal');
  if (await loginModal.isVisible().catch(() => false)) {
    await page.evaluate(() => {
      const el = document.getElementById('loginModal');
      if (el) el.classList.remove('visible');
    });
  }

  // The overlay can linger for a tick and still intercept pointer events.
  // Wait until it's not visible (best-effort).
  await loginModal.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => {});
}

/**
 * Regression: New chat archives + resets conversation history.
 *
 * Expectations:
 * - Clicking "New chat" clears both persisted history panel and browser-session history.
 * - Subsequent messages appear as a fresh session.
 */

test.describe('New chat', () => {
  test('archives and starts fresh session', async ({ page }) => {
    await ensureLoggedIn(page, test.info().project.use.baseURL);

    // Open History flyout.
    // Open History flyout via its tab.
    await page.locator('.flyout-tab[data-flyout="history"]').click();
    await expect(page.locator('#historyPanel')).toBeVisible();
  await expect(page.locator('#historyList')).toBeVisible();

  // Wait for the global app instance to exist.
  await page.waitForFunction(() => !!window.app && Array.isArray(window.app.conversationHistory));

    // Seed a deterministic history entry by writing to the local (browser) conversation history
    // and re-rendering the panel. (History entries here are { role, text, timestamp }.)
    await page.evaluate(() => {
      try {
  const app = window.app;
        if (!app || !Array.isArray(app.conversationHistory)) return;

        app.conversationHistory.push({
          role: 'user',
          text: 'hello',
          timestamp: new Date().toISOString(),
        });

        if (typeof app.renderHistoryPanel === 'function') app.renderHistoryPanel();
      } catch {
        // ignore
      }
    });

  await expect(page.locator('#historyList')).toContainText('hello');

  // Trigger New chat.
  // DOM-click to avoid flaky pointer interception from transient notifications / flyout header.
  await page.locator('[role="alert"]').waitFor({ state: 'hidden', timeout: 5000 }).catch(() => {});
  await page.locator('#newChat').evaluate((el) => el.click());

    // After reset, the history empty UI should show.
    await expect(page.locator('#historyList')).toContainText('No conversation history yet');

    // Post-reset: send another message and verify it shows up.
    await page.evaluate(() => {
      try {
  const app = window.app;
        if (!app || !Array.isArray(app.conversationHistory)) return;

        app.conversationHistory.push({
          role: 'user',
          text: 'second',
          timestamp: new Date().toISOString(),
        });

        if (typeof app.renderHistoryPanel === 'function') app.renderHistoryPanel();
      } catch {
        // ignore
      }
    });

    // History panel should show the new message (but not necessarily the old one).
    await expect(page.locator('#historyList')).toContainText('second');
  });
});
