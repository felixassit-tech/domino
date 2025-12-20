export class ErrorMonitor {
  /** @param {import('@playwright/test').Page} page */
  constructor(page) {
    this.errors = [];
    this.warnings = [];

    const shouldIgnoreNotFound = (url) => {
      try {
        const u = new URL(url);
        const p = u.pathname || '';
        // Browsers commonly probe these paths; missing them shouldn't fail UI tests.
        return (
          p === '/favicon.ico' ||
          p === '/apple-touch-icon.png' ||
          p === '/apple-touch-icon-precomposed.png' ||
          p === '/robots.txt'
        );
      } catch {
        return false;
      }
    };

    const shouldIgnoreRequest = (url, status) => {
      if (status === 404 && shouldIgnoreNotFound(url)) return true;
      return false;
    };

    page.on('console', (msg) => {
      const type = msg.type();
      const text = msg.text();
      if (type === 'error') this.errors.push(text);
      if (type === 'warning') this.warnings.push(text);
    });

    page.on('pageerror', (err) => {
      this.errors.push(`pageerror: ${err?.message || String(err)}`);
    });

    page.on('requestfailed', (req) => {
      const failure = req.failure();
      const url = req.url();
      const errorText = failure?.errorText || 'unknown error';
      if (errorText.includes('404') && shouldIgnoreNotFound(url)) return;
      this.errors.push(`requestfailed: ${req.method()} ${url} :: ${errorText}`);
    });

    // Some 404s only show up as console errors ("Failed to load resource") and won't trigger requestfailed.
    // Capture them here with status codes.
    page.on('requestfinished', async (req) => {
      try {
        const resp = await req.response();
        const status = resp?.status();
        if (!status) return;
        if (shouldIgnoreRequest(req.url(), status)) return;
        if (status >= 400) {
          this.errors.push(`request: ${req.method()} ${req.url()} :: ${status}`);
        }
      } catch {
        // ignore
      }
    });
  }

  clear() {
    this.errors = [];
    this.warnings = [];
  }

  getErrors() {
    return this.errors;
  }

  getWarnings() {
    return this.warnings;
  }
}
