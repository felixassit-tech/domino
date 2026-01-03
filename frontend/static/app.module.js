/**
 * Voice Agent - Main Application v3.0
 * Modular architecture with ES6 modules
 */

import { AudioHandler } from './audio.module.js';
import { escapeHtml, base64ToArrayBuffer, cleanToolCallText } from './utils.js';
import { loadSettings, saveSettings, getSetting, setSetting, getAllSettings, setAvailableVoices, getValidVoices, syncSettingsFromServer } from './settings.js';
import { initTheme, applyTheme, nextTheme, prevTheme, updateThemeSwatches } from './theme.js';
import { initAvatar, setAvatarState, setInterrupted, AVATAR_STATES } from './avatar.js';
import { initNotifications, showError, showSuccess, showInfo } from './notifications.js';
import { 
    initMusicPlayer, 
    updateMusicState, 
    handleMusicToolResult, 
    duckVolume, 
    restoreVolume,
    isMusicPlaying,
    startStatusPolling,
    showPlayer 
} from './music.js';

class VoiceAgentApp {
    constructor() {
        // WebSocket
        this.ws = null;
        const wsScheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
        // Default to current origin, but allow overriding host for dev setups.
        // Example: http://localhost:8000/?wsHost=0.0.0.0:8000
        const urlParams = new URLSearchParams(window.location.search);
        const wsHostOverride = urlParams.get('wsHost');
        const wsHost = wsHostOverride || window.location.host;
        this.wsUrl = `${wsScheme}://${wsHost}/ws`;
        this.reconnectAttempts = 0;
        this.maxReconnectAttempts = 10;
        this.reconnectDelay = 1000;
        
        // Audio handler
        this.audioHandler = new AudioHandler();
        
        // State
        this.isConnected = false;
        this.isListening = false;
        this.currentState = 'idle';
        this.isMuted = false;

    // Music status polling guard (prevents double intervals on reconnect).
    this._musicPollingStarted = false;

        // Persisted chat history (server-provided) for the History flyout.
        // Shape: [{ role: 'user'|'assistant'|'tool'|'system', content: string, tool_name?: string, ts?: number|string }]
        this.persistedHistory = [];
        
        // DOM elements cache
        this.elements = {};

        // Voice state cache
        this._voiceLoadState = 'idle';
        
        // Flyout state
        this.currentFlyout = null;

        // UI modules (flyout tabs)
        this.uiModules = [];

    // Optional debug overlays (URL-togglable)
    this._debugOverlayEl = null;
    this._debugLastModulesSnapshot = null;

        // Plugin flyout renderers keyed by moduleId
        this.flyoutRenderers = new Map();

        // Calendar cache
        this.calendarItems = [];
        
        // Visualization
        this.visualizationFrame = null;
        this.canvasCtx = null;
        
        // Conversation history
        this.conversationHistory = [];
        this.attachedFiles = [];

        // Prompt feedback (LM Studio-style)
        // We compute this client-side from streaming events so it works across backends.
        // Wires nicely into future server-provided token usage if/when available.
        this.promptFeedback = {
            assistantMsgEl: null,
            startedAtMs: 0,
            firstChunkAtMs: 0,
            lastUpdateAtMs: 0,
            finalAtMs: 0,
            finalText: '',
        };
        
        // Initialize
        this.init();
    }

    _allowedFlyoutTabTypes() {
        // Explicit allowlist of flyouts visible in the tab strip.
        // (Some other flyouts may still be opened programmatically, e.g. tool-driven browser/code/terminal.)
        return new Set([
            'knowledge',
            'preview',
            'images',
            'music',
            'calendar',
            'audio',
            'history',
            'plugin.skill_macros',
            'plugin.memory_timeline',
            'plugin.podcast_mode',
            'plugin.sim_studio',
        ]);
    }

    _allowedFlyoutModuleIds() {
        // Allowlist for websocket-driven flyouts and plugin renderer registration.
        // Includes core flyout moduleIds plus a small set of allowed plugin flyouts.
        return new Set([
            // Core flyouts (ws messages)
            'core.preview',
            'core.browser',
            'core.code',
            'core.terminal',

            // Core flyouts (tabs)
            'core.history',
            'core.audio',
            'core.calendar',
            'core.music',

            // Allowed plugin flyouts
            'plugin.skill_macros',
            'plugin.memory_timeline',
            'plugin.podcast_mode',
            'plugin.inspector',
            'plugin.sim_studio',
        ]);
    }

    _isAllowedFlyoutModuleId(moduleId) {
        return this._allowedFlyoutModuleIds().has(moduleId);
    }

    _exposeGlobalApi() {
        // Provide a stable, minimal global for plugin modules and debugging.
        // Modules are loaded before connect(), so this must not depend on ws being open.
        try {
            window.felixApp = window.felixApp || {};
            window.felixApp.send = (data) => this.send(data);
            window.felixApp.openFlyout = (id) => this.openFlyout(id);
            window.felixApp.getState = () => ({
                isConnected: this.isConnected,
                isListening: this.isListening,
                currentState: this.currentState,
                isMuted: this.isMuted,
            });
        } catch {
            // Never let global exposure break app init.
        }
    }
    
    async init() {
        // Load settings first
        loadSettings();

        // Expose a small global API for plugins as early as possible.
        this._exposeGlobalApi();
        
        // Cache DOM elements
        this.cacheElements();
        
        // Initialize subsystems
        initNotifications();
        initTheme();
        initAvatar(document.getElementById('avatar'));
        initMusicPlayer((data) => this.send(data));  // Pass WebSocket send function

        // Radial menu removed: flyouts are the primary UI navigation.
        
        // Setup canvas
        if (this.elements.waveformCanvas) {
            this.canvasCtx = this.elements.waveformCanvas.getContext('2d');
        }
        
        // Setup event listeners
        this.setupEventListeners();

            // Start music status polling once (safe even if MPD isn't running; server will ignore errors)
            if (!this._musicPollingStarted) {
                this._musicPollingStarted = true;
                startStatusPolling(5000);
            }

    // When auth is enabled, `/api/ui/modules` returns a user-specific view.
    // If we fetch modules before we've confirmed the session, a hard-refresh can briefly
    // render "default" modules and then flip after login, which looks like a different
    // set of flyouts. So: check auth first, then hydrate modules.
    // (When auth is disabled, checkAuthRequired() is a no-op and this ordering is fine.)
        const hasMockWs = !!(window.__DominoMockWebSocket || window.__FelixMockWebSocket || window.__MockWebSocket);

        const authed = await this.checkAuthRequired();
        if (!authed && !hasMockWs) {
            // Auth is enabled and we need the user to log in.
            // Don't proceed with module hydration / websocket connect as the "default" user.
            return;
        }

        // If already authenticated, sync settings from server
        if (authed) {
            await syncSettingsFromServer();
            loadSettings();  // Reload into memory after server sync
            this.updateUIFromSettings();
        }

        // Hydrate UI modules before connecting so tabs render immediately.
        // This is user-specific when auth is enabled.
        await this.loadUiModules();

        // Load dynamic voice list (best-effort) before rendering UI.
        await this.loadAvailableVoices();

        // Subsystem status lights (Chat / STT / TTS)
        this.initSubsystemStatus();
        
        // Update UI from settings
        this.updateUIFromSettings();
        
        // Connect to server
        this.connect();
    }

    // ========================================
    // Voices (dynamic)
    // ========================================

    async loadAvailableVoices(manual = false) {
        this._voiceLoadState = 'loading';
            this.updateVoiceStatusBadge('Checking...', 'muted');

        try {
            const resp = await fetch('/api/voices', { credentials: 'include' });
            if (!resp.ok) {
                throw new Error(`voice list error ${resp.status}`);
            }

            const data = await resp.json();
            const voices = Array.isArray(data?.voices) ? data.voices : [];
            this._voicesAll = voices.filter(v => v?.id);

            const availableIds = this._voicesAll
                .filter(v => v?.available !== false)
                .map(v => v?.id)
                .filter(Boolean);
            if (availableIds.length > 0) setAvailableVoices(availableIds);

            this._voiceMetaById = new Map(this._voicesAll.map(v => [v.id, v]));

            const hasAny = Array.isArray(this._voicesAll) && this._voicesAll.length > 0;
            this._voiceLoadState = hasAny ? 'ready' : 'empty';
            this.updateVoiceStatusBadge(hasAny ? 'Voices ready' : 'No voices', hasAny ? 'good' : 'muted');
            if (manual && hasAny) showInfo('Voices refreshed');
            if (manual && !hasAny) showError('No voices returned from server');
        } catch (e) {
            console.error('voice_load_failed', e);
            this._voiceLoadState = 'error';
            this.updateVoiceStatusBadge('Voice fetch failed', 'danger');
            if (manual) showError('Could not refresh voices');
        }

        // Refresh any currently-rendered selects.
        this.refreshVoiceSelectOptions();
    }

    refreshVoiceSelectOptions() {
        const settings = getAllSettings();
        const voicesAll = Array.isArray(this._voicesAll) && this._voicesAll.length > 0
            ? this._voicesAll
            : null;
        let voices = voicesAll ? voicesAll.map(v => v?.id).filter(Boolean) : getValidVoices();

        // If user uploaded a clone voice and named it, ensure it's surfaced with that label.
        const cloneLabel = settings.cloneSpeakerLabel;
        const hasCloneFile = typeof settings.cloneSpeakerWav === 'string' && settings.cloneSpeakerWav.trim();
        if (hasCloneFile) {
            const cloneId = 'clone';
            if (!voices.includes(cloneId)) {
                voices = [...voices, cloneId];
            }
            const meta = this._voiceMetaById ? new Map(this._voiceMetaById) : new Map();
            const existing = meta.get(cloneId) || { id: cloneId };
            if (cloneLabel) existing.name = cloneLabel;
            existing.available = true;
            meta.set(cloneId, existing);
            this._voiceMetaById = meta;

            try {
                const currentAvail = getValidVoices();
                if (!currentAvail.includes(cloneId)) {
                    setAvailableVoices([...currentAvail, cloneId]);
                }
            } catch {
                // ignore
            }
        }
        const selects = [this.elements.voiceSelect, this.elements.flyoutVoiceSelect].filter(Boolean);

        for (const selectEl of selects) {
            const currentValue = settings.voice;
            const meta = this._voiceMetaById;

            if (!voices.length) {
                selectEl.innerHTML = '<option disabled selected>Voices unavailable</option>';
                continue;
            }

            selectEl.innerHTML = voices.map((id) => {
                const v = meta?.get?.(id);
                const labelBase = v?.name ? v.name : id;
                const lang = v?.language ? ` • ${v.language}` : '';
                const unavailable = (v && v.available === false);
                const label = `${labelBase}${lang}${unavailable ? ' (not installed)' : ''}`;
                const disabledAttr = unavailable ? ' disabled' : '';
                return `<option value="${escapeHtml(id)}"${disabledAttr}>${escapeHtml(label)}</option>`;
            }).join('');

            // Best-effort restore selection.
            if (voices.includes(currentValue)) {
                selectEl.value = currentValue;
            } else if (voices.length > 0) {
                selectEl.value = voices[0];
            }
        }

        if (!voices.length) {
            this.updateVoiceStatusBadge('No voices', 'muted');
        } else if (!voicesAll && (this._voiceLoadState === 'idle' || this._voiceLoadState === 'error')) {
            this.updateVoiceStatusBadge('Using built-in voices', 'muted');
        }

        this.refreshVoiceMetaHint();
    }

    updateVoiceStatusBadge(label, tone = 'muted') {
        const badge = this.elements?.flyoutVoiceStatus;
        if (!badge) return;
        badge.textContent = label;
        badge.setAttribute('data-tone', tone);
    }

    refreshVoiceMetaHint() {
        const hintEl = this.elements?.flyoutVoiceMeta;
        if (!hintEl) return;
        const select = this.elements.flyoutVoiceSelect || this.elements.voiceSelect;
        const voiceId = select?.value;

        if (!voiceId) {
            hintEl.textContent = 'No voice selected yet';
            return;
        }

        const meta = this._voiceMetaById?.get?.(voiceId);
        if (!meta) {
            hintEl.textContent = `Using ${voiceId}`;
            return;
        }

        const bits = [];
        if (meta.language) bits.push(meta.language);
        if (meta.accent) bits.push(meta.accent);
        if (Array.isArray(meta.tags) && meta.tags.length) bits.push(meta.tags.slice(0, 2).join(', '));
        if (meta.available === false) bits.push('not installed');

        hintEl.textContent = bits.length ? bits.join(' • ') : `Using ${meta.name || meta.id}`;
    }

    showVoicePeek() {
        const select = this.elements.flyoutVoiceSelect || this.elements.voiceSelect;
        const voiceId = select?.value;
        if (!voiceId) {
            showInfo('No voice selected');
            return;
        }

        const meta = this._voiceMetaById?.get?.(voiceId);
        if (!meta) {
            showInfo(`Voice: ${voiceId}`);
            return;
        }

        const lines = [];
        lines.push(meta.name ? `${meta.name} (${voiceId})` : voiceId);
        if (meta.language) lines.push(`Language: ${meta.language}`);
        if (meta.accent) lines.push(`Accent: ${meta.accent}`);
        if (meta.description) lines.push(meta.description);
        if (meta.available === false) lines.push('Not installed on server');

        showInfo(lines.join('\n'));
    }

    // ========================================
    // Debug overlays
    // ========================================

    _debugEnabled() {
        try {
            const qs = new URLSearchParams(window.location.search);
            return qs.has('debug') || qs.has('debugFlyouts');
        } catch {
            return false;
        }
    }

    _ensureDebugOverlay() {
        if (!this._debugEnabled()) return null;
        if (this._debugOverlayEl) return this._debugOverlayEl;

        const el = document.createElement('div');
        el.id = 'felixDebugOverlay';
        el.style.cssText = [
            'position:fixed',
            'left:12px',
            'bottom:12px',
            'z-index:9999',
            'max-width:min(560px, calc(100vw - 24px))',
            'max-height:min(50vh, calc(100vh - 24px))',
            'overflow:auto',
            'padding:10px 12px',
            'border-radius:10px',
            'border:1px solid rgba(255,255,255,0.18)',
            'background:rgba(0,0,0,0.72)',
            'color:#fff',
            'font:12px/1.35 ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace',
            'backdrop-filter:blur(6px)',
            'box-shadow:0 10px 30px rgba(0,0,0,0.35)',
        ].join(';');

        el.innerHTML = '<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;">'
            + '<div style="font-weight:700;">Felix debug</div>'
            + '<button id="felixDebugOverlayClose" style="all:unset;cursor:pointer;padding:2px 6px;border-radius:6px;border:1px solid rgba(255,255,255,0.22);">hide</button>'
            + '</div>'
            + '<div id="felixDebugOverlayBody" style="margin-top:8px;white-space:pre-wrap;"></div>';

        document.body.appendChild(el);
        el.querySelector('#felixDebugOverlayClose')?.addEventListener('click', () => {
            try { el.remove(); } catch {}
            this._debugOverlayEl = null;
        });

        this._debugOverlayEl = el;
        return el;
    }

    _updateDebugOverlay(extra = {}) {
        const el = this._ensureDebugOverlay();
        if (!el) return;

        const body = el.querySelector('#felixDebugOverlayBody');
        if (!body) return;

        const enabledModules = Array.isArray(this.uiModules)
            ? this.uiModules.filter(m => m && m.enabled).map(m => ({
                id: m.id,
                title: m.title,
                source: m.source,
                builtin: m.builtin,
            }))
            : [];

        const flyoutTabs = Array.from(document.querySelectorAll('.flyout-tab'))
            .map(el => el.getAttribute('data-flyout'))
            .filter(Boolean);

        const snapshot = {
            now: new Date().toISOString(),
            href: window.location.href,
            auth: {
                wsConnected: Boolean(this.ws && this.ws.readyState === WebSocket.OPEN),
            },
            modules: {
                count: Array.isArray(this.uiModules) ? this.uiModules.length : 0,
                enabledCount: enabledModules.length,
                enabled: enabledModules,
            },
            flyouts: {
                tabs: flyoutTabs,
            },
            ...extra,
        };

        // Avoid thrashing: only update DOM if snapshot materially changed.
        const nextText = JSON.stringify(snapshot, null, 2);
        if (this._debugLastModulesSnapshot !== nextText) {
            body.textContent = nextText;
            this._debugLastModulesSnapshot = nextText;
        }
    }

    async loadUiModules() {
        // If the endpoint isn't available yet (old server), fall back to static tabs.
        try {
            const res = await fetch('/api/ui/modules', { credentials: 'include' });
            if (!res.ok) {
                return;
            }
            const data = await res.json();
            if (!data || !Array.isArray(data.modules)) {
                return;
            }
            this.uiModules = data.modules;

            // Debug overlay makes the actual module set explicit.
            this._updateDebugOverlay({
                api_ui_modules: {
                    auth_enabled: data.auth_enabled,
                    user: data.user,
                }
            });

            // Load enabled plugin modules (frontend-only) before rendering tabs.
            await this.loadPluginModules();
            this.renderFlyoutTabsFromModules();

            // Tabs are now rendered; include them.
            this._updateDebugOverlay();
        } catch (e) {
            // Silent fallback.
        }
    }

    async loadPluginModules() {
        const allowed = this._allowedFlyoutModuleIds();
        const plugins = (this.uiModules || []).filter(
            m => m && m.builtin === false && typeof m.entry === 'string' && allowed.has(m.id)
        );
        if (plugins.length === 0) return;

        const ctx = {
            registerFlyoutRenderer: (moduleId, renderer) => {
                // Flyouts are restricted to an explicit allowlist.
                if (!this._isAllowedFlyoutModuleId(moduleId)) return;
                if (typeof renderer === 'function') this.flyoutRenderers.set(moduleId, renderer);
            },
            showFlyout: (moduleId, payload, opts = {}) => {
                // Flyouts are restricted to an explicit allowlist.
                if (!this._isAllowedFlyoutModuleId(moduleId)) return;
                this.showPluginFlyout(moduleId, payload, opts);
            },
            escapeHtml,
        };

        for (const m of plugins) {
            try {
                if (!m.enabled) continue;
                const mod = await import(m.entry);
                if (mod && typeof mod.register === 'function') {
                    await mod.register(ctx);
                }

                // Plugins are expected to register a renderer for their own module id.
                // If they don't, treat that as a load failure so we don't render a dead tab.
                if (!this.flyoutRenderers.has(m.id)) {
                    console.warn('Plugin module loaded but did not register a renderer', m?.id);
                }
            } catch (err) {
                console.warn('Plugin module failed to load', m?.id, err);
            }
        }
    }

    showPluginFlyout(moduleId, payload, opts = {}) {
        // Flyouts are restricted to an explicit allowlist.
        if (!this._isAllowedFlyoutModuleId(moduleId)) {
            console.warn('Blocked non-allowlisted flyout module', moduleId);
            return;
        }
        const renderer = this.flyoutRenderers.get(moduleId);
        if (!renderer) {
            console.warn('No renderer registered for flyout module', moduleId);
            return;
        }

        // Show flyout shell, but render custom content.
        this.currentFlyout = moduleId;
        this.elements.flyoutContainer?.classList.add('open');
        this.elements.mainContent?.classList.add('flyout-open');

        document.querySelectorAll('.flyout-tab').forEach(tab => {
            tab.classList.toggle('active', tab.dataset.flyout === moduleId);
        });

        if (this.elements.flyoutTitle) this.elements.flyoutTitle.textContent = opts.title || moduleId;
        if (this.elements.flyoutIcon) this.elements.flyoutIcon.className = 'flyout-title-icon';
        if (this.elements.flyoutUrlBar) this.elements.flyoutUrlBar.style.display = 'none';

        const content = this.elements.flyoutContent;
        if (!content) return;
        content.innerHTML = '';

        // Renderer signature compatibility:
        // - New: renderer({ container, payload })
        // - Legacy (some modules): renderer(container, payload)
        // Prefer the object form, but fall back safely.
        const safePayload = payload || {};
        try {
            renderer({ payload: safePayload, container: content });
        } catch (err) {
            try {
                renderer(content, safePayload);
            } catch (err2) {
                console.warn('Flyout renderer failed', moduleId, err2);
            }
        }
    }

    renderFlyoutTabsFromModules() {
        const container = this.elements.flyoutTabs;
        if (!container) return;

        // Keep existing static tabs if we didn't load any modules.
        if (!Array.isArray(this.uiModules) || this.uiModules.length === 0) {
            return;
        }

        const enabled = this.uiModules.filter(m => m && m.enabled);
        if (enabled.length === 0) {
            return;
        }

        const iconSvgFor = (flyoutType) => {
            // Minimal inline svg set; matches existing tabs.
            switch (flyoutType) {
                case 'browser':
                    return `<svg viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-1 17.93c-3.95-.49-7-3.85-7-7.93 0-.62.08-1.21.21-1.79L9 15v1c0 1.1.9 2 2 2v1.93zm6.9-2.54c-.26-.81-1-1.39-1.9-1.39h-1v-3c0-.55-.45-1-1-1H8v-2h2c.55 0 1-.45 1-1V7h2c1.1 0 2-.9 2-2v-.41c2.93 1.19 5 4.06 5 7.41 0 2.08-.8 3.97-2.1 5.39z"/></svg>`;
                case 'knowledge':
                    return `<svg viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 17h-2v-2h2v2zm2.07-7.75l-.9.92C13.45 12.9 13 13.5 13 15h-2v-.5c0-1.1.45-2.1 1.17-2.83l1.24-1.26c.37-.36.59-.86.59-1.41 0-1.1-.9-2-2-2s-2 .9-2 2H8c0-2.21 1.79-4 4-4s4 1.79 4 4c0 .88-.36 1.68-.93 2.25z"/></svg>`;
                case 'history':
                    return `<svg viewBox="0 0 24 24"><path d="M13 3c-4.97 0-9 4.03-9 9H1l3.89 3.89.07.14L9 12H6c0-3.87 3.13-7 7-7s7 3.13 7 7-3.13 7-7 7c-1.93 0-3.68-.79-4.94-2.06l-1.42 1.42C8.27 19.99 10.51 21 13 21c4.97 0 9-4.03 9-9s-4.03-9-9-9zm-1 5v5l4.28 2.54.72-1.21-3.5-2.08V8H12z"/></svg>`;
                case 'audio':
                    return `<svg viewBox="0 0 24 24"><path d="M3 10v4h2l3 3V7L5 10H3zm13.5 2c0-1.77-1.02-3.29-2.5-4.03v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z"/></svg>`;
                case 'calendar':
                    return `<svg viewBox="0 0 24 24"><path d="M19 4h-1V2h-2v2H8V2H6v2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 16H5V10h14v10zm0-12H5V6h14v2z"/></svg>`;
                case 'music':
                    return `<svg viewBox="0 0 24 24"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>`;
                case 'code':
                    return `<svg viewBox="0 0 24 24"><path d="M9.4 16.6L4.8 12l4.6-4.6L8 6l-6 6 6 6 1.4-1.4zm5.2 0l4.6-4.6-4.6-4.6L16 6l6 6-6 6-1.4-1.4z"/></svg>`;
                case 'terminal':
                    return `<svg viewBox="0 0 24 24"><path d="M20 19V7H4v12h16m0-14a2 2 0 012 2v12a2 2 0 01-2 2H4a2 2 0 01-2-2V7a2 2 0 012-2h16M7 9l4 4-4 4 1.4 1.4 5.4-5.4L8.4 7.6 7 9m6 7h4v2h-4v-2z"/></svg>`;
                case 'preview':
                    return `<svg viewBox="0 0 24 24"><path d="M19 3H5a2 2 0 00-2 2v14a2 2 0 002 2h14a2 2 0 002-2V5a2 2 0 00-2-2zm0 16H5V5h14v14zM12 8.5c1.93 0 3.5 1.57 3.5 3.5s-1.57 3.5-3.5 3.5-3.5-1.57-3.5-3.5 1.57-3.5 3.5-3.5zm0 5c.83 0 1.5-.67 1.5-1.5s-.67-1.5-1.5-1.5-1.5.67-1.5 1.5.67 1.5 1.5 1.5z"/></svg>`;
                case 'images':
                    return `<svg viewBox="0 0 24 24"><path d="M19 3H5a2 2 0 00-2 2v14a2 2 0 002 2h14a2 2 0 002-2V5a2 2 0 00-2-2zm0 16H5V5h14v14zM12 8.5c1.93 0 3.5 1.57 3.5 3.5s-1.57 3.5-3.5 3.5-3.5-1.57-3.5-3.5 1.57-3.5 3.5-3.5zm0 5c.83 0 1.5-.67 1.5-1.5s-.67-1.5-1.5-1.5-1.5.67-1.5 1.5.67 1.5 1.5 1.5z"/></svg>`;
                case 'comfy':
                    return `<svg viewBox="0 0 24 24"><path d="M12 2a10 10 0 1 0 .001 20.001A10 10 0 0 0 12 2zm-1 3h2v3h-2V5zm0 4h2v10h-2V9z"/></svg>`;
                default:
                    // Plugins/unknown: show a distinct "puzzle piece" style icon instead of a plain dot.
                    return `<svg viewBox="0 0 24 24"><path d="M20 13a2 2 0 0 1-2 2h-1v1a2 2 0 1 1-4 0v-1H11v2H9v-2H7a2 2 0 0 1-2-2v-2h2v-2H5V7a2 2 0 0 1 2-2h2v2h2V5h2a2 2 0 1 1 0 4h-1v2h2V9h2v2h2v2z"/></svg>`;
            }
        };

        const toFlyoutType = (moduleId, moduleDef) => {
            switch (moduleId) {
                case 'core.history':
                    return 'history';
                case 'core.audio':
                    return 'audio';
                case 'core.calendar':
                    return 'calendar';
                case 'core.music':
                    return 'music';
                default:
                    // Allow a small set of plugin flyouts.
                    if (moduleDef && moduleDef.builtin === false) {
                        const allowTabs = this._allowedFlyoutTabTypes();
                        return allowTabs.has(moduleId) ? moduleId : null;
                    }
                    return null;
            }
        };

        // Build a deterministic, de-duped tab set.
        // Policy:
        // 1) Preserve the existing static (index.html) ordering.
        // 2) De-dupe by flyoutType so we never render two tabs that open the same flyout.
        // 3) Place Skills (plugin.skill_macros) immediately after Knowledge.

        const moduleByFlyoutType = new Map();
        for (const m of enabled) {
            const flyoutType = toFlyoutType(m.id, m);
            if (!flyoutType) continue;
            // If multiple modules map to the same flyoutType, the first enabled wins.
            if (!moduleByFlyoutType.has(flyoutType)) moduleByFlyoutType.set(flyoutType, m);
        }

        const staticOrder = [
            'knowledge',
            'plugin.skill_macros',
            'plugin.memory_timeline',
            'plugin.podcast_mode',
            'music',
            'calendar',
            'audio',
            'images',
            'preview',
            'history',
        ];
        const buttons = [];
        const seen = new Set();
        const allowTabs = this._allowedFlyoutTabTypes();

        const addTab = (flyoutType) => {
            if (!allowTabs.has(flyoutType)) return;
            if (!flyoutType || seen.has(flyoutType)) return;

            // For plugin tabs, only render if:
            //  - the module is present+enabled (so it exists in moduleByFlyoutType)
            //  - the renderer is registered (so the tab actually works)
            if (flyoutType.startsWith('plugin.')) {
                const mod = moduleByFlyoutType.get(flyoutType);
                if (!mod) return;
                if (!this.flyoutRenderers || !this.flyoutRenderers.has(flyoutType)) return;
            }

            seen.add(flyoutType);
            const m = moduleByFlyoutType.get(flyoutType);
            const title = m?.title || flyoutType;
            buttons.push(
                `<button class="flyout-tab" data-flyout="${flyoutType}" title="${escapeHtml(title)}">${iconSvgFor(flyoutType)}</button>`
            );
        };

        for (const flyoutType of staticOrder) addTab(flyoutType);

        // Append remaining enabled allowlisted module flyouts in a stable order.
        for (const m of enabled) addTab(toFlyoutType(m.id, m));

        container.innerHTML = buttons.join('');

        this._updateDebugOverlay();
    }
    
    cacheElements() {
        this.elements = {
            // Status
            statusDot: document.getElementById('statusDot'),
            statusText: document.getElementById('statusText'),
            modelName: document.getElementById('modelName'),

            // Subsystem status lights (Chat / STT / TTS)
            statusLights: document.getElementById('statusLights'),
            lightChat: document.getElementById('lightChat'),
            lightStt: document.getElementById('lightStt'),
            lightTts: document.getElementById('lightTts'),
            
            // Main orb
            orb: document.getElementById('orb'),
            waveformCanvas: document.getElementById('waveformCanvas'),
            mainContent: document.getElementById('mainContent'),
            
            // Conversation
            conversation: document.getElementById('conversation'),
            
            // Controls
            clearBtn: document.getElementById('clearBtn'),
            settingsBtn: document.getElementById('settingsBtn'),
            interruptBtn: document.getElementById('interruptBtn'),
            
            // Tools
            toolsIndicator: document.getElementById('toolsIndicator'),
            toolName: document.getElementById('toolName'),
            
            // Flyout
            flyoutContainer: document.getElementById('flyoutContainer'),
            flyoutTabs: document.getElementById('flyoutTabs'),
            flyoutClose: document.getElementById('flyoutClose'),
            flyoutTitle: document.getElementById('flyoutTitle'),
            flyoutIcon: document.getElementById('flyoutIcon'),
            flyoutContent: document.getElementById('flyoutContent'),
            flyoutUrl: document.getElementById('flyoutUrl'),
            flyoutUrlBar: document.getElementById('flyoutUrlBar'),

            // Calendar flyout (created dynamically)
            calendarList: document.getElementById('calendarList'),
            calendarFilterStart: document.getElementById('calendarFilterStart'),
            calendarFilterEnd: document.getElementById('calendarFilterEnd'),
            calendarRefreshBtn: document.getElementById('calendarRefreshBtn'),
            calendarNewType: document.getElementById('calendarNewType'),
            calendarNewTitle: document.getElementById('calendarNewTitle'),
            calendarNewWhen: document.getElementById('calendarNewWhen'),
            calendarNewSaveBtn: document.getElementById('calendarNewSaveBtn'),
            
            // Audio flyout controls (created dynamically)
            flyoutVolumeSlider: document.getElementById('flyoutVolumeSlider'),
            flyoutVolumeValue: document.getElementById('flyoutVolumeValue'),
            flyoutVoiceSpeedSlider: document.getElementById('flyoutVoiceSpeedSlider'),
            flyoutVoiceSpeedValue: document.getElementById('flyoutVoiceSpeedValue'),
            flyoutVoiceSelect: document.getElementById('flyoutVoiceSelect'),
            flyoutTestAudioBtn: document.getElementById('flyoutTestAudioBtn'),
            flyoutTtsEngineSelect: document.getElementById('flyoutTtsEngineSelect'),
            flyoutEmitEmotionTags: document.getElementById('flyoutEmitEmotionTags'),
            
            // Settings modal
            settingsModal: document.getElementById('settingsModal'),
            closeSettings: document.getElementById('closeSettings'),
            saveSettings: document.getElementById('saveSettings'),
            voiceSelect: document.getElementById('voiceSelect'),
            modelSelect: document.getElementById('modelSelect'),
            modelCustom: document.getElementById('modelCustom'),
            refreshModelsBtn: document.getElementById('refreshModelsBtn'),
            autoListen: document.getElementById('autoListen'),
            showTimestamps: document.getElementById('showTimestamps'),
            showPromptFeedback: document.getElementById('showPromptFeedback'),
            wakeWordEnabled: document.getElementById('wakeWordEnabled'),
            wakeWord: document.getElementById('wakeWord'),
            wakeWordRow: document.getElementById('wakeWordRow'),
            
            // Backend settings
            backendSelect: document.getElementById('backendSelect'),
            ollamaUrl: document.getElementById('ollamaUrl'),
            lmstudioUrl: document.getElementById('lmstudioUrl'),
            openaiUrl: document.getElementById('openaiUrl'),
            openrouterUrl: document.getElementById('openrouterUrl'),
            apiKeyInput: document.getElementById('apiKeyInput'),
            ollamaUrlSetting: document.getElementById('ollamaUrlSetting'),
            lmstudioUrlSetting: document.getElementById('lmstudioUrlSetting'),
            openaiUrlSetting: document.getElementById('openaiUrlSetting'),
            openrouterUrlSetting: document.getElementById('openrouterUrlSetting'),
            apiKeySetting: document.getElementById('apiKeySetting'),

            // Backend status
            testBackendBtn: document.getElementById('testBackendBtn'),
            backendStatus: document.getElementById('backendStatus'),
            
            // Volume and speed sliders (legacy IDs; these are now in the Audio flyout)
            volumeSlider: document.getElementById('volumeSlider'),
            volumeValue: document.getElementById('volumeValue'),
            voiceSpeedSlider: document.getElementById('voiceSpeedSlider'),
            voiceSpeedValue: document.getElementById('voiceSpeedValue'),
            
            // Shortcuts modal
            shortcutsModal: document.getElementById('shortcutsModal'),
            closeShortcuts: document.getElementById('closeShortcuts'),
            
            // Test audio button (legacy; now in Audio flyout)
            testAudioBtn: document.getElementById('testAudioBtn'),
            
            // Onboarding button
            startOnboardingBtn: document.getElementById('startOnboardingBtn'),
            
            // Chat input elements
            textInput: document.getElementById('textInput'),
            sendBtn: document.getElementById('sendBtn'),
            attachmentBtn: document.getElementById('attachmentBtn'),
            fileInput: document.getElementById('fileInput'),
            charCounter: document.getElementById('charCounter'),
            muteBtn: document.getElementById('muteBtn'),
            
            // History flyout
            historyPanel: document.getElementById('historyPanel'),
            historyList: document.getElementById('historyList'),
            exportHistory: document.getElementById('exportHistory'),
            demoHistoryBtn: document.getElementById('demoHistory'),
            clearHistoryBtn: document.getElementById('clearHistory'),
            newChatBtn: document.getElementById('newChat'),
            
            // Login modal
            loginModal: document.getElementById('loginModal'),
            loginForm: document.getElementById('loginForm'),
            loginUsername: document.getElementById('loginUsername'),
            loginPassword: document.getElementById('loginPassword'),
            loginSubmit: document.getElementById('loginSubmit'),
            loginRegister: document.getElementById('loginRegister'),
            loginCancel: document.getElementById('loginCancel'),
            loginError: document.getElementById('loginError'),
        };
    }
    
    setupEventListeners() {
        // Orb click
        this.elements.orb?.addEventListener('click', () => this.handleOrbClick());
        
        // Clear button
        this.elements.clearBtn?.addEventListener('click', () => this.clearConversation());
        
        // Settings modal
        this.elements.settingsBtn?.addEventListener('click', () => this.openModal());
        this.elements.closeSettings?.addEventListener('click', (e) => {
            // Defensive: if these buttons ever end up inside a <form>, prevent accidental submit/reload.
            e?.preventDefault?.();
            this.closeModal();
        });
        this.elements.saveSettings?.addEventListener('click', (e) => {
            // Defensive: prevent implicit form submit / page reload so settings actually persist.
            e?.preventDefault?.();
            this.handleSaveSettings();
            // Immediately re-hydrate any dependent UI (backend visibility, timestamps class, etc.)
            this.updateUIFromSettings();
            this.closeModal();
        });

        // Also support "Enter" to save when focus is inside the settings modal.
        this.elements.settingsModal?.addEventListener('keydown', (e) => {
            if (e.key !== 'Enter') return;
            const target = e.target;
            const tag = target?.tagName;
            // Allow Enter to insert new lines in a textarea, not submit.
            if (tag === 'TEXTAREA') return;
            // If user is typing in an input, Enter should save.
            if (this.elements.settingsModal?.classList.contains('visible')) {
                e.preventDefault();
                this.handleSaveSettings();
                this.updateUIFromSettings();
                this.closeModal();
            }
        });
        
        // Theme swatches
        document.querySelectorAll('.theme-swatch').forEach(swatch => {
            swatch.addEventListener('click', () => {
                const theme = swatch.dataset.theme;
                applyTheme(theme);
                updateThemeSwatches();
                showInfo(`Theme: ${theme}`, { duration: 1500 });
            });
        });
        
        // Close modal on backdrop click
        this.elements.settingsModal?.addEventListener('click', (e) => {
            if (e.target === this.elements.settingsModal) {
                this.closeModal();
            }
        });
        
        // Shortcuts modal
        this.elements.closeShortcuts?.addEventListener('click', () => this.closeShortcutsModal());
        this.elements.shortcutsModal?.addEventListener('click', (e) => {
            if (e.target === this.elements.shortcutsModal) {
                this.closeShortcutsModal();
            }
        });
        
    // Test audio button (legacy; now in flyout)
    this.elements.testAudioBtn?.addEventListener('click', () => this.testAudio());
        
        // Onboarding button
        this.elements.startOnboardingBtn?.addEventListener('click', () => {
            this.closeModal();
            
            // Add message to conversation UI
            this.addMessage('user', 'start onboarding', true);
            
            // Send to server
            this.send({
                type: 'text_message',
                text: 'start onboarding',
                attachments: []
            });
        });
        
        // Flyout tabs (delegated so we can rebuild tabs dynamically)
        this.elements.flyoutTabs?.addEventListener('click', (e) => {
            const btn = e.target?.closest?.('.flyout-tab');
            if (!btn) return;
            const flyoutType = btn.dataset.flyout;
            if (!flyoutType) return;

            // Defensive: plugin tabs should never route through legacy toggleFlyout.
            if (flyoutType.startsWith('plugin.') && (!this.flyoutRenderers || !this.flyoutRenderers.has(flyoutType))) {
                showError(`Flyout plugin not available: ${flyoutType}`);
                return;
            }

            // Plugin flyouts use moduleId as their identity.
            // Route them through the plugin renderer path.
            if (this.flyoutRenderers && this.flyoutRenderers.has(flyoutType) && this._isAllowedFlyoutModuleId(flyoutType)) {
                if (this.currentFlyout === flyoutType) {
                    this.closeFlyout();
                } else {
                    const mod = (this.uiModules || []).find(m => m && m.id === flyoutType);
                    this.showPluginFlyout(flyoutType, {}, { title: mod?.title || flyoutType });
                }
                return;
            }

            this.toggleFlyout(flyoutType);
        });
        
        // Flyout close
        this.elements.flyoutClose?.addEventListener('click', () => this.closeFlyout());
        
        // URL bar
        this.elements.flyoutUrl?.addEventListener('keypress', (e) => {
            if (e.key === 'Enter') {
                this.loadUrl(this.elements.flyoutUrl.value);
            }
        });
        
        // Volume slider (legacy; now in flyout)
        this.elements.volumeSlider?.addEventListener('input', (e) => {
            const value = e.target.value;
            if (this.elements.volumeValue) {
                this.elements.volumeValue.textContent = `${value}%`;
            }
            // Apply volume to audio handler immediately
            this.audioHandler.setVolume(value / 100);
        });
        
        // Voice speed slider (legacy; now in flyout)
        this.elements.voiceSpeedSlider?.addEventListener('input', (e) => {
            const value = e.target.value;
            const speed = (value / 100).toFixed(1);
            if (this.elements.voiceSpeedValue) {
                this.elements.voiceSpeedValue.textContent = `${speed}x`;
            }
        });
        
        // Backend selection change
        this.elements.backendSelect?.addEventListener('change', (e) => {
            this.updateBackendVisibility(e.target.value);
            this.fetchModels(e.target.value);
            this.updateBackendStatusUI({ state: 'idle' });
        });

        // Backend health test
        this.elements.testBackendBtn?.addEventListener('click', () => {
            this.testBackendConnection();
        });
        
        // Refresh models button
        this.elements.refreshModelsBtn?.addEventListener('click', () => {
            const backend = this.elements.backendSelect?.value || 'lmstudio';
            this.fetchModels(backend);
        });
        
        // Text input handling
        this.elements.textInput?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                this.sendTextMessage();
            }
        });
        
        this.elements.textInput?.addEventListener('input', () => {
            this.updateCharCounter();
            this.autoResizeTextInput();
        });
        
        this.elements.sendBtn?.addEventListener('click', () => this.sendTextMessage());
        
        // Attachment handling
        this.elements.attachmentBtn?.addEventListener('click', () => {
            this.elements.fileInput?.click();
        });
        
        this.elements.fileInput?.addEventListener('change', (e) => {
            this.handleFileAttachment(e.target.files);
        });
        
        // Mute button
        this.elements.muteBtn?.addEventListener('click', () => this.toggleMute());

    // Manual interrupt (stop TTS)
    this.elements.interruptBtn?.addEventListener('click', () => this.interrupt());
        
        // History flyout buttons
        this.elements.exportHistory?.addEventListener('click', () => this.exportConversationHistory());
    this.elements.demoHistoryBtn?.addEventListener('click', () => this.populateDemoConversationHistory());
        this.elements.clearHistoryBtn?.addEventListener('click', () => this.clearConversationHistory());
        this.elements.newChatBtn?.addEventListener('click', () => this.startNewChatSession());
        
        // Login modal
        this.elements.loginCancel?.addEventListener('click', () => this.closeLoginModal());
        this.elements.loginForm?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.handleLogin();
        });
        this.elements.loginRegister?.addEventListener('click', () => this.handleRegister());
        
        // Audio callbacks
        this.audioHandler.onAudioData = (pcmData) => this.sendAudio(pcmData);
        this.audioHandler.onVisualizationData = (data) => this.drawWaveform(data);
        this.audioHandler.onPlaybackEnd = () => this.handlePlaybackEnd();
        
        // Keyboard shortcuts
        document.addEventListener('keydown', (e) => this.handleKeydown(e));
    }
    
    handleKeydown(e) {
        // Ignore when typing in inputs
        if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') {
            return;
        }
        
        switch (e.code) {
            case 'Space':
                e.preventDefault();
                this.handleOrbClick();
                break;
            case 'Escape':
                if (this.elements.shortcutsModal?.classList.contains('visible')) {
                    this.closeShortcutsModal();
                } else if (this.currentFlyout) {
                    this.closeFlyout();
                } else if (this.elements.settingsModal?.classList.contains('visible')) {
                    this.closeModal();
                } else if (this.isListening) {
                    this.stopListening();
                } else {
                    // Global escape hatch: stop TTS/playback
                    this.interrupt();
                }
                break;
            case 'KeyT':
                if (!e.ctrlKey && !e.metaKey) {
                    const newTheme = e.shiftKey ? prevTheme() : nextTheme();
                    showInfo(`Theme: ${newTheme}`, { duration: 1500 });
                }
                break;
            case 'Slash':
                if (e.ctrlKey || e.metaKey) {
                    e.preventDefault();
                    this.toggleSettings();
                } else if (e.shiftKey) {
                    // ? key (Shift + /)
                    e.preventDefault();
                    this.toggleShortcutsModal();
                }
                break;
        }
    }
    
    toggleSettings() {
        if (this.elements.settingsModal?.classList.contains('visible')) {
            this.closeModal();
        } else {
            this.openModal();
        }
    }
    
    updateUIFromSettings() {
        const settings = getAllSettings();
        
        // Voice select moved into flyout; keep legacy if present
        if (this.elements.voiceSelect) {
            this.elements.voiceSelect.value = settings.voice;
        }
        if (this.elements.modelSelect) {
            this.elements.modelSelect.value = settings.model;
        }
        if (this.elements.autoListen) {
            this.elements.autoListen.checked = settings.autoListen;
        }
        if (this.elements.showTimestamps) {
            this.elements.showTimestamps.checked = settings.showTimestamps;
        }

        if (this.elements.showPromptFeedback) {
            // Default: on (so users see the LM Studio-style feedback immediately)
            this.elements.showPromptFeedback.checked = settings.showPromptFeedback !== false;
        }

        // Wake word mode
        if (this.elements.wakeWordEnabled) {
            this.elements.wakeWordEnabled.checked = !!settings.wakeWordEnabled;
        }
        if (this.elements.wakeWord) {
            this.elements.wakeWord.value = settings.wakeWord || 'felix';
        }
        if (this.elements.wakeWordRow) {
            this.elements.wakeWordRow.style.display = settings.wakeWordEnabled ? 'block' : 'none';
        }
        if (this.elements.modelName) {
            this.elements.modelName.textContent = settings.model.split(':')[0];
        }
        
        // Backend settings
        if (this.elements.backendSelect) {
            this.elements.backendSelect.value = settings.llmBackend || 'lmstudio';
        }
        if (this.elements.ollamaUrl) {
            this.elements.ollamaUrl.value = settings.ollamaUrl || 'http://localhost:11434';
        }
        if (this.elements.lmstudioUrl) {
            this.elements.lmstudioUrl.value = settings.lmstudioUrl || 'http://localhost:1234';
        }
        if (this.elements.openaiUrl) {
            this.elements.openaiUrl.value = settings.openaiUrl || 'https://api.openai.com';
        }
        if (this.elements.openrouterUrl) {
            this.elements.openrouterUrl.value = settings.openrouterUrl || 'https://openrouter.ai/api/v1';
        }
        if (this.elements.apiKeyInput) {
            this.elements.apiKeyInput.value = settings.openaiApiKey || '';
        }
        this.updateBackendVisibility(settings.llmBackend || 'lmstudio');
        
        // Fetch available models for the current backend
        // Store the current model to restore after fetch
        this._pendingModel = settings.model;
        this.fetchModels(settings.llmBackend || 'lmstudio');

    // Backend status (reset on settings load)
    this.updateBackendStatusUI({ state: 'idle' });
        
        // Volume slider (legacy)
        if (this.elements.volumeSlider) {
            this.elements.volumeSlider.value = settings.volume;
        }
        if (this.elements.volumeValue) {
            this.elements.volumeValue.textContent = `${settings.volume}%`;
        }
        
        // Voice speed slider (legacy)
        if (this.elements.voiceSpeedSlider) {
            this.elements.voiceSpeedSlider.value = settings.voiceSpeed;
        }
        if (this.elements.voiceSpeedValue) {
            this.elements.voiceSpeedValue.textContent = `${(settings.voiceSpeed / 100).toFixed(1)}x`;
        }

        // Audio flyout controls (if currently rendered)
        this.refreshAudioFlyoutUIFromSettings();
        
        // Apply volume to audio handler
        this.audioHandler.setVolume(settings.volume / 100);
        
        // Apply timestamps setting to conversation
        if (settings.showTimestamps) {
            this.elements.conversation?.classList.add('show-timestamps');
        } else {
            this.elements.conversation?.classList.remove('show-timestamps');
        }
    }

    isPromptFeedbackEnabled() {
        try {
            const s = getAllSettings();
            return s?.showPromptFeedback !== false;
        } catch {
            return true;
        }
    }

    updateBackendStatusUI({ state, message } = {}) {
        const el = this.elements.backendStatus;
        if (!el) return;

        el.classList.remove('ok', 'bad');

        if (state === 'checking') {
            el.textContent = 'Checking…';
            return;
        }

        if (state === 'ok') {
            el.classList.add('ok');
            el.textContent = message || 'OK';
            return;
        }

        if (state === 'bad') {
            el.classList.add('bad');
            el.textContent = message || 'Failed';
            return;
        }

        el.textContent = message || 'Not checked';
    }

    // ========================================
    // Subsystem Status Lights (Chat / STT / TTS)
    // ========================================

    initSubsystemStatus() {
        // override values: null | 'good' | 'warn' | 'bad' | 'off'
        const settings = getAllSettings();
        this.subsystemStatus = {
            derived: { chat: 'warn', stt: 'warn', tts: 'warn' },
            override: {
                chat: settings?.statusOverrideChat ?? null,
                stt: settings?.statusOverrideStt ?? null,
                tts: settings?.statusOverrideTts ?? null,
            },
        };

        const cycle = (current) => {
            const order = [null, 'good', 'warn', 'bad', 'off'];
            const idx = order.indexOf(current);
            return order[(idx + 1) % order.length];
        };

        const onClick = (subsystem) => {
            const next = cycle(this.subsystemStatus.override[subsystem]);
            this.subsystemStatus.override[subsystem] = next;

            saveSettings({
                statusOverrideChat: this.subsystemStatus.override.chat,
                statusOverrideStt: this.subsystemStatus.override.stt,
                statusOverrideTts: this.subsystemStatus.override.tts,
            });

            this.renderSubsystemLights();
        };

        this.elements.lightChat?.addEventListener('click', () => onClick('chat'));
        this.elements.lightStt?.addEventListener('click', () => onClick('stt'));
        this.elements.lightTts?.addEventListener('click', () => onClick('tts'));

        // Initialize default derived values
        this.updateSubsystemDerivedStatus({
            chat: this.isConnected ? 'good' : 'warn',
            stt: 'good',
            tts: 'good',
        });
        this.renderSubsystemLights();
    }

    updateSubsystemDerivedStatus(partial) {
        if (!this.subsystemStatus) return;
        this.subsystemStatus.derived = { ...this.subsystemStatus.derived, ...partial };
        this.renderSubsystemLights();
    }

    _applyLightClass(el, level, isOverride) {
        if (!el) return;
        el.classList.remove('good', 'warn', 'bad', 'off', 'override');
        if (level) el.classList.add(level);
        if (isOverride) el.classList.add('override');
    }

    renderSubsystemLights() {
        if (!this.subsystemStatus) return;
        const pick = (k) => this.subsystemStatus.override[k] ?? this.subsystemStatus.derived[k];

        this._applyLightClass(this.elements.lightChat, pick('chat'), this.subsystemStatus.override.chat != null);
        this._applyLightClass(this.elements.lightStt, pick('stt'), this.subsystemStatus.override.stt != null);
        this._applyLightClass(this.elements.lightTts, pick('tts'), this.subsystemStatus.override.tts != null);
    }

    async testBackendConnection() {
        const backend = this.elements.backendSelect?.value || 'lmstudio';

        let url = '';
        let apiKey = '';
        switch (backend) {
            case 'ollama':
                url = this.elements.ollamaUrl?.value || 'http://localhost:11434';
                break;
            case 'lmstudio':
                url = this.elements.lmstudioUrl?.value || 'http://localhost:1234';
                break;
            case 'openai':
                url = this.elements.openaiUrl?.value || 'https://api.openai.com';
                apiKey = this.elements.apiKeyInput?.value || '';
                break;
            case 'openrouter':
                url = this.elements.openrouterUrl?.value || 'https://openrouter.ai/api/v1';
                apiKey = this.elements.apiKeyInput?.value || '';
                break;
        }

        const btn = this.elements.testBackendBtn;
        if (btn) {
            btn.disabled = true;
        }
        this.updateBackendStatusUI({ state: 'checking' });

        try {
            const params = new URLSearchParams({ backend, url });
            if (apiKey) params.append('api_key', apiKey);

            const res = await fetch(`/api/models?${params.toString()}`);
            const data = await res.json();
            if (!res.ok || data?.error) {
                throw new Error(data?.error || `HTTP ${res.status}`);
            }
            const count = Array.isArray(data?.models) ? data.models.length : 0;
            this.updateBackendStatusUI({ state: 'ok', message: `OK (${count} models)` });
        } catch (e) {
            this.updateBackendStatusUI({ state: 'bad', message: `Failed: ${e?.message || e}` });
        } finally {
            if (btn) {
                btn.disabled = false;
            }
        }
    }
    
    updateBackendVisibility(backend) {
        // Hide all backend-specific settings first
        this.elements.ollamaUrlSetting?.classList.add('hidden');
        this.elements.lmstudioUrlSetting?.classList.add('hidden');
        this.elements.openaiUrlSetting?.classList.add('hidden');
        this.elements.openrouterUrlSetting?.classList.add('hidden');
        this.elements.apiKeySetting?.classList.add('hidden');
        
        // Show relevant settings based on backend
        switch (backend) {
            case 'ollama':
                this.elements.ollamaUrlSetting?.classList.remove('hidden');
                break;
            case 'lmstudio':
                this.elements.lmstudioUrlSetting?.classList.remove('hidden');
                break;
            case 'openai':
                this.elements.openaiUrlSetting?.classList.remove('hidden');
                this.elements.apiKeySetting?.classList.remove('hidden');
                break;
            case 'openrouter':
                this.elements.openrouterUrlSetting?.classList.remove('hidden');
                this.elements.apiKeySetting?.classList.remove('hidden');
                break;
        }
    }
    
    async fetchModels(backend = 'lmstudio') {
        // Get the URL for the current backend
        let url = '';
        let apiKey = '';
        
        switch (backend) {
            case 'ollama':
                url = this.elements.ollamaUrl?.value || 'http://localhost:11434';
                break;
            case 'lmstudio':
                url = this.elements.lmstudioUrl?.value || 'http://localhost:1234';
                break;
            case 'openai':
                url = this.elements.openaiUrl?.value || 'https://api.openai.com';
                apiKey = this.elements.apiKeyInput?.value || '';
                break;
            case 'openrouter':
                url = this.elements.openrouterUrl?.value || 'https://openrouter.ai/api/v1';
                apiKey = this.elements.apiKeyInput?.value || '';
                break;
        }
        
        // Show loading state
        const refreshBtn = this.elements.refreshModelsBtn;
        const modelSelect = this.elements.modelSelect;
        const currentModel = this._pendingModel || modelSelect?.value || getAllSettings().model;
        this._pendingModel = null;  // Clear pending model
        
        if (refreshBtn) {
            refreshBtn.classList.add('loading');
            refreshBtn.disabled = true;
        }
        
        if (modelSelect) {
            modelSelect.innerHTML = '<option value="">Loading...</option>';
            modelSelect.disabled = true;
        }
        
        try {
            // Build URL with query params
            const params = new URLSearchParams({ backend, url });
            if (apiKey) {
                params.append('api_key', apiKey);
            }
            
            const response = await fetch(`/api/models?${params.toString()}`);
            const contentType = (response.headers.get('content-type') || '').toLowerCase();

            if (!response.ok) {
                // Some auth/proxy setups respond with HTML (login page) which would explode on .json().
                const text = await response.text();
                const looksLikeHtml = contentType.includes('text/html') || text.trim().startsWith('<!DOCTYPE');
                throw new Error(
                    looksLikeHtml
                        ? 'Not logged in (or session expired). Please sign in and refresh.'
                        : (text || `Request failed (${response.status})`)
                );
            }

            if (!contentType.includes('application/json')) {
                const text = await response.text();
                throw new Error(text || 'Server returned a non-JSON response while loading models');
            }

            const data = await response.json();
            
            if (data.error) {
                throw new Error(data.error);
            }
            
            const models = data.models || [];
            
            if (modelSelect) {
                modelSelect.innerHTML = '';
                
                if (models.length === 0) {
                    const option = document.createElement('option');
                    option.value = '';
                    option.textContent = 'No models found';
                    modelSelect.appendChild(option);
                } else {
                    models.forEach(model => {
                        const option = document.createElement('option');
                        option.value = model.name;
                        
                        // Format display name
                        let displayName = model.name;
                        if (model.size) {
                            const sizeGB = (model.size / (1024 * 1024 * 1024)).toFixed(1);
                            displayName += ` (${sizeGB}GB)`;
                        }
                        option.textContent = displayName;
                        modelSelect.appendChild(option);
                    });
                    
                    // Try to restore the previous selection
                    if (currentModel && models.some(m => m.name === currentModel)) {
                        modelSelect.value = currentModel;
                    } else if (models.length > 0) {
                        // Default to first model
                        modelSelect.value = models[0].name;
                    }
                }
                
                modelSelect.disabled = false;
            }
            
            console.log(`Loaded ${models.length} models for ${backend}`);
            
        } catch (error) {
            console.error('Failed to fetch models:', error);
            
            if (modelSelect) {
                modelSelect.innerHTML = '';
                const option = document.createElement('option');
                option.value = currentModel || 'llama3.2';
                option.textContent = currentModel || 'llama3.2';
                modelSelect.appendChild(option);
                modelSelect.disabled = false;
            }
            
            showError(`Could not load models: ${error.message}`);
        } finally {
            if (refreshBtn) {
                refreshBtn.classList.remove('loading');
                refreshBtn.disabled = false;
            }
        }
    }
    
    handleSaveSettings() {
        // Preserve existing settings when an element isn't present.
        // This matters because some settings controls live in flyouts or may not be rendered.
        const existing = getAllSettings();

        const voiceEl = this.elements.voiceSelect || this.elements.flyoutVoiceSelect;
        const volumeEl = this.elements.volumeSlider || this.elements.flyoutVolumeSlider;
        const voiceSpeedEl = this.elements.voiceSpeedSlider || this.elements.flyoutVoiceSpeedSlider;

        // Prefer flyout controls when present; otherwise a hidden settings-modal control
        // can override the user's interaction and immediately revert the checkbox.
        const wakeWordEnabledEl = this.elements.flyoutWakeWordEnabled || this.elements.wakeWordEnabled;
        const wakeWordEl = this.elements.flyoutWakeWord || this.elements.wakeWord;
        const bargeInEnabledEl = this.elements.flyoutBargeInEnabled;
        const bargeInThresholdEl = this.elements.flyoutBargeInThreshold;
        const bargeInMinSpeechMsEl = this.elements.flyoutBargeInMinSpeechMs;

        const ttsEngineEl = this.elements.flyoutTtsEngineSelect;
        const emitEmotionTagsEl = this.elements.flyoutEmitEmotionTags;

        const newSettings = {
            voice: voiceEl ? voiceEl.value : existing.voice,
            model: this.elements.modelSelect ? this.elements.modelSelect.value : existing.model,

            autoListen: this.elements.autoListen ? this.elements.autoListen.checked : existing.autoListen,
            showTimestamps: this.elements.showTimestamps ? this.elements.showTimestamps.checked : existing.showTimestamps,
            showPromptFeedback: this.elements.showPromptFeedback ? this.elements.showPromptFeedback.checked : existing.showPromptFeedback,

            wakeWordEnabled: wakeWordEnabledEl ? wakeWordEnabledEl.checked : existing.wakeWordEnabled,
            wakeWord: (wakeWordEl ? wakeWordEl.value : existing.wakeWord) || 'felix',
            // bargeIn lives in the Audio flyout; if not present, keep existing.
            bargeInEnabled: bargeInEnabledEl ? bargeInEnabledEl.checked : existing.bargeInEnabled,

            bargeInThreshold: bargeInThresholdEl
                ? Math.max(0, Math.min(1, Number(bargeInThresholdEl.value || 0) / 100))
                : existing.bargeInThreshold,
            bargeInMinSpeechMs: bargeInMinSpeechMsEl
                ? parseInt(bargeInMinSpeechMsEl.value || existing.bargeInMinSpeechMs || 150, 10)
                : existing.bargeInMinSpeechMs,

            volume: volumeEl ? parseInt(volumeEl.value || existing.volume) : existing.volume,
            voiceSpeed: voiceSpeedEl ? parseInt(voiceSpeedEl.value || existing.voiceSpeed) : existing.voiceSpeed,

            // TTS
            ttsEngine: ttsEngineEl ? ttsEngineEl.value : existing.ttsEngine,
            emitEmotionTags: emitEmotionTagsEl ? !!emitEmotionTagsEl.checked : !!existing.emitEmotionTags,
            cloneSpeakerWav: typeof existing.cloneSpeakerWav === 'string' ? existing.cloneSpeakerWav : '',

            // Backend settings
            llmBackend: this.elements.backendSelect ? this.elements.backendSelect.value : (existing.llmBackend || 'lmstudio'),
            ollamaUrl: this.elements.ollamaUrl ? this.elements.ollamaUrl.value : existing.ollamaUrl,
            lmstudioUrl: this.elements.lmstudioUrl ? this.elements.lmstudioUrl.value : existing.lmstudioUrl,
            openaiUrl: this.elements.openaiUrl ? this.elements.openaiUrl.value : existing.openaiUrl,
            openrouterUrl: this.elements.openrouterUrl ? this.elements.openrouterUrl.value : existing.openrouterUrl,
            openaiApiKey: this.elements.apiKeyInput ? this.elements.apiKeyInput.value : existing.openaiApiKey,
        };
        
        saveSettings(newSettings);

        // Apply immediate UI effects that are purely client-side.
        // (We still also send the settings over WS below when connected.)
        this.audioHandler.setVolume((newSettings.volume ?? 80) / 100);

        // Wake word UI
        if (this.elements.wakeWordRow) {
            this.elements.wakeWordRow.style.display = newSettings.wakeWordEnabled ? 'block' : 'none';
        }

        // Audio flyout wake word UI
        if (this.elements.flyoutWakeWordRow) {
            this.elements.flyoutWakeWordRow.style.display = newSettings.wakeWordEnabled ? 'block' : 'none';
        }

        // Keep checkboxes/inputs in sync between settings modal and flyout
        if (this.elements.wakeWordEnabled && this.elements.wakeWordEnabled.checked !== !!newSettings.wakeWordEnabled) {
            this.elements.wakeWordEnabled.checked = !!newSettings.wakeWordEnabled;
        }
        if (this.elements.flyoutWakeWordEnabled && this.elements.flyoutWakeWordEnabled.checked !== !!newSettings.wakeWordEnabled) {
            this.elements.flyoutWakeWordEnabled.checked = !!newSettings.wakeWordEnabled;
        }
        if (this.elements.wakeWord && this.elements.wakeWord.value !== newSettings.wakeWord) {
            this.elements.wakeWord.value = newSettings.wakeWord;
        }
        if (this.elements.flyoutWakeWord && this.elements.flyoutWakeWord.value !== newSettings.wakeWord) {
            this.elements.flyoutWakeWord.value = newSettings.wakeWord;
        }
        if (this.elements.flyoutBargeInEnabled && this.elements.flyoutBargeInEnabled.checked !== !!newSettings.bargeInEnabled) {
            this.elements.flyoutBargeInEnabled.checked = !!newSettings.bargeInEnabled;
        }
        
        if (this.elements.modelName) {
            this.elements.modelName.textContent = newSettings.model.split(':')[0];
        }
        
        // Apply timestamps setting
        if (newSettings.showTimestamps) {
            this.elements.conversation?.classList.add('show-timestamps');
        } else {
            this.elements.conversation?.classList.remove('show-timestamps');
        }

        // Ensure backend-specific fields visibility matches the new backend.
        this.updateBackendVisibility(newSettings.llmBackend || 'lmstudio');
        
        // Send to server
        if (this.isConnected) {
            this.send({
                type: 'settings',
                voice: newSettings.voice,
                model: newSettings.model,
                voiceSpeed: newSettings.voiceSpeed / 100,  // Send as multiplier
                wakeWordEnabled: !!newSettings.wakeWordEnabled,
                wakeWord: newSettings.wakeWord,
                bargeInEnabled: newSettings.bargeInEnabled !== false,
                bargeInThreshold: newSettings.bargeInThreshold,
                bargeInMinSpeechMs: newSettings.bargeInMinSpeechMs,
                // TTS
                ttsEngine: newSettings.ttsEngine,
                emitEmotionTags: !!newSettings.emitEmotionTags,
                cloneSpeakerWav: newSettings.cloneSpeakerWav,
                // Backend settings
                llmBackend: newSettings.llmBackend,
                ollamaUrl: newSettings.ollamaUrl,
                lmstudioUrl: newSettings.lmstudioUrl,
                openaiUrl: newSettings.openaiUrl,
                openrouterUrl: newSettings.openrouterUrl,
                openaiApiKey: newSettings.openaiApiKey,
            });
        }
        
        showSuccess('Settings saved');

        // Keep Audio flyout bits up to date (visibility + label).
        this.refreshAudioFlyoutUIFromSettings?.();
    }
    
    // ========================================
    // WebSocket & Connection
    // ========================================
    
    connect() {
        this.updateStatus('connecting', 'Connecting...');

        // Chat/LLM depends on server reachability
        this.updateSubsystemDerivedStatus({ chat: 'warn' });
        
        try {
            // Get auth token from localStorage if available
            const authToken = this._getAuthToken?.();
            
            // Add token to WebSocket URL as query parameter
            const url = new URL(this.wsUrl);
            if (authToken) {
                url.searchParams.append('token', authToken);
            }
            
            // Playwright tests may inject a controllable mock WebSocket under a known global.
            // Prefer it if present so tests can deterministically drive UI via emitMessage().
            const MockWS = window.__DominoMockWebSocket || window.__FelixMockWebSocket || window.__MockWebSocket;
            const WebSocketCtor = (typeof MockWS === 'function' && Array.isArray(MockWS.instances)) ? MockWS : WebSocket;

            this.ws = new WebSocketCtor(url.toString());
            this.ws.binaryType = 'arraybuffer';  // Ensure binary data is sent/received as ArrayBuffer
            
            this.ws.onopen = () => {
                this.isConnected = true;
                this.reconnectAttempts = 0;
                this.reconnectDelay = 1000;
                this.updateStatus('connected', 'Ready');

                this.updateSubsystemDerivedStatus({ chat: 'good' });
                
                // Reset audio state on connect/reconnect to prevent stale isPlaying flag
                console.log('[Domino] WebSocket connected, resetting audio state. isPlaying was:', this.audioHandler.isPlaying);
                this.audioHandler.stopPlayback();
                console.log('[Domino] After stopPlayback, isPlaying is:', this.audioHandler.isPlaying);
                
                // Send initial settings (including backend config)
                const settings = getAllSettings();
                this.send({
                    type: 'settings',
                    voice: settings.voice,
                    model: settings.model,
                    voiceSpeed: settings.voiceSpeed / 100,  // Send as multiplier
                    wakeWordEnabled: !!settings.wakeWordEnabled,
                    wakeWord: settings.wakeWord,
                    bargeInEnabled: settings.bargeInEnabled !== false,
                    bargeInThreshold: settings.bargeInThreshold,
                    bargeInMinSpeechMs: settings.bargeInMinSpeechMs,
                    // TTS
                    ttsEngine: settings.ttsEngine,
                    emitEmotionTags: !!settings.emitEmotionTags,
                    cloneSpeakerWav: settings.cloneSpeakerWav,
                    llmBackend: settings.llmBackend,
                    ollamaUrl: settings.ollamaUrl,
                    lmstudioUrl: settings.lmstudioUrl,
                    openaiUrl: settings.openaiUrl,
                    openrouterUrl: settings.openrouterUrl,
                    openaiApiKey: settings.openaiApiKey,
                });
                
                // Music polling is started once during init(); avoid double-starting here.

                // Load persisted conversation history (best-effort).
                // This powers the History flyout so users can see old sessions.
                this.loadPersistedHistory?.();
            };
            
            this.ws.onclose = () => {
                this.isConnected = false;
                this.updateStatus('disconnected', 'Disconnected');
                this.stopListening();
                this.updateSubsystemDerivedStatus({ chat: 'bad' });
                this.scheduleReconnect();
            };
            
            this.ws.onerror = (error) => {
                console.error('WebSocket error:', error);
                this.updateStatus('error', 'Connection error');
                this.updateSubsystemDerivedStatus({ chat: 'bad' });
            };
            
            this.ws.onmessage = (event) => this.handleWsMessage(event);
            
        } catch (error) {
            console.error('Failed to create WebSocket:', error);
            this.scheduleReconnect();
        }
    }
    
    scheduleReconnect() {
        if (this.reconnectAttempts >= this.maxReconnectAttempts) {
            this.updateStatus('error', 'Connection failed');
            showError('Unable to connect to server. Please refresh the page.');
            return;
        }
        
        this.reconnectAttempts++;
        const delay = Math.min(this.reconnectDelay * Math.pow(1.5, this.reconnectAttempts - 1), 30000);
        
        this.updateStatus('disconnected', `Reconnecting in ${Math.round(delay / 1000)}s...`);

        // Chat/LLM is in a transient reconnecting state
        this.updateSubsystemDerivedStatus({ chat: 'warn' });
        
        setTimeout(() => this.connect(), delay);
    }
    
    handleWsMessage(event) {
        try {
            // Binary audio data
            if (event.data instanceof Blob) {
                event.data.arrayBuffer().then(buffer => {
                    this.audioHandler.playAudio(buffer);
                });
                return;
            }
            
            const message = JSON.parse(event.data);
            
            switch (message.type) {
                case 'state':
                    this.handleStateChange(message.state);
                    break;
                case 'transcript':
                    this.addMessage('user', message.text, message.is_final);
                    break;
                case 'response':
                    this.finalizePromptFeedback(message);
                    this.finalizeAssistantMessage(this.cleanAssistantText(message.text));
                    break;
                case 'response_chunk':
                    this.notePromptFeedbackChunk(message);
                    this.updateAssistantMessage(this.cleanAssistantText(message.text));
                    break;
                case 'tool_call':
                    this.showToolIndicator(message.tool);
                    break;
                case 'tool_result':
                    this.hideToolIndicator();
                    // Check if this is a music tool result
                    if (message.tool && message.tool.startsWith('music_')) {
                        handleMusicToolResult(message.result);
                    }
                    break;
                case 'music_state':
                    // Handle music state updates from server
                    updateMusicState(message);
                    this.applyMusicFlyoutState(message);
                    break;
                case 'flyout':
                    this.handleFlyoutMessage(message);
                    break;
                case 'podcast_status':
                    // Forward to plugin modules.
                    // This keeps modules decoupled from the core websocket implementation.
                    try {
                        window.dispatchEvent(new CustomEvent('felix:podcast_status', { detail: message }));
                    } catch {
                        // Ignore.
                    }
                    break;
                case 'error':
                    this.handleError(message.message || message.error || 'Unknown error');
                    break;
                case 'audio':
                    const audioData = base64ToArrayBuffer(message.data);
                    this.audioHandler.playAudio(audioData);
                    // Start safety timeout in case playback doesn't complete normally.
                    // Use WAV duration when possible to avoid getting stuck "speaking".
                    {
                        const durMs = this.audioHandler?.estimateWavDurationMs?.(audioData);
                        const timeoutMs = Math.max(3000, Math.min(60000, (durMs || 15000) + 2000));
                        this.startPlaybackTimeout(timeoutMs);
                    }
                    break;
                case 'settings_updated':
                    // Server confirmed settings change
                    // Also reconcile any server-side overrides (e.g., unavailable voice fallback).
                    try {
                        if (message.voice) setSetting('voice', message.voice);
                        if (typeof message.voiceSpeed === 'number' && isFinite(message.voiceSpeed)) {
                            setSetting('voiceSpeed', Math.round(message.voiceSpeed * 100));
                        }
                        if (message.ttsEngine) setSetting('ttsEngine', message.ttsEngine);
                        if (typeof message.emitEmotionTags === 'boolean') setSetting('emitEmotionTags', message.emitEmotionTags);
                        if (typeof message.cloneSpeakerWav === 'string') setSetting('cloneSpeakerWav', message.cloneSpeakerWav);
                        if (typeof message.wakeWordEnabled === 'boolean') setSetting('wakeWordEnabled', message.wakeWordEnabled);
                        if (typeof message.wakeWord === 'string' && message.wakeWord.trim()) setSetting('wakeWord', message.wakeWord.trim());
                        if (typeof message.bargeInEnabled === 'boolean') setSetting('bargeInEnabled', message.bargeInEnabled);
                        if (typeof message.bargeInThreshold === 'number' && isFinite(message.bargeInThreshold)) setSetting('bargeInThreshold', message.bargeInThreshold);
                        if (typeof message.bargeInMinSpeechMs === 'number' && isFinite(message.bargeInMinSpeechMs)) setSetting('bargeInMinSpeechMs', message.bargeInMinSpeechMs);
                    } catch {
                        // Ignore reconciliation errors.
                    }

                    // Refresh UI elements that depend on settings.
                    this.updateUIFromSettings();
                    this.refreshVoiceSelectOptions();
                    this.refreshAudioFlyoutUIFromSettings?.();

                    if (message.llmBackend && message.model) {
                        const backendLabel = message.llmBackend === 'lmstudio' ? 'LM Studio' : 
                                            message.llmBackend === 'openai' ? 'OpenAI' : 'Ollama';
                        showSuccess(`Using ${backendLabel}: ${message.model}`);
                        if (this.elements.modelName) {
                            this.elements.modelName.textContent = message.model.split(':')[0];
                        }
                    }
                    break;

                case 'settings_warning':
                    showInfo(message.message || 'Settings updated with a warning');
                    break;
            }
        } catch (error) {
            console.error('Error handling message:', error);
        }
    }

    // ========================================
    // Prompt feedback (LM Studio-style)
    // ========================================

    startPromptFeedbackIfNeeded() {
        // Called on first streaming chunk of an assistant response.
        if (!this.promptFeedback.startedAtMs) {
            this.promptFeedback.startedAtMs = performance.now();
            this.promptFeedback.firstChunkAtMs = 0;
            this.promptFeedback.lastUpdateAtMs = 0;
            this.promptFeedback.finalAtMs = 0;
            this.promptFeedback.finalText = '';
            this.promptFeedback.assistantMsgEl = null;
        }
    }

    notePromptFeedbackChunk(message) {
        if (!this.isPromptFeedbackEnabled()) return;

        // Track TTFT and in-progress speed.
        this.startPromptFeedbackIfNeeded();

        const now = performance.now();

        if (!this.promptFeedback.firstChunkAtMs) {
            this.promptFeedback.firstChunkAtMs = now;
        }
        this.promptFeedback.lastUpdateAtMs = now;

        // Try to attach to the current streaming DOM node.
        // (updateAssistantMessage creates/updates `.message.assistant.streaming`.)
        if (!this.promptFeedback.assistantMsgEl) {
            const el = this.elements.conversation?.querySelector('.message.assistant.streaming');
            if (el) this.promptFeedback.assistantMsgEl = el;
        }

        const text = (message && typeof message.text === 'string') ? message.text : '';
        this.promptFeedback.finalText = text;

        // Render/refresh the debug row during streaming (throttled).
        // Keep it light to avoid reflow spam.
        if (!this.promptFeedback._nextRenderAt || now >= this.promptFeedback._nextRenderAt) {
            this.promptFeedback._nextRenderAt = now + 250;
            this.renderPromptFeedbackRow({ isFinal: false });
        }
    }

    finalizePromptFeedback(message) {
        if (!this.isPromptFeedbackEnabled()) return;

        const now = performance.now();

        // If this response never streamed (server sends a single "response"),
        // start and set TTFT to 0.
        if (!this.promptFeedback.startedAtMs) {
            this.promptFeedback.startedAtMs = now;
            this.promptFeedback.firstChunkAtMs = now;
        }

        this.promptFeedback.finalAtMs = now;
        if (message && typeof message.text === 'string') {
            this.promptFeedback.finalText = message.text;
        }

        // Attach to the finalized assistant message element.
        // finalizeAssistantMessage removes `.streaming`.
        // We'll set assistantMsgEl after DOM updates by a microtask.
        queueMicrotask(() => {
            const el = this.elements.conversation?.querySelector('.message.assistant:not(.streaming):last-child');
            if (el) this.promptFeedback.assistantMsgEl = el;
            this.renderPromptFeedbackRow({ isFinal: true, rawMessage: message });
            this.resetPromptFeedbackState();
        });
    }

    resetPromptFeedbackState() {
        // Keep last computed values in the DOM; reset tracker for the next assistant response.
        this.promptFeedback.startedAtMs = 0;
        this.promptFeedback.firstChunkAtMs = 0;
        this.promptFeedback.lastUpdateAtMs = 0;
        this.promptFeedback.finalAtMs = 0;
        this.promptFeedback.finalText = '';
        this.promptFeedback.assistantMsgEl = null;
        this.promptFeedback._nextRenderAt = 0;
    }

    renderPromptFeedbackRow({ isFinal, rawMessage } = {}) {
        if (!this.isPromptFeedbackEnabled()) return;

        const host = this.promptFeedback.assistantMsgEl;
        if (!host) return;

        const started = this.promptFeedback.startedAtMs;
        const first = this.promptFeedback.firstChunkAtMs || started;
        const end = (isFinal ? (this.promptFeedback.finalAtMs || performance.now()) : performance.now());
        const ttftMs = Math.max(0, first - started);
        const totalMs = Math.max(1, end - started);
        const genMs = Math.max(1, end - first);

        // We don't have authoritative token counts across backends yet.
        // Approximate using a rough chars->tokens heuristic (English-ish): 4 chars/token.
        // This keeps the UI useful while we add server-side usage later.
        const text = (this.promptFeedback.finalText || '').toString();
        const approxTokens = Math.max(0, Math.round(text.length / 4));
        const tps = approxTokens ? (approxTokens / (genMs / 1000)) : 0;

        // Stop reason: if server provides one, show it; otherwise leave blank.
        const stopReason = (rawMessage && (rawMessage.stop_reason || rawMessage.finish_reason || rawMessage.stopReason))
            ? (rawMessage.stop_reason || rawMessage.finish_reason || rawMessage.stopReason)
            : '';

        let row = host.querySelector('.prompt-feedback');
        if (!row) {
            row = document.createElement('div');
            row.className = 'prompt-feedback';

            // Prefer placing prompt feedback in the assistant meta row (Option A).
            // Fallback is directly under the message bubble.
            const metaLeft = host.querySelector(':scope > .message-actions .message-meta-left');
            if (metaLeft) {
                metaLeft.appendChild(row);
            } else {
                host.appendChild(row);
            }
        }

        const parts = [
            `${tps.toFixed(2)} tok/sec`,
            `${approxTokens} tokens`,
            `${(ttftMs / 1000).toFixed(2)}s to first token`,
        ];
        if (stopReason) {
            parts.push(`Stop reason: ${stopReason}`);
        }

        row.textContent = `DEBUG INFO • ${parts.join(' • ')}`;
    }

    // Keep the Music flyout in sync with server-provided music_state updates.
    // This is intentionally defensive: the flyout may not be open, and the
    // static Music panel UX is primarily driven by local browser playback.
    applyMusicFlyoutState(message) {
        try {
            const panel = document.getElementById('musicPanel');
            if (!panel) return;

            const titleEl = document.getElementById('musicNowPlayingTitle');
            const metaEl = document.getElementById('musicNowPlayingMeta');
            if (!titleEl || !metaEl) return;

            const title = (message && typeof message.title === 'string' && message.title.trim()) ? message.title.trim() : '';
            const artist = (message && typeof message.artist === 'string' && message.artist.trim()) ? message.artist.trim() : '';

            if (message?.state === 'stop' || (!title && !artist)) {
                titleEl.textContent = 'Not Playing';
                metaEl.textContent = '—';
                return;
            }

            titleEl.textContent = title || 'Now Playing';
            metaEl.textContent = artist || '—';
        } catch {
            // Never let UI sync issues break the whole message pipeline.
        }
    }

    cleanAssistantText(text) {
        // Never display model internal reasoning/thought blocks.
        // Mirrors server-side TTS sanitization in server/llm/ollama.py:_clean_tool_artifacts.
        if (!text || typeof text !== 'string') return text;

        let result = text;
        // Common wrappers: <think>...</think>, <thinking>...</thinking>, <reasoning>...</reasoning>
        // and model-specific token wrappers: <|think|> ... </|think|>
        //
        // Note: streaming chunks can contain *partial* tags, so we also aggressively
        // drop any trailing content after an opening tag.

        // Paired tag removals (HTML-ish)
        result = result.replace(/<think>[\s\S]*?<\/think>/gi, '');
        result = result.replace(/<thinking>[\s\S]*?<\/thinking>/gi, '');
        result = result.replace(/<reasoning>[\s\S]*?<\/reasoning>/gi, '');
        result = result.replace(/<reason>[\s\S]*?<\/reason>/gi, '');

        // Paired tag removals (token-ish)
        result = result.replace(/<\|think\|>[\s\S]*?<\/?\|think\|>/gi, '');
        result = result.replace(/<\|thinking\|>[\s\S]*?<\/?\|thinking\|>/gi, '');
        result = result.replace(/<\|reasoning\|>[\s\S]*?<\/?\|reasoning\|>/gi, '');
        result = result.replace(/<\|reason\|>[\s\S]*?<\/?\|reason\|>/gi, '');

        // Unclosed/opening-tag-to-end removals (for streaming)
        result = result.replace(/<think>[\s\S]*$/gi, '');
        result = result.replace(/<thinking>[\s\S]*$/gi, '');
        result = result.replace(/<reasoning>[\s\S]*$/gi, '');
        result = result.replace(/<reason>[\s\S]*$/gi, '');
        result = result.replace(/<\|think\|>[\s\S]*$/gi, '');
        result = result.replace(/<\|thinking\|>[\s\S]*$/gi, '');
        result = result.replace(/<\|reasoning\|>[\s\S]*$/gi, '');
        result = result.replace(/<\|reason\|>[\s\S]*$/gi, '');

        // Collapse excessive whitespace/newlines after removal
        result = result.replace(/\n{3,}/g, '\n\n');
        return result.trim();
    }

    // ========================================
    // Flyout routing (legacy + canonical)
    // ========================================

    handleFlyoutMessage(message) {
        // Canonical shape: { type:'flyout', moduleId, payload, ... }
        if (message && typeof message.moduleId === 'string') {
            // Flyouts are restricted to an explicit allowlist.
            if (!this._isAllowedFlyoutModuleId(message.moduleId)) {
                console.warn('Blocked non-allowlisted flyout message', message.moduleId);
                return;
            }
            // Plugin renderer path
            if (this.flyoutRenderers && this.flyoutRenderers.has(message.moduleId)) {
                this.showPluginFlyout(message.moduleId, message.payload || {}, { title: message.title || message.moduleId });
                return;
            }

            const mapped = this.mapModuleIdToLegacyFlyout(message.moduleId, message.payload);
            if (mapped) {
                this.showInFlyout(mapped.type, mapped.content);
                return;
            }
        }

        // Legacy shape: { type:'flyout', flyout_type, content }
        if (message && message.flyout_type) {
            this.showInFlyout(message.flyout_type, message.content);
            return;
        }

        console.warn('Unknown flyout message shape', message);
    }

    mapModuleIdToLegacyFlyout(moduleId, payload) {
        // Temporary shim until UI modules have their own renderers.
        // Expected payload shapes come from server/main.py legacy mapping.
        const p = payload || {};
        switch (moduleId) {
            case 'core.browser':
            case 'core.preview': {
                const url = typeof p.dataUrl === 'string' ? p.dataUrl : (typeof p.url === 'string' ? p.url : (typeof p === 'string' ? p : null));
                if (!url) return null;
                return { type: moduleId === 'core.preview' ? 'preview' : 'browser', content: url };
            }
            case 'core.code': {
                const code = typeof p.code === 'string' ? p.code : (typeof p === 'string' ? p : null);
                if (code == null) return null;
                return { type: 'code', content: code };
            }
            case 'core.terminal': {
                const output = typeof p.output === 'string' ? p.output : (typeof p === 'string' ? p : null);
                if (output == null) return null;
                return { type: 'terminal', content: output };
            }
            default:
                return null;
        }
    }
    
    handleStateChange(state) {
        this.currentState = state;
        const orb = this.elements.orb;
        
        // Remove all orb state classes
        orb?.classList.remove('active', 'processing', 'speaking');
        
        switch (state) {
            case 'idle':
                this.updateStatus('connected', 'Ready');
                this.updateSubsystemDerivedStatus({ stt: 'good', tts: 'good' });
                // Restore music volume when returning to idle
                if (isMusicPlaying()) {
                    restoreVolume();
                    setAvatarState(AVATAR_STATES.GROOVING);
                } else {
                    setAvatarState(AVATAR_STATES.IDLE);
                }
                break;
            case 'listening':
                this.updateStatus('listening', 'Listening...');
                orb?.classList.add('active');
                setAvatarState(AVATAR_STATES.LISTENING);
                this.updateSubsystemDerivedStatus({ stt: 'good' });
                break;
            case 'processing':
                this.updateStatus('processing', 'Thinking...');
                orb?.classList.add('processing');
                setAvatarState(AVATAR_STATES.THINKING);
                this.updateSubsystemDerivedStatus({ stt: 'good' });
                // Keep recording for seamless barge-in transition
                break;
            case 'speaking':
                this.updateStatus('speaking', 'Speaking...');
                orb?.classList.add('speaking');
                setAvatarState(AVATAR_STATES.SPEAKING);
                this.updateSubsystemDerivedStatus({ tts: 'good' });
                // Duck music volume when Felix speaks
                if (isMusicPlaying()) {
                    duckVolume(20);  // Duck to 20%
                }
                // BARGE-IN: Ensure recording continues during TTS playback
                // so we can detect user interrupts
                if (!this.audioHandler.isRecording) {
                    console.log('Restarting recording for barge-in detection');
                    this.audioHandler.startRecording().catch(e => 
                        console.error('Failed to restart recording:', e)
                    );
                }
                break;
            case 'interrupted':
                this.updateStatus('listening', 'Interrupted');
                this.audioHandler.stopPlayback();
                orb?.classList.add('active');
                setInterrupted();
                this.updateSubsystemDerivedStatus({ stt: 'good', tts: 'warn' });
                // Restore music volume on interrupt
                if (isMusicPlaying()) {
                    restoreVolume();
                }
                                                                                                                                                                                                                                                                                                                                                     break;
        }
    }
    
    handleError(message) {
        console.error('Server error:', message);
        showError(message);
        this.addMessage('system', `⚠️ ${message}`, true);
    }
    
    // ========================================
    // Audio & Recording
    // ========================================
    
    handleOrbClick() {
        console.log('[Domino] Orb clicked! isListening:', this.isListening);
        if (this.isListening) {
            this.stopListening();
        } else {
            this.startListening();
        }
    }
    
    async startListening() {
        console.log('[Domino] startListening called, isConnected:', this.isConnected);
        if (!this.isConnected) {
            showError('Not connected to server');
            return;
        }
        
        try {
            // Unlock TTS playback in a user gesture context to avoid autoplay blocking.
            await this.audioHandler?.unlockPlayback?.();
            console.log('[Domino] Starting audio recording...');
            await this.audioHandler.startRecording();
            this.isListening = true;
            this.updateSubsystemDerivedStatus({ stt: 'good' });
            
            this.elements.orb?.classList.add('active');
            console.log('[Domino] Sending start_listening to server');
            this.send({ type: 'start_listening' });
            this.startVisualization();
        } catch (error) {
            console.error('Failed to start listening:', error);
            showError('Could not access microphone. Make sure you\'re using localhost.');
            this.updateSubsystemDerivedStatus({ stt: 'bad' });
        }
    }
    
    stopListening() {
        this.audioHandler.stopRecording();
        this.isListening = false;
        
        this.elements.orb?.classList.remove('active');
        this.send({ type: 'stop_listening' });
        this.stopVisualization();
    }
    
    sendAudio(pcmData) {
        const isPlaying = this.audioHandler.isPlaying;
        const isRecording = this.audioHandler.isRecording;
        
        // Debug: log every audio send
        console.log('[Domino] sendAudio called:', 
            'dataSize=' + pcmData.length,
            'isListening=' + this.isListening, 
            'isConnected=' + this.isConnected,
            'wsState=' + (this.ws ? this.ws.readyState : 'null')
        );
        
        // Check connection
        if (!this.isConnected) {
            console.log('[Domino] Not connected, skipping audio');
            return;
        }
        
        const settings = getAllSettings();
        const wakeWordEnabled = !!settings.wakeWordEnabled;
        const bargeInEnabled = settings.bargeInEnabled !== false;

        // Only stream mic audio when the user is actively listening.
        // If barge-in is enabled, also stream during TTS playback to allow voice interrupts.
        const shouldStream = this.isListening || (bargeInEnabled && isPlaying);
        if (!shouldStream) {
            console.log('[Domino] Not listening and barge-in disabled, skipping audio');
            return;
        }

        // If wake word mode is enabled, do not stream background audio during playback.
        // (Wake word mode is intended to prevent false interrupts from speaker bleed/UI sounds.)
        if (wakeWordEnabled && isPlaying) {
            return;
        }
        
        const isTTSPlaying = isPlaying ? 1 : 0;
        const packet = new Uint8Array(1 + pcmData.buffer.byteLength);
        packet[0] = isTTSPlaying;
        packet.set(new Uint8Array(pcmData.buffer), 1);
        
        console.log('[Domino] Sending audio packet, size=' + packet.length);
        this.ws.send(packet.buffer);
    }

    interrupt() {
        // Stop local audio immediately for responsive UX
        try {
            this.audioHandler?.stopPlayback?.();
        } catch (e) {
            console.warn('[Domino] stopPlayback failed:', e);
        }

        // Clear speak state (message-level speak action)
        this._clearActiveSpeakButton();

        // Tell server to interrupt/cancel generation + TTS
        this.send({ type: 'interrupt' });
    }
    
    send(data) {
        if (!this.isConnected || !this.ws) return;
        this.ws.send(JSON.stringify(data));
    }
    
    handlePlaybackEnd() {
        // Always send playback_done when playback ends, regardless of current state
        // This prevents the server from getting stuck in SPEAKING state
        console.log('[playback] Audio playback ended, state:', this.currentState);
        this.send({ type: 'playback_done' });

        // Clear speak state (message-level speak action)
        this._clearActiveSpeakButton();
        
        // Clear any pending playback timeout
        if (this._playbackTimeout) {
            clearTimeout(this._playbackTimeout);
            this._playbackTimeout = null;
        }
        
        const autoListen = getSetting('autoListen');
        if (autoListen && this.currentState === 'speaking') {
            setTimeout(() => {
                if (!this.isListening) {
                    this.startListening();
                }
            }, 500);
        }
    }
    
    // Safety timeout - if playback doesn't end naturally, force send playback_done
    startPlaybackTimeout(durationMs = 30000) {
        if (this._playbackTimeout) {
            clearTimeout(this._playbackTimeout);
        }
        this._playbackTimeout = setTimeout(() => {
            console.warn('[playback] Safety timeout reached, sending playback_done');
            this.send({ type: 'playback_done' });
            this._playbackTimeout = null;
        }, durationMs);
    }

    // ========================================
    // Message-level Speak toggle helpers
    // ========================================

    _setActiveSpeakButton(messageEl) {
        try {
            // Clear any previous active button first
            this._clearActiveSpeakButton();

            if (!messageEl) return;
            const btn = messageEl.querySelector('.action-btn[data-action="speak"]');
            if (!btn) return;

            if (!btn.dataset.defaultTitle) {
                btn.dataset.defaultTitle = btn.title || 'Read aloud';
            }

            btn.classList.add('is-active');
            btn.title = 'Stop speaking';
            btn.setAttribute('aria-label', 'Stop speaking');

            this._activeSpeakMessageEl = messageEl;
        } catch (e) {
            // Non-fatal
        }
    }

    _clearActiveSpeakButton() {
        try {
            const msg = this._activeSpeakMessageEl;
            const btn = msg?.querySelector?.('.action-btn[data-action="speak"]');
            if (btn) {
                btn.classList.remove('is-active');
                btn.title = btn.dataset?.defaultTitle || 'Read aloud';
                btn.setAttribute('aria-label', 'Read aloud');
            }
        } catch (e) {
            // Non-fatal
        } finally {
            this._activeSpeakMessageEl = null;
        }
    }
    
    // ========================================
    // Visualization
    // ========================================
    
    startVisualization() {
        if (this.visualizationFrame) return;
        
        const draw = () => {
            const data = this.audioHandler.getVisualizationData();
            if (data) {
                this.drawWaveform(data);
            }
            this.visualizationFrame = requestAnimationFrame(draw);
        };
        
        draw();
    }
    
    stopVisualization() {
        if (this.visualizationFrame) {
            cancelAnimationFrame(this.visualizationFrame);
            this.visualizationFrame = null;
        }
        this.clearWaveform();
    }
    
    drawWaveform(dataArray) {
        const canvas = this.elements.waveformCanvas;
        if (!canvas || !this.canvasCtx) return;
        
        const ctx = this.canvasCtx;
        const width = canvas.width;
        const height = canvas.height;
        const centerX = width / 2;
        const centerY = height / 2;
        const radius = 100;
        
        ctx.clearRect(0, 0, width, height);
        
        ctx.beginPath();
        ctx.strokeStyle = this.isListening ? 'rgba(99, 102, 241, 0.6)' : 'rgba(255, 255, 255, 0.2)';
        ctx.lineWidth = 3;
        
        const points = 64;
        for (let i = 0; i <= points; i++) {
            const angle = (i / points) * Math.PI * 2 - Math.PI / 2;
            const dataIndex = Math.floor((i / points) * dataArray.length);
            const amplitude = (dataArray[dataIndex] - 128) / 128;
            const r = radius + amplitude * 30;
            
            const x = centerX + Math.cos(angle) * r;
            const y = centerY + Math.sin(angle) * r;
            
            if (i === 0) {
                ctx.moveTo(x, y);
            } else {
                ctx.lineTo(x, y);
            }
        }
        
        ctx.closePath();
        ctx.stroke();
    }
    
    clearWaveform() {
        const canvas = this.elements.waveformCanvas;
        if (!canvas || !this.canvasCtx) return;
        this.canvasCtx.clearRect(0, 0, canvas.width, canvas.height);
    }
    
    // ========================================
    // Conversation UI
    // ========================================
    
    addMessage(role, text, isFinal = true) {
        const conversation = this.elements.conversation;
        if (!conversation) return;

        // Never show model reasoning / tool scaffolding tags in the UI.
        // (We already do this for streaming assistant updates; this makes it consistent
        // for all message paths, including non-streaming assistant messages.)
        const displayText = (role === 'assistant')
            ? this.cleanAssistantText(cleanToolCallText(text || ''))
            : (text || '');
        
        let messageEl = conversation.querySelector(`.message.${role}.interim`);
        
        if (messageEl && isFinal) {
            messageEl.classList.remove('interim');
            messageEl.querySelector('p').textContent = displayText;
            // Add action buttons for assistant and user messages
            if (!messageEl.querySelector('.message-actions')) {
                if (role === 'assistant') {
                    this.addMessageActions(messageEl, displayText, 'assistant');
                } else if (role === 'user') {
                    this.addMessageActions(messageEl, displayText, 'user');
                }
            }
            // Add to history when finalized
            if (role !== 'system') {
                this.addToHistory(role, displayText);
            }
        } else if (!messageEl) {
            messageEl = document.createElement('div');
            messageEl.className = `message ${role}${isFinal ? '' : ' interim'}`;
            messageEl.innerHTML = `<p>${escapeHtml(displayText)}</p>`;
            conversation.appendChild(messageEl);
            // Add action buttons for assistant and user messages if final
            if (isFinal) {
                if (role === 'assistant') {
                    this.addMessageActions(messageEl, displayText, 'assistant');
                } else if (role === 'user') {
                    this.addMessageActions(messageEl, displayText, 'user');
                }
            }
            // Add to history if final and not system
            if (isFinal && role !== 'system') {
                this.addToHistory(role, displayText);
            }
        } else {
            messageEl.querySelector('p').textContent = displayText;
        }
        
        conversation.scrollTop = conversation.scrollHeight;
    }
    
    updateAssistantMessage(text) {
        const conversation = this.elements.conversation;
        if (!conversation) return;
        
        // Clean any tool call JSON from the text
        const cleanedText = this.cleanAssistantText(cleanToolCallText(text));
        
        let messageEl = conversation.querySelector('.message.assistant.streaming');
        
        if (!messageEl) {
            messageEl = document.createElement('div');
            messageEl.className = 'message assistant streaming';
            messageEl.innerHTML = '<p></p>';
            conversation.appendChild(messageEl);
        }
        
        messageEl.querySelector('p').textContent = cleanedText;
        conversation.scrollTop = conversation.scrollHeight;
    }
    
    finalizeAssistantMessage(text) {
        const conversation = this.elements.conversation;
        if (!conversation) return;
        
        // Clean any tool call JSON from the text
        const cleanedText = this.cleanAssistantText(cleanToolCallText(text));
        
        let messageEl = conversation.querySelector('.message.assistant.streaming');
        
        if (messageEl) {
            messageEl.classList.remove('streaming');
            messageEl.querySelector('p').textContent = cleanedText;
            // Add action buttons
            this.addMessageActions(messageEl, cleanedText, 'assistant');
        } else {
            messageEl = document.createElement('div');
            messageEl.className = 'message assistant';
            messageEl.innerHTML = `<p>${escapeHtml(cleanedText)}</p>`;
            conversation.appendChild(messageEl);
            // Add action buttons
            this.addMessageActions(messageEl, cleanedText, 'assistant');
        }
        
        // Add to history
        if (cleanedText) {
            this.addToHistory('assistant', cleanedText);
        }
        
        conversation.scrollTop = conversation.scrollHeight;
    }
    
    addMessageActions(messageEl, text, role = 'assistant') {
        // Don't add if already has actions
        if (messageEl.querySelector('.message-actions')) return;
        
        const actionsDiv = document.createElement('div');
        actionsDiv.className = 'message-actions';
        
        if (role === 'assistant') {
            // Assistant message actions: copy, speak, regenerate, save
            actionsDiv.innerHTML = `
                <div class="message-meta-row">
                    <div class="message-meta-left"></div>
                    <div class="message-meta-actions">
                        <button class="action-btn" data-action="copy" title="Copy to clipboard">
                            <svg viewBox="0 0 24 24">
                                <path d="M16 1H4c-1.1 0-2 .9-2 2v14h2V3h12V1zm3 4H8c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z"/>
                            </svg>
                        </button>
                        <button class="action-btn" data-action="speak" title="Read aloud">
                            <svg class="icon-speak" viewBox="0 0 24 24" aria-hidden="true">
                                <path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3c0-1.77-1.02-3.29-2.5-4.03v8.05c1.48-.73 2.5-2.25 2.5-4.02z"/>
                            </svg>
                            <svg class="icon-stop" viewBox="0 0 24 24" aria-hidden="true">
                                <path d="M6 6h12v12H6z"/>
                            </svg>
                        </button>
                        <button class="action-btn" data-action="regenerate" title="Regenerate response">
                            <svg viewBox="0 0 24 24">
                                <path d="M17.65 6.35C16.2 4.9 14.21 4 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6s2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z"/>
                            </svg>
                        </button>
                        <button class="action-btn" data-action="save" title="Save to memory">
                            <svg viewBox="0 0 24 24">
                                <path d="M17 3H5c-1.11 0-2 .9-2 2v14c0 1.1.89 2 2 2h14c1.1 0 2-.9 2-2V7l-4-4zm-5 16c-1.66 0-3-1.34-3-3s1.34-3 3-3 3 1.34 3 3-1.34 3-3 3zm3-10H5V5h10v4z"/>
                            </svg>
                        </button>
                    </div>
                </div>
            `;
        } else if (role === 'user') {
            // User message actions: copy, edit
            actionsDiv.innerHTML = `
                <button class="action-btn" data-action="copy" title="Copy to clipboard">
                    <svg viewBox="0 0 24 24">
                        <path d="M16 1H4c-1.1 0-2 .9-2 2v14h2V3h12V1zm3 4H8c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z"/>
                    </svg>
                </button>
                <button class="action-btn" data-action="edit" title="Edit and resubmit">
                    <svg viewBox="0 0 24 24">
                        <path d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04c.39-.39.39-1.02 0-1.41l-2.34-2.34c-.39-.39-1.02-.39-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"/>
                    </svg>
                </button>
            `;
        }
        
        messageEl.appendChild(actionsDiv);

        // If a prompt feedback chip exists (assistant only), move it into the meta row's left cluster.
        if (role === 'assistant') {
            const chip = messageEl.querySelector(':scope > .prompt-feedback');
            const left = actionsDiv.querySelector('.message-meta-left');
            if (chip && left) {
                left.appendChild(chip);
            }
        }
        
        // Add click handlers
        actionsDiv.querySelectorAll('.action-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const action = btn.dataset.action;
                this.handleMessageAction(action, text, messageEl, role);
            });
        });
    }
    
    async handleMessageAction(action, text, messageEl, role = 'assistant') {
        const btn = messageEl?.querySelector(`.action-btn[data-action="${action}"]`);

        const setBtnState = (state, { label, title, timeoutMs = 1200 } = {}) => {
            if (!btn) return;
            if (!state) {
                btn.classList.remove('is-busy', 'is-success', 'is-active');
                btn.removeAttribute('aria-busy');
                btn.removeAttribute('aria-label');
                btn.title = btn.dataset?.defaultTitle || btn.title;
                return;
            }

            // Preserve original title once
            if (!btn.dataset.defaultTitle) {
                btn.dataset.defaultTitle = btn.title;
            }

            btn.classList.remove('is-busy', 'is-success', 'is-active');
            btn.classList.add(state);

            if (state === 'is-busy') {
                btn.setAttribute('aria-busy', 'true');
            } else {
                btn.removeAttribute('aria-busy');
            }

            if (label) btn.setAttribute('aria-label', label);
            if (title) btn.title = title;

            if (timeoutMs && (state === 'is-success')) {
                window.setTimeout(() => {
                    // Only clear if state unchanged
                    if (btn.classList.contains('is-success')) setBtnState(null);
                }, timeoutMs);
            }
        };

        switch(action) {
            case 'copy':
                try {
                    setBtnState('is-busy', { label: 'Copying…', title: 'Copying…' });
                    // Clean the text by removing markdown and extra whitespace
                    const cleanText = text
                        .replace(/\*\*/g, '')  // Remove bold markers
                        .replace(/\*/g, '')    // Remove italic markers
                        .replace(/`([^`]+)`/g, '$1')  // Remove inline code markers
                        .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')  // Remove links, keep text
                        .trim();
                    
                    await navigator.clipboard.writeText(cleanText);
                    setBtnState('is-success', { label: 'Copied', title: 'Copied', timeoutMs: 1200 });
                    showSuccess('Copied to clipboard!', { duration: 1500 });
                } catch (err) {
                    setBtnState(null);
                    console.error('Copy failed:', err);
                    showError('Failed to copy to clipboard');
                }
                break;
                
            case 'speak':
                try {
                    // Toggle behavior:
                    // - Clicking the active speak button interrupts.
                    // - Clicking a different message's speak button switches to that one.
                    const isActive = !!btn?.classList?.contains('is-active');
                    if (isActive) {
                        this.interrupt();
                        // interrupt() clears button state
                        showInfo('Stopped', { duration: 900 });
                    } else {
                        // Switch active speak button to this message
                        this._setActiveSpeakButton(messageEl);
                        setBtnState('is-active', { label: 'Stop speaking', title: 'Stop speaking', timeoutMs: 0 });
                        this.send({ type: 'test_audio', text: text });
                        showInfo('Reading message...', { duration: 1500 });
                    }
                } catch (err) {
                    setBtnState(null);
                    console.error('Speak failed:', err);
                    showError('Failed to read message');
                }
                break;
                
            case 'regenerate':
                try {
                    // Find the user message that prompted this response
                    const messages = this.elements.conversation.querySelectorAll('.message');
                    let userMessageText = null;
                    
                    // Find the user message before this assistant message
                    for (let i = 0; i < messages.length; i++) {
                        if (messages[i] === messageEl) {
                            // Look backwards for the last user message
                            for (let j = i - 1; j >= 0; j--) {
                                if (messages[j].classList.contains('user')) {
                                    userMessageText = messages[j].querySelector('p')?.textContent;
                                    break;
                                }
                            }
                            break;
                        }
                    }
                    
                    if (userMessageText) {
                        // Remove the current assistant response
                        messageEl.remove();
                        
                        // Resend the user message
                        this.send({
                            type: 'text_message',
                            text: userMessageText,
                            attachments: []
                        });
                        showInfo('Regenerating response...', { duration: 2000 });
                    } else {
                        showError('Could not find original message');
                    }
                } catch (err) {
                    console.error('Regenerate failed:', err);
                    showError('Failed to regenerate response');
                }
                break;
                
            case 'save':
                try {
                    // Save to memory using the remember tool
                    setBtnState('is-busy', { label: 'Saving…', title: 'Saving…' });
                    this.send({
                        type: 'text_message',
                        text: `remember this important information: ${text}`,
                        attachments: []
                    });
                    // We don't have a definitive tool-result ack here; give quick optimistic feedback.
                    setBtnState('is-success', { label: 'Saved', title: 'Saved', timeoutMs: 1200 });
                    showSuccess('Saving to memory...', { duration: 2000 });
                } catch (err) {
                    setBtnState(null);
                    console.error('Save failed:', err);
                    showError('Failed to save to memory');
                }
                break;
                
            case 'edit':
                try {
                    // Make the message editable inline
                    const messageContent = messageEl.querySelector('p');
                    const actionsDiv = messageEl.querySelector('.message-actions');
                    const originalText = messageContent.textContent;
                    
                    // Hide actions during edit
                    actionsDiv.style.display = 'none';
                    
                    // Create editable textarea
                    const textarea = document.createElement('textarea');
                    textarea.className = 'message-edit-input';
                    textarea.value = originalText;
                    textarea.style.cssText = `
                        width: 100%;
                        min-height: 60px;
                        padding: 0.5rem;
                        border: 2px solid var(--accent-primary);
                        border-radius: 8px;
                        background: var(--bg-glass);
                        color: var(--text-primary);
                        font-family: inherit;
                        font-size: inherit;
                        resize: vertical;
                        outline: none;
                    `;
                    
                    // Create button container
                    const btnContainer = document.createElement('div');
                    btnContainer.style.cssText = `
                        display: flex;
                        gap: 0.5rem;
                        margin-top: 0.5rem;
                        justify-content: flex-end;
                    `;
                    
                    // Create Save and Cancel buttons
                    const saveBtn = document.createElement('button');
                    saveBtn.textContent = 'Save & Resubmit';
                    saveBtn.className = 'input-btn send-btn';
                    saveBtn.style.cssText = `
                        padding: 0.5rem 1rem;
                        border-radius: 8px;
                        width: auto;
                        height: auto;
                    `;
                    
                    const cancelBtn = document.createElement('button');
                    cancelBtn.textContent = 'Cancel';
                    cancelBtn.className = 'input-btn';
                    cancelBtn.style.cssText = `
                        padding: 0.5rem 1rem;
                        border-radius: 8px;
                        width: auto;
                        height: auto;
                    `;
                    
                    btnContainer.appendChild(cancelBtn);
                    btnContainer.appendChild(saveBtn);
                    
                    // Replace message content with editor
                    messageContent.style.display = 'none';
                    messageEl.insertBefore(textarea, actionsDiv);
                    messageEl.insertBefore(btnContainer, actionsDiv);
                    
                    // Focus textarea
                    textarea.focus();
                    textarea.setSelectionRange(textarea.value.length, textarea.value.length);
                    
                    // Cancel handler
                    cancelBtn.onclick = () => {
                        textarea.remove();
                        btnContainer.remove();
                        messageContent.style.display = '';
                        actionsDiv.style.display = '';
                    };
                    
                    // Save handler
                    saveBtn.onclick = () => {
                        const newText = textarea.value.trim();
                        if (!newText) {
                            showError('Message cannot be empty');
                            return;
                        }
                        
                        // Find and remove all messages after this one (user message + assistant responses)
                        const messages = this.elements.conversation.querySelectorAll('.message');
                        let foundCurrent = false;
                        const toRemove = [];
                        
                        for (let i = 0; i < messages.length; i++) {
                            if (messages[i] === messageEl) {
                                foundCurrent = true;
                                continue;
                            }
                            if (foundCurrent) {
                                toRemove.push(messages[i]);
                            }
                        }
                        
                        // Remove subsequent messages
                        toRemove.forEach(msg => msg.remove());
                        
                        // Update the current message with new text
                        messageContent.textContent = newText;
                        textarea.remove();
                        btnContainer.remove();
                        messageContent.style.display = '';
                        actionsDiv.style.display = '';
                        
                        // Resend the edited message
                        this.send({
                            type: 'text_message',
                            text: newText,
                            attachments: []
                        });
                        
                        showInfo('Message updated and resubmitted', { duration: 2000 });
                    };
                    
                    // Allow Enter to save (Shift+Enter for new line)
                    textarea.addEventListener('keydown', (e) => {
                        if (e.key === 'Enter' && !e.shiftKey) {
                            e.preventDefault();
                            saveBtn.click();
                        }
                        if (e.key === 'Escape') {
                            e.preventDefault();
                            cancelBtn.click();
                        }
                    });
                    
                } catch (err) {
                    console.error('Edit failed:', err);
                    showError('Failed to edit message');
                }
                break;
                
            case 'resubmit':
                try {
                    // Resend the user message as-is
                    this.send({
                        type: 'text_message',
                        text: text,
                        attachments: []
                    });
                    showInfo('Resubmitting message...', { duration: 1500 });
                } catch (err) {
                    console.error('Resubmit failed:', err);
                    showError('Failed to resubmit message');
                }
                break;
        }
    }
    
    clearConversation() {
        if (!this.elements.conversation) return;
        
        this.elements.conversation.innerHTML = `
            <div class="message system">
                <p>Conversation cleared. Click the orb to start talking.</p>
            </div>
        `;
        this.send({ type: 'clear_conversation' });
        showInfo('Conversation cleared');
    }
    
    // ========================================
    // Flyout Panel
    // ========================================
    
    toggleFlyout(type) {
        if (this.currentFlyout === type) {
            this.closeFlyout();
        } else {
            this.openFlyout(type);
        }
    }
    
    openFlyout(type) {
        this.currentFlyout = type;

        // Some flyouts want more/less horizontal space.
        // We expose the active type for CSS selectors.
        if (this.elements.flyoutContainer) {
            this.elements.flyoutContainer.dataset.flyout = type;
        }
        
        this.elements.flyoutContainer?.classList.add('open');
        this.elements.mainContent?.classList.add('flyout-open');
        
        // Enable 3-column layout for Tahoe themes when flyout opens
        this.updateThreeColumnLayout(true);
        
        document.querySelectorAll('.flyout-tab').forEach(tab => {
            tab.classList.toggle('active', tab.dataset.flyout === type);
        });
        
        const configs = {
            browser: { title: 'Browser', icon: 'browser', showUrlBar: true },
            knowledge: { title: 'Knowledge Base', icon: 'knowledge', showUrlBar: false },
            code: { title: 'Code Editor', icon: 'code', showUrlBar: false },
            terminal: { title: 'Terminal', icon: 'terminal', showUrlBar: false },
            preview: { title: 'Preview', icon: 'preview', showUrlBar: true },
            images: { title: 'Images', icon: 'preview', showUrlBar: false },
            audio: { title: 'Audio', icon: 'audio', showUrlBar: false },
            history: { title: 'Conversation History', icon: 'history', showUrlBar: false },
            music: { title: 'Music', icon: 'music', showUrlBar: false },
            calendar: { title: 'Calendar', icon: 'calendar', showUrlBar: false },
        };
        
        const config = configs[type];
        if (config) {
            if (this.elements.flyoutTitle) this.elements.flyoutTitle.textContent = config.title;
            if (this.elements.flyoutIcon) this.elements.flyoutIcon.className = `flyout-title-icon ${config.icon}`;
            if (this.elements.flyoutUrlBar) this.elements.flyoutUrlBar.style.display = config.showUrlBar ? 'flex' : 'none';
        }
        
        // Some flyout renderers can accidentally detach the tab strip.
        // Re-attach it defensively to its intended location.
        this.ensureFlyoutTabsMounted();

        this.setFlyoutContent(type);
    }

    ensureFlyoutTabsMounted() {
        const tabs = document.getElementById('flyoutTabs');
        if (!tabs) return;

        // Update cached ref if needed.
        if (!this.elements.flyoutTabs) {
            this.elements.flyoutTabs = tabs;
        }

        // Intended structure in index.html: #mainContent contains #flyoutContainer and #flyoutTabs as siblings.
        // Never move tabs into the flyout header; doing so makes them disappear when the flyout closes.
        const main = this.elements.mainContent || document.getElementById('mainContent');
        if (!main) return;

        const container = this.elements.flyoutContainer || document.getElementById('flyoutContainer');
        if (tabs.parentElement !== main) {
            if (container && container.parentElement === main) {
                // Keep ordering: place tabs right after the flyout container.
                main.insertBefore(tabs, container.nextSibling);
            } else {
                main.appendChild(tabs);
            }
        }
    }
    
    closeFlyout() {
        this.currentFlyout = null;
        if (this.elements.flyoutContainer) {
            delete this.elements.flyoutContainer.dataset.flyout;
        }
        this.elements.flyoutContainer?.classList.remove('open');
        this.elements.mainContent?.classList.remove('flyout-open');
        
        // Disable 3-column layout when flyout closes
        this.updateThreeColumnLayout(false);

        // Defensive: some flyout implementations (notably Preview/iframe-based)
        // can disturb the flyout header DOM. Closing should never remove the
        // tab strip, so make sure it's mounted before we leave.
        this.ensureFlyoutTabsMounted();
        
        document.querySelectorAll('.flyout-tab').forEach(tab => {
            tab.classList.remove('active');
        });

        // The calendar flyout shell is intentionally kept mounted to preserve
        // controls/state between switches. Ensure it can't visually bleed into
        // other flyouts after closing.
        const calendarShell = document.getElementById('flyoutCalendar');
        if (calendarShell) calendarShell.style.display = 'none';
    }
    
    /**
     * Toggle 3-column layout for Tahoe themes.
     * When enabled: sidebar | main | flyout
     * @param {boolean} enable - Whether to enable or disable 3-column layout
     */
    updateThreeColumnLayout(enable) {
        const theme = document.documentElement.dataset.theme || '';
        const isTahoe = theme.startsWith('tahoe');
        const appContainer = document.getElementById('appContainer');
        const sidebar = document.getElementById('historySidebar');
        
        if (!appContainer) return;
        
        // Only enable 3-column layout for Tahoe themes on wider screens
        const isWideEnough = window.innerWidth >= 1200;
        const shouldEnable = enable && isTahoe && isWideEnough;
        
        if (shouldEnable) {
            appContainer.classList.add('three-column-layout');
            if (sidebar) sidebar.style.display = 'flex';
        } else {
            appContainer.classList.remove('three-column-layout');
            if (sidebar) sidebar.style.display = 'none';
        }
    }
    
    setFlyoutContent(type) {
        const content = this.elements.flyoutContent;
        if (!content) return;

        // Reset flyout content so switching tabs always feels fresh and doesn't leave
        // stale plugin/iframe DOM hanging around.
        // IMPORTANT: Do not wipe out the static history/music panel markup from index.html.
        // Instead, remove only dynamic flyout content (iframes, calendar/audio, etc.).
        // Otherwise we fall back to a minimal shell and the Music flyout looks "empty".
        for (const node of Array.from(content.children)) {
            // Keep static panels (history/music) and the dynamic calendar shell.
            // Calendar controls live inside #flyoutCalendar; if we remove it while
            // switching flyouts and something prevents a full rerender, the calendar
            // appears "missing buttons".
            if (node && (node.id === 'historyPanel' || node.id === 'musicPanel' || node.id === 'flyoutCalendar')) {
                continue;
            }
            node.remove();
        }

        // Some panels (history/music) are static markup in index.html.
        // If another flyout type previously replaced the flyoutContent innerHTML,
        // those static nodes may have been removed from the DOM.
        this.ensureStaticFlyoutPanelsMounted();
        
    // Hide history/music panels by default (they live as static markup).
    const historyPanel = document.getElementById('historyPanel');
    if (historyPanel) historyPanel.style.display = 'none';

    const musicPanel = document.getElementById('musicPanel');
    musicPanel?.classList.add('hidden');

    // Clear any leftover inline display styles from other flyouts.
    if (musicPanel && musicPanel.style) musicPanel.style.display = '';

    // Calendar shell is kept mounted; hide it unless we're actively viewing it.
    const calendarShell = document.getElementById('flyoutCalendar');
    if (calendarShell) calendarShell.style.display = (type === 'calendar') ? 'block' : 'none';
        
    // No iframe by default (we fully rebuild dynamic content per flyout)
        
        switch (type) {
            case 'browser':
            case 'preview':
                {
                    const iframe = document.createElement('iframe');
                    iframe.className = 'flyout-browser';
                    iframe.id = 'flyoutBrowser';
                    iframe.src = 'about:blank';
                    content.appendChild(iframe);
                }
                break;
            case 'comfy':
                // Simple launch-ready integration: show ComfyUI in an iframe.
                // We assume the server exposes it locally (or via a reverse proxy route).
                {
                    const iframe = document.createElement('iframe');
                    iframe.className = 'flyout-browser';
                    iframe.id = 'flyoutComfy';
                    iframe.src = '/comfyui';
                    iframe.title = 'ComfyUI';
                    content.appendChild(iframe);
                }
                break;
            case 'knowledge':
                {
                    const iframe = document.createElement('iframe');
                    iframe.className = 'flyout-browser';
                    iframe.id = 'flyoutKnowledge';
                    iframe.src = '/static/knowledge.html';
                    content.appendChild(iframe);
                }
                break;
            case 'code':
                {
                    const wrapper = document.createElement('div');
                    wrapper.className = 'flyout-code';
                    wrapper.id = 'flyoutCode';
                    wrapper.innerHTML = `
                        <div><span class="line-number">1</span><span style="color:#89b4fa">// Code editor ready</span></div>
                        <div><span class="line-number">2</span><span style="color:#cdd6f4">// AI-generated code will appear here</span></div>
                    `;
                    content.appendChild(wrapper);
                }
                break;
            case 'terminal':
                {
                    const wrapper = document.createElement('div');
                    wrapper.className = 'flyout-terminal';
                    wrapper.id = 'flyoutTerminal';
                    wrapper.innerHTML = `
                        <div><span class="prompt">$</span> <span class="output">Terminal ready...</span></div>
                    `;
                    content.appendChild(wrapper);
                }
                break;
            case 'history':
                // Use the existing history panel from HTML
                if (historyPanel) {
                    historyPanel.style.display = 'block';
                    this.renderHistoryPanel();
                }
                break;

            case 'music': {
                // Use static markup from index.html (library + queue); logic lives in frontend/static/music.js
                musicPanel?.classList.remove('hidden');

                // Ensure Playwright-visible: some layouts only toggle the `.hidden` class.
                if (musicPanel) musicPanel.style.display = 'block';

                // Re-render the music panel UI from localStorage each time we open it.
                // This ensures state persists across flyout switches.
                if (typeof window.initLocalLibraryQueue === 'function') {
                    window.initLocalLibraryQueue();
                }

                // If the static markup ever went missing and we fell back to a minimal
                // shell, the Music flyout looks "empty" (now-playing only). A full page
                // reload restores the original index.html markup.
                // If we ever hit the fallback shell, we keep the app usable (music.js can still bind),
                // but we don't auto-reload here because it can interrupt tests and user flows.
                // (The underlying issue is the static markup being removed; a hard reload restores it.)
                break;
            }

            case 'audio':
                this.renderAudioFlyout();
                break;

            case 'calendar':
                // If calendar is already mounted (e.g., user is switching away/back),
                // don't rebuild it unless necessary.
                if (!document.getElementById('flyoutCalendar')) {
                    this.renderCalendarFlyout();
                    const calendarShell = document.getElementById('flyoutCalendar');
                    if (calendarShell) calendarShell.style.display = 'block';
                } else {
                    // Re-cache elements in case something else moved nodes around.
                    this.elements.calendarList = document.getElementById('calendarList');
                    this.elements.calendarFilterStart = document.getElementById('calendarFilterStart');
                    this.elements.calendarFilterEnd = document.getElementById('calendarFilterEnd');
                    this.elements.calendarRefreshBtn = document.getElementById('calendarRefreshBtn');
                    this.elements.calendarNewType = document.getElementById('calendarNewType');
                    this.elements.calendarNewTitle = document.getElementById('calendarNewTitle');
                    this.elements.calendarNewWhen = document.getElementById('calendarNewWhen');
                    this.elements.calendarNewSaveBtn = document.getElementById('calendarNewSaveBtn');
                    this.elements.calendarMonthTitle = document.getElementById('calendarMonthTitle');
                    this.elements.calendarMonthGrid = document.getElementById('calendarMonthGrid');
                    this.elements.calendarMonthPrev = document.getElementById('calendarMonthPrev');
                    this.elements.calendarMonthNext = document.getElementById('calendarMonthNext');
                    this.elements.calendarMonthToday = document.getElementById('calendarMonthToday');
                }
                break;

            case 'images':
                this.renderImagesFlyout();
                break;
        }
    }

    _getAuthToken() {
        try {
            const primaryKey = 'dominoAuthToken';
            const legacyKey = 'felixAuthToken';

            const primary = localStorage.getItem(primaryKey);
            const legacy = localStorage.getItem(legacyKey);

            // One-way migration: if we only have the legacy token, copy it forward.
            if (!primary && legacy) {
                try { localStorage.setItem(primaryKey, legacy); } catch {}
            }

            return primary || legacy || localStorage.getItem('access_token');
        } catch {
            return null;
        }
    }

    async _authedFetch(url, options = {}) {
        const headers = new Headers(options.headers || undefined);
        const token = this._getAuthToken();
        if (token && !headers.has('Authorization')) {
            headers.set('Authorization', `Bearer ${token}`);
        }
        return fetch(url, {
            credentials: 'include',
            ...options,
            headers,
        });
    }

    renderImagesFlyout() {
        const content = this.elements.flyoutContent;
        if (!content) return;

        const wrapper = document.createElement('div');
        wrapper.id = 'imagesPanel';
        wrapper.className = 'images-panel';
        wrapper.innerHTML = `
            <div class="images-toolbar">
                <button class="btn btn-secondary" id="imagesRefreshBtn">Refresh</button>
            </div>
            <div class="images-list" id="imagesList"></div>
        `;
        content.appendChild(wrapper);

        const refreshBtn = document.getElementById('imagesRefreshBtn');
        refreshBtn?.addEventListener('click', () => this.refreshImagesFlyout());

        this.refreshImagesFlyout();
    }

    async refreshImagesFlyout() {
        const listEl = document.getElementById('imagesList');
        if (!listEl) return;

        listEl.innerHTML = `<div class="images-empty">Loading…</div>`;

        try {
            const res = await this._authedFetch('/api/images?limit=50');
            if (!res.ok) {
                listEl.innerHTML = `<div class="images-empty">Failed to load images</div>`;
                return;
            }
            const data = await res.json();
            const images = Array.isArray(data?.images) ? data.images : [];
            this._renderImagesList(listEl, images);
        } catch (e) {
            console.error('Failed to load images', e);
            listEl.innerHTML = `<div class="images-empty">Failed to load images</div>`;
        }
    }

    _renderImagesList(listEl, images) {
        listEl.innerHTML = '';
        if (!images.length) {
            listEl.innerHTML = `<div class="images-empty">No images found</div>`;
            return;
        }

        for (const img of images) {
            const relPath = typeof img?.path === 'string' ? img.path : '';
            const filename = typeof img?.filename === 'string' ? img.filename : relPath;
            if (!relPath) continue;

            const row = document.createElement('div');
            row.className = 'images-entry';
            row.dataset.imagePath = relPath;

            const title = document.createElement('div');
            title.className = 'images-title';
            title.textContent = filename;

            const actions = document.createElement('div');
            actions.className = 'images-actions';
            actions.innerHTML = `
                <button class="btn btn-secondary btn-small" data-action="rename">Rename</button>
                <button class="btn btn-secondary btn-small" data-action="delete">Delete</button>
            `;

            row.appendChild(title);
            row.appendChild(actions);
            listEl.appendChild(row);

            actions.querySelector('button[data-action="rename"]')?.addEventListener('click', async () => {
                const currentPath = row.dataset.imagePath;
                if (!currentPath) return;
                const newName = prompt('Rename image to:', filename);
                if (!newName) return;

                try {
                    const resp = await this._authedFetch('/api/images/rename', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path: currentPath, new_name: newName }),
                    });
                    if (!resp.ok) {
                        console.warn('Rename failed', await resp.text().catch(() => ''));
                    }
                } catch (e) {
                    console.error('Rename failed', e);
                }

                await this.refreshImagesFlyout();
            });

            actions.querySelector('button[data-action="delete"]')?.addEventListener('click', async () => {
                const currentPath = row.dataset.imagePath;
                if (!currentPath) return;
                const ok = confirm('Delete this image?');
                if (!ok) return;

                try {
                    const resp = await this._authedFetch('/api/images/delete', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path: currentPath }),
                    });
                    if (!resp.ok) {
                        console.warn('Delete failed', await resp.text().catch(() => ''));
                    }
                } catch (e) {
                    console.error('Delete failed', e);
                }

                await this.refreshImagesFlyout();
            });
        }
    }

    ensureStaticFlyoutPanelsMounted() {
        const content = this.elements.flyoutContent;
        if (!content) return;

        // If the history/music panels are missing (because other flyouts use innerHTML
        // replacement), recreate minimal shells so the UI remains functional.
        // Note: in normal operation they exist in index.html; this is a safety net.
        // Prefer moving existing nodes back into #flyoutContent (they may have been
        // removed if we replaced innerHTML earlier).
        const existingHistory = document.getElementById('historyPanel');
        if (existingHistory && existingHistory.parentElement !== content) {
            content.appendChild(existingHistory);
        }

        const existingMusic = document.getElementById('musicPanel');
        if (existingMusic && existingMusic.parentElement !== content) {
            content.appendChild(existingMusic);
        }

        // Last resort: create minimal shells.
        if (!document.getElementById('historyPanel')) {
            const historyPanel = document.createElement('div');
            historyPanel.id = 'historyPanel';
            historyPanel.className = 'history-panel';
            historyPanel.style.display = 'none';
            content.appendChild(historyPanel);
        }

        if (!document.getElementById('musicPanel')) {
            const musicPanel = document.createElement('div');
            musicPanel.id = 'musicPanel';
            musicPanel.className = 'music-panel hidden';
            musicPanel.dataset.fallback = '1';
            // Minimal functional shell (used only if static markup was removed).
            // Keep IDs consistent so music.js can still bind.
            musicPanel.innerHTML = `
                <div class="music-panel-inner">
                    <div class="music-nowplaying">
                        <div class="music-nowplaying-title" id="musicNowPlayingTitle">Not Playing</div>
                        <div class="music-nowplaying-meta"><span id="musicNowPlayingMeta">—</span></div>
                        <div class="music-nowplaying-controls">
                            <button id="musicQueuePrev" title="Previous">Prev</button>
                            <button id="musicQueuePlayPause" title="Play / Pause">Play</button>
                            <button id="musicQueueNext" title="Next">Next</button>
                        </div>
                    </div>
                    <div class="music-list" id="musicLibraryList"></div>
                    <div class="music-list" id="musicQueueList"></div>
                    <div class="music-list" id="musicPlaylistList"></div>
                    <input type="file" id="musicFileInput" accept="audio/*" multiple hidden>
                </div>
            `;
            content.appendChild(musicPanel);
        }
    }

    // ========================================
    // Music Flyout
    // ========================================

    // Music flyout is now a static panel in index.html.
    // Playback and persistence are handled in frontend/static/music.js.

    // ========================================
    // Calendar Flyout
    // ========================================

    renderCalendarFlyout() {
        const content = this.elements.flyoutContent;
        if (!content) return;

        // Build DOM without replacing the entire flyoutContent innerHTML.
        // This prevents static panels (music/history) from being accidentally removed,
        // which can cause intermittent missing toolbars/buttons depending on tab order.
        const wrapper = document.createElement('div');
        wrapper.className = 'flyout-calendar';
        wrapper.id = 'flyoutCalendar';
        wrapper.innerHTML = `
            <div class="calendar-hero">
                <div class="calendar-hero-main">
                    <p class="eyebrow">Schedule</p>
                    <h2 class="calendar-hero-title">Keep the week tight</h2>
                    <p class="calendar-hero-copy">Choose a window, see conflicts, and drop reminders without leaving the flow.</p>
                    <div class="calendar-hero-filters">
                        <div class="setting inline tight">
                            <label for="calendarFilterStart">From</label>
                            <input type="datetime-local" id="calendarFilterStart">
                        </div>
                        <div class="setting inline tight">
                            <label for="calendarFilterEnd">To</label>
                            <input type="datetime-local" id="calendarFilterEnd">
                        </div>
                        <button class="btn btn-secondary" id="calendarRefreshBtn">Refresh</button>
                    </div>
                </div>
                <div class="calendar-hero-stats">
                    <div class="calendar-stat">
                        <span class="label">View</span>
                        <span class="value">Month focus</span>
                        <span class="hint">Navigate or jump to Today</span>
                    </div>
                    <div class="calendar-stat">
                        <span class="label">Time</span>
                        <span class="value">Local time</span>
                        <span class="hint">Matches your browser clock</span>
                    </div>
                </div>
            </div>

            <div class="flyout-calendar-split calendar-balanced">
                <div class="flyout-calendar-panel calendar-month-card">
                    <div class="calendar-month" id="calendarMonth">
                        <div class="calendar-month-header">
                            <div class="calendar-month-title-block">
                                <p class="eyebrow"><span id="calendarViewLabel">Month</span></p>
                                <div class="calendar-month-title" id="calendarMonthTitle">Month</div>
                            </div>
                            <div class="calendar-month-actions">
                                <button class="btn btn-secondary btn-small" id="calendarViewToggle" title="Toggle week/month view">Week</button>
                                <button class="btn btn-secondary btn-small" id="calendarMonthPrev" title="Previous">‹</button>
                                <button class="btn btn-secondary btn-small" id="calendarMonthToday" title="Today">Today</button>
                                <button class="btn btn-secondary btn-small" id="calendarMonthNext" title="Next">›</button>
                            </div>
                        </div>
                        <div class="calendar-month-grid" id="calendarMonthGrid" role="grid" aria-label="Calendar view"></div>
                        <div class="calendar-legend">
                            <span class="legend-dot today"></span> Today
                            <span class="legend-dot selected"></span> Selected
                        </div>
                    </div>

                    <div class="calendar-panel-heading">
                        <div>
                            <p class="eyebrow">Agenda</p>
                            <h3 class="calendar-agenda-title">Upcoming</h3>
                        </div>
                    </div>
                    <div class="calendar-list" id="calendarList"></div>
                </div>

                <div class="flyout-calendar-panel calendar-agenda-card">
                    <div class="calendar-quickadd">
                        <div class="calendar-quickadd-header">
                            <p class="eyebrow">Quick add</p>
                            <span class="microcopy">Save to your local calendar store</span>
                        </div>
                        <div class="calendar-quickadd-grid">
                            <div class="setting">
                                <label for="calendarNewType">Type</label>
                                <select id="calendarNewType">
                                    <option value="appointment">Appointment</option>
                                    <option value="reminder">Reminder</option>
                                    <option value="note">Note</option>
                                </select>
                            </div>
                            <div class="setting">
                                <label for="calendarNewTitle">Title</label>
                                <input type="text" id="calendarNewTitle" placeholder="e.g., Demo review">
                            </div>
                            <div class="setting">
                                <label for="calendarNewWhen">When (optional)</label>
                                <input type="datetime-local" id="calendarNewWhen">
                                <p class="setting-hint">Leave blank for notes. For reminders/appointments, pick a start time.</p>
                            </div>
                            <div class="setting quickadd-action">
                                <button class="btn btn-primary" id="calendarNewSaveBtn">Add to list</button>
                            </div>
                        </div>
                    </div>
                </div>
            </div>
        `;
        content.appendChild(wrapper);

        // Re-cache dynamic elements
        this.elements.calendarList = document.getElementById('calendarList');
        this.elements.calendarFilterStart = document.getElementById('calendarFilterStart');
        this.elements.calendarFilterEnd = document.getElementById('calendarFilterEnd');
        this.elements.calendarRefreshBtn = document.getElementById('calendarRefreshBtn');
        this.elements.calendarNewType = document.getElementById('calendarNewType');
        this.elements.calendarNewTitle = document.getElementById('calendarNewTitle');
        this.elements.calendarNewWhen = document.getElementById('calendarNewWhen');
        this.elements.calendarNewSaveBtn = document.getElementById('calendarNewSaveBtn');

        // Month view elements
        this.elements.calendarMonthTitle = document.getElementById('calendarMonthTitle');
        this.elements.calendarMonthGrid = document.getElementById('calendarMonthGrid');
        this.elements.calendarMonthPrev = document.getElementById('calendarMonthPrev');
        this.elements.calendarMonthNext = document.getElementById('calendarMonthNext');
        this.elements.calendarMonthToday = document.getElementById('calendarMonthToday');
        this.elements.calendarViewToggle = document.getElementById('calendarViewToggle');
        this.elements.calendarViewLabel = document.getElementById('calendarViewLabel');

        // Calendar view state
        this.calendarSelectedDay = null; // YYYY-MM-DD
        this.calendarViewMode = 'month'; // 'month' or 'week'
        const now = new Date();
        this.calendarMonthCursor = new Date(now.getFullYear(), now.getMonth(), 1);
        this.calendarWeekCursor = this._getWeekStart(now);

        // Default range: today through 30 days out so "Upcoming" is populated without a day click
        const defaultStart = this._startOfDayLocal(now);
        const defaultEnd = this._endOfDayLocal(new Date(defaultStart.getTime() + 30 * 24 * 60 * 60 * 1000));
        if (this.elements.calendarFilterStart && !this.elements.calendarFilterStart.value) {
            this.elements.calendarFilterStart.value = this._formatForDatetimeLocal(defaultStart);
        }
        if (this.elements.calendarFilterEnd && !this.elements.calendarFilterEnd.value) {
            this.elements.calendarFilterEnd.value = this._formatForDatetimeLocal(defaultEnd);
        }

        this.elements.calendarRefreshBtn?.addEventListener('click', () => this.refreshCalendar());
        this.elements.calendarNewSaveBtn?.addEventListener('click', () => this.createCalendarFromQuickAdd());

        // View toggle
        this.elements.calendarViewToggle?.addEventListener('click', () => {
            this.calendarViewMode = this.calendarViewMode === 'month' ? 'week' : 'month';
            this._updateCalendarViewUI();
            this.renderCalendarView();
        });

        this.elements.calendarMonthPrev?.addEventListener('click', () => {
            if (this.calendarViewMode === 'week') {
                this.calendarWeekCursor = new Date(this.calendarWeekCursor.getTime() - 7 * 24 * 60 * 60 * 1000);
            } else {
                const d = this.calendarMonthCursor;
                this.calendarMonthCursor = new Date(d.getFullYear(), d.getMonth() - 1, 1);
            }
            this.renderCalendarView();
        });
        this.elements.calendarMonthNext?.addEventListener('click', () => {
            if (this.calendarViewMode === 'week') {
                this.calendarWeekCursor = new Date(this.calendarWeekCursor.getTime() + 7 * 24 * 60 * 60 * 1000);
            } else {
                const d = this.calendarMonthCursor;
                this.calendarMonthCursor = new Date(d.getFullYear(), d.getMonth() + 1, 1);
            }
            this.renderCalendarView();
        });
        this.elements.calendarMonthToday?.addEventListener('click', () => {
            const t = new Date();
            this.calendarMonthCursor = new Date(t.getFullYear(), t.getMonth(), 1);
            this.calendarWeekCursor = this._getWeekStart(t);
            this.calendarSelectedDay = this._formatYmd(t);
            this._applyDaySelectionToFilters();
            this.renderCalendarView();
            this.renderCalendarList();
        });

        this._updateCalendarViewUI();
        this.renderCalendarView();

        // Initial load
        this.refreshCalendar();
    }

    _getWeekStart(date) {
        const d = new Date(date);
        const day = d.getDay();
        d.setDate(d.getDate() - day);
        d.setHours(0, 0, 0, 0);
        return d;
    }

    _updateCalendarViewUI() {
        const toggle = this.elements.calendarViewToggle;
        const label = this.elements.calendarViewLabel;
        if (this.calendarViewMode === 'week') {
            if (toggle) toggle.textContent = 'Month';
            if (label) label.textContent = 'Week';
        } else {
            if (toggle) toggle.textContent = 'Week';
            if (label) label.textContent = 'Month';
        }
    }

    renderCalendarView() {
        if (this.calendarViewMode === 'week') {
            this.renderCalendarWeek();
        } else {
            this.renderCalendarMonth();
        }
    }

    renderCalendarWeek() {
        const grid = this.elements.calendarMonthGrid;
        const titleEl = this.elements.calendarMonthTitle;
        if (!grid || !titleEl) return;

        const weekStart = this.calendarWeekCursor;
        const weekEnd = new Date(weekStart.getTime() + 6 * 24 * 60 * 60 * 1000);
        
        const startStr = weekStart.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
        const endStr = weekEnd.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
        titleEl.textContent = `${startStr} - ${endStr}`;

        const todayYmd = this._formatYmd(new Date());
        const selected = this.calendarSelectedDay;

        const weekday = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
            .map(d => `<div class="calendar-month-weekday" role="columnheader">${d}</div>`)
            .join('');

        const cells = [];
        for (let i = 0; i < 7; i++) {
            const d = new Date(weekStart.getFullYear(), weekStart.getMonth(), weekStart.getDate() + i);
            const ymd = this._formatYmd(d);
            const isToday = ymd === todayYmd;
            const isSelected = selected && ymd === selected;

            const cls = [
                'calendar-month-day',
                'in-month',
                'week-view-day',
                isToday ? 'is-today' : '',
                isSelected ? 'is-selected' : '',
            ].filter(Boolean).join(' ');

            cells.push(
                `<button type="button" class="${cls}" data-ymd="${ymd}" role="gridcell" aria-label="${d.toDateString()}">${d.getDate()}</button>`
            );
        }

        grid.innerHTML = `${weekday}${cells.join('')}`;
        grid.classList.add('week-view');

        grid.querySelectorAll('button.calendar-month-day').forEach(btn => {
            btn.addEventListener('click', () => {
                const ymd = btn.getAttribute('data-ymd');
                if (!ymd) return;
                this.calendarSelectedDay = ymd;
                this._applyDaySelectionToFilters();
                this.renderCalendarWeek();
                this.refreshCalendar();
            });
        });
    }

    _formatYmd(d) {
        const yyyy = d.getFullYear();
        const mm = String(d.getMonth() + 1).padStart(2, '0');
        const dd = String(d.getDate()).padStart(2, '0');
        return `${yyyy}-${mm}-${dd}`;
    }

    _formatForDatetimeLocal(dt) {
        const pad = (n) => String(n).padStart(2, '0');
        return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    }

    _startOfDayLocal(d) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 0, 0, 0, 0);
    }

    _endOfDayLocal(d) {
        return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 23, 59, 59, 999);
    }

    _applyDaySelectionToFilters() {
        if (!this.calendarSelectedDay) return;
        // Keep filters as datetime-local strings.
        const localDay = new Date(`${this.calendarSelectedDay}T00:00:00`);
        const start = this._startOfDayLocal(localDay);
        const end = this._endOfDayLocal(localDay);

        if (this.elements.calendarFilterStart) this.elements.calendarFilterStart.value = this._formatForDatetimeLocal(start);
        if (this.elements.calendarFilterEnd) this.elements.calendarFilterEnd.value = this._formatForDatetimeLocal(end);

        // Prefill quick add date (we leave time empty so user can choose)
        if (this.elements.calendarNewWhen && !this.elements.calendarNewWhen.value) {
            const noon = new Date(`${this.calendarSelectedDay}T12:00:00`);
            this.elements.calendarNewWhen.value = this._formatForDatetimeLocal(noon);
        }
    }

    renderCalendarMonth() {
        const grid = this.elements.calendarMonthGrid;
        const titleEl = this.elements.calendarMonthTitle;
        if (!grid || !titleEl) return;

        const cursor = this.calendarMonthCursor || new Date();
        const year = cursor.getFullYear();
        const month = cursor.getMonth();

        const monthLabel = cursor.toLocaleString(undefined, { month: 'long', year: 'numeric' });
        titleEl.textContent = monthLabel;

        const first = new Date(year, month, 1);
        const firstDow = first.getDay(); // Sun=0
        const gridStart = new Date(year, month, 1 - firstDow);

        const todayYmd = this._formatYmd(new Date());
        const selected = this.calendarSelectedDay;

        const weekday = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
            .map(d => `<div class="calendar-month-weekday" role="columnheader">${d}</div>`)
            .join('');

        const cells = [];
        for (let i = 0; i < 42; i++) {
            const d = new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + i);
            const ymd = this._formatYmd(d);
            const inMonth = d.getMonth() === month;
            const isToday = ymd === todayYmd;
            const isSelected = selected && ymd === selected;

            const cls = [
                'calendar-month-day',
                inMonth ? 'in-month' : 'out-month',
                isToday ? 'is-today' : '',
                isSelected ? 'is-selected' : '',
            ].filter(Boolean).join(' ');

            cells.push(
                `<button type="button" class="${cls}" data-ymd="${ymd}" role="gridcell" aria-label="${d.toDateString()}">${d.getDate()}</button>`
            );
        }

        grid.innerHTML = `${weekday}${cells.join('')}`;

        grid.querySelectorAll('button.calendar-month-day').forEach(btn => {
            btn.addEventListener('click', () => {
                const ymd = btn.getAttribute('data-ymd');
                if (!ymd) return;
                this.calendarSelectedDay = ymd;
                this._applyDaySelectionToFilters();
                this.renderCalendarMonth();
                // Optionally refresh from server only when day changes.
                this.refreshCalendar();
            });
        });
    }

    _toIsoFromDatetimeLocal(value) {
        if (!value) return null;
        // datetime-local is local time; convert to ISO.
        const d = new Date(value);
        if (Number.isNaN(d.getTime())) return null;
        return d.toISOString();
    }

    _formatCalendarTime(iso) {
        if (!iso) return '';
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return iso;
        return d.toLocaleString();
    }

    async refreshCalendar() {
        try {
            const startIso = this._toIsoFromDatetimeLocal(this.elements.calendarFilterStart?.value);
            const endIso = this._toIsoFromDatetimeLocal(this.elements.calendarFilterEnd?.value);

            const url = new URL('/api/calendar', window.location.origin);
            if (startIso) url.searchParams.set('start', startIso);
            if (endIso) url.searchParams.set('end', endIso);

            const resp = await fetch(url.toString(), { credentials: 'include' });
            if (!resp.ok) {
                if (resp.status === 401) {
                    showError('Calendar requires login');
                    return;
                }
                throw new Error(`Calendar request failed: ${resp.status}`);
            }
            const body = await resp.json();
            this.calendarItems = body.items || [];
            this.renderCalendarList();
        } catch (e) {
            console.error('calendar_refresh_failed', e);
            showError('Failed to load calendar');
        }
    }

    renderCalendarList() {
        const el = this.elements.calendarList;
        if (!el) return;

        let items = Array.isArray(this.calendarItems) ? this.calendarItems : [];

        // If a day is selected, filter client-side as a fast UX layer even if the server
        // returns a broader range.
        if (this.calendarSelectedDay) {
            const start = new Date(`${this.calendarSelectedDay}T00:00:00`);
            const end = new Date(`${this.calendarSelectedDay}T23:59:59.999`);
            items = items.filter(it => {
                const when = it.start_at || it.remind_at || it.updated_at || it.created_at;
                if (!when) return false;
                const d = new Date(when);
                if (Number.isNaN(d.getTime())) return false;
                return d >= start && d <= end;
            });
        }
        if (items.length === 0) {
            el.innerHTML = `<div class="calendar-empty">No items yet.</div>`;
            return;
        }

        // Sort by start_at if present, otherwise updated_at / created_at
        const sorted = [...items].sort((a, b) => {
            const ak = a.start_at || a.remind_at || a.updated_at || a.created_at || '';
            const bk = b.start_at || b.remind_at || b.updated_at || b.created_at || '';
            return String(ak).localeCompare(String(bk));
        });

        el.innerHTML = sorted.map(item => {
            const when = item.start_at || item.remind_at || '';
            const whenLabel = when ? this._formatCalendarTime(when) : '';
            const type = escapeHtml(item.type || 'item');
            const title = escapeHtml(item.title || '(untitled)');
            const itemId = escapeHtml(item.id || '');

            return `
                <div class="calendar-item" data-id="${itemId}">
                    <div class="calendar-item-main">
                        <div class="calendar-item-title">
                            <span class="calendar-pill">${type}</span>
                            <span>${title}</span>
                        </div>
                        ${whenLabel ? `<div class="calendar-item-when">${escapeHtml(whenLabel)}</div>` : ''}
                    </div>
                    <div class="calendar-item-actions">
                        <button class="btn btn-secondary btn-small" data-action="delete" data-id="${itemId}">Delete</button>
                    </div>
                </div>
            `;
        }).join('');

        el.querySelectorAll('button[data-action="delete"]').forEach(btn => {
            btn.addEventListener('click', async () => {
                const id = btn.getAttribute('data-id');
                if (!id) return;
                await this.deleteCalendarItem(id);
            });
        });
    }

    async createCalendarFromQuickAdd() {
        const type = this.elements.calendarNewType?.value || 'appointment';
        const title = (this.elements.calendarNewTitle?.value || '').trim();
        const whenIso = this._toIsoFromDatetimeLocal(this.elements.calendarNewWhen?.value);

        if (!title) {
            showError('Title is required');
            return;
        }

        const payload = { type, title };
        if (whenIso) {
            payload.start_at = whenIso;
            // default duration: 30 min for appointments, otherwise exact moment
            if (type === 'appointment') {
                payload.end_at = new Date(new Date(whenIso).getTime() + 30 * 60 * 1000).toISOString();
            }
            if (type === 'reminder') {
                payload.remind_at = whenIso;
            }
        }

        try {
            const resp = await fetch('/api/calendar', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify(payload),
            });
            if (!resp.ok) {
                if (resp.status === 401) {
                    showError('Calendar requires login');
                    return;
                }
                throw new Error(`Create failed: ${resp.status}`);
            }

            // Reset inputs
            if (this.elements.calendarNewTitle) this.elements.calendarNewTitle.value = '';
            if (this.elements.calendarNewWhen) this.elements.calendarNewWhen.value = '';

            showSuccess('Added to calendar');
            await this.refreshCalendar();
        } catch (e) {
            console.error('calendar_create_failed', e);
            showError('Failed to create calendar item');
        }
    }

    async deleteCalendarItem(id) {
        try {
            const resp = await fetch(`/api/calendar/${encodeURIComponent(id)}`, {
                method: 'DELETE',
                credentials: 'include',
            });
            if (!resp.ok) {
                if (resp.status === 401) {
                    showError('Calendar requires login');
                    return;
                }
                throw new Error(`Delete failed: ${resp.status}`);
            }
            showInfo('Deleted');
            await this.refreshCalendar();
        } catch (e) {
            console.error('calendar_delete_failed', e);
            showError('Failed to delete item');
        }
    }

    renderAudioFlyout() {
        const content = this.elements.flyoutContent;
        if (!content) return;

        const wrapper = document.createElement('div');
        wrapper.className = 'flyout-audio';
        wrapper.id = 'flyoutAudio';
        wrapper.innerHTML = `
                <div class="flyout-hero">
                    <div class="flyout-hero-text">
                        <p class="eyebrow">Audio control</p>
                        <h2>Shape how Felix sounds</h2>
                        <p class="microcopy">Tune playback, choose a voice, and set how quickly Felix yields the mic.</p>
                    </div>
                    <div class="flyout-hero-badges">
                        <span class="pill soft">Real-time</span>
                        <span class="pill soft">Low-latency</span>
                        <span class="pill soft">Voice-aware</span>
                    </div>
                </div>

                <div class="flyout-grid audio-grid">
                    <div class="flyout-section voice-block voice-main">
                        <div class="flyout-section-header">
                            <h3>Voice</h3>
                            <div class="pill" id="flyoutVoiceStatus">Loading...</div>
                        </div>

                        <div class="setting voice-row">
                            <label for="flyoutVoiceSelect">Voice</label>
                            <div class="voice-select-stack">
                                <select id="flyoutVoiceSelect"></select>
                                <div class="voice-actions">
                                    <button class="ghost-button" id="flyoutVoiceRefreshBtn" title="Refresh voices">↻</button>
                                    <button class="ghost-button" id="flyoutVoicePeekBtn" title="Show details">?</button>
                                </div>
                            </div>
                            <p class="setting-hint" id="flyoutVoiceMeta">—</p>
                        </div>

                        <div class="setting">
                            <label for="flyoutTtsEngineSelect">TTS Engine</label>
                            <select id="flyoutTtsEngineSelect">
                                <option value="piper">Piper (local)</option>
                                <option value="clone">Clone (XTTS)</option>
                            </select>
                            <p class="setting-hint">Clone requires optional server dependencies and a reference .wav below.</p>
                        </div>

                        <div class="setting" id="flyoutCloneSpeakerWavRow">
                            <label for="flyoutCloneSpeakerWavInput">Clone speaker WAV</label>
                            <input type="file" id="flyoutCloneSpeakerWavInput" accept=".wav,audio/wav,audio/x-wav">
                            <p class="setting-hint" id="flyoutCloneSpeakerWavStatus">Upload a .wav reference (required for Clone)</p>
                        </div>

                        <div class="setting">
                            <label class="flyout-checkbox">
                                <input type="checkbox" id="flyoutEmitEmotionTags">
                                Enable emotion tags (LLM)
                            </label>
                            <p class="setting-hint">Felix will prefix speech with an emotion tag like [HAPPY] or [NEUTRAL].</p>
                        </div>
                    </div>

                    <div class="flyout-section playback-card">
                        <div class="flyout-section-header">
                            <h3>Playback</h3>
                            <span class="pill muted">Quick tune</span>
                        </div>

                        <div class="setting">
                            <label for="flyoutVolumeSlider">
                                <span>Speaker Volume</span>
                                <span class="setting-value" id="flyoutVolumeValue">80%</span>
                            </label>
                            <input type="range" id="flyoutVolumeSlider" min="0" max="100" value="80" class="slider">
                            <p class="setting-hint">Applies instantly so you can find the sweet spot.</p>
                        </div>

                        <div class="setting">
                            <label for="flyoutVoiceSpeedSlider">
                                <span>Voice Speed</span>
                                <span class="setting-value" id="flyoutVoiceSpeedValue">1.0x</span>
                            </label>
                            <input type="range" id="flyoutVoiceSpeedSlider" min="50" max="200" value="100" class="slider">
                            <p class="setting-hint">Slow for clarity; faster for snappier replies.</p>
                        </div>

                        <div class="inline-actions">
                            <button class="btn btn-secondary" id="flyoutTestAudioBtn">🔊 Test</button>
                            <span class="microcopy">Runs a short test phrase with the selected voice.</span>
                        </div>
                    </div>

                    <div class="flyout-section listening-card">
                        <div class="flyout-section-header">
                            <h3>Listening</h3>
                            <span class="pill muted">Interrupt + wake</span>
                        </div>

                        <div class="setting">
                            <label class="flyout-checkbox">
                                <input type="checkbox" id="flyoutBargeInEnabled">
                                Barge-in (interrupt during playback)
                            </label>
                            <p class="setting-hint">Streams mic audio during playback to catch you saying “wait”. Turn off if speaker bleed causes false triggers.</p>
                        </div>

                        <div class="setting">
                            <label for="flyoutBargeInThreshold">
                                <span>Barge-in sensitivity</span>
                                <span class="setting-value" id="flyoutBargeInThresholdValue">0.50</span>
                            </label>
                            <input type="range" id="flyoutBargeInThreshold" min="0" max="100" value="50" class="slider">
                            <p class="setting-hint">Higher = interrupts more easily.</p>
                        </div>

                        <div class="setting">
                            <label for="flyoutBargeInMinSpeechMs">
                                <span>Min speech time</span>
                                <span class="setting-value" id="flyoutBargeInMinSpeechMsValue">150 ms</span>
                            </label>
                            <input type="range" id="flyoutBargeInMinSpeechMs" min="50" max="2000" step="10" value="150" class="slider">
                            <p class="setting-hint">Ignore ultra-short blips; raise if your room is noisy.</p>
                        </div>

                        <div class="setting">
                            <label class="flyout-checkbox">
                                <input type="checkbox" id="flyoutWakeWordEnabled">
                                Wake word mode
                            </label>
                            <p class="setting-hint">Felix will wait for the wake word before listening.</p>
                        </div>

                        <div class="setting" id="flyoutWakeWordRow">
                            <label for="flyoutWakeWord">Wake word</label>
                            <input type="text" id="flyoutWakeWord" placeholder="e.g. felix">
                        </div>
                    </div>
                </div>

        `;

        content.appendChild(wrapper);

        // Re-cache dynamic elements
        this.elements.flyoutVolumeSlider = document.getElementById('flyoutVolumeSlider');
        this.elements.flyoutVolumeValue = document.getElementById('flyoutVolumeValue');
        this.elements.flyoutVoiceSpeedSlider = document.getElementById('flyoutVoiceSpeedSlider');
        this.elements.flyoutVoiceSpeedValue = document.getElementById('flyoutVoiceSpeedValue');
        this.elements.flyoutVoiceSelect = document.getElementById('flyoutVoiceSelect');
        this.elements.flyoutVoiceStatus = document.getElementById('flyoutVoiceStatus');
        this.elements.flyoutVoiceMeta = document.getElementById('flyoutVoiceMeta');
        this.elements.flyoutVoiceRefreshBtn = document.getElementById('flyoutVoiceRefreshBtn');
        this.elements.flyoutVoicePeekBtn = document.getElementById('flyoutVoicePeekBtn');
        this.elements.flyoutTestAudioBtn = document.getElementById('flyoutTestAudioBtn');
        this.elements.flyoutTtsEngineSelect = document.getElementById('flyoutTtsEngineSelect');
        this.elements.flyoutCloneSpeakerWavRow = document.getElementById('flyoutCloneSpeakerWavRow');
        this.elements.flyoutCloneSpeakerWavInput = document.getElementById('flyoutCloneSpeakerWavInput');
        this.elements.flyoutCloneSpeakerWavStatus = document.getElementById('flyoutCloneSpeakerWavStatus');
        this.elements.flyoutEmitEmotionTags = document.getElementById('flyoutEmitEmotionTags');
    this.elements.flyoutBargeInEnabled = document.getElementById('flyoutBargeInEnabled');
    this.elements.flyoutBargeInThreshold = document.getElementById('flyoutBargeInThreshold');
    this.elements.flyoutBargeInThresholdValue = document.getElementById('flyoutBargeInThresholdValue');
    this.elements.flyoutBargeInMinSpeechMs = document.getElementById('flyoutBargeInMinSpeechMs');
    this.elements.flyoutBargeInMinSpeechMsValue = document.getElementById('flyoutBargeInMinSpeechMsValue');
    this.elements.flyoutWakeWordEnabled = document.getElementById('flyoutWakeWordEnabled');
    this.elements.flyoutWakeWord = document.getElementById('flyoutWakeWord');
    this.elements.flyoutWakeWordRow = document.getElementById('flyoutWakeWordRow');

        // Wire listeners
        this.elements.flyoutTestAudioBtn?.addEventListener('click', () => this.testAudio());

        this.elements.flyoutVolumeSlider?.addEventListener('input', (e) => {
            const value = e.target.value;
            if (this.elements.flyoutVolumeValue) {
                this.elements.flyoutVolumeValue.textContent = `${value}%`;
            }
            this.audioHandler.setVolume(value / 100);
        });

        this.elements.flyoutVoiceSpeedSlider?.addEventListener('input', (e) => {
            const value = e.target.value;
            const speed = (value / 100).toFixed(1);
            if (this.elements.flyoutVoiceSpeedValue) {
                this.elements.flyoutVoiceSpeedValue.textContent = `${speed}x`;
            }
        });

        this.elements.flyoutBargeInThreshold?.addEventListener('input', (e) => {
            const value = Number(e.target.value || 0);
            const thr = Math.max(0, Math.min(1, value / 100));
            if (this.elements.flyoutBargeInThresholdValue) {
                this.elements.flyoutBargeInThresholdValue.textContent = thr.toFixed(2);
            }
        });

        this.elements.flyoutBargeInMinSpeechMs?.addEventListener('input', (e) => {
            const value = parseInt(e.target.value || 150, 10);
            if (this.elements.flyoutBargeInMinSpeechMsValue) {
                this.elements.flyoutBargeInMinSpeechMsValue.textContent = `${value} ms`;
            }
        });

        // Persist on change (same as settings modal concept, but immediate)
        this.elements.flyoutVoiceSelect?.addEventListener('change', () => {
            this.refreshVoiceMetaHint();
            this.handleSaveSettings();
        });
        this.elements.flyoutVolumeSlider?.addEventListener('change', () => this.handleSaveSettings());
        this.elements.flyoutVoiceSpeedSlider?.addEventListener('change', () => this.handleSaveSettings());
        this.elements.flyoutTtsEngineSelect?.addEventListener('change', () => this.handleSaveSettings());
        this.elements.flyoutEmitEmotionTags?.addEventListener('change', () => this.handleSaveSettings());

        this.elements.flyoutVoiceRefreshBtn?.addEventListener('click', () => this.loadAvailableVoices(true));
        this.elements.flyoutVoicePeekBtn?.addEventListener('click', () => this.showVoicePeek());

        this.elements.flyoutCloneSpeakerWavInput?.addEventListener('change', async (e) => {
            const input = e?.target;
            const file = input?.files?.[0];
            if (!file) return;

            const fileName = String(file.name || 'file').trim();
            const lowerName = fileName.toLowerCase();
            const type = String(file.type || '').toLowerCase();
            const isWav = lowerName.endsWith('.wav') || type === 'audio/wav' || type === 'audio/x-wav' || type === 'audio/wave' || type === 'audio/vnd.wave';

            if (!isWav) {
                if (this.elements.flyoutCloneSpeakerWavStatus) {
                    this.elements.flyoutCloneSpeakerWavStatus.textContent = 'Please choose a .wav file';
                }
                showError('Clone speaker reference must be a .wav file');
                if (input) input.value = '';
                return;
            }

            if (this.elements.flyoutCloneSpeakerWavStatus) {
                this.elements.flyoutCloneSpeakerWavStatus.textContent = `Uploading: ${fileName}`;
            }

            await this.uploadCloneSpeakerWav(file);

            // Allow re-selecting the same file later.
            if (input) input.value = '';
        });

    this.elements.flyoutBargeInEnabled?.addEventListener('change', () => this.handleSaveSettings());
    this.elements.flyoutBargeInThreshold?.addEventListener('change', () => this.handleSaveSettings());
    this.elements.flyoutBargeInMinSpeechMs?.addEventListener('change', () => this.handleSaveSettings());
    this.elements.flyoutWakeWordEnabled?.addEventListener('change', () => this.handleSaveSettings());
    this.elements.flyoutWakeWord?.addEventListener('change', () => this.handleSaveSettings());

        // Populate voice options (best effort; uses cached /api/voices when available)
        this.refreshVoiceSelectOptions();
        this.refreshAudioFlyoutUIFromSettings();
    }

    async uploadCloneSpeakerWav(file) {
        try {
            const fd = new FormData();
            fd.append('file', file);

            const resp = await fetch('/api/tts/clone/speaker_wav', {
                method: 'POST',
                body: fd,
                credentials: 'include',
            });

            if (!resp.ok) {
                let message = resp.status === 401 ? 'Upload requires a session' : `Upload failed (${resp.status})`;
                try {
                    const err = await resp.json();
                    const detail = err?.detail || err?.error || err?.message;
                    if (typeof detail === 'string' && detail.trim()) {
                        message = detail;
                    }
                } catch {
                    // ignore parse errors
                }

                if (this.elements.flyoutCloneSpeakerWavStatus) {
                    this.elements.flyoutCloneSpeakerWavStatus.textContent = 'Upload failed';
                }
                showError(message);
                return;
            }

            const data = await resp.json();
            if (!data?.path) {
                showError('Upload failed');
                return;
            }

            setSetting('cloneSpeakerWav', data.path);
            // Ask user to name this clone voice; fall back to existing label if prompt is skipped.
            try {
                const existing = getSetting('cloneSpeakerLabel') || '';
                const label = window.prompt('Name this cloned voice', existing || 'My clone');
                if (label && typeof label === 'string' && label.trim()) {
                    setSetting('cloneSpeakerLabel', label.trim());
                }
            } catch {
                // ignore prompt failures (e.g., blocked)
            }
            this.refreshAudioFlyoutUIFromSettings();
            this.handleSaveSettings();
            this.refreshVoiceSelectOptions();
            showSuccess('Clone WAV uploaded');
        } catch (e) {
            console.error('clone_wav_upload_failed', e);
            if (this.elements.flyoutCloneSpeakerWavStatus) {
                this.elements.flyoutCloneSpeakerWavStatus.textContent = 'Upload failed';
            }
            showError('Upload failed');
        }
    }

    refreshAudioFlyoutUIFromSettings() {
        const settings = getAllSettings();

        if (this.elements.flyoutVoiceSelect) {
            this.elements.flyoutVoiceSelect.value = settings.voice;
            this.refreshVoiceMetaHint();
        }
        if (this.elements.flyoutVolumeSlider) {
            this.elements.flyoutVolumeSlider.value = settings.volume;
        }
        if (this.elements.flyoutVolumeValue) {
            this.elements.flyoutVolumeValue.textContent = `${settings.volume}%`;
        }
        if (this.elements.flyoutVoiceSpeedSlider) {
            this.elements.flyoutVoiceSpeedSlider.value = settings.voiceSpeed;
        }
        if (this.elements.flyoutVoiceSpeedValue) {
            this.elements.flyoutVoiceSpeedValue.textContent = `${(settings.voiceSpeed / 100).toFixed(1)}x`;
        }

        if (this.elements.flyoutBargeInEnabled) {
            this.elements.flyoutBargeInEnabled.checked = settings.bargeInEnabled !== false;
        }

        if (this.elements.flyoutBargeInThreshold) {
            const thr = (typeof settings.bargeInThreshold === 'number') ? settings.bargeInThreshold : 0.5;
            this.elements.flyoutBargeInThreshold.value = Math.round(Math.max(0, Math.min(1, thr)) * 100);
        }
        if (this.elements.flyoutBargeInThresholdValue) {
            const thr = (typeof settings.bargeInThreshold === 'number') ? settings.bargeInThreshold : 0.5;
            this.elements.flyoutBargeInThresholdValue.textContent = Math.max(0, Math.min(1, thr)).toFixed(2);
        }
        if (this.elements.flyoutBargeInMinSpeechMs) {
            const ms = parseInt(settings.bargeInMinSpeechMs ?? 150, 10);
            this.elements.flyoutBargeInMinSpeechMs.value = String(Math.min(2000, Math.max(50, Number.isFinite(ms) ? ms : 150)));
        }
        if (this.elements.flyoutBargeInMinSpeechMsValue) {
            const ms = parseInt(settings.bargeInMinSpeechMs ?? 150, 10);
            this.elements.flyoutBargeInMinSpeechMsValue.textContent = `${Math.min(2000, Math.max(50, Number.isFinite(ms) ? ms : 150))} ms`;
        }

        if (this.elements.flyoutWakeWordEnabled) {
            this.elements.flyoutWakeWordEnabled.checked = !!settings.wakeWordEnabled;
        }

        if (this.elements.flyoutWakeWord) {
            this.elements.flyoutWakeWord.value = settings.wakeWord || 'felix';
        }

        if (this.elements.flyoutWakeWordRow) {
            this.elements.flyoutWakeWordRow.style.display = settings.wakeWordEnabled ? 'block' : 'none';
        }

        if (this.elements.flyoutTtsEngineSelect) {
            this.elements.flyoutTtsEngineSelect.value = settings.ttsEngine || 'piper';
        }

        if (this.elements.flyoutCloneSpeakerWavRow) {
            const show = (settings.ttsEngine || 'piper') === 'clone';
            this.elements.flyoutCloneSpeakerWavRow.style.display = show ? 'block' : 'none';
        }
        if (this.elements.flyoutCloneSpeakerWavStatus) {
            const p = settings.cloneSpeakerWav;
            const label = (typeof p === 'string' && p.trim()) ? p.split('/').pop() : '';
            const customName = settings.cloneSpeakerLabel ? `“${settings.cloneSpeakerLabel}”` : '';
            const base = label ? `Current: ${label}` : 'Upload a .wav reference (required for Clone)';
            this.elements.flyoutCloneSpeakerWavStatus.textContent = customName ? `${base} · ${customName}` : base;
        }

        if (this.elements.flyoutEmitEmotionTags) {
            this.elements.flyoutEmitEmotionTags.checked = !!settings.emitEmotionTags;
        }
    }
    
    loadUrl(url) {
        if (
            url.startsWith('data:') ||
            url.startsWith('blob:') ||
            url.startsWith('about:') ||
            url.startsWith('/') ||
            url.startsWith('http://') ||
            url.startsWith('https://')
        ) {
            // keep as-is
        } else {
            url = 'https://' + url;
        }
        const iframe = document.querySelector('.flyout-browser');
        if (iframe) {
            iframe.src = url;
        }
    }
    
    showInFlyout(type, content) {
        this.openFlyout(type);

        const applyContent = () => {
            switch (type) {
                case 'browser':
                case 'preview':
                    if (this.elements.flyoutUrl) this.elements.flyoutUrl.value = content;
                    // Defer iframe navigation by a tick so that if the flyout is immediately
                    // replaced (e.g., browser -> code), we don't start a request that will be
                    // immediately aborted.
                    {
                        const expectedType = type;
                        const expectedContent = content;
                        setTimeout(() => {
                            if (this.currentFlyout !== expectedType) return;
                            if (!document.querySelector('.flyout-browser')) return;
                            this.loadUrl(expectedContent);
                        }, 0);
                    }
                    break;
                case 'code':
                    {
                        const codeEl = document.getElementById('flyoutCode');
                        if (codeEl) {
                            codeEl.innerHTML = this.formatCode(content);
                        }
                    }
                    break;
                case 'terminal':
                    {
                        const termEl = document.getElementById('flyoutTerminal');
                        if (termEl) {
                            termEl.innerHTML += `<div><span class="prompt">$</span> <span class="output">${escapeHtml(content)}</span></div>`;
                            termEl.scrollTop = termEl.scrollHeight;
                        }
                    }
                    break;
            }
        };

        // Apply immediately; openFlyout() synchronously mounts the iframe.
        // Fallback: retry next tick if the expected dynamic DOM isn't present yet.
        applyContent();
        if ((type === 'browser' || type === 'preview') && !document.querySelector('.flyout-browser')) {
            setTimeout(applyContent, 0);
        }
    }
    
    formatCode(code) {
        const lines = code.split('\n');
        return lines.map((line, i) => 
            `<div><span class="line-number">${i + 1}</span>${escapeHtml(line)}</div>`
        ).join('');
    }
    
    // ========================================
    // UI Helpers
    // ========================================
    
    showToolIndicator(toolName) {
        if (this.elements.toolName) this.elements.toolName.textContent = toolName;
        this.elements.toolsIndicator?.classList.remove('hidden');
    }
    
    hideToolIndicator() {
        this.elements.toolsIndicator?.classList.add('hidden');
    }
    
    updateStatus(status, text) {
        if (this.elements.statusDot) {
            this.elements.statusDot.className = `status-dot ${status}`;
        }
        if (this.elements.statusText) {
            this.elements.statusText.textContent = text;
        }
    }
    
    openModal() {
        this.elements.settingsModal?.classList.add('visible');
        updateThemeSwatches();
    }
    
    closeModal() {
        this.elements.settingsModal?.classList.remove('visible');
    }
    
    // Shortcuts modal
    openShortcutsModal() {
        this.elements.shortcutsModal?.classList.add('visible');
    }
    
    closeShortcutsModal() {
        this.elements.shortcutsModal?.classList.remove('visible');
    }
    
    toggleShortcutsModal() {
        if (this.elements.shortcutsModal?.classList.contains('visible')) {
            this.closeShortcutsModal();
        } else {
            this.openShortcutsModal();
        }
    }
    
    // Test audio - sends request to server for TTS test
    async testAudio() {
        if (!this.isConnected) {
            showError('Not connected to server');
            return;
        }

        // Ensure playback AudioContext is resumed in a user gesture path.
        await this.audioHandler?.unlockPlayback?.();
        
        this.send({
            type: 'test_audio',
            voice: this.elements.voiceSelect?.value || 'amy',
        });
        
        showInfo('Playing test audio...', { duration: 2000 });
    }
    
    // ========================================
    // Text Input & Chat Features
    // ========================================
    
    async sendTextMessage() {
        const text = this.elements.textInput?.value?.trim();
        if (!text || !this.isConnected) return;

        // Unlock TTS playback in the send button's user gesture context.
        // (Without this, some browsers will keep AudioContext suspended and audio will be silent.)
        await this.audioHandler?.unlockPlayback?.();
        
        // Add to conversation UI (also adds to history)
        this.addMessage('user', text, true);
        
        // Send to server
        this.send({
            type: 'text_message',
            text: text,
            attachments: this.attachedFiles.map(f => ({
                name: f.name,
                type: f.type,
                data: f.data
            }))
        });
        
        // Clear input and attachments
        if (this.elements.textInput) {
            this.elements.textInput.value = '';
            this.autoResizeTextInput();
        }
        this.clearAttachments();
        this.updateCharCounter();
    }
    
    updateCharCounter() {
        const text = this.elements.textInput?.value || '';
        const count = text.length;
        const maxLength = 2000;
        
        if (this.elements.charCounter) {
            this.elements.charCounter.textContent = `${count}/${maxLength}`;
            this.elements.charCounter.classList.toggle('warning', count > maxLength * 0.8);
            this.elements.charCounter.classList.toggle('danger', count > maxLength * 0.95);
        }
        
        // Disable send button if empty
        if (this.elements.sendBtn) {
            this.elements.sendBtn.disabled = count === 0;
        }
    }
    
    autoResizeTextInput() {
        const textarea = this.elements.textInput;
        if (!textarea) return;
        
        textarea.style.height = 'auto';
        textarea.style.height = Math.min(textarea.scrollHeight, 120) + 'px';
    }
    
    // ========================================
    // File Attachments
    // ========================================
    
    handleFileAttachment(files) {
        if (!files || files.length === 0) return;
        
        Array.from(files).forEach(file => {
            const reader = new FileReader();
            reader.onload = (e) => {
                this.attachedFiles.push({
                    name: file.name,
                    type: file.type,
                    size: file.size,
                    data: e.target.result.split(',')[1] // Base64 data
                });
                this.renderAttachments();
                showInfo(`Attached: ${file.name}`, { duration: 2000 });
            };
            reader.readAsDataURL(file);
        });
        
        // Clear file input
        if (this.elements.fileInput) {
            this.elements.fileInput.value = '';
        }
    }
    
    renderAttachments() {
        // Create or get attachment preview area
        let preview = document.querySelector('.attachment-preview');
        if (!preview && this.attachedFiles.length > 0) {
            preview = document.createElement('div');
            preview.className = 'attachment-preview';
            const chatInputArea = document.querySelector('.chat-input-area');
            chatInputArea?.parentNode?.insertBefore(preview, chatInputArea.nextSibling);
        }
        
        if (preview) {
            if (this.attachedFiles.length === 0) {
                preview.remove();
                return;
            }
            
            preview.innerHTML = this.attachedFiles.map((file, i) => `
                <div class="attachment-item" data-index="${i}">
                    <span>${escapeHtml(file.name)}</span>
                    <span class="remove-attachment" onclick="app.removeAttachment(${i})">×</span>
                </div>
            `).join('');
        }
    }
    
    removeAttachment(index) {
        this.attachedFiles.splice(index, 1);
        this.renderAttachments();
    }
    
    clearAttachments() {
        this.attachedFiles = [];
        this.renderAttachments();
    }
    
    // ========================================
    // Mute Toggle
    // ========================================
    
    toggleMute() {
        this.isMuted = !this.isMuted;
        this.elements.muteBtn?.classList.toggle('muted', this.isMuted);
        
        // Mute/unmute TTS audio
        this.audioHandler.setMuted?.(this.isMuted);

        // When unmuting, try to resume playback immediately (user gesture).
        if (!this.isMuted) {
            this.audioHandler?.unlockPlayback?.();
        }

        // If muted, user won't hear TTS
        this.updateSubsystemDerivedStatus({ tts: this.isMuted ? 'warn' : 'good' });
        
        showInfo(this.isMuted ? 'Audio muted' : 'Audio unmuted', { duration: 1500 });
    }
    
    // ========================================
    // Conversation History
    // ========================================

    async loadPersistedHistory() {
        try {
            const res = await fetch('/api/history', { credentials: 'include' });
            // Best-effort: older servers / some test harnesses may not implement this route.
            if (!res.ok) {
                if (res.status === 404) {
                    this.persistedHistory = [];
                    if (this.currentFlyout === 'history') this.renderHistoryPanel();
                }
                return;
            }
            const data = await res.json();

            // Server returns the canonical LLM message format (role/content).
            if (data && Array.isArray(data.messages)) {
                this.persistedHistory = data.messages;
            } else {
                this.persistedHistory = [];
            }

            if (this.currentFlyout === 'history') {
                this.renderHistoryPanel();
            }
        } catch (err) {
            // History is a nice-to-have; don't break core chat.
            console.debug('[Domino] Failed to load persisted history:', err);
        }
    }
    
    addToHistory(role, text) {
        this.conversationHistory.push({
            role,
            text,
            timestamp: new Date().toISOString()
        });
        
        // Update history panel if open
        if (this.currentFlyout === 'history') {
            this.renderHistoryPanel();
        }
    }
    
    renderHistoryPanel() {
        const historyList = this.elements.historyList;
        if (!historyList) return;

        const persisted = Array.isArray(this.persistedHistory) ? this.persistedHistory : [];
        const local = Array.isArray(this.conversationHistory) ? this.conversationHistory : [];
        const hasPersisted = persisted.length > 0;
        const hasLocal = local.length > 0;

        if (!hasPersisted && !hasLocal) {
            historyList.innerHTML = `
                <div class="history-empty">
                    <svg viewBox="0 0 24 24">
                        <path fill="currentColor" d="M13 3c-4.97 0-9 4.03-9 9H1l3.89 3.89.07.14L9 12H6c0-3.87 3.13-7 7-7s7 3.13 7 7-3.13 7-7 7c-1.93 0-3.68-.79-4.94-2.06l-1.42 1.42C8.27 19.99 10.51 21 13 21c4.97 0 9-4.03 9-9s-4.03-9-9-9zm-1 5v5l4.28 2.54.72-1.21-3.5-2.08V8H12z"/>
                    </svg>
                    <p>No conversation history yet</p>
                    <span>Start talking to see your conversation here</span>
                </div>
            `;
            return;
        }

        // Prefer persisted history (full session log), but still show local entries
        // if we failed to fetch persisted data.
        const rows = [];

        if (hasPersisted) {
            rows.push(`<div class="history-section-title">Saved sessions</div>`);
            rows.push(persisted.map((msg) => {
                const role = msg.role || 'unknown';
                const content = (msg.content ?? '').toString();
                // Many persisted messages don't include timestamps; keep UX stable.
                const timeLabel = msg.ts ? new Date(msg.ts).toLocaleTimeString() : '';
                return `
                    <div class="history-entry ${escapeHtml(role)}">
                        <div class="history-entry-header">
                            <span class="history-entry-role">${escapeHtml(role)}</span>
                            <span class="history-entry-time">${escapeHtml(timeLabel)}</span>
                        </div>
                        <div class="history-entry-text">${escapeHtml(content)}</div>
                    </div>
                `;
            }).join(''));
        }

        if (hasLocal) {
            rows.push(`<div class="history-section-title">This browser session</div>`);
            rows.push(local.map(entry => {
                const time = new Date(entry.timestamp).toLocaleTimeString();
                return `
                    <div class="history-entry ${entry.role}">
                        <div class="history-entry-header">
                            <span class="history-entry-role">${entry.role}</span>
                            <span class="history-entry-time">${time}</span>
                        </div>
                        <div class="history-entry-text">${escapeHtml(entry.text)}</div>
                    </div>
                `;
            }).join(''));
        }

        historyList.innerHTML = rows.join('');
        
        historyList.scrollTop = historyList.scrollHeight;
    }
    
    exportConversationHistory() {
        if (this.conversationHistory.length === 0) {
            showInfo('No conversation to export');
            return;
        }
        
        const content = this.conversationHistory.map(entry => {
            const time = new Date(entry.timestamp).toLocaleString();
            return `[${time}] ${entry.role.toUpperCase()}: ${entry.text}`;
        }).join('\n\n');
        
        const blob = new Blob([content], { type: 'text/plain' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `conversation-${new Date().toISOString().slice(0, 10)}.txt`;
        a.click();
        URL.revokeObjectURL(url);
        
        showSuccess('Conversation exported');
    }
    
    clearConversationHistory() {
        this.conversationHistory = [];
        this.renderHistoryPanel();
        showInfo('History cleared');
    }

    async startNewChatSession() {
        // Server-backed: archive + reset persisted history; then clear local browser history.
        // Fallback: if not supported/offline, clear local state only.
        try {
            const res = await fetch('/api/history/new', { method: 'POST', credentials: 'include' });
            if (!res.ok) {
                if (res.status === 404) {
                    this.conversationHistory = [];
                    this.persistedHistory = [];
                    this.renderHistoryPanel();
                    showInfo('Started new chat (local only)');
                    return;
                }
                throw new Error(`New chat failed (${res.status})`);
            }

            const data = await res.json().catch(() => ({}));

            this.conversationHistory = [];
            this.persistedHistory = [];
            this.renderHistoryPanel();

            if (data?.archived) {
                showSuccess('Archived chat and started a new one');
            } else {
                showInfo('Started new chat');
            }
        } catch (err) {
            console.debug('[Domino] startNewChatSession failed:', err);
            this.conversationHistory = [];
            this.persistedHistory = [];
            this.renderHistoryPanel();
            showInfo('Started new chat (local only)');
        }
    }

    populateDemoConversationHistory() {
        const now = Date.now();
        const ts = (offsetMs) => new Date(now + offsetMs).toISOString();

        // Reset + populate with deterministic sample content.
        this.conversationHistory = [
            {
                role: 'user',
                text: 'Hey Domino — what can you do?',
                timestamp: ts(-120000),
            },
            {
                role: 'assistant',
                text: 'I can listen, transcribe, chat, run tools, and show results in flyouts. Want to try music or calendar?',
                timestamp: ts(-118000),
            },
            {
                role: 'user',
                text: 'Show me the Music flyout and a demo track.',
                timestamp: ts(-90000),
            },
            {
                role: 'assistant',
                text: 'Opening Music. You can click Demo there to populate Now Playing even without MPD.',
                timestamp: ts(-88000),
            },
            {
                role: 'user',
                text: 'Nice. Now show chat history.',
                timestamp: ts(-40000),
            },
            {
                role: 'assistant',
                text: 'You got it — this History flyout is rendering from your in-browser session history.',
                timestamp: ts(-38000),
            },
        ];

        this.renderHistoryPanel();
        showSuccess('Loaded demo conversation history');
    }
    
    // ========================================
    // Authentication
    // ========================================
    
    async checkAuthRequired() {
        try {
            // This endpoint is cookie-based in normal operation.
            // Always include credentials so we reliably see the logged-in user.
            // Also tolerate non-JSON responses (e.g., proxy/login HTML) to avoid breaking init.
            const headers = {};
            try {
                const token = this._getAuthToken?.();
                if (token) headers['Authorization'] = `Bearer ${token}`;
            } catch {
                // ignore
            }

            const response = await fetch('/api/auth/user', { credentials: 'include', headers });
            
            if (response.status === 401) {
                // Authentication is required but no token provided
                this.showLoginModal();
                return false;
            }
            
            const contentType = response.headers.get('content-type') || '';
            const data = contentType.includes('application/json') ? await response.json() : null;
            if (!data) {
                // If we can't parse JSON, don't block the app. Just proceed.
                return true;
            }
            
            if (data.auth_enabled && !data.user) {
                // Authentication is enabled but no user is logged in
                this.showLoginModal();
                return false;
            }
            
            return true;
        } catch (error) {
            console.error('Error checking auth:', error);
            return true; // Continue if auth check fails
        }
    }
    
    showLoginModal() {
        if (this.elements.loginModal) {
            this.elements.loginModal.classList.add('visible');
            if (this.elements.loginError) this.elements.loginError.textContent = '';
            if (this.elements.loginUsername) this.elements.loginUsername.value = '';
            if (this.elements.loginPassword) this.elements.loginPassword.value = '';
        }

        this._updateDebugOverlay({ loginModal: { visible: true } });
    }
    
    closeLoginModal() {
        if (this.elements.loginModal) {
            this.elements.loginModal.classList.remove('visible');
        }

        this._updateDebugOverlay({ loginModal: { visible: false } });
    }
    
    async handleLogin() {
        const username = this.elements.loginUsername?.value;
        const password = this.elements.loginPassword?.value;
        
        if (!username || !password) {
            this.showLoginError('Please enter both username and password');
            return;
        }
        
        try {
            const response = await fetch('/api/auth/login', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                credentials: 'include',
                body: JSON.stringify({ username, password }),
            });
            
            const data = await response.json();
            
            if (!response.ok) {
                this.showLoginError(data.detail || 'Login failed');
                return;
            }
            
            // Prefer cookie-based auth; keep token only as a fallback if the server returns it.
            if (data && (data.access_token || data.token)) {
                const token = data.access_token || data.token;
                localStorage.setItem('dominoAuthToken', token);
                try { localStorage.setItem('felixAuthToken', token); } catch {}
            } else {
                try { localStorage.removeItem('dominoAuthToken'); } catch {}
                try { localStorage.removeItem('felixAuthToken'); } catch {}
            }
            
            // Close modal, sync user settings from server, then hydrate modules and connect.
            this.closeLoginModal();
            
            // Sync settings from server after login
            await syncSettingsFromServer();
            loadSettings();  // Reload into memory
            this.updateUIFromSettings();
            
            await this.loadUiModules();
            this.connect();
            
        } catch (error) {
            console.error('Login error:', error);
            this.showLoginError('Network error. Please try again.');
        }
    }
    
    async handleRegister() {
        const username = this.elements.loginUsername?.value;
        const password = this.elements.loginPassword?.value;
        
        if (!username || !password) {
            this.showLoginError('Please enter both username and password');
            return;
        }
        
        try {
            const response = await fetch('/api/auth/register', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                credentials: 'include',
                body: JSON.stringify({ username, password }),
            });
            
            const data = await response.json();
            
            if (!response.ok) {
                this.showLoginError(data.detail || 'Registration failed');
                return;
            }
            
            // Prefer cookie-based auth; keep token only as a fallback if the server returns it.
            if (data && data.access_token) {
                localStorage.setItem('dominoAuthToken', data.access_token);
                try { localStorage.setItem('felixAuthToken', data.access_token); } catch {}
            } else {
                try { localStorage.removeItem('dominoAuthToken'); } catch {}
                try { localStorage.removeItem('felixAuthToken'); } catch {}
            }
            
            // Close modal, hydrate user-specific modules, then connect.
            this.closeLoginModal();
            await this.loadUiModules();
            this.connect();
            
        } catch (error) {
            console.error('Registration error:', error);
            this.showLoginError('Network error. Please try again.');
        }
    }
    
    showLoginError(message) {
        if (this.elements.loginError) {
            this.elements.loginError.textContent = message;
        }
    }
}

// Initialize app when DOM is ready
document.addEventListener('DOMContentLoaded', () => {
    console.log('[Domino] DOM loaded, initializing app...');
    window.app = new VoiceAgentApp();
    console.log('[Domino] App instance created:', window.app);
});
