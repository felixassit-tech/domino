// Felix UI module: plugin.inspector
// Shows structured data emitted by the server in a flyout.

function prettyJson(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.inspector', ({ payload, container }) => {
    const title = payload && typeof payload.title === 'string' ? payload.title : 'Inspector';
    const data = payload && 'data' in payload ? payload.data : payload;

    container.innerHTML = `
      <div style="padding: 16px; display: grid; gap: 12px;">
        <div style="display:flex; align-items:center; justify-content:space-between; gap:10px;">
          <h3 style="margin:0; font-size: 16px;">${ctx.escapeHtml(title)}</h3>
          <button id="inspectorCopy" style="padding:8px 10px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.06); color:inherit; cursor:pointer;">Copy JSON</button>
        </div>

        <pre id="inspectorJson" style="margin:0; white-space: pre-wrap; overflow:auto; max-height: 60vh; padding: 12px; border-radius: 12px; border:1px solid rgba(255,255,255,0.12); background: rgba(0,0,0,0.25);">${ctx.escapeHtml(prettyJson(data))}</pre>

        <div style="font-size: 12px; opacity: 0.7;">
          Tip: ask Felix to "inspect system status" or "show settings".
        </div>
      </div>
    `;

    const btn = container.querySelector('#inspectorCopy');
    btn?.addEventListener('click', async () => {
      const text = prettyJson(data);
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        // Fallback: select the pre text.
        const pre = container.querySelector('#inspectorJson');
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
