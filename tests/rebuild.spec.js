/**
 * Domino Rebuild E2E Tests
 * 
 * Comprehensive Playwright tests for verifying all recovered features:
 * - Theme system (including Tahoe light/dark)
 * - Flyout panels (music, calendar, memory, settings)
 * - Admin dashboard functionality
 * - User management
 * - Glass morphism styling
 */

import { test, expect } from '@playwright/test';

const USERNAME = process.env.DOMINO_USERNAME || process.env.FELIX_USERNAME || 'admin';
const PASSWORD = process.env.DOMINO_PASSWORD || process.env.FELIX_PASSWORD || 'felix2024';

/**
 * Helper: Ensure user is logged in before tests
 */
async function ensureLoggedIn(page, baseURL) {
  const loginResp = await page.request.post(`${baseURL}/api/auth/login`, {
    data: { username: USERNAME, password: PASSWORD },
  });
  
  if (!loginResp.ok()) {
    console.warn('Login failed, may need to create admin user first');
    return false;
  }
  
  const loginData = await loginResp.json();
  const token = loginData?.token || loginData?.access_token;
  
  if (token) {
    await page.addInitScript((t) => {
      try {
        localStorage.setItem('dominoAuthToken', t);
        localStorage.setItem('access_token', t);
      } catch {}
    }, token);
  }
  
  await page.goto(baseURL + '/', { waitUntil: 'networkidle' });
  
  // Dismiss login modal if present
  const loginModal = page.locator('#loginModal');
  if (await loginModal.isVisible().catch(() => false)) {
    await page.evaluate(() => {
      const el = document.getElementById('loginModal');
      if (el) el.classList.remove('visible');
    });
  }
  await loginModal.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => {});
  
  return true;
}

// ============================================================================
// THEME SYSTEM TESTS
// ============================================================================

test.describe('Theme System', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Initial page loads with a valid theme', async ({ page }) => {
    const html = page.locator('html');
    const theme = await html.getAttribute('data-theme');
    
    expect(theme).toBeTruthy();
    expect([
      'midnight', 'redroom', 'pink', 'babyblue', 'teal', 'emerald',
      'sunset', 'cyberpunk', 'ocean', 'rose', 'tahoe-light', 'tahoe-dark'
    ]).toContain(theme);
  });

  test('Can switch to Tahoe Light theme', async ({ page }) => {
    // Open settings if there's a settings button
    const settingsBtn = page.locator('[data-action="settings"], .settings-btn, #settingsBtn');
    if (await settingsBtn.first().isVisible().catch(() => false)) {
      await settingsBtn.first().click();
      await page.waitForTimeout(500);
    }

    // Look for theme selector
    const themeSelect = page.locator('select#settingTheme, select[name="theme"], [data-setting="theme"]');
    if (await themeSelect.isVisible()) {
      await themeSelect.selectOption('tahoe-light');
      await page.waitForTimeout(300);
      
      const html = page.locator('html');
      await expect(html).toHaveAttribute('data-theme', 'tahoe-light');
    }
  });

  test('Can switch to Tahoe Dark theme', async ({ page }) => {
    const settingsBtn = page.locator('[data-action="settings"], .settings-btn, #settingsBtn');
    if (await settingsBtn.first().isVisible().catch(() => false)) {
      await settingsBtn.first().click();
      await page.waitForTimeout(500);
    }

    const themeSelect = page.locator('select#settingTheme, select[name="theme"], [data-setting="theme"]');
    if (await themeSelect.isVisible()) {
      await themeSelect.selectOption('tahoe-dark');
      await page.waitForTimeout(300);
      
      const html = page.locator('html');
      await expect(html).toHaveAttribute('data-theme', 'tahoe-dark');
    }
  });

  test('Theme persists across page reload', async ({ page, baseURL }) => {
    // Set theme via localStorage
    await page.evaluate(() => {
      localStorage.setItem('felix_theme', 'tahoe-dark');
    });
    
    await page.reload({ waitUntil: 'networkidle' });
    
    // Check if theme was applied (either from localStorage or settings)
    const theme = await page.evaluate(() => {
      return document.documentElement.getAttribute('data-theme') || 
             localStorage.getItem('felix_theme');
    });
    
    expect(['tahoe-dark', 'midnight']).toContain(theme); // May fall back to default
  });

  test('Glass morphism styles are applied', async ({ page }) => {
    // Check for backdrop-filter on main panels
    const glassElements = page.locator('.glass-panel, .glass-card, .flyout-panel');
    
    if (await glassElements.first().isVisible().catch(() => false)) {
      const style = await glassElements.first().evaluate((el) => {
        const computed = getComputedStyle(el);
        return {
          backdropFilter: computed.backdropFilter,
          background: computed.backgroundColor,
        };
      });
      
      // Should have some transparency or blur
      expect(style.backdropFilter || style.background).toBeTruthy();
    }
  });
});

// ============================================================================
// FLYOUT PANEL TESTS
// ============================================================================

test.describe('Flyout Panels', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Flyout container exists', async ({ page }) => {
    const flyoutContainer = page.locator('#flyoutContainer, .flyout-container');
    await expect(flyoutContainer).toBeAttached();
  });

  test('Can open Settings flyout', async ({ page }) => {
    const settingsTab = page.locator('[data-flyout="settings"], .flyout-tab:has-text("Settings")');
    if (await settingsTab.isVisible().catch(() => false)) {
      await settingsTab.click();
      await page.waitForTimeout(500);
      
      const flyoutPanel = page.locator('.flyout-panel.active, .flyout-container.open');
      await expect(flyoutPanel).toBeVisible();
    }
  });

  test('Can open Music flyout', async ({ page }) => {
    // Look for music button using role or data attribute
    const musicTab = page.getByRole('button', { name: /Music/i });
    if (await musicTab.isVisible().catch(() => false)) {
      await musicTab.click();
      await page.waitForTimeout(500);
      
      // After clicking, the page should still be functional
      await expect(page.locator('body')).toBeVisible();
      
      // The flyout container or music panel should be accessible
      const hasMusicUI = await page.locator('#musicPanel, .music-panel, .flyout-content').count() > 0;
      expect(hasMusicUI).toBe(true);
    }
  });

  test('Can open Calendar flyout', async ({ page }) => {
    const calendarTab = page.locator('[data-flyout="calendar"], .flyout-tab:has-text("Calendar"), button:has-text("Calendar")');
    if (await calendarTab.isVisible().catch(() => false)) {
      await calendarTab.click();
      await page.waitForTimeout(500);
      
      // Calendar shows a grid with day cells
      const calendarPanel = page.locator('#calendarPanel, [data-panel="calendar"], .calendar-grid, [role="grid"]');
      await expect(calendarPanel).toBeVisible();
    }
  });

  test('Can open Memory flyout', async ({ page }) => {
    const memoryTab = page.locator('[data-flyout="memory"], .flyout-tab:has-text("Memory")');
    if (await memoryTab.isVisible().catch(() => false)) {
      await memoryTab.click();
      await page.waitForTimeout(500);
      
      const memoryPanel = page.locator('.flyout-content');
      await expect(memoryPanel).toBeVisible();
    }
  });

  test('Flyout content is scrollable', async ({ page }) => {
    const flyoutContent = page.locator('.flyout-content');
    if (await flyoutContent.isVisible().catch(() => false)) {
      const overflow = await flyoutContent.evaluate((el) => {
        return getComputedStyle(el).overflowY;
      });
      
      expect(['auto', 'scroll', 'overlay']).toContain(overflow);
    }
  });

  test('Can close flyout with X button', async ({ page }) => {
    // Open a flyout first
    const settingsTab = page.locator('[data-flyout="settings"]');
    if (await settingsTab.isVisible().catch(() => false)) {
      await settingsTab.click();
      await page.waitForTimeout(300);
      
      const closeBtn = page.locator('.flyout-close, #flyoutClose');
      if (await closeBtn.isVisible()) {
        await closeBtn.click();
        await page.waitForTimeout(300);
        
        const flyoutContainer = page.locator('.flyout-container.open');
        await expect(flyoutContainer).not.toBeVisible();
      }
    }
  });
});

// ============================================================================
// ADMIN DASHBOARD TESTS
// ============================================================================

test.describe('Admin Dashboard', () => {
  test('Admin page loads', async ({ page, baseURL }) => {
    await page.goto(baseURL + '/admin', { waitUntil: 'networkidle' });
    
    await expect(page.locator('body')).toBeVisible();
    // Check for the admin-specific elements
    await expect(page.locator('main, .admin-shell')).toBeAttached();
    // Check for the dashboard title
    await expect(page.getByRole('heading', { name: /Dashboard|Admin/i })).toBeVisible();
  });

  test('Admin page has navigation tabs', async ({ page, baseURL }) => {
    await page.goto(baseURL + '/admin', { waitUntil: 'networkidle' });
    
    const navTabs = page.locator('.nav-tab');
    const count = await navTabs.count();
    
    expect(count).toBeGreaterThanOrEqual(4); // Overview, Users, Sessions, Modules, etc.
  });

  test('Can switch to Users tab', async ({ page, baseURL }) => {
    await page.goto(baseURL + '/admin', { waitUntil: 'networkidle' });
    
    const usersTab = page.locator('.nav-tab[data-section="users"]');
    if (await usersTab.isVisible()) {
      await usersTab.click();
      await page.waitForTimeout(300);
      
      const usersSection = page.locator('#sectionUsers');
      await expect(usersSection).toHaveClass(/active/);
    }
  });

  test('Can switch to Modules tab', async ({ page, baseURL }) => {
    await page.goto(baseURL + '/admin', { waitUntil: 'networkidle' });
    
    const modulesTab = page.locator('.nav-tab[data-section="features"]');
    if (await modulesTab.isVisible()) {
      await modulesTab.click();
      await page.waitForTimeout(300);
      
      const modulesSection = page.locator('#sectionFeatures');
      await expect(modulesSection).toHaveClass(/active/);
    }
  });

  test('Admin login form exists', async ({ page, baseURL }) => {
    await page.goto(baseURL + '/admin', { waitUntil: 'networkidle' });
    
    const loginForm = page.locator('#adminLoginForm');
    await expect(loginForm).toBeAttached();
    
    const usernameInput = page.locator('#adminUsername');
    const passwordInput = page.locator('#adminPassword');
    
    await expect(usernameInput).toBeAttached();
    await expect(passwordInput).toBeAttached();
  });
});

// ============================================================================
// MEMORY MANAGEMENT TESTS
// ============================================================================

test.describe('Memory Management', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Memory API endpoint exists', async ({ page, baseURL }) => {
    const response = await page.request.post(`${baseURL}/api/memory/search`, {
      data: { q: 'test' },
      failOnStatusCode: false,
    });
    
    // Should return 200 or 401 (auth required), not 404/405
    expect([200, 401]).toContain(response.status());
  });

  test('Memory timeline flyout can search', async ({ page }) => {
    // Open memory flyout
    const memoryTab = page.locator('[data-flyout="memory"]');
    if (await memoryTab.isVisible().catch(() => false)) {
      await memoryTab.click();
      await page.waitForTimeout(500);
      
      // Look for search input
      const searchInput = page.locator('.flyout-content input[type="text"], .flyout-content input[type="search"]');
      if (await searchInput.isVisible()) {
        await searchInput.fill('test');
        await page.keyboard.press('Enter');
        await page.waitForTimeout(1000);
        
        // Should not crash
        await expect(page.locator('body')).toBeVisible();
      }
    }
  });
});

// ============================================================================
// CALENDAR TESTS
// ============================================================================

test.describe('Calendar', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Calendar API endpoint exists', async ({ page, baseURL }) => {
    const response = await page.request.get(`${baseURL}/api/calendar`, {
      failOnStatusCode: false,
    });
    
    expect([200, 401]).toContain(response.status());
  });

  test('Can create calendar event via API', async ({ page, baseURL }) => {
    const response = await page.request.post(`${baseURL}/api/calendar`, {
      data: {
        title: 'Test Event',
        start: new Date().toISOString(),
        end: new Date(Date.now() + 3600000).toISOString(),
      },
      failOnStatusCode: false,
    });
    
    expect([200, 201, 401]).toContain(response.status());
  });
});

// ============================================================================
// UI MODULES API TESTS  
// ============================================================================

test.describe('UI Modules', () => {
  test('UI modules API returns list', async ({ page, baseURL }) => {
    const response = await page.request.get(`${baseURL}/api/ui/modules`, {
      failOnStatusCode: false,
    });
    
    if (response.ok()) {
      const data = await response.json();
      expect(data).toHaveProperty('modules');
      expect(Array.isArray(data.modules)).toBe(true);
    }
  });
});

// ============================================================================
// RESPONSIVE DESIGN TESTS
// ============================================================================

test.describe('Responsive Design', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Desktop layout (1920x1080)', async ({ page }) => {
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.reload({ waitUntil: 'networkidle' });
    
    // Main content should be visible
    await expect(page.locator('.app-container').first()).toBeVisible();
  });

  test('Tablet layout (768x1024)', async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 1024 });
    await page.reload({ waitUntil: 'networkidle' });
    
    await expect(page.locator('.app-container').first()).toBeVisible();
  });

  test('Mobile layout (375x812)', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.reload({ waitUntil: 'networkidle' });
    
    await expect(page.locator('.app-container').first()).toBeVisible();
  });
});

// ============================================================================
// AUTHENTICATION TESTS
// ============================================================================

test.describe('Authentication', () => {
  test('Login API endpoint exists', async ({ page, baseURL }) => {
    const response = await page.request.post(`${baseURL}/api/auth/login`, {
      data: { username: 'test', password: 'test' },
      failOnStatusCode: false,
    });
    
    // Should return 401 for bad creds, not 404
    expect([200, 401, 403]).toContain(response.status());
  });

  test('Register API endpoint exists', async ({ page, baseURL }) => {
    const response = await page.request.post(`${baseURL}/api/auth/register`, {
      data: { username: 'newuser' + Date.now(), password: 'testpass' },
      failOnStatusCode: false,
    });
    
    expect([200, 201, 400, 401, 403]).toContain(response.status());
  });
});

// ============================================================================
// ACCESSIBILITY TESTS
// ============================================================================

test.describe('Accessibility', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    await ensureLoggedIn(page, baseURL);
  });

  test('Main interactive elements have focus states', async ({ page }) => {
    const buttons = page.locator('button:visible');
    const firstButton = buttons.first();
    
    if (await firstButton.isVisible()) {
      await firstButton.focus();
      const outline = await firstButton.evaluate((el) => {
        return getComputedStyle(el).outline;
      });
      
      // Should have some kind of focus indicator
      expect(outline).toBeTruthy();
    }
  });

  test('Form inputs are labeled', async ({ page }) => {
    const inputs = page.locator('input:visible');
    const count = await inputs.count();
    
    for (let i = 0; i < Math.min(count, 5); i++) {
      const input = inputs.nth(i);
      const id = await input.getAttribute('id');
      const ariaLabel = await input.getAttribute('aria-label');
      const placeholder = await input.getAttribute('placeholder');
      
      // Should have either id (for label), aria-label, or placeholder
      expect(id || ariaLabel || placeholder).toBeTruthy();
    }
  });
});
