export async function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.hello', ({ container }) => {
    container.innerHTML = '';

    const title = document.createElement('div');
    title.style.fontWeight = '700';
    title.style.fontSize = '16px';
    title.textContent = 'Hello';

    const body = document.createElement('div');
    body.style.marginTop = '8px';
    body.style.fontSize = '13px';
    body.style.opacity = '0.85';
    body.textContent = 'This is a sample plugin module.';

    container.appendChild(title);
    container.appendChild(body);
  });
}
