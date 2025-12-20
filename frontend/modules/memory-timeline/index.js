// Felix UI module: plugin.memory_timeline
// Memory Timeline flyout (v0): search + list + pin/forget + drop result into chat.

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') node.className = v;
    else if (k === 'style') node.setAttribute('style', v);
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
  for (const c of children) {
    if (c == null) continue;
    node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return node;
}

function badge(text) {
  return el('span', {
    style: [
      'display:inline-block',
      'padding:2px 8px',
      'border-radius:999px',
      'border:1px solid rgba(255,255,255,0.12)',
      'background:rgba(255,255,255,0.06)',
      'font-size:12px',
      'opacity:0.85',
    ].join(';'),
  }, [text]);
}

function formatWhen(iso) {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleString();
  } catch {
    return '';
  }
}

export function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.memory_timeline', ({ payload, container }) => {
    container.innerHTML = '';

    const state = {
      items: [],
      cursor: null,
      loading: false,
      lastQuery: '',
      lastError: '',
    };

    const header = el('div', { style: 'display:flex; gap:10px; align-items:center; justify-content:space-between;' }, [
      el('div', {}, [
        el('div', { style: 'font-weight:600; font-size:16px;' }, ['Memory Timeline']),
        el('div', { style: 'font-size:12px; opacity:0.7; margin-top:2px;' }, ['Search and manage your memories.']),
      ]),
      badge('local / OpenMemory'),
    ]);

    function startOnboarding() {
      // Preferred: drive the existing chat input/submit UX so this works even if module APIs change.
      const input = document.getElementById('messageInput');
      const sendBtn = document.getElementById('sendBtn');

      if (input && sendBtn) {
        input.value = 'start onboarding';
        input.focus();
        sendBtn.click();
        setStatus('Starting onboarding…');
        return;
      }

      // Fallback: if the app exposes a direct send API.
      try {
        if (window.felixApp?.send) {
          window.felixApp.send({ type: 'text_message', text: 'start onboarding', attachments: [] });
          setStatus('Starting onboarding…');
        } else {
          setStatus('Could not start onboarding (chat UI not ready).', true);
        }
      } catch (e) {
        setStatus(String(e?.message || e), true);
      }
    }

    const onboardingRow = el('div', {
      style: [
        'display:flex',
        'gap:10px',
        'align-items:center',
        'justify-content:space-between',
        'padding:10px 12px',
        'border-radius:14px',
        'border:1px solid rgba(255,255,255,0.12)',
        'background:rgba(0,0,0,0.22)',
      ].join(';'),
    }, [
      el('div', {}, [
        el('div', { style: 'font-weight:600;' }, ['New here? Run onboarding']),
        el('div', { style: 'font-size:12px; opacity:0.75; margin-top:2px;' }, ['A short questionnaire so Felix can remember your preferences.']),
      ]),
      el('button', {
        style: [
          'padding:10px 12px',
          'border-radius:12px',
          'border:1px solid rgba(255,255,255,0.12)',
          'background:rgba(255,255,255,0.06)',
          'color:inherit',
          'cursor:pointer',
          'white-space:nowrap',
        ].join(';'),
        onclick: startOnboarding,
      }, ['Start onboarding']),
    ]);

    const queryInput = el('input', {
      type: 'text',
      placeholder: 'Search memories…',
      style: [
        'width:100%',
        'padding:10px 12px',
        'border-radius:12px',
        'border:1px solid rgba(255,255,255,0.12)',
        'background:rgba(0,0,0,0.25)',
        'color:inherit',
        'outline:none',
      ].join(';'),
    });

    const searchBtn = el('button', {
      style: [
        'padding:10px 12px',
        'border-radius:12px',
        'border:1px solid rgba(255,255,255,0.12)',
        'background:rgba(255,255,255,0.06)',
        'color:inherit',
        'cursor:pointer',
        'white-space:nowrap',
      ].join(';'),
    }, ['Search']);

    const loadMoreBtn = el('button', {
      style: [
        'padding:10px 12px',
        'border-radius:12px',
        'border:1px solid rgba(255,255,255,0.12)',
        'background:rgba(255,255,255,0.06)',
        'color:inherit',
        'cursor:pointer',
        'white-space:nowrap',
      ].join(';'),
    }, ['Load more']);

    const statusLine = el('div', { style: 'font-size:12px; opacity:0.75;' }, ['']);

    const list = el('div', { style: 'display:grid; gap:10px; margin-top:12px;' });

    function setStatus(text, isError = false) {
      statusLine.textContent = text || '';
      statusLine.style.color = isError ? '#ff7b7b' : '';
    }

    function setLoading(on) {
      state.loading = on;
      searchBtn.disabled = on;
      loadMoreBtn.disabled = on;
      searchBtn.style.opacity = on ? '0.6' : '1';
      loadMoreBtn.style.opacity = on ? '0.6' : '1';
    }

    function renderItems() {
      list.innerHTML = '';
      if (!state.items.length && !state.loading) {
        list.appendChild(el('div', { style: 'opacity:0.7; padding:10px 0;' }, ['No memories yet. Try searching.']));
        return;
      }

      for (const item of state.items) {
        const top = el('div', { style: 'display:flex; justify-content:space-between; gap:10px; align-items:flex-start;' }, [
          el('div', { style: 'display:flex; gap:8px; align-items:center; flex-wrap:wrap;' }, [
            badge(item.source || 'memory'),
            item.pinned ? badge('pinned') : null,
            item.created_at ? el('span', { style: 'font-size:12px; opacity:0.7;' }, [formatWhen(item.created_at)]) : null,
          ]),
        ]);

        const text = el('div', { style: 'white-space:pre-wrap; line-height:1.35;' }, [String(item.text || '')]);

        const btnRow = el('div', { style: 'display:flex; gap:8px; flex-wrap:wrap; margin-top:10px;' });

        const pinBtn = el('button', {
          style: 'padding:8px 10px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.06); color:inherit; cursor:pointer;',
        }, [item.pinned ? 'Unpin' : 'Pin']);

        const forgetBtn = el('button', {
          style: 'padding:8px 10px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.06); color:inherit; cursor:pointer;',
        }, ['Forget']);

        const useBtn = el('button', {
          style: 'padding:8px 10px; border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.06); color:inherit; cursor:pointer;',
        }, ['Use in chat']);

        pinBtn.addEventListener('click', async () => {
          try {
            setLoading(true);
            const res = await fetch('/api/memory/pin', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              credentials: 'include',
              body: JSON.stringify({ id: item.id, pinned: !item.pinned }),
            });
            if (!res.ok) throw new Error(`pin failed (${res.status})`);
            item.pinned = !item.pinned;
            setStatus('Updated.');
            renderItems();
          } catch (e) {
            setStatus(String(e?.message || e), true);
          } finally {
            setLoading(false);
          }
        });

        forgetBtn.addEventListener('click', async () => {
          if (!confirm('Forget this memory?')) return;
          try {
            setLoading(true);
            const res = await fetch('/api/memory/forget', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              credentials: 'include',
              body: JSON.stringify({ id: item.id }),
            });
            if (!res.ok) throw new Error(`forget failed (${res.status})`);
            state.items = state.items.filter(x => x.id !== item.id);
            setStatus('Forgotten.');
            renderItems();
          } catch (e) {
            setStatus(String(e?.message || e), true);
          } finally {
            setLoading(false);
          }
        });

        useBtn.addEventListener('click', () => {
          const text = (item.text || '').trim();
          if (!text) return;
          // Best-effort integration: append a quote to the chat input.
          const input = document.getElementById('messageInput');
          if (input) {
            const prefix = input.value && !input.value.endsWith('\n') ? '\n' : '';
            input.value = `${input.value}${prefix}Memory: ${text}`;
            input.focus();
            setStatus('Added to chat input.');
          } else {
            setStatus('Chat input not found on page.', true);
          }
        });

        btnRow.appendChild(pinBtn);
        btnRow.appendChild(forgetBtn);
        btnRow.appendChild(useBtn);

        const card = el('div', {
          style: [
            'padding:12px',
            'border-radius:14px',
            'border:1px solid rgba(255,255,255,0.12)',
            'background:rgba(0,0,0,0.22)',
          ].join(';'),
        }, [top, text, btnRow]);

        list.appendChild(card);
      }
    }

    async function doSearch({ append } = { append: false }) {
      const query = (queryInput.value || '').trim();
      state.lastQuery = query;
      if (!append) {
        state.cursor = null;
        state.items = [];
      }

      try {
        setLoading(true);
        setStatus('Loading…');

        const res = await fetch('/api/memory/search', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'include',
          body: JSON.stringify({ query, limit: 25, cursor: state.cursor }),
        });

        if (!res.ok) {
          const t = await res.text().catch(() => '');
          throw new Error(`search failed (${res.status}) ${t}`);
        }

        const data = await res.json();
        const items = Array.isArray(data.items) ? data.items : [];
        state.cursor = data.cursor || null;
        state.items = append ? state.items.concat(items) : items;

        setStatus(items.length ? `Loaded ${items.length} item(s).` : 'No results.');
        renderItems();
      } catch (e) {
        setStatus(String(e?.message || e), true);
        renderItems();
      } finally {
        setLoading(false);
      }
    }

    searchBtn.addEventListener('click', () => doSearch({ append: false }));
    loadMoreBtn.addEventListener('click', () => doSearch({ append: true }));
    queryInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') doSearch({ append: false });
    });

    const controls = el('div', { style: 'display:flex; gap:10px; margin-top:12px;' }, [
      el('div', { style: 'flex:1;' }, [queryInput]),
      searchBtn,
      loadMoreBtn,
    ]);

    const root = el('div', { style: 'padding: 16px; display:grid; gap:10px;' }, [
      header,
      onboardingRow,
      controls,
      statusLine,
      list,
    ]);

    container.appendChild(root);

    // Auto-run initial list.
    if (payload && typeof payload.prefill === 'string') {
      queryInput.value = payload.prefill;
    }
    doSearch({ append: false });
  });
}
