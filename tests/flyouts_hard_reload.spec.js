// Repro: a hard reload (Ctrl+Shift+R) can render a different flyout set than a normal reload.
// This test compares the visible flyout tabs between a regular reload and a "hard" reload
// (new browser context with cache disabled), after login.
//
// Goal: catch nondeterministic init ordering issues (auth vs /api/ui/modules hydration).

import { test, expect } from '@playwright/test';

async function login(page) {
  await page.goto('/');

  // If you’re already logged in this modal won’t be visible.
  const modal = page.locator('#loginModal');
  if (await modal.isVisible().catch(() => false)) {
    await page.fill('#loginUsername', 'admin');
    await page.fill('#loginPassword', 'felix2024');
    await page.click('#loginForm button[type="submit"]');
    await expect(modal).toBeHidden({ timeout: 10_000 });
  }
}

async function flyoutTabIds(page) {
  // Wait for flyout tabs to exist (modules fetched + rendered).
  await page.waitForSelector('.flyout-tab', { timeout: 10_000 });
  return page.$$eval('.flyout-tab', (els) =>
    els
      .map((el) => el.getAttribute('data-flyout') || '')
      .filter(Boolean)
  );
}

test.describe('Flyout tabs stable across reload types', () => {
  test('flyout set matches between reload and hard reload', async ({ browser }) => {
    // Baseline: normal context (cache enabled default)
    const ctx1 = await browser.newContext();
    const page1 = await ctx1.newPage();
    await login(page1);

    const tabsBefore = await flyoutTabIds(page1);

    // A normal reload.
    await page1.reload();
    const tabsAfterReload = await flyoutTabIds(page1);

    // Now simulate "hard reload": fresh context, cache disabled.
    const ctx2 = await browser.newContext({ bypassCSP: true });
    await ctx2.setOffline(false);
    // Disable cache at the page level.
    const page2 = await ctx2.newPage();
    await page2.route('**/*', (route) => route.continue());
    await page2.context().setHTTPCredentials(null).catch(() => {});
    await page2.setExtraHTTPHeaders({ 'Cache-Control': 'no-cache' }).catch(() => {});

    // Playwright doesn't expose a direct "disable cache" flag on context in stable API,
    // but Chromium honors Cache-Control headers and the fresh context avoids memory caches.
    await login(page2);
    const tabsAfterHard = await flyoutTabIds(page2);

    // All comparisons are order-sensitive because the UI order is meaningful.
    expect(tabsAfterReload).toEqual(tabsBefore);
    expect(tabsAfterHard).toEqual(tabsBefore);

    await ctx1.close();
    await ctx2.close();
  });
});
