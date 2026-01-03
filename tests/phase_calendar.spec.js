// Playwright smoke test: Calendar flyout CRUD (auth + UI)
//
// Run:
//   npx playwright test tests/phase_calendar.spec.js
//
// Assumptions:
// - Domino server running at http://127.0.0.1:8000
// - Auth enabled and login modal present
// - Credentials: admin / felix2024

import { test, expect } from '@playwright/test';

const BASE_URL = process.env.DOMINO_BASE_URL || process.env.FELIX_BASE_URL || 'http://127.0.0.1:8000';
const USERNAME = process.env.DOMINO_USERNAME || process.env.FELIX_USERNAME || 'admin';
const PASSWORD = process.env.DOMINO_PASSWORD || process.env.FELIX_PASSWORD || 'felix2024';

async function ensureLoggedIn(page) {
  // Deterministic auth: log in via API, then plant token into localStorage before app boot.
  const loginResp = await page.request.post(`${BASE_URL}/api/auth/login`, {
    data: { username: USERNAME, password: PASSWORD },
  });
  expect(loginResp.ok()).toBeTruthy();
  const loginData = await loginResp.json();
  const loginToken = loginData?.token || loginData?.access_token;
  expect(loginToken).toBeTruthy();

  await page.addInitScript((t) => {
    try {
      localStorage.setItem('dominoAuthToken', t);
    } catch {
      // ignore
    }
  }, loginToken);

  await page.goto(BASE_URL, { waitUntil: 'domcontentloaded' });

  const getAuthHeader = async () => {
    try {
      const token = await page.evaluate(() => localStorage.getItem('dominoAuthToken'));
      if (!token) return {};
      return { Authorization: `Bearer ${token}` };
    } catch {
      return {};
    }
  };

  const isAuthenticated = async () => {
    // Frontend auth uses localStorage('dominoAuthToken') and sends it as Bearer.
    // Use the same mechanism here; otherwise page.request won't see cookie-less auth.
    const headers = await getAuthHeader();
    const r = await page.request.get(`${BASE_URL}/api/calendar`, { headers });
    return r.ok();
  };

  // If the login modal is present, keep it from stealing clicks.
  const loginModal = page.locator('#loginModal');
  if (await loginModal.isVisible().catch(() => false)) {
    await page.evaluate(() => {
      const el = document.getElementById('loginModal');
      if (el) el.classList.remove('visible');
    });
  }

  // Validate auth after attempted login.
  expect(await isAuthenticated()).toBeTruthy();

  // Wait for websocket status bar to settle (best-effort)
  await page.waitForTimeout(500);
}

test('calendar flyout: add + delete item', async ({ page }) => {
  await ensureLoggedIn(page);

  // If the login modal is still visible, attempt to dismiss it by clicking outside.
  // (The radial toggle force-click also helps.)
  const loginModal = page.locator('#loginModal');
  if (await loginModal.isVisible().catch(() => false)) {
    await page.mouse.click(5, 5);
    await page.waitForTimeout(250);
  }

  // Open Calendar flyout via flyout tabs
  // Tabs are built from /api/ui/modules; calendar should be available as a built-in module.
  const calendarTab = page.locator('.flyout-tab[data-flyout="calendar"]');
  await expect(calendarTab).toHaveCount(1);
  await calendarTab.click({ force: true });

  // Flyout opens, title becomes Calendar
  await expect(page.locator('#flyoutContainer')).toHaveClass(/open/);
  await expect(page.locator('#flyoutTitle')).toHaveText(/Calendar/i);

  // Quick add
  const title = `Playwright test item ${Date.now()}`;
  await page.fill('#calendarNewTitle', title);
  await page.selectOption('#calendarNewType', 'note');
  // Login modal can sometimes still exist and intercept pointer events; click via DOM.
  await page.evaluate(() => {
    const btn = document.querySelector('#calendarNewSaveBtn');
    if (btn) btn.click();
  });

  // Item appears in list
  const list = page.locator('#calendarList');
  await expect(list).toContainText(title, { timeout: 10_000 });

  // Delete the newly created item (first matching row)
  const row = page.locator('.calendar-item', { hasText: title }).first();
  await expect(row).toBeVisible();
  await row.locator('button[data-action="delete"]').click();

  // Verify it disappears
  await expect(list).not.toContainText(title, { timeout: 10_000 });
});
