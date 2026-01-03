import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

import { installMockWebSocketInitScript, waitForWsInstance, emitWsJson } from './mockups/mock_websocket.js';

const USERNAME = process.env.DOMINO_USERNAME || process.env.FELIX_USERNAME || 'admin';
const PASSWORD = process.env.DOMINO_PASSWORD || process.env.FELIX_PASSWORD || 'felix2024';

async function apiLogin(page, baseURL) {
  const loginResp = await page.request.post(`${baseURL}/api/auth/login`, {
    data: { username: USERNAME, password: PASSWORD },
  });
  expect(loginResp.ok()).toBeTruthy();
  const loginData = await loginResp.json();
  return loginData?.token || loginData?.access_token;
}

async function ensureLoggedIn(page, baseURL) {
  const token = await apiLogin(page, baseURL);

  // Best-effort: keep token available for any paths that still consult localStorage.
  await page.addInitScript((t) => {
    try {
      localStorage.setItem('dominoAuthToken', t);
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
  await loginModal.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => {});
}

test('Flyout: core.preview supports dataUrl', async ({ page, baseURL }) => {
  await page.addInitScript(installMockWebSocketInitScript({ globalName: '__DominoMockWebSocket' }), {
    globalName: '__DominoMockWebSocket',
  });

  await ensureLoggedIn(page, baseURL);
  await waitForWsInstance(page, { globalName: '__DominoMockWebSocket' });

  // 1x1 PNG
  const dataUrl =
    'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABJzQnCgAAAABJRU5ErkJggg==';

  await emitWsJson(
    page,
    {
      type: 'flyout',
      moduleId: 'core.preview',
      title: 'Preview',
      payload: { dataUrl },
      focus: true,
      replace: true,
    },
    { globalName: '__DominoMockWebSocket' }
  );

  await expect(page.locator('#flyoutContainer')).toHaveClass(/open/);
  await expect(page.locator('.flyout-tab[data-flyout="preview"]')).toHaveClass(/active/);

  const src = await page.locator('#flyoutBrowser').getAttribute('src');
  expect(src || '').toContain('data:image/png;base64');
});

test('Flyout: Images list + rename + delete', async ({ page, baseURL }) => {
  await ensureLoggedIn(page, baseURL);

  // Seed a deterministic image in the Comfy output folder.
  const outputDir = path.join(process.cwd(), 'comfy', 'output');
  fs.mkdirSync(outputDir, { recursive: true });

  const pngBase64 =
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABJzQnCgAAAABJRU5ErkJggg==';
  const originalName = 'playwright_test_image.png';
  const originalPath = path.join(outputDir, originalName);
  fs.writeFileSync(originalPath, Buffer.from(pngBase64, 'base64'));

  await page.locator('.flyout-tab[data-flyout="images"]').click();
  await expect(page.locator('#imagesPanel')).toBeVisible();

  // Wait until our entry renders.
  const row = page.locator(`.images-entry[data-image-path="${originalName}"]`);
  await expect(row).toBeVisible();

  // Rename.
  const renamedName = 'playwright_test_image_renamed.png';
  page.once('dialog', async (dialog) => {
    expect(dialog.type()).toBe('prompt');
    await dialog.accept(renamedName);
  });
  await row.locator('button[data-action="rename"]').click();

  const renamedRow = page.locator(`.images-entry[data-image-path="${renamedName}"]`);
  await expect(renamedRow).toBeVisible();

  // Delete.
  page.once('dialog', async (dialog) => {
    expect(dialog.type()).toBe('confirm');
    await dialog.accept();
  });
  await renamedRow.locator('button[data-action="delete"]').click();

  await expect(renamedRow).toHaveCount(0);
  expect(fs.existsSync(path.join(outputDir, renamedName))).toBeFalsy();
});
