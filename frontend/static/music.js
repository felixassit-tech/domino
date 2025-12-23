/**
 * Voice Agent - Music Player Module
 * Handles music playback UI and WebSocket communication with MPD
 */

import { setAvatarState, getAvatarState, AVATAR_STATES } from './avatar.js';

// Music player state
let musicPlayerEl = null;
let isPlaying = false;
let isMuted = false;
let currentVolume = 80;
let previousVolume = 80;  // For ducking
let isDucked = false;
let pollInterval = null;
let sendMessage = null;  // WebSocket send function

// Music info
let currentTrack = {
    title: 'Not Playing',
    artist: '—',
    elapsed: 0,
    duration: 0
};

// ========================================
// Browser-local library + queue (no uploads)
// ========================================

const STORAGE_KEY = 'felix_music_library_v1';
const QUEUE_KEY = 'felix_music_queue_v1';
const PLAYLISTS_KEY = 'felix_music_playlists_v1';
const SETTINGS_KEY = 'felix_music_settings_v1';

/**
 * Ephemeral in-memory file handles.
 * Keyed by track id; never persisted.
 * @type {Map<string, File>}
 */
const fileHandles = new Map();

/**
 * Persisted library metadata.
 * Each: { id, name, type, size, lastModified }
 */
let library = [];

/**
 * Queue of track ids (persisted)
 */
let queue = [];

/**
 * Persisted playlists: { [name: string]: string[] }
 */
let playlists = {};

/**
 * Persisted settings
 */
let settings = {
    repeat: false,
};

/**
 * Playback element (client-side)
 */
let audioEl = null;
let currentQueueIndex = -1;

// Demo mode (deterministic, no file picker) for tests + onboarding.
// In demo mode we generate a couple short tones and expose them as pseudo-files
// via a Blob, so normal playback paths work.
const MUSIC_DEMO_KEY = 'felix_music_demo_v1';
let demoModeEnabled = false;
let progressRaf = null;

function loadDemoModeFromStorage() {
    demoModeEnabled = localStorage.getItem(MUSIC_DEMO_KEY) === '1';
}

function setDemoModeEnabled(enabled) {
    demoModeEnabled = !!enabled;
    localStorage.setItem(MUSIC_DEMO_KEY, demoModeEnabled ? '1' : '0');
}

function safeJsonParse(str, fallback) {
    try { return JSON.parse(str); } catch { return fallback; }
}

function escapeHtml(str) {
    return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function loadLibraryFromStorage() {
    const raw = localStorage.getItem(STORAGE_KEY);
    const data = safeJsonParse(raw, []);
    library = Array.isArray(data) ? data : [];
}

function saveLibraryToStorage() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(library));
}

function loadQueueFromStorage() {
    const raw = localStorage.getItem(QUEUE_KEY);
    const data = safeJsonParse(raw, []);
    queue = Array.isArray(data) ? data : [];
}

function saveQueueToStorage() {
    localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
}

function loadPlaylistsFromStorage() {
    const raw = localStorage.getItem(PLAYLISTS_KEY);
    const data = safeJsonParse(raw, {});
    playlists = (data && typeof data === 'object' && !Array.isArray(data)) ? data : {};
}

function savePlaylistsToStorage() {
    localStorage.setItem(PLAYLISTS_KEY, JSON.stringify(playlists));
}

function loadSettingsFromStorage() {
    const raw = localStorage.getItem(SETTINGS_KEY);
    const data = safeJsonParse(raw, null);
    if (data && typeof data === 'object') {
        settings = { ...settings, ...data };
    }
}

function saveSettingsToStorage() {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
}

function trackIdForFile(f) {
    // Stable-ish per-file key without storing content.
    // Collisions are unlikely in practice; if they occur, the newest pick wins.
    return `${f.name}::${f.size}::${f.lastModified}`;
}

function ensureAudioEl() {
    if (audioEl) return audioEl;
    audioEl = document.createElement('audio');
    audioEl.preload = 'metadata';
    audioEl.addEventListener('timeupdate', () => {
        updateLocalProgressUI();
    });
    audioEl.addEventListener('loadedmetadata', () => {
        updateLocalProgressUI();
    });
    audioEl.addEventListener('ended', () => {
        // Auto-advance within queue
        queueNext();
    });
    audioEl.addEventListener('play', () => {
        setLocalPlaying(true);
        startProgressLoop();
    });
    audioEl.addEventListener('pause', () => {
        setLocalPlaying(false);
        stopProgressLoop();
    });
    return audioEl;
}

function formatTime(seconds) {
    const s = Math.max(0, Math.floor(seconds || 0));
    const mm = String(Math.floor(s / 60)).padStart(2, '0');
    const ss = String(s % 60).padStart(2, '0');
    return `${mm}:${ss}`;
}

function updateLocalProgressUI() {
    const nowMetaEl = document.getElementById('musicNowPlayingMeta');
    if (!nowMetaEl) return;
    if (!audioEl) return;

    const elapsed = Number.isFinite(audioEl.currentTime) ? audioEl.currentTime : 0;
    const duration = Number.isFinite(audioEl.duration) ? audioEl.duration : 0;
    const pct = duration > 0 ? Math.min(100, (elapsed / duration) * 100) : 0;

    // Preserve any base meta prefix (set in setNowPlayingFromMeta)
    // and append a deterministic timer suffix for UX + tests.
    const base = nowMetaEl.dataset.baseMeta || nowMetaEl.textContent || '—';
    nowMetaEl.textContent = `${base} • ${formatTime(elapsed)} / ${duration > 0 ? formatTime(duration) : '--:--'}`;

    // Also update the mini player progress bar so it reflects local playback.
    const progressBar = document.getElementById('musicProgressBar');
    if (progressBar) progressBar.style.width = `${pct}%`;
}

function startProgressLoop() {
    if (progressRaf) return;
    const tick = () => {
        progressRaf = requestAnimationFrame(tick);
        updateLocalProgressUI();
    };
    progressRaf = requestAnimationFrame(tick);
}

function stopProgressLoop() {
    if (!progressRaf) return;
    cancelAnimationFrame(progressRaf);
    progressRaf = null;
}

function setLocalPlaying(playing) {
    const wasPlaying = isPlaying;
    isPlaying = !!playing;
    updatePlayerUI();

    // Update avatar state
    if (isPlaying && !wasPlaying) {
        const currentAvatarState = getAvatarState();
        if (currentAvatarState === AVATAR_STATES.IDLE) {
            setAvatarState(AVATAR_STATES.GROOVING);
        }
    } else if (!isPlaying && wasPlaying) {
        const currentAvatarState = getAvatarState();
        if (currentAvatarState === AVATAR_STATES.GROOVING) {
            setAvatarState(AVATAR_STATES.IDLE);
        }
    }

    // Sync queue play/pause button label if present
    const qp = document.getElementById('musicQueuePlayPause');
    if (qp) qp.textContent = isPlaying ? 'Pause' : 'Play';
}

function setNowPlayingFromMeta(meta) {
    currentTrack.title = meta?.name || 'Unknown Track';
    currentTrack.artist = 'Local file';
    currentTrack.elapsed = 0;
    currentTrack.duration = 0;
    updatePlayerUI();

    const titleEl = document.getElementById('musicNowPlayingTitle');
    const metaEl = document.getElementById('musicNowPlayingMeta');
    if (titleEl) titleEl.textContent = currentTrack.title;
    if (metaEl) {
        const base = meta?.type ? meta.type : '—';
        metaEl.dataset.baseMeta = base;
        metaEl.textContent = base;
    }
}

function writeAscii(view, offset, str) {
    for (let i = 0; i < str.length; i++) {
        view.setUint8(offset + i, str.charCodeAt(i));
    }
}

function generateToneWavBlob({
    durationSeconds = 0.8,
    frequencyHz = 440,
    sampleRate = 44100,
    volume = 0.18,
} = {}) {
    const length = Math.floor(sampleRate * durationSeconds);
    const channels = 1;
    const bytesPerSample = 2;
    const blockAlign = channels * bytesPerSample;
    const byteRate = sampleRate * blockAlign;
    const dataSize = length * blockAlign;

    const buffer = new ArrayBuffer(44 + dataSize);
    const view = new DataView(buffer);

    // RIFF header
    writeAscii(view, 0, 'RIFF');
    view.setUint32(4, 36 + dataSize, true);
    writeAscii(view, 8, 'WAVE');

    // fmt chunk
    writeAscii(view, 12, 'fmt ');
    view.setUint32(16, 16, true); // PCM
    view.setUint16(20, 1, true); // audio format
    view.setUint16(22, channels, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, byteRate, true);
    view.setUint16(32, blockAlign, true);
    view.setUint16(34, bytesPerSample * 8, true);

    // data chunk
    writeAscii(view, 36, 'data');
    view.setUint32(40, dataSize, true);

    // Samples
    const twoPiF = 2 * Math.PI * frequencyHz;
    let offset = 44;
    for (let i = 0; i < length; i++) {
        const t = i / sampleRate;
        // Gentle fade in/out to avoid clicks
        const fade = Math.min(1, i / 200, (length - i) / 200);
        const sample = Math.sin(twoPiF * t) * volume * fade;
        const int16 = Math.max(-1, Math.min(1, sample)) * 0x7fff;
        view.setInt16(offset, int16, true);
        offset += 2;
    }

    return new Blob([buffer], { type: 'audio/wav' });
}

function ensureDemoTracksSeeded() {
    if (!demoModeEnabled) return;
    const demoPrefix = 'demo:';

    // Make sure we have the latest persisted state in memory before deciding.
    // (The Playwright hook calls this too, but this keeps it safe if used elsewhere.)
    if (!Array.isArray(library) || library.length === 0) {
        loadLibraryFromStorage();
    }
    if (!Array.isArray(queue)) {
        loadQueueFromStorage();
    }

    // If demo tracks already exist, do nothing.
    if (library.some(t => String(t.id || '').startsWith(demoPrefix))) return;

    const demos = [
        { id: `${demoPrefix}tone-a4`, name: 'Demo Track 1 (A4)', type: 'audio/wav', freq: 440 },
        { id: `${demoPrefix}tone-c5`, name: 'Demo Track 2 (C5)', type: 'audio/wav', freq: 523.25 },
    ];

    for (const d of demos) {
        library.push({
            id: d.id,
            name: d.name,
            type: d.type,
            size: 0,
            lastModified: Date.now(),
        });

        const wav = generateToneWavBlob({ frequencyHz: d.freq });
        const file = new File([wav], `${d.name}.wav`, { type: d.type, lastModified: Date.now() });
        fileHandles.set(d.id, file);
    }

    // Make demo mode immediately playable.
    if (queue.length === 0) {
        queue = demos.map(d => d.id);
        saveQueueToStorage();
    }

    saveLibraryToStorage();
}

function renderMusicPanel() {
    const libraryList = document.getElementById('musicLibraryList');
    const queueList = document.getElementById('musicQueueList');
    const libraryEmpty = document.getElementById('musicLibraryEmpty');
    const queueEmpty = document.getElementById('musicQueueEmpty');
    const libraryCount = document.getElementById('musicLibraryCount');
    const playlistList = document.getElementById('musicPlaylistList');
    const playlistEmpty = document.getElementById('musicPlaylistEmpty');
    const playlistCount = document.getElementById('musicPlaylistCount');

    if (libraryCount) libraryCount.textContent = `${library.length} ${library.length === 1 ? 'track' : 'tracks'}`;

    if (libraryList) {
        libraryList.innerHTML = '';
        if (library.length === 0) {
            if (libraryEmpty) libraryList.appendChild(libraryEmpty);
        } else {
            for (const t of library) {
                const row = document.createElement('div');
                row.className = 'music-row';
                row.innerHTML = `
                    <div class="music-row-main">
                        <div class="music-row-title">${escapeHtml(t.name || 'Unknown')}</div>
                        <div class="music-row-meta">${escapeHtml(t.type || 'audio')}</div>
                    </div>
                    <div class="music-row-actions">
                        <button class="music-row-btn" data-action="add" data-id="${escapeHtml(t.id)}">Queue</button>
                        <button class="music-row-btn" data-action="play" data-id="${escapeHtml(t.id)}">Play</button>
                    </div>
                `;
                libraryList.appendChild(row);
            }
        }
    }

    if (queueList) {
        queueList.innerHTML = '';
        if (queue.length === 0) {
            if (queueEmpty) queueList.appendChild(queueEmpty);
        } else {
            queue.forEach((id, idx) => {
                const meta = library.find(t => t.id === id);
                const row = document.createElement('div');
                row.className = 'music-row';
                row.innerHTML = `
                    <div class="music-row-main">
                        <div class="music-row-title">${escapeHtml(meta?.name || 'Missing track')}</div>
                        <div class="music-row-meta">#${idx + 1}</div>
                    </div>
                    <div class="music-row-actions">
                        <button class="music-row-btn" data-action="up" data-idx="${idx}">↑</button>
                        <button class="music-row-btn" data-action="down" data-idx="${idx}">↓</button>
                        <button class="music-row-btn" data-action="remove" data-idx="${idx}">Remove</button>
                    </div>
                `;
                queueList.appendChild(row);
            });
        }
    }

    const playlistNames = Object.keys(playlists || {}).sort((a, b) => a.localeCompare(b));
    if (playlistCount) playlistCount.textContent = `${playlistNames.length}`;

    if (playlistList) {
        playlistList.innerHTML = '';
        if (playlistNames.length === 0) {
            if (playlistEmpty) playlistList.appendChild(playlistEmpty);
        } else {
            for (const name of playlistNames) {
                const row = document.createElement('div');
                row.className = 'music-row';
                const size = Array.isArray(playlists[name]) ? playlists[name].length : 0;
                row.innerHTML = `
                    <div class="music-row-main">
                        <div class="music-row-title">${escapeHtml(name)}</div>
                        <div class="music-row-meta">${size} ${size === 1 ? 'track' : 'tracks'}</div>
                    </div>
                    <div class="music-row-actions">
                        <button class="music-row-btn" data-action="load" data-name="${escapeHtml(name)}">Load</button>
                        <button class="music-row-btn" data-action="rename" data-name="${escapeHtml(name)}">Rename</button>
                        <button class="music-row-btn" data-action="delete" data-name="${escapeHtml(name)}">Delete</button>
                    </div>
                `;
                playlistList.appendChild(row);
            }
        }
    }
}

function attachMusicPanelEvents() {
    const addDemoBtn = document.getElementById('musicAddDemoTracks');
    const addFilesBtn = document.getElementById('musicAddFiles');
    const emptyAddDemoBtn = document.getElementById('musicEmptyAddDemo');
    const emptyAddFilesBtn = document.getElementById('musicEmptyAddFiles');
    const fileInput = document.getElementById('musicFileInput');
    const clearLibraryBtn = document.getElementById('musicClearLibrary');
    const queueClearBtn = document.getElementById('musicQueueClear');
    const libraryList = document.getElementById('musicLibraryList');
    const queueList = document.getElementById('musicQueueList');
    const prevBtn = document.getElementById('musicQueuePrev');
    const nextBtn = document.getElementById('musicQueueNext');
    const playPauseBtn = document.getElementById('musicQueuePlayPause');
    const shuffleBtn = document.getElementById('musicQueueShuffle');
    const relinkBtn = document.getElementById('musicRelinkFiles');
    const playlistName = document.getElementById('musicPlaylistName');
    const playlistSaveBtn = document.getElementById('musicPlaylistSave');
    const playlistList = document.getElementById('musicPlaylistList');

    async function addDemoTracksAndRender() {
        // Generate demo audio locally, seed library/queue metadata, and update UI.
        setDemoModeEnabled(true);
        loadLibraryFromStorage();
        loadQueueFromStorage();
        ensureDemoTracksSeeded();
        renderMusicPanel();
    }

    addDemoBtn?.addEventListener('click', () => {
        addDemoTracksAndRender();
    });

    emptyAddDemoBtn?.addEventListener('click', () => {
        addDemoTracksAndRender();
    });

    addFilesBtn?.addEventListener('click', () => fileInput?.click());
    emptyAddFilesBtn?.addEventListener('click', () => fileInput?.click());

    relinkBtn?.addEventListener('click', () => fileInput?.click());

    fileInput?.addEventListener('change', (e) => {
        const files = Array.from(e.target.files || []);
        if (files.length === 0) return;

        for (const f of files) {
            const id = trackIdForFile(f);
            fileHandles.set(id, f);

            if (!library.some(t => t.id === id)) {
                library.push({
                    id,
                    name: f.name,
                    type: f.type || 'audio',
                    size: f.size,
                    lastModified: f.lastModified,
                });
            }
        }

        saveLibraryToStorage();
        renderMusicPanel();

        // Reset input so selecting same file later still triggers change
        e.target.value = '';
    });

    clearLibraryBtn?.addEventListener('click', () => {
        library = [];
        queue = [];
        playlists = {};
        fileHandles.clear();
        saveLibraryToStorage();
        saveQueueToStorage();
        savePlaylistsToStorage();
        stopLocal();
        renderMusicPanel();
    });

    queueClearBtn?.addEventListener('click', () => {
        queue = [];
        saveQueueToStorage();
        currentQueueIndex = -1;
        renderMusicPanel();
    });

    shuffleBtn?.addEventListener('click', () => {
        // Fisher-Yates shuffle
        for (let i = queue.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            const tmp = queue[i];
            queue[i] = queue[j];
            queue[j] = tmp;
        }
        saveQueueToStorage();
        renderMusicPanel();
    });

    playlistSaveBtn?.addEventListener('click', () => {
        const name = (playlistName?.value || '').trim();
        if (!name) return;
        playlists[name] = [...queue];
        savePlaylistsToStorage();
        if (playlistName) playlistName.value = '';
        renderMusicPanel();
    });

    playlistList?.addEventListener('click', (e) => {
        const btn = e.target?.closest('button');
        if (!btn) return;
        const action = btn.getAttribute('data-action');
        const name = btn.getAttribute('data-name');
        if (!action || !name) return;

        if (action === 'load') {
            const items = Array.isArray(playlists[name]) ? playlists[name] : [];
            queue = [...items];
            saveQueueToStorage();
            currentQueueIndex = -1;
            renderMusicPanel();
        } else if (action === 'delete') {
            delete playlists[name];
            savePlaylistsToStorage();
            renderMusicPanel();
        } else if (action === 'rename') {
            const newName = prompt('Rename playlist', name);
            if (!newName) return;
            const trimmed = String(newName).trim();
            if (!trimmed || trimmed === name) return;
            if (playlists[trimmed]) {
                const ok = confirm(`Overwrite existing playlist “${trimmed}”?`);
                if (!ok) return;
            }
            playlists[trimmed] = Array.isArray(playlists[name]) ? playlists[name] : [];
            delete playlists[name];
            savePlaylistsToStorage();
            renderMusicPanel();
        }
    });

    libraryList?.addEventListener('click', (e) => {
        const btn = e.target?.closest('button');
        if (!btn) return;
        const id = btn.getAttribute('data-id');
        const action = btn.getAttribute('data-action');
        if (!id || !action) return;

        if (action === 'add') {
            queue.push(id);
            saveQueueToStorage();
            renderMusicPanel();
        } else if (action === 'play') {
            if (!queue.includes(id)) {
                queue.push(id);
                saveQueueToStorage();
            }
            const idx = queue.lastIndexOf(id);
            queuePlayIndex(idx);
            renderMusicPanel();
        }
    });

    queueList?.addEventListener('click', (e) => {
        const btn = e.target?.closest('button');
        if (!btn) return;
        const action = btn.getAttribute('data-action');
        const idxStr = btn.getAttribute('data-idx');
        const idx = idxStr != null ? parseInt(idxStr, 10) : NaN;
        if (!action || Number.isNaN(idx)) return;

        if (action === 'remove') {
            queue.splice(idx, 1);
            saveQueueToStorage();
            if (currentQueueIndex === idx) {
                // If we removed the playing item, stop
                stopLocal();
                currentQueueIndex = -1;
            } else if (currentQueueIndex > idx) {
                currentQueueIndex -= 1;
            }
            renderMusicPanel();
        } else if (action === 'up' && idx > 0) {
            const tmp = queue[idx - 1];
            queue[idx - 1] = queue[idx];
            queue[idx] = tmp;
            saveQueueToStorage();
            if (currentQueueIndex === idx) currentQueueIndex -= 1;
            else if (currentQueueIndex === idx - 1) currentQueueIndex += 1;
            renderMusicPanel();
        } else if (action === 'down' && idx < queue.length - 1) {
            const tmp = queue[idx + 1];
            queue[idx + 1] = queue[idx];
            queue[idx] = tmp;
            saveQueueToStorage();
            if (currentQueueIndex === idx) currentQueueIndex += 1;
            else if (currentQueueIndex === idx + 1) currentQueueIndex -= 1;
            renderMusicPanel();
        }
    });

    prevBtn?.addEventListener('click', () => queuePrev());
    nextBtn?.addEventListener('click', () => queueNext());
    playPauseBtn?.addEventListener('click', () => {
        const el = ensureAudioEl();
        if (el.paused) {
            if (currentQueueIndex < 0 && queue.length > 0) {
                queuePlayIndex(0);
            } else {
                el.play().catch(() => {});
            }
        } else {
            el.pause();
        }
    });
}

function resolveFileForTrackId(id) {
    return fileHandles.get(id) || null;
}

function queuePlayIndex(idx) {
    if (idx < 0 || idx >= queue.length) return;
    const id = queue[idx];

    const file = resolveFileForTrackId(id);
    const meta = library.find(t => t.id === id);
    setNowPlayingFromMeta(meta);

    currentQueueIndex = idx;

    if (!file) {
        // The metadata exists but the user hasn't selected the file this session.
        // We can't play it; show a gentle hint.
        const metaEl = document.getElementById('musicNowPlayingMeta');
        if (metaEl) metaEl.textContent = 'Select the file again (not uploaded)';
        setLocalPlaying(false);
        return;
    }

    const el = ensureAudioEl();
    // Revoke previous object URL if any
    if (el.dataset.objectUrl) {
        URL.revokeObjectURL(el.dataset.objectUrl);
    }
    const url = URL.createObjectURL(file);
    el.dataset.objectUrl = url;
    el.src = url;
    el.currentTime = 0;
    el.play().catch(() => {
        setLocalPlaying(false);
    });

    showPlayer();
}

function queuePrev() {
    if (queue.length === 0) return;
    const idx = currentQueueIndex > 0 ? currentQueueIndex - 1 : 0;
    queuePlayIndex(idx);
}

function queueNext() {
    if (queue.length === 0) return;
    const idx = currentQueueIndex + 1;
    if (idx >= queue.length) {
        if (settings.repeat) {
            queuePlayIndex(0);
            return;
        }
        // Stop at end of queue
        stopLocal();
        currentQueueIndex = -1;
        return;
    }
    queuePlayIndex(idx);
}

function stopLocal() {
    if (!audioEl) return;
    audioEl.pause();
    audioEl.currentTime = 0;
    setLocalPlaying(false);
    stopProgressLoop();
}

function initLocalLibraryQueue() {
    // Only initialize if the panel exists.
    if (!document.getElementById('musicPanel')) return;
    loadDemoModeFromStorage();
    loadLibraryFromStorage();
    loadQueueFromStorage();
    loadPlaylistsFromStorage();
    loadSettingsFromStorage();
    ensureDemoTracksSeeded();
    attachMusicPanelEvents();
    renderMusicPanel();
}

// For Playwright + debugging: window.__felixMusicDemo(true)
// Keep it small, deterministic, and browser-only.
if (typeof window !== 'undefined') {
    window.__felixMusicDemo = async (enabled = true) => {
        setDemoModeEnabled(enabled);
        loadDemoModeFromStorage();
        loadLibraryFromStorage();
        loadQueueFromStorage();
        ensureDemoTracksSeeded();
        renderMusicPanel();
        await new Promise(resolve => requestAnimationFrame(resolve));
        return { enabled: demoModeEnabled, libraryCount: library.length, queueCount: queue.length };
    };

    window.__felixMusicDebugSnapshot = () => {
        return {
            demoModeEnabled,
            libraryCount: Array.isArray(library) ? library.length : 0,
            queueCount: Array.isArray(queue) ? queue.length : 0,
            firstLibraryName: Array.isArray(library) && library[0] ? library[0].name : null,
            currentQueueIndex,
        };
    };
}

/**
 * Initialize music player module
 * @param {Function} wsSend - WebSocket send function
 */
export function initMusicPlayer(wsSend) {
    sendMessage = wsSend;
    
    // Cache elements
    musicPlayerEl = document.getElementById('musicPlayer');
    if (!musicPlayerEl) {
        console.warn('Music player element not found');
        return;
    }
    
    // Setup event listeners
    setupEventListeners();

    // Init the browser-local library + queue UI
    initLocalLibraryQueue();
    
    console.log('Music player initialized');
}

/**
 * Setup event listeners for music controls
 */
function setupEventListeners() {
    // Play/Pause button
    const playPauseBtn = document.getElementById('musicPlayPause');
    playPauseBtn?.addEventListener('click', () => {
        if (isPlaying) {
            sendMusicCommand('music_pause');
        } else {
            sendMusicCommand('music_play');
        }
    });
    
    // Previous button
    const prevBtn = document.getElementById('musicPrev');
    prevBtn?.addEventListener('click', () => {
        sendMusicCommand('music_previous');
    });
    
    // Next button
    const nextBtn = document.getElementById('musicNext');
    nextBtn?.addEventListener('click', () => {
        sendMusicCommand('music_next');
    });
    
    // Volume slider
    const volumeSlider = document.getElementById('musicVolumeSlider');
    volumeSlider?.addEventListener('input', (e) => {
        const volume = parseInt(e.target.value);
        setVolume(volume);
    });
    
    // Mute button
    const muteBtn = document.getElementById('musicMute');
    muteBtn?.addEventListener('click', () => {
        toggleMute();
    });
    
    // Close button
    const closeBtn = document.getElementById('musicClose');
    closeBtn?.addEventListener('click', () => {
        hidePlayer();
        sendMusicCommand('music_stop');
    });
}

/**
 * Send a music command via WebSocket
 */
function sendMusicCommand(command, params = {}) {
    if (!sendMessage) {
        console.warn('WebSocket not connected');
        return;
    }
    
    sendMessage({
        type: 'music_command',
        command: command,
        params: params
    });
}

/**
 * Update music player state from server
 * @param {Object} state - Music state from server
 */
export function updateMusicState(state) {
    if (!state) return;
    
    const wasPlaying = isPlaying;
    // Server sends MPD state as "play" | "pause" | "stop".
    // Older paths/tools may send booleans instead.
    if (typeof state.state === 'string') {
        isPlaying = state.state === 'play';
    } else if (typeof state.is_playing === 'boolean') {
        isPlaying = state.is_playing;
    }
    
    // Update track info
    const trackTitle = state.title ?? state.current_track ?? null;
    const trackArtist = state.artist ?? null;
    const trackFile = state.file ?? null;

    if (trackTitle || trackFile || trackArtist) {
        currentTrack.title = trackTitle || extractFilename(trackFile) || 'Unknown Track';
        currentTrack.artist = trackArtist || '—';
        currentTrack.elapsed = state.elapsed ?? 0;
        currentTrack.duration = state.duration ?? 0;
    }
    
    // Update volume (unless ducked)
    if (state.volume !== undefined && !isDucked) {
        currentVolume = state.volume;
        updateVolumeUI(state.volume);
    }
    
    // Update UI
    updatePlayerUI();
    
    // Show/hide player based on state
    const isPauseState = state.state === 'pause' || state.is_paused === true;
    if (isPlaying || isPauseState) {
        showPlayer();
    }
    
    // Update avatar state
    if (isPlaying && !wasPlaying) {
        // Only set grooving if we're idle (don't interrupt speaking/listening)
        const currentAvatarState = getAvatarState();
        if (currentAvatarState === AVATAR_STATES.IDLE) {
            setAvatarState(AVATAR_STATES.GROOVING);
        }
    } else if (!isPlaying && wasPlaying) {
        // Return to idle when music stops (if currently grooving)
        const currentAvatarState = getAvatarState();
        if (currentAvatarState === AVATAR_STATES.GROOVING) {
            setAvatarState(AVATAR_STATES.IDLE);
        }
    }
}

/**
 * Extract filename from path
 */
function extractFilename(path) {
    if (!path) return null;
    const parts = path.split('/');
    const filename = parts[parts.length - 1];
    // Remove extension
    return filename.replace(/\.[^/.]+$/, '');
}

/**
 * Update the player UI elements
 */
function updatePlayerUI() {
    // Update title and artist
    const titleEl = document.getElementById('musicTitle');
    const artistEl = document.getElementById('musicArtist');
    if (titleEl) titleEl.textContent = currentTrack.title;
    if (artistEl) artistEl.textContent = currentTrack.artist;
    
    // Update play/pause button
    const playIcon = musicPlayerEl?.querySelector('.play-icon');
    const pauseIcon = musicPlayerEl?.querySelector('.pause-icon');
    if (playIcon && pauseIcon) {
        playIcon.style.display = isPlaying ? 'none' : 'block';
        pauseIcon.style.display = isPlaying ? 'block' : 'none';
    }
    
    // Update progress bar
    const progressBar = document.getElementById('musicProgressBar');
    if (progressBar && currentTrack.duration > 0) {
        const progress = (currentTrack.elapsed / currentTrack.duration) * 100;
        progressBar.style.width = `${progress}%`;
    }
    
    // Update paused class for animations
    if (musicPlayerEl) {
        musicPlayerEl.classList.toggle('paused', !isPlaying);
    }
}

/**
 * Update volume UI
 */
function updateVolumeUI(volume) {
    const volumeSlider = document.getElementById('musicVolumeSlider');
    if (volumeSlider) {
        volumeSlider.value = volume;
    }
    
    // Update mute icons
    const volumeIcon = musicPlayerEl?.querySelector('.volume-icon');
    const muteIcon = musicPlayerEl?.querySelector('.mute-icon');
    if (volumeIcon && muteIcon) {
        volumeIcon.style.display = volume > 0 ? 'block' : 'none';
        muteIcon.style.display = volume > 0 ? 'none' : 'block';
    }
}

/**
 * Set volume
 */
function setVolume(volume) {
    currentVolume = volume;
    sendMusicCommand('music_volume', { level: volume });
    updateVolumeUI(volume);
    
    // Update muted state
    isMuted = volume === 0;
}

/**
 * Toggle mute
 */
function toggleMute() {
    if (isMuted) {
        setVolume(previousVolume || 80);
        isMuted = false;
    } else {
        previousVolume = currentVolume;
        setVolume(0);
        isMuted = true;
    }
}

/**
 * Show the music player
 */
export function showPlayer() {
    if (musicPlayerEl) {
        musicPlayerEl.classList.remove('hidden');
    }
}

/**
 * Hide the music player
 */
export function hidePlayer() {
    if (musicPlayerEl) {
        musicPlayerEl.classList.add('hidden');
    }
    
    // Return avatar to idle if grooving
    const currentAvatarState = getAvatarState();
    if (currentAvatarState === AVATAR_STATES.GROOVING) {
        setAvatarState(AVATAR_STATES.IDLE);
    }
}

/**
 * Duck the music volume (when Felix is speaking)
 * @param {number} duckLevel - Volume level to duck to (0-100)
 */
export function duckVolume(duckLevel = 20) {
    if (isDucked || !isPlaying) return;
    
    isDucked = true;
    previousVolume = currentVolume;
    
    // Send duck command
    sendMusicCommand('music_volume', { level: duckLevel });
    
    // Update UI to show ducked state
    if (musicPlayerEl) {
        musicPlayerEl.classList.add('ducked');
    }
    
    console.log(`Music ducked from ${previousVolume}% to ${duckLevel}%`);
}

/**
 * Restore volume after ducking
 */
export function restoreVolume() {
    if (!isDucked) return;
    
    isDucked = false;
    
    // Restore previous volume
    sendMusicCommand('music_volume', { level: previousVolume });
    
    // Remove ducked state
    if (musicPlayerEl) {
        musicPlayerEl.classList.remove('ducked');
    }
    
    console.log(`Music restored to ${previousVolume}%`);
}

/**
 * Check if music is currently playing
 */
export function isMusicPlaying() {
    return isPlaying;
}

/**
 * Get current volume
 */
export function getCurrentVolume() {
    return currentVolume;
}

/**
 * Handle music tool results
 * @param {Object} result - Tool result from server
 */
export function handleMusicToolResult(result) {
    if (!result) return;
    
    // The tool result may contain updated state
    if (result.state !== undefined) {
        updateMusicState(result);
    }
    
    // If it's a play command result, show the player
    if (result.text && result.text.includes('Playing')) {
        showPlayer();
    }
}

/**
 * Start polling for music status
 * @param {number} interval - Poll interval in ms
 */
export function startStatusPolling(interval = 5000) {
    if (pollInterval) return;
    
    pollInterval = setInterval(() => {
        if (isPlaying || !musicPlayerEl?.classList.contains('hidden')) {
            sendMusicCommand('music_now_playing');
        }
    }, interval);
}

/**
 * Stop polling for music status
 */
export function stopStatusPolling() {
    if (pollInterval) {
        clearInterval(pollInterval);
        pollInterval = null;
    }
}

/**
 * Cleanup music player
 */
export function destroyMusicPlayer() {
    stopStatusPolling();
    hidePlayer();
    sendMessage = null;
}
