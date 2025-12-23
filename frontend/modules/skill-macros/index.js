// frontend/modules/skill-macros/index.js
// UI module for managing per-user tool macros (Skill Builder).

export function register(ctx) {
  ctx.registerFlyoutRenderer('plugin.skill_macros', (container, payload = {}) => {
    container.innerHTML = '';

    const root = document.createElement('div');
    root.className = 'skill-macros';

    const header = document.createElement('div');
    header.style.display = 'flex';
    header.style.gap = '8px';
    header.style.alignItems = 'center';

    const title = document.createElement('div');
    title.textContent = 'Skill Builder (Macros)';
    title.style.fontWeight = '600';

    const refreshBtn = document.createElement('button');
    refreshBtn.textContent = 'Refresh';
    refreshBtn.className = 'btn';

    header.appendChild(title);
    header.appendChild(refreshBtn);

    const note = document.createElement('div');
    note.style.opacity = '0.8';
    note.style.fontSize = '12px';
    note.style.margin = '8px 0';
    note.textContent = 'Macros replay a safe allowlist of tools. They run step-by-step and show results here.';

    const allowedBox = document.createElement('div');
    allowedBox.style.fontSize = '12px';
    allowedBox.style.opacity = '0.9';

    const list = document.createElement('div');
    list.style.display = 'flex';
    list.style.flexDirection = 'column';
    list.style.gap = '8px';

    const editor = document.createElement('div');
    editor.style.marginTop = '12px';
    editor.style.borderTop = '1px solid rgba(255,255,255,0.08)';
    editor.style.paddingTop = '12px';

    const editorTitle = document.createElement('div');
    editorTitle.textContent = 'Create / Edit Macro';
    editorTitle.style.fontWeight = '600';

    const nameInput = document.createElement('input');
    nameInput.placeholder = 'Macro name';
    nameInput.style.width = '100%';

    const descInput = document.createElement('textarea');
    descInput.placeholder = 'Description (optional)';
    descInput.rows = 2;
    descInput.style.width = '100%';

    const stepsInput = document.createElement('textarea');
    stepsInput.placeholder = 'Steps JSON (array). Example: [{"tool":"get_current_time","arguments":{}}]';
    stepsInput.rows = 8;
    stepsInput.style.width = '100%';

    const saveRow = document.createElement('div');
    saveRow.style.display = 'flex';
    saveRow.style.gap = '8px';
    saveRow.style.alignItems = 'center';

    const saveBtn = document.createElement('button');
    saveBtn.textContent = 'Save Macro';
    saveBtn.className = 'btn';

    const clearBtn = document.createElement('button');
    clearBtn.textContent = 'Clear';
    clearBtn.className = 'btn';

    const saveStatus = document.createElement('div');
    saveStatus.style.fontSize = '12px';
    saveStatus.style.opacity = '0.85';

    saveRow.appendChild(saveBtn);
    saveRow.appendChild(clearBtn);
    saveRow.appendChild(saveStatus);

    editor.appendChild(editorTitle);
    editor.appendChild(document.createElement('div')).style.height = '8px';
    editor.appendChild(nameInput);
    editor.appendChild(document.createElement('div')).style.height = '8px';
    editor.appendChild(descInput);
    editor.appendChild(document.createElement('div')).style.height = '8px';
    editor.appendChild(stepsInput);
    editor.appendChild(document.createElement('div')).style.height = '8px';
    editor.appendChild(saveRow);

    const runLog = document.createElement('div');
    runLog.style.marginTop = '12px';

    root.appendChild(header);
    root.appendChild(note);
    root.appendChild(allowedBox);
    root.appendChild(list);
    root.appendChild(editor);
    root.appendChild(runLog);

    container.appendChild(root);

    let currentEditId = null;

    function renderEvents(events) {
      runLog.innerHTML = '';
      if (!events || !events.length) return;

      const h = document.createElement('div');
      h.textContent = 'Run log';
      h.style.fontWeight = '600';
      h.style.marginBottom = '6px';
      runLog.appendChild(h);

      const pre = document.createElement('pre');
      pre.style.whiteSpace = 'pre-wrap';
      pre.style.background = 'rgba(0,0,0,0.25)';
      pre.style.padding = '10px';
      pre.style.borderRadius = '8px';
      pre.textContent = JSON.stringify(events, null, 2);
      runLog.appendChild(pre);
    }

    async function api(path, opts = {}) {
      const res = await fetch(path, {
        headers: {
          'content-type': 'application/json',
          ...(opts.headers || {})
        },
        ...opts
      });
      const text = await res.text();
      let data;
      try { data = JSON.parse(text); } catch { data = { raw: text }; }
      if (!res.ok) {
        const msg = data?.detail || data?.error || (`HTTP ${res.status}`);
        throw new Error(msg);
      }
      return data;
    }

    function card(m) {
      const c = document.createElement('div');
      c.style.border = '1px solid rgba(255,255,255,0.08)';
      c.style.borderRadius = '10px';
      c.style.padding = '10px';
      c.style.cursor = 'pointer';

      const top = document.createElement('div');
      top.style.display = 'flex';
      top.style.justifyContent = 'space-between';
      top.style.gap = '8px';

      const left = document.createElement('div');
      const nm = document.createElement('div');
      nm.textContent = m.name;
      nm.style.fontWeight = '600';
      const ds = document.createElement('div');
      ds.textContent = m.description || '';
      ds.style.fontSize = '12px';
      ds.style.opacity = '0.85';
      left.appendChild(nm);
      left.appendChild(ds);

      const right = document.createElement('div');
      right.style.display = 'flex';
      right.style.gap = '6px';

      const runBtn = document.createElement('button');
      runBtn.textContent = 'Run';
      runBtn.className = 'btn';

      const editBtn = document.createElement('button');
      editBtn.textContent = 'Edit';
      editBtn.className = 'btn';

      const delBtn = document.createElement('button');
      delBtn.textContent = 'Delete';
      delBtn.className = 'btn';

      right.appendChild(runBtn);
      right.appendChild(editBtn);
      right.appendChild(delBtn);

      top.appendChild(left);
      top.appendChild(right);

      const meta = document.createElement('div');
      meta.style.marginTop = '6px';
      meta.style.fontSize = '12px';
      meta.style.opacity = '0.75';
      meta.textContent = `${(m.steps || []).length} step(s) • updated ${m.updated_at}`;

      c.appendChild(top);
      c.appendChild(meta);

      // Single-selection highlight for macro cards.
      // Without this, the browser :active state + focus ring can look like a second selection.
      c.onclick = () => {
        // Ignore clicks coming from buttons (Run/Edit/Delete) so they don't change selection.
        // (Users expect the selection to follow explicit edit actions.)
        // We still allow clicking the card body to select.
        const active = document.activeElement;
        if (active && c.contains(active) && active.tagName === 'BUTTON') return;
        list.querySelectorAll('.skill-macros-card.is-selected').forEach((el) => el.classList.remove('is-selected'));
        c.classList.add('is-selected');
      };

      runBtn.onclick = async () => {
        try {
          const res = await api(`/api/macros/${encodeURIComponent(m.id)}/run`, {
            method: 'POST',
            body: JSON.stringify({ stop_on_error: true })
          });
          renderEvents(res.events);
        } catch (e) {
          renderEvents([{ type: 'error', error: String(e?.message || e) }]);
        }
      };

      editBtn.onclick = () => {
        // Selecting the edited macro keeps the UI consistent.
        list.querySelectorAll('.skill-macros-card.is-selected').forEach((el) => el.classList.remove('is-selected'));
        c.classList.add('is-selected');
        currentEditId = m.id;
        nameInput.value = m.name || '';
        descInput.value = m.description || '';
        stepsInput.value = JSON.stringify(m.steps || [], null, 2);
        saveStatus.textContent = `Editing: ${m.id}`;
      };

      delBtn.onclick = async () => {
        if (!confirm(`Delete macro "${m.name}"?`)) return;
        try {
          await api(`/api/macros/${encodeURIComponent(m.id)}`, { method: 'DELETE' });
          await refresh();
        } catch (e) {
          alert(String(e?.message || e));
        }
      };

      // Stable class hooks for styling/testing.
      c.classList.add('skill-macros-card');
      return c;
    }

    async function refresh() {
      list.innerHTML = 'Loading…';
      try {
        const [allowed, macros] = await Promise.all([
          api('/api/macros/allowed_tools', { method: 'GET', headers: {} }),
          api('/api/macros', { method: 'GET', headers: {} }),
        ]);

        allowedBox.textContent = `Allowed tools: ${(allowed.tools || []).join(', ') || '(none)'}`;

        list.innerHTML = '';
        const items = macros.macros || [];
        if (!items.length) {
          const empty = document.createElement('div');
          empty.style.opacity = '0.8';
          empty.textContent = 'No macros yet. Create one below.';
          list.appendChild(empty);
        } else {
          items.forEach(m => list.appendChild(card(m)));
        }
      } catch (e) {
        list.innerHTML = '';
        const err = document.createElement('div');
        err.style.color = 'var(--danger, #ff6b6b)';
        err.textContent = `Failed to load macros: ${String(e?.message || e)}`;
        list.appendChild(err);
      }
    }

    refreshBtn.onclick = refresh;

    saveBtn.onclick = async () => {
      saveStatus.textContent = '';
      let steps;
      try {
        steps = JSON.parse(stepsInput.value || '[]');
      } catch (e) {
        saveStatus.textContent = 'Invalid JSON in steps.';
        return;
      }

      try {
        const payload = {
          id: currentEditId,
          name: nameInput.value,
          description: descInput.value,
          steps,
          tags: [],
        };
        const res = await api('/api/macros', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        currentEditId = res.macro?.id || null;
        saveStatus.textContent = `Saved: ${currentEditId}`;
        await refresh();
      } catch (e) {
        saveStatus.textContent = String(e?.message || e);
      }
    };

    clearBtn.onclick = () => {
      currentEditId = null;
      nameInput.value = '';
      descInput.value = '';
      stepsInput.value = '';
      saveStatus.textContent = '';
      runLog.innerHTML = '';
    };

    // initial data load
    refresh();

    // support tool-driven flyout open (payload can prefill name/steps)
    if (payload && payload.prefill) {
      try {
        const p = payload.prefill;
        if (p.name) nameInput.value = p.name;
        if (p.description) descInput.value = p.description;
        if (p.steps) stepsInput.value = JSON.stringify(p.steps, null, 2);
      } catch {}
    }
  });
}
