// Felix UI module: plugin.flyout_demo
// Demonstrates canonical flyout envelopes (title/focus/replace/meta) and payload rendering.

function prettyJson(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function ensureStyles(prefix = 'flyoutDemo') {
  if (document.getElementById(`${prefix}Styles`)) return;
  const style = document.createElement('style');
  style.id = `${prefix}Styles`;
  style.textContent = `
    .flyoutDemoWrap{padding:16px;display:grid;gap:12px;}
    .flyoutDemoHeader{display:flex;align-items:center;justify-content:space-between;gap:12px;}
    .flyoutDemoActions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;}
    .flyoutDemoBtn{padding:8px 10px;border-radius:10px;border:1px solid rgba(255,255,255,0.12);background:rgba(255,255,255,0.06);color:inherit;cursor:pointer;}
    .flyoutDemoBtn:hover{background:rgba(255,255,255,0.09);}
    .flyoutDemoCard{padding:12px;border-radius:12px;border:1px solid rgba(255,255,255,0.12);background:rgba(0,0,0,0.25);}
    .flyoutDemoSmall{font-size:12px;opacity:.75;}
    .flyoutDemoPre{margin:0;white-space:pre-wrap;overflow:auto;max-height:55vh;}
  `;
  document.head.appendChild(style);
}

export function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.flyout_demo', ({ payload, container, meta }) => {
    ensureStyles();

    const title = payload && typeof payload.title === 'string' ? payload.title : 'Flyout Demo';
    const data = payload && 'data' in payload ? payload.data : payload;

    container.innerHTML = `
      <div class="flyoutDemoWrap">
        <div class="flyoutDemoHeader">
          <h3 style="margin:0;font-size:16px;">${ctx.escapeHtml(title)}</h3>
          <div class="flyoutDemoActions">
            <button id="flyoutDemoCopy" class="flyoutDemoBtn">Copy JSON</button>
          </div>
        </div>

        <div class="flyoutDemoCard">
          <div class="flyoutDemoSmall" style="margin-bottom:8px;">This flyout is rendered by <code>plugin.flyout_demo</code>. The server can open it via a tool result without needing the LLM.</div>
          <pre id="flyoutDemoJson" class="flyoutDemoPre">${ctx.escapeHtml(prettyJson({ payload: data, meta }))}</pre>
        </div>

        <div class="flyoutDemoSmall">
          Tip: trigger it from the Admin page (or future API) using the built-in tool <code>demo_flyout</code>.
        </div>
      </div>
    `;

    const btn = container.querySelector('#flyoutDemoCopy');
    btn?.addEventListener('click', async () => {
      const text = prettyJson({ payload: data, meta });
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const pre = container.querySelector('#flyoutDemoJson');
        if (pre) {
          const range = document.createRange();
          range.selectNodeContents(pre);
          const sel = window.getSelection();
          sel?.removeAllRanges();
          sel?.addRange(range);
        }
      }
    });
  });
}
