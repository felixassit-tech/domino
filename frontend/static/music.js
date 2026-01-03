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

const STORAGE_KEY = 'domino_music_library_v1';
const QUEUE_KEY = 'domino_music_queue_v1';
const PLAYLISTS_KEY = 'domino_music_playlists_v1';
const SETTINGS_KEY = 'domino_music_settings_v1';

// Legacy keys (pre-rename). We migrate on startup.
const LEGACY_STORAGE_KEY = 'felix_music_library_v1';
const LEGACY_QUEUE_KEY = 'felix_music_queue_v1';
const LEGACY_PLAYLISTS_KEY = 'felix_music_playlists_v1';
const LEGACY_SETTINGS_KEY = 'felix_music_settings_v1';

// IndexedDB for persisting file blobs
const DB_NAME = 'domino_music_db';
const LEGACY_DB_NAME = 'felix_music_db';
const DB_VERSION = 1;
const STORE_NAME = 'tracks';

function migrateLegacyLocalStorage() {
    const pairs = [
        [LEGACY_STORAGE_KEY, STORAGE_KEY],
        [LEGACY_QUEUE_KEY, QUEUE_KEY],
        [LEGACY_PLAYLISTS_KEY, PLAYLISTS_KEY],
        [LEGACY_SETTINGS_KEY, SETTINGS_KEY],
    ];
    for (const [legacyKey, newKey] of pairs) {
        try {
            if (localStorage.getItem(newKey) == null) {
                const legacyValue = localStorage.getItem(legacyKey);
                if (legacyValue != null) {
                    localStorage.setItem(newKey, legacyValue);
                }
            }
        } catch {
            // Ignore storage errors
        }
    }
}

async function migrateLegacyIndexedDB() {
    // Best-effort migration from the old DB name to the new one.
    // If anything fails, we keep going; the app remains usable.
    try {
        // Quick existence check: opening a DB that doesn't exist still succeeds.
        const legacyRequest = indexedDB.open(LEGACY_DB_NAME, DB_VERSION);
        const legacyDb = await new Promise((resolve, reject) => {
            legacyRequest.onerror = () => reject(legacyRequest.error);
            legacyRequest.onsuccess = () => resolve(legacyRequest.result);
            legacyRequest.onupgradeneeded = () => {
                // Old DB didn't exist; nothing to migrate.
            };
        });

        // If the legacy DB has no tracks store, nothing to do.
        if (!legacyDb.objectStoreNames.contains(STORE_NAME)) {
            try { legacyDb.close(); } catch { /* ignore */ }
            return;
        }

        const newDb = await openDB();

        const readTx = legacyDb.transaction(STORE_NAME, 'readonly');
        const readStore = readTx.objectStore(STORE_NAME);
        const keysRequest = readStore.getAllKeys();
        const keys = await new Promise((resolve, reject) => {
            keysRequest.onsuccess = () => resolve(keysRequest.result || []);
            keysRequest.onerror = () => reject(keysRequest.error);
        });

        if (!keys.length) {
            try { legacyDb.close(); } catch { /* ignore */ }
            return;
        }

        const writeTx = newDb.transaction(STORE_NAME, 'readwrite');
        const writeStore = writeTx.objectStore(STORE_NAME);

        for (const key of keys) {
            const getReq = readStore.get(key);
            // eslint-disable-next-line no-await-in-loop
            const value = await new Promise((resolve, reject) => {
                getReq.onsuccess = () => resolve(getReq.result);
                getReq.onerror = () => reject(getReq.error);
            });
            if (value) {
                writeStore.put(value, key);
            }
        }

        await new Promise((resolve, reject) => {
            writeTx.oncomplete = () => resolve();
            writeTx.onerror = () => reject(writeTx.error);
        });

        try { legacyDb.close(); } catch { /* ignore */ }

        // If we got this far, we can delete the legacy DB.
        try {
            indexedDB.deleteDatabase(LEGACY_DB_NAME);
        } catch {
            // Ignore
        }
    } catch {
        // Ignore migration failures
    }
}

function openDB() {
    return new Promise((resolve, reject) => {
        const request = indexedDB.open(DB_NAME, DB_VERSION);
        request.onerror = () => reject(request.error);
        request.onsuccess = () => resolve(request.result);
        request.onupgradeneeded = (event) => {
            const db = event.target.result;
            if (!db.objectStoreNames.contains(STORE_NAME)) {
                db.createObjectStore(STORE_NAME);
            }
        };
    });
}

async function saveFileToDB(id, file) {
    try {
        const db = await openDB();
        const tx = db.transaction(STORE_NAME, 'readwrite');
        const store = tx.objectStore(STORE_NAME);
        store.put(file, id);
        return new Promise((resolve, reject) => {
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        });
    } catch (e) {
        console.error('Failed to save file to DB:', e);
    }
}

async function loadFilesFromDB() {
    try {
        const db = await openDB();
        const tx = db.transaction(STORE_NAME, 'readonly');
        const store = tx.objectStore(STORE_NAME);
        const request = store.getAllKeys();
        
        const keys = await new Promise((resolve, reject) => {
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });

        for (const key of keys) {
            const fileRequest = store.get(key);
            const file = await new Promise((resolve, reject) => {
                fileRequest.onsuccess = () => resolve(fileRequest.result);
                fileRequest.onerror = () => reject(fileRequest.error);
            });
            if (file) {
                fileHandles.set(key, file);
            }
        }
        console.log(`Restored ${keys.length} tracks from IndexedDB`);
    } catch (e) {
        console.error('Failed to load files from DB:', e);
    }
}

async function deleteFileFromDB(id) {
    try {
        const db = await openDB();
        const tx = db.transaction(STORE_NAME, 'readwrite');
        const store = tx.objectStore(STORE_NAME);
        store.delete(id);
        return new Promise((resolve, reject) => {
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        });
    } catch (e) {
        console.error('Failed to delete file from DB:', e);
    }
}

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

let progressRaf = null;

function hasLocalQueue() {
    return Array.isArray(queue) && queue.length > 0;
}

function isLocalPlaybackAvailable() {
    // Local playback is available if we have a queued track or an active audio element source.
    return hasLocalQueue() || (!!audioEl && !!audioEl.src);
}

function shouldUseServerPlayback() {
    // Server/MPD playback is a fallback when there is no browser-local queue.
    return !isLocalPlaybackAvailable();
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
    // Apply current UI volume to the local audio element.
    audioEl.volume = Math.max(0, Math.min(1, (currentVolume || 0) / 100));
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
    const mm = String(Math.floor(s / 60));
    const ss = String(s % 60).padStart(2, '0');
    return `${mm}:${ss}`;
}

function updatePlayPauseIcon() {
    const btn = document.getElementById('musicBtnPlayPause');
    if (!btn) return;
    const playIcon = btn.querySelector('.icon-play');
    const pauseIcon = btn.querySelector('.icon-pause');
    if (playIcon) playIcon.style.display = isPlaying ? 'none' : 'block';
    if (pauseIcon) pauseIcon.style.display = isPlaying ? 'block' : 'none';
}

function updateLocalProgressUI() {
    if (!audioEl) return;

    const elapsed = Number.isFinite(audioEl.currentTime) ? audioEl.currentTime : 0;
    const duration = Number.isFinite(audioEl.duration) ? audioEl.duration : 0;
    const pct = duration > 0 ? Math.min(100, (elapsed / duration) * 100) : 0;

    // Update new fullscreen player progress
    const timeElapsed = document.getElementById('musicTimeElapsed');
    const timeRemaining = document.getElementById('musicTimeRemaining');
    const progressFill = document.getElementById('musicProgressFill');
    const progressThumb = document.getElementById('musicProgressThumb');
    
    if (timeElapsed) timeElapsed.textContent = formatTime(elapsed);
    if (timeRemaining) timeRemaining.textContent = duration > 0 ? `-${formatTime(duration - elapsed)}` : '-0:00';
    if (progressFill) progressFill.style.width = `${pct}%`;
    if (progressThumb) progressThumb.style.left = `${pct}%`;

    // Also update the mini player progress bar
    const progressBar = document.getElementById('musicProgressBar');
    if (progressBar) progressBar.style.width = `${pct}%`;
    
    // Update track info in fullscreen player
    const trackTitle = document.getElementById('musicTrackTitle');
    const trackArtist = document.getElementById('musicTrackArtist');
    if (trackTitle && currentQueueIndex >= 0) {
        const meta = library.find(t => t.id === queue[currentQueueIndex]);
        trackTitle.textContent = meta?.name?.replace(/\.[^/.]+$/, '') || 'Unknown Track';
        trackArtist.textContent = meta?.artist || 'Unknown Artist';
    }
    
    // Update play/pause icon
    updatePlayPauseIcon();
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
    updatePlayPauseIcon();
    renderMusicPanel(); // Update carousel active state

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
}

function setNowPlayingFromMeta(meta) {
    currentTrack.title = meta?.name?.replace(/\.[^/.]+$/, '') || 'Unknown Track';
    currentTrack.artist = meta?.artist || 'Local file';
    currentTrack.elapsed = 0;
    currentTrack.duration = 0;
    updatePlayerUI();

    // Update new music panel UI elements
    const titleEl = document.getElementById('musicTrackTitle');
    const artistEl = document.getElementById('musicTrackArtist');
    if (titleEl) titleEl.textContent = currentTrack.title;
    if (artistEl) artistEl.textContent = currentTrack.artist;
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

function renderMusicPanel() {
    const libraryList = document.getElementById('musicLibraryList');
    const queueList = document.getElementById('musicQueueList');
    const libraryEmpty = document.getElementById('musicLibraryEmpty');
    const queueEmpty = document.getElementById('musicQueueEmpty');
    const carouselTrack = document.getElementById('musicCarouselTrack');
    const trackTitle = document.getElementById('musicTrackTitle');
    const trackArtist = document.getElementById('musicTrackArtist');
    const timeElapsed = document.getElementById('musicTimeElapsed');
    const timeRemaining = document.getElementById('musicTimeRemaining');
    const progressFill = document.getElementById('musicProgressFill');
    const progressThumb = document.getElementById('musicProgressThumb');

    // Update now playing display
    if (trackTitle) {
        if (currentQueueIndex >= 0 && currentQueueIndex < queue.length) {
            const meta = library.find(t => t.id === queue[currentQueueIndex]);
            trackTitle.textContent = meta?.name?.replace(/\.[^/.]+$/, '') || 'Unknown Track';
            trackArtist.textContent = meta?.artist || 'Unknown Artist';
        } else {
            trackTitle.textContent = 'Not Playing';
            trackArtist.textContent = 'Select a track to begin';
        }
    }

    // Render carousel album covers
    if (carouselTrack) {
        carouselTrack.innerHTML = '';
        const tracks = queue.length > 0 ? queue : library.map(t => t.id);
        
        if (tracks.length === 0) {
            // Empty state - show placeholder
            const placeholder = document.createElement('div');
            placeholder.className = 'music-album-cover active';
            placeholder.innerHTML = `<div class="music-album-placeholder"><svg viewBox="0 0 24 24"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg></div>`;
            carouselTrack.appendChild(placeholder);
        } else {
            // Show up to 5 covers centered on current
            const activeIdx = currentQueueIndex >= 0 ? currentQueueIndex : 0;
            const start = Math.max(0, activeIdx - 2);
            const end = Math.min(tracks.length, activeIdx + 3);
            
            for (let i = start; i < end; i++) {
                const id = tracks[i];
                const meta = library.find(t => t.id === id);
                const cover = document.createElement('div');
                cover.className = 'music-album-cover' + (i === activeIdx ? ' active' : '');
                cover.dataset.idx = i;
                cover.innerHTML = `<div class="music-album-placeholder"><svg viewBox="0 0 24 24"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg></div>`;
                cover.addEventListener('click', () => queuePlayIndex(i));
                carouselTrack.appendChild(cover);
            }
        }
    }

    // Render library list
    if (libraryList) {
        // Keep empty state element if exists
        const emptyEl = libraryEmpty;
        libraryList.innerHTML = '';
        
        if (library.length === 0) {
            if (emptyEl) {
                emptyEl.style.display = '';
                libraryList.appendChild(emptyEl);
            }
        } else {
            if (emptyEl) emptyEl.style.display = 'none';
            
            for (const t of library) {
                const isCurrentTrack = queue[currentQueueIndex] === t.id;
                const row = document.createElement('div');
                row.className = 'music-list-item' + (isCurrentTrack ? ' playing' : '');
                row.innerHTML = `
                    <div class="album-art">
                        <svg viewBox="0 0 24 24" fill="#666"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>
                    </div>
                    <div class="track-info">
                        <div class="track-title">${escapeHtml(t.name?.replace(/\.[^/.]+$/, '') || 'Unknown')}</div>
                        <div class="track-artist">${escapeHtml(t.artist || 'Unknown Artist')}</div>
                    </div>
                    <div class="track-duration">--:--</div>
                `;
                row.addEventListener('click', () => {
                    // Add to queue and play
                    if (!queue.includes(t.id)) {
                        queue.push(t.id);
                        saveQueueToStorage();
                    }
                    const idx = queue.indexOf(t.id);
                    queuePlayIndex(idx);
                });
                libraryList.appendChild(row);
            }
        }
    }

    // Render queue list
    if (queueList) {
        const emptyEl = queueEmpty;
        queueList.innerHTML = '';
        
        if (queue.length === 0) {
            if (emptyEl) {
                emptyEl.style.display = '';
                queueList.appendChild(emptyEl);
            }
        } else {
            if (emptyEl) emptyEl.style.display = 'none';
            
            queue.forEach((id, idx) => {
                const meta = library.find(t => t.id === id);
                const isCurrentTrack = idx === currentQueueIndex;
                const row = document.createElement('div');
                row.className = 'music-list-item' + (isCurrentTrack ? ' playing' : '');
                row.innerHTML = `
                    <div class="album-art">
                        <svg viewBox="0 0 24 24" fill="#666"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>
                    </div>
                    <div class="track-info">
                        <div class="track-title">${escapeHtml(meta?.name?.replace(/\.[^/.]+$/, '') || 'Unknown')}</div>
                        <div class="track-artist">${escapeHtml(meta?.artist || 'Unknown Artist')}</div>
                    </div>
                    <div class="track-duration">--:--</div>
                `;
                row.addEventListener('click', () => queuePlayIndex(idx));
                queueList.appendChild(row);
            });
        }
    }
}

function attachMusicPanelEvents() {
    // New UI element IDs
    const addFilesBtn = document.getElementById('musicAddFilesBtn');
    const emptyAddFilesBtn = document.getElementById('musicEmptyAddFiles');
    const fileInput = document.getElementById('musicFileInput');
    const clearQueueBtn = document.getElementById('musicClearQueue');
    const shuffleQueueBtn = document.getElementById('musicShuffleQueue');
    const libraryList = document.getElementById('musicLibraryList');
    const queueList = document.getElementById('musicQueueList');
    
    // Main player controls
    const btnPlayPause = document.getElementById('musicBtnPlayPause');
    const btnPrev = document.getElementById('musicBtnPrev');
    const btnNext = document.getElementById('musicBtnNext');
    const btnShuffle = document.getElementById('musicBtnShuffle');
    const progressTrack = document.getElementById('musicProgressTrack');
    
    // Tab navigation
    const tabs = document.querySelectorAll('.music-tab');
    const panels = document.querySelectorAll('.music-tab-panel');

    // File input handling
    addFilesBtn?.addEventListener('click', () => fileInput?.click());
    emptyAddFilesBtn?.addEventListener('click', () => fileInput?.click());
    
    // Tab switching
    tabs.forEach(tab => {
        tab.addEventListener('click', () => {
            const targetPanel = tab.dataset.tab;
            tabs.forEach(t => t.classList.toggle('active', t === tab));
            panels.forEach(p => p.classList.toggle('active', p.dataset.panel === targetPanel));
        });
    });
    
    // Main player controls
    btnPlayPause?.addEventListener('click', () => {
        const el = ensureAudioEl();
        if (el.paused) {
            if (currentQueueIndex < 0 && queue.length > 0) {
                queuePlayIndex(0);
            } else if (currentQueueIndex < 0 && library.length > 0) {
                // Auto-queue first library item
                queue.push(library[0].id);
                saveQueueToStorage();
                queuePlayIndex(0);
            } else {
                el.play().catch(() => {});
            }
        } else {
            el.pause();
        }
        updatePlayPauseIcon();
    });
    
    btnPrev?.addEventListener('click', () => queuePrev());
    btnNext?.addEventListener('click', () => queueNext());
    
    btnShuffle?.addEventListener('click', () => {
        btnShuffle.classList.toggle('active');
        // Fisher-Yates shuffle
        for (let i = queue.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            [queue[i], queue[j]] = [queue[j], queue[i]];
        }
        saveQueueToStorage();
        renderMusicPanel();
    });
    
    // Progress bar seeking
    progressTrack?.addEventListener('click', (e) => {
        const el = ensureAudioEl();
        if (!el.duration) return;
        const rect = progressTrack.getBoundingClientRect();
        const pct = (e.clientX - rect.left) / rect.width;
        el.currentTime = pct * el.duration;
    });
    
    // Queue actions
    clearQueueBtn?.addEventListener('click', () => {
        queue = [];
        saveQueueToStorage();
        currentQueueIndex = -1;
        stopLocal();
        renderMusicPanel();
    });
    
    fileInput?.addEventListener('change', async (e) => {
        const files = Array.from(e.target.files || []);
        if (files.length === 0) return;

        for (const f of files) {
            const id = trackIdForFile(f);
            fileHandles.set(id, f);
            // Persist file blob
            await saveFileToDB(id, f);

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

    clearLibraryBtn?.addEventListener('click', async () => {
        library = [];
        queue = [];
        playlists = {};
        fileHandles.clear();
        
        // Clear IndexedDB
        try {
            const db = await openDB();
            const tx = db.transaction(STORE_NAME, 'readwrite');
            tx.objectStore(STORE_NAME).clear();
        } catch (e) {
            console.error('Failed to clear DB:', e);
        }

        saveLibraryToStorage();
        saveQueueToStorage();
        savePlaylistsToStorage();
        stopLocal();
        renderMusicPanel();
    });
}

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
        const artistEl = document.getElementById('musicTrackArtist');
        if (artistEl) artistEl.textContent = 'Select the file again (not uploaded)';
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
    try {
        audioEl.pause();
    } catch {
        // Ignore
    }
    try {
        audioEl.currentTime = 0;
    } catch {
        // Ignore
    }

    // Fully detach the source so audio can't keep playing in weird states.
    try {
        if (audioEl.dataset.objectUrl) {
            URL.revokeObjectURL(audioEl.dataset.objectUrl);
            delete audioEl.dataset.objectUrl;
        }
        audioEl.removeAttribute('src');
        audioEl.load();
    } catch {
        // Ignore
    }
    setLocalPlaying(false);
    stopProgressLoop();
}

/**
 * (Re-)initialize the local library/queue UI. Call when opening the Music flyout.
 */
export function initLocalLibraryQueue() {
    // Only initialize if the panel exists.
    if (!document.getElementById('musicPanel')) return;
    loadLibraryFromStorage();
    loadQueueFromStorage();
    loadPlaylistsFromStorage();
    loadSettingsFromStorage();
    attachMusicPanelEvents();
    renderMusicPanel();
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

    // One-time migration from pre-rename storage/DB keys.
    migrateLegacyLocalStorage();
    migrateLegacyIndexedDB();

    // Load persisted local state early so mini-player controls can operate local playback
    // even if the Music panel hasn't been opened yet.
    loadLibraryFromStorage();
    loadQueueFromStorage();
    loadPlaylistsFromStorage();
    loadSettingsFromStorage();
    loadFilesFromDB();
    
    // Setup event listeners
    setupEventListeners();

    // Init the browser-local library + queue UI
    initLocalLibraryQueue();
    
    // Expose for app.module.js to call when re-opening the music flyout
    if (typeof window !== 'undefined') {
        window.initLocalLibraryQueue = initLocalLibraryQueue;
    }
    
    console.log('Music player initialized');
}

/**
 * Setup event listeners for music controls (server playback fallback)
 * Note: The main music panel controls are handled in attachMusicPanelEvents()
 */
function setupEventListeners() {
    // The new music panel uses different element IDs and its controls 
    // are set up in attachMusicPanelEvents(). This function is kept for
    // compatibility but the elements no longer exist in the new UI.
    // The logic is now integrated into attachMusicPanelEvents().
}

/**
 * Send a music command via WebSocket
 */
function sendMusicCommand(command, params = {}) {
    if (!sendMessage) {
        console.warn('WebSocket not connected');
        return;
    }

    // Defensive: if the UI asks to stop, also hard-stop any local audio
    // so the user never gets stuck with unstoppable sound.
    if (command === 'music_stop') {
        stopLocal();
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
    isPlaying = state.state === 'play';

    // If the server says we're stopped, make sure any browser-local playback
    // is also stopped (demo/local queue can otherwise keep playing).
    if (state.state === 'stop') {
        stopLocal();
    }
    
    // Update track info
    if (state.title || state.file) {
        currentTrack.title = state.title || extractFilename(state.file) || 'Unknown Track';
        currentTrack.artist = state.artist || '—';
        currentTrack.elapsed = state.elapsed || 0;
        currentTrack.duration = state.duration || 0;
    }
    
    // Update volume (unless ducked)
    if (state.volume !== undefined && !isDucked) {
        currentVolume = state.volume;
        updateVolumeUI(state.volume);
    }
    
    // Update UI
    updatePlayerUI();
    
    // Show/hide player based on state
    if (isPlaying || state.state === 'pause') {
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
    // Update title and artist (new music panel IDs)
    const titleEl = document.getElementById('musicTrackTitle');
    const artistEl = document.getElementById('musicTrackArtist');
    if (titleEl) titleEl.textContent = currentTrack.title;
    if (artistEl) artistEl.textContent = currentTrack.artist;
    
    // Update play/pause button icon
    updatePlayPauseIcon();
    
    // Update progress bar (new music panel IDs)
    const progressFill = document.getElementById('musicProgressFill');
    if (progressFill && currentTrack.duration > 0) {
        const progress = (currentTrack.elapsed / currentTrack.duration) * 100;
        progressFill.style.width = `${progress}%`;
    }
    
    // Update time displays
    const elapsedEl = document.getElementById('musicTimeElapsed');
    const remainingEl = document.getElementById('musicTimeRemaining');
    if (elapsedEl) elapsedEl.textContent = formatTime(currentTrack.elapsed);
    if (remainingEl && currentTrack.duration > 0) {
        remainingEl.textContent = '-' + formatTime(currentTrack.duration - currentTrack.elapsed);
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
    // Always apply to browser-local playback.
    if (audioEl) {
        audioEl.volume = Math.max(0, Math.min(1, (currentVolume || 0) / 100));
    }

    // Only forward to server when we're in server/MPD mode.
    if (shouldUseServerPlayback()) {
        sendMusicCommand('music_volume', { level: volume });
    }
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
 * Duck the music volume (when Domino is speaking)
 * @param {number} duckLevel - Volume level to duck to (0-100)
 */
export function duckVolume(duckLevel = 20) {
    if (isDucked || !isPlaying) return;
    
    isDucked = true;
    previousVolume = currentVolume;
    
    // Apply local duck immediately.
    if (audioEl) {
        audioEl.volume = Math.max(0, Math.min(1, duckLevel / 100));
    }

    // Also send duck to server if in server/MPD mode.
    if (shouldUseServerPlayback()) {
        sendMusicCommand('music_volume', { level: duckLevel });
    }
    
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
    
    // Restore local volume.
    if (audioEl) {
        audioEl.volume = Math.max(0, Math.min(1, (previousVolume || 0) / 100));
    }

    // Restore server volume if in server/MPD mode.
    if (shouldUseServerPlayback()) {
        sendMusicCommand('music_volume', { level: previousVolume });
    }
    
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
        // Only poll server/MPD state when we're using server playback.
        // The browser-local player updates UI directly and doesn't need polling.
        if (!shouldUseServerPlayback()) return;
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
