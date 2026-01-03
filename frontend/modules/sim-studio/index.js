// Felix UI module: plugin.sim_studio
// Opens Sim Studio in a new tab/window (embedding is blocked by Sim CSP/XFO).

function ensureStyles(prefix = 'simStudio') {
  if (document.getElementById(`${prefix}Styles`)) return;
  const style = document.createElement('style');
  style.id = `${prefix}Styles`;
  style.textContent = `
    .simStudioWrap{padding:16px;display:grid;gap:12px;}
    .simStudioHeader{display:flex;align-items:center;justify-content:space-between;gap:12px;}
    .simStudioActions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;}
    .simStudioBtn{padding:8px 10px;border-radius:10px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.06);color:inherit;cursor:pointer;}
    .simStudioBtn:hover{background:rgba(255,255,255,0.09);}
    .simStudioCard{padding:12px;border-radius:12px;border:1px solid rgba(255,255,255,0.12);background:rgba(0,0,0,0.25);}
    .simStudioSmall{font-size:12px;opacity:.75;}
    .simStudioCode{font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;}
  `;
  document.head.appendChild(style);
}

function defaultSimUrl() {
  // Prefer server-provided SIM base URL if present.
  // Back-compat: some pages may still expose `window.__FELIX_ENV__`.
  const env = window.__DOMINO_ENV__ || window.__FELIX_ENV__ || {};
  const url = (env.SIM_API_URL || env.SIM_URL || '').trim();
  return url || 'http://localhost:3000';
}

function normalizeSimBaseUrl(maybeApiUrl) {
  const raw = (maybeApiUrl || '').trim();
  if (!raw) return '';
  return raw.replace(/\/(api)\/?$/, '');
}

export function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.sim_studio', ({ payload, container }) => {
    ensureStyles();

    const rawUrl = (payload && typeof payload.url === 'string' && payload.url.trim()) ? payload.url.trim() : defaultSimUrl();
    const simUrl = normalizeSimBaseUrl(rawUrl) || rawUrl;

    container.innerHTML = `
      <div class="simStudioWrap">
        <div class="simStudioHeader">
          <h3 style="margin:0;font-size:16px;">Sim Studio (Embedded)</h3>
          <div class="simStudioActions">
            <button id="simStudioOpen" class="simStudioBtn">Open Sim Studio</button>
            <button id="simStudioCopy" class="simStudioBtn">Copy URL</button>
          </div>
        </div>

        <div class="simStudioCard">
          <div class="simStudioSmall" style="margin-bottom:8px;">
            If the iframe is blocked, configure Sim to allow embedding (set <span class="simStudioCode">SIM_EMBED_ALLOWED_ORIGINS</span> to Felix's origin) and restart Sim.
          </div>
          <div class="simStudioSmall">Target URL:</div>
          <div class="simStudioCode" style="word-break:break-all;">${ctx.escapeHtml(simUrl)}</div>
        </div>

        <div class="simStudioCard" style="padding:0;overflow:hidden;">
          <iframe
            title="Sim Studio"
            src="${ctx.escapeHtml(simUrl)}"
            style="border:0;width:100%;height:70vh;min-height:520px;display:block;"
            referrerpolicy="no-referrer"
            allow="clipboard-read; clipboard-write"
          ></iframe>
        </div>

        <div class="simStudioSmall">
          Tip: if your Sim server isn't on <span class="simStudioCode">localhost:3000</span>, open this flyout via the console:
          <span class="simStudioCode">window.felixApp.openFlyout('plugin.sim_studio')</span>
        </div>
      </div>
    `;

    container.querySelector('#simStudioOpen')?.addEventListener('click', () => {
      window.open(simUrl, '_blank', 'noopener,noreferrer');
    });

    container.querySelector('#simStudioCopy')?.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(simUrl);
      } catch {
        // noop
      }
    });
  });
}
