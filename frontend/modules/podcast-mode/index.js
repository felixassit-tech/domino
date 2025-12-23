// frontend/modules/podcast-mode/index.js
// Podcast Mode flyout UI: edit episodes + control playback.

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

function pill(text) {
  return el('span', {
    style: [
      'display:inline-block',
      'padding:2px 8px',
      'border-radius:999px',
      'border:1px solid rgba(255,255,255,0.12)',
      'background:rgba(255,255,255,0.06)',
      'font-size:12px',
      'opacity:0.9',
    ].join(';'),
  }, [text]);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: {
      'content-type': 'application/json',
      ...(opts.headers || {}),
    },
    credentials: 'include',
    ...opts,
  });
  const text = await res.text().catch(() => '');
  let data;
  try { data = JSON.parse(text); } catch { data = { raw: text }; }
  if (!res.ok) {
    const msg = data?.detail || data?.error || (text || `HTTP ${res.status}`);
    throw new Error(String(msg));
  }
  return data;
}

export async function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.podcast_mode', ({ payload, container }) => {
    container.innerHTML = '';

    const state = {
      episodes: [],
      playback: null,
      selectedId: null,
      lastStatus: null,
    };

    const header = el('div', { style: 'display:flex; align-items:flex-start; justify-content:space-between; gap:10px;' }, [
      el('div', {}, [
        el('div', { style: 'font-weight:700; font-size:16px;' }, ['Podcast Mode']),
        el('div', { style: 'font-size:12px; opacity:0.75; margin-top:2px;' }, ['Chapters, queue playback, and barge-in friendly longform. (Tap Help if you’re new.)']),
      ]),
      el('div', { style: 'display:flex; gap:8px; align-items:center;' }, [
        el('button', {
          class: 'btn btn-secondary',
          title: 'Open Podcast Mode help',
          onclick: () => {
            try {
              // Open docs in the Browser flyout so users don’t lose context.
              if (window.felixApp?.openFlyout) {
                window.felixApp.openFlyout('browser');
              }
              // Small delay lets the iframe mount before setting src.
              setTimeout(() => {
                const iframe = document.getElementById('flyoutBrowser');
                if (iframe) iframe.src = '/docs/PODCAST_MODE_HELP.md';
              }, 100);
            } catch {
              // no-op
            }
          },
        }, ['Help']),
        pill('Felix FM'),
      ]),
    ]);

    const statusLine = el('div', { style: 'margin-top:10px; font-size:12px; opacity:0.85;' }, ['']);

    const controls = el('div', { style: 'display:flex; gap:8px; flex-wrap:wrap; margin-top:10px;' });
    const playBtn = el('button', { class: 'btn' }, ['Play']);
    const pauseBtn = el('button', { class: 'btn' }, ['Pause']);
    const skipBtn = el('button', { class: 'btn' }, ['Skip →']);
    const refreshBtn = el('button', { class: 'btn' }, ['Refresh']);

    controls.appendChild(playBtn);
    controls.appendChild(pauseBtn);
    controls.appendChild(skipBtn);
    controls.appendChild(refreshBtn);

    const columns = el('div', { style: 'display:grid; grid-template-columns: 1fr; gap:12px; margin-top:12px;' });

    const listBox = el('div', { style: 'border:1px solid rgba(255,255,255,0.12); border-radius:14px; background:rgba(0,0,0,0.22); padding:12px;' });
    const editorBox = el('div', { style: 'border:1px solid rgba(255,255,255,0.12); border-radius:14px; background:rgba(0,0,0,0.22); padding:12px;' });

    const listTitle = el('div', { style: 'font-weight:600;' }, ['Episodes']);
    const list = el('div', { style: 'display:grid; gap:8px; margin-top:10px;' });

    const newBtn = el('button', { class: 'btn', style: 'margin-top:8px;' }, ['New episode']);

    listBox.appendChild(listTitle);
    listBox.appendChild(list);
    listBox.appendChild(newBtn);

    const editorTitle = el('div', { style: 'font-weight:600;' }, ['Editor']);

    const idLine = el('div', { style: 'font-size:12px; opacity:0.75; margin-top:6px;' }, ['']);

    const titleInput = el('input', {
      type: 'text',
      placeholder: 'Episode title',
      style: 'width:100%; padding:10px 12px; border-radius:12px; border:1px solid rgba(255,255,255,0.12); background:rgba(0,0,0,0.25); color:inherit; outline:none; margin-top:10px;',
    });

    const descInput = el('textarea', {
      rows: 2,
      placeholder: 'Description (optional)',
      style: 'width:100%; padding:10px 12px; border-radius:12px; border:1px solid rgba(255,255,255,0.12); background:rgba(0,0,0,0.25); color:inherit; outline:none; margin-top:10px;',
    });

    const segmentsInput = el('textarea', {
      rows: 10,
      placeholder: 'Segments JSON (array). Example:\n[\n  {"title":"Intro","text":"Hello"},\n  {"title":"Topic","text":"..."}\n]',
      style: 'width:100%; padding:10px 12px; border-radius:12px; border:1px solid rgba(255,255,255,0.12); background:rgba(0,0,0,0.25); color:inherit; outline:none; margin-top:10px; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;',
    });

    const editorButtons = el('div', { style: 'display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; align-items:center;' });
    const saveBtn = el('button', { class: 'btn' }, ['Save']);
    const queueBtn = el('button', { class: 'btn' }, ['Queue from start']);
    const delBtn = el('button', { class: 'btn' }, ['Delete']);
    const clearBtn = el('button', { class: 'btn' }, ['Clear']);

    editorButtons.appendChild(saveBtn);
    editorButtons.appendChild(queueBtn);
    editorButtons.appendChild(delBtn);
    editorButtons.appendChild(clearBtn);

    editorBox.appendChild(editorTitle);
    editorBox.appendChild(idLine);
    editorBox.appendChild(titleInput);
    editorBox.appendChild(descInput);
    editorBox.appendChild(segmentsInput);
    editorBox.appendChild(editorButtons);

    columns.appendChild(listBox);
    columns.appendChild(editorBox);

    container.appendChild(header);
    container.appendChild(statusLine);
    container.appendChild(controls);
    container.appendChild(columns);

    function setStatus(text, isError = false) {
      statusLine.textContent = text || '';
      statusLine.style.color = isError ? '#ff7b7b' : '';
    }

    function pretty(o) {
      return JSON.stringify(o, null, 2);
    }

    function parseSegments() {
      const raw = (segmentsInput.value || '').trim();
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) throw new Error('Segments must be a JSON array');
      return parsed;
    }

    function selectEpisode(ep) {
      state.selectedId = ep?.id || null;
      idLine.textContent = state.selectedId ? `Editing: ${state.selectedId}` : 'New episode (not saved yet)';
      titleInput.value = ep?.title || '';
      descInput.value = ep?.description || '';
      segmentsInput.value = pretty((ep?.segments || []).map(s => ({
        id: s.id,
        title: s.title,
        text: s.text,
        created_at: s.created_at,
      })));
    }

    function renderList() {
      list.innerHTML = '';
      const eps = state.episodes || [];

      if (!eps.length) {
        list.appendChild(el('div', { style: 'opacity:0.7;' }, ['No episodes yet. Hit “New episode” or refresh (Felix FM should appear).']));
        return;
      }

      for (const ep of eps) {
        const card = el('div', {
          style: [
            'padding:10px',
            'border-radius:12px',
            'border:1px solid rgba(255,255,255,0.12)',
            'background:rgba(0,0,0,0.18)',
            state.selectedId === ep.id ? 'outline:2px solid rgba(0,160,255,0.35)' : '',
          ].filter(Boolean).join(';'),
        });

        const top = el('div', { style: 'display:flex; justify-content:space-between; gap:10px; align-items:flex-start;' }, [
          el('div', {}, [
            el('div', { style: 'font-weight:600;' }, [ep.title || 'Untitled']),
            el('div', { style: 'font-size:12px; opacity:0.75; margin-top:2px;' }, [`${(ep.segments || []).length} segment(s)`]),
          ]),
        ]);

        const btns = el('div', { style: 'display:flex; gap:6px; flex-wrap:wrap; align-items:center;' });
        const editBtn = el('button', { class: 'btn' }, ['Edit']);
        const queueHereBtn = el('button', { class: 'btn' }, ['Queue']);

        btns.appendChild(editBtn);
        btns.appendChild(queueHereBtn);

        card.appendChild(top);
        card.appendChild(btns);

        editBtn.onclick = () => selectEpisode(ep);
        queueHereBtn.onclick = async () => {
          try {
            await api('/api/podcast/queue', { method: 'POST', body: JSON.stringify({ episode_id: ep.id, start_index: 0 }) });
            setStatus(`Queued: ${ep.title}`);
            await refresh();
          } catch (e) {
            setStatus(`Queue failed: ${String(e?.message || e)}`, true);
          }
        };

        list.appendChild(card);
      }
    }

    async function refresh() {
      try {
        const data = await api('/api/podcast/episodes', { method: 'GET' });
        state.episodes = Array.isArray(data.episodes) ? data.episodes : [];
        state.playback = data.playback || null;

        if (!state.selectedId && state.episodes.length) {
          selectEpisode(state.episodes[0]);
        } else if (state.selectedId) {
          const found = state.episodes.find(e => e.id === state.selectedId);
          if (found) selectEpisode(found);
        }

        renderList();

        if (state.playback?.episode_id) {
          setStatus(`Queued episode: ${state.playback.episode_id} • index ${state.playback.segment_index} • ${state.playback.playing ? 'playing' : 'paused'}`);
        } else {
          setStatus('No episode queued. Queue one from the list, then hit Play.');
        }
      } catch (e) {
        setStatus(`Failed to load podcast data: ${String(e?.message || e)}`, true);
      }
    }

    // Buttons
    refreshBtn.onclick = refresh;

    const sendWs = (msg) => {
      const fn = window?.felixApp?.send;
      if (typeof fn !== 'function') throw new Error('WebSocket send not available');
      fn(msg);
    };

    playBtn.onclick = () => {
      try {
        // Starts/resumes playback loop on the active connection.
        sendWs({ type: 'podcast_play' });
        setStatus('Play requested…');
      } catch (e) {
        setStatus('WebSocket not available for play (open Felix main UI).', true);
      }
    };

    pauseBtn.onclick = () => {
      try {
        sendWs({ type: 'podcast_pause' });
        setStatus('Pause requested…');
      } catch (e) {
        setStatus('WebSocket not available for pause.', true);
      }
    };

    skipBtn.onclick = () => {
      try {
        sendWs({ type: 'podcast_skip', delta: 1 });
        setStatus('Skip requested…');
      } catch (e) {
        setStatus('WebSocket not available for skip.', true);
      }
    };

    newBtn.onclick = () => {
      state.selectedId = null;
      selectEpisode({ id: null, title: '', description: '', segments: [] });
    };

    clearBtn.onclick = () => {
      state.selectedId = null;
      selectEpisode({ id: null, title: '', description: '', segments: [] });
      setStatus('Cleared.');
    };

    saveBtn.onclick = async () => {
      try {
        const segments = parseSegments();
        const body = {
          id: state.selectedId,
          title: (titleInput.value || '').trim(),
          description: String(descInput.value || ''),
          segments,
        };
        const res = await api('/api/podcast/episodes', { method: 'POST', body: JSON.stringify(body) });
        const ep = res.episode;
        state.selectedId = ep?.id || state.selectedId;
        setStatus('Saved.');
        await refresh();
      } catch (e) {
        setStatus(`Save failed: ${String(e?.message || e)}`, true);
      }
    };

    queueBtn.onclick = async () => {
      try {
        if (!state.selectedId) throw new Error('Save the episode first, then queue it.');
        await api('/api/podcast/queue', { method: 'POST', body: JSON.stringify({ episode_id: state.selectedId, start_index: 0 }) });
        setStatus('Queued from start.');
        await refresh();
      } catch (e) {
        setStatus(`Queue failed: ${String(e?.message || e)}`, true);
      }
    };

    delBtn.onclick = async () => {
      try {
        if (!state.selectedId) throw new Error('Nothing selected to delete.');
        if (!confirm('Delete this episode?')) return;
        await api(`/api/podcast/episodes/${encodeURIComponent(state.selectedId)}`, { method: 'DELETE' });
        state.selectedId = null;
        setStatus('Deleted.');
        await refresh();
      } catch (e) {
        setStatus(`Delete failed: ${String(e?.message || e)}`, true);
      }
    };

    // Try to listen for server status events.
    // The core app isn't built as an external event bus, so we do best-effort only.
    window.addEventListener('felix:podcast_status', (ev) => {
      const detail = ev?.detail;
      if (!detail) return;
      state.lastStatus = detail;

      // Expected from server/main.py: a compact status payload.
      // Be defensive: show something useful even if fields evolve.
      const playing = detail.playing;
      const idx = (typeof detail.segmentIndex === 'number') ? detail.segmentIndex : null;
      const total = (typeof detail.segmentCount === 'number') ? detail.segmentCount : null;
      const title = detail.segmentTitle || detail.title || '';

      const bits = [];
      if (playing === true) bits.push('playing');
      if (playing === false) bits.push('paused');
      if (title) bits.push(`“${title}”`);
      if (idx != null && total != null) bits.push(`${idx + 1}/${total}`);
      else if (idx != null) bits.push(`index ${idx}`);

      if (bits.length) setStatus(`Podcast: ${bits.join(' • ')}`);
    });

    // Initial load
    refresh();
  });
}
