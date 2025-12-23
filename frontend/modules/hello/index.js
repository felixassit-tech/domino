// Felix UI module: plugin.hello
// Minimal example of a frontend-only flyout module.

export function register(ctx) {
  // Add a flyout renderer. Called when server sends {type:'flyout', moduleId:'plugin.hello', payload:{...}}
  ctx.registerFlyoutRenderer('plugin.hello', ({ payload, container }) => {
    const name = payload && typeof payload.name === 'string' ? payload.name : 'friend';

    container.innerHTML = `
      <div style="padding: 16px; display: grid; gap: 12px;">
        <h3 style="margin:0; font-size: 16px;">Hello module</h3>
        <div style="opacity: 0.9;">Hi, <strong>${ctx.escapeHtml(name)}</strong>. This flyout is rendered by a plugin.</div>
        <div style="display:flex; gap:8px; align-items:center;">
          <input id="helloName" type="text" placeholder="Type your name" style="flex:1; padding:10px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(0,0,0,0.25); color:inherit;" />
          <button id="helloBtn" style="padding:10px 12px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.06); color:inherit; cursor:pointer;">Show</button>
        </div>
        <div style="font-size: 12px; opacity: 0.7;">
          Tip: the server can trigger this with a tool that emits moduleId <code>plugin.hello</code>.
        </div>
      </div>
    `;

    const input = container.querySelector('#helloName');
    const btn = container.querySelector('#helloBtn');
    btn?.addEventListener('click', () => {
      const next = (input?.value || '').trim() || 'friend';
      ctx.showFlyout('plugin.hello', { name: next }, { title: 'Hello' });
    });
  });
}
