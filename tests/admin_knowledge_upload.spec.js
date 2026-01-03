import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';

const USERNAME = process.env.DOMINO_USERNAME || process.env.FELIX_USERNAME || 'admin';
const PASSWORD = process.env.DOMINO_PASSWORD || process.env.FELIX_PASSWORD || 'felix2024';

async function loginAdmin(page, baseURL) {
  await page.goto(baseURL + '/admin.html', { waitUntil: 'networkidle' });

  await page.locator('#adminUsername').fill(USERNAME);
  await page.locator('#adminPassword').fill(PASSWORD);

  await page.locator('#adminLoginBtn').click();

  // Login sets cookie; then admin endpoints should start responding.
  await expect(page.getByText('Logged in. Loading admin data…')).toBeVisible({ timeout: 15_000 });

  // Health load should eventually paint OK status.
  await expect(page.locator('#statusValue')).toHaveText(/ok|ready|running|unknown/i, { timeout: 20_000 });
}

test('Admin can upload Knowledge dataset and search it', async ({ page, baseURL }, testInfo) => {
  test.setTimeout(120_000);

  await loginAdmin(page, baseURL);

  // Go to Knowledge tab
  await page.locator('.nav-tab[data-section="knowledge"]').click();
  await expect(page.locator('#sectionKnowledge')).toBeVisible();

  const datasetName = `e2e-kb-${Date.now()}`;
  const uniqueTerm = `unicorn${Math.floor(Math.random() * 1e6)}`;

  const mdPath = testInfo.outputPath('kb-upload.md');
  await fs.writeFile(mdPath, `# E2E Knowledge Upload\n\nThis is a test doc: ${uniqueTerm}\n`, 'utf-8');

  await page.locator('#kbDatasetName').fill(datasetName);
  await page.locator('#kbDatasetDescription').fill('E2E uploaded dataset');
  await page.locator('#kbDatasetFile').setInputFiles(mdPath);

  await page.locator('#kbUploadBtn').click();

  // Success toast
  await expect(page.getByText(`Uploaded dataset "${datasetName}"`)).toBeVisible({ timeout: 30_000 });

  // Dataset list should include the new dataset
  await expect(page.locator('#kbDatasetsList')).toContainText(datasetName, { timeout: 30_000 });

  // Now open Knowledge UI and verify search hits.
  await page.goto(baseURL + '/static/knowledge.html', { waitUntil: 'networkidle' });

  // Wait for datasets to populate and select ours.
  const datasetSelect = page.locator('#kbDataset');
  await expect(datasetSelect).toBeVisible();

  await page.waitForFunction(
    (name) => {
      const sel = document.getElementById('kbDataset');
      if (!sel) return false;
      const opts = Array.from(sel.querySelectorAll('option')).map((o) => o.value);
      return opts.includes(name);
    },
    datasetName,
    { timeout: 30_000 }
  );

  await datasetSelect.selectOption(datasetName);
  await page.locator('#kbQuery').fill(uniqueTerm);
  await page.locator('#kbSearchBtn').click();

  await expect(page.locator('#kbResults')).toContainText(uniqueTerm, { timeout: 30_000 });
});
