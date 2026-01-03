/**
 * Voice Agent - Settings Management
 * Handles user preferences and persistence
 */

// Default settings
const DEFAULT_SETTINGS = {
    // Appearance
    theme: 'midnight',
    reducedMotion: false,
    
    // Audio
    volume: 80,
    voiceSpeed: 100,  // 100 = 1.0x, 50 = 0.5x, 200 = 2.0x
    
    // Voice
    voice: 'amy',
    model: 'llama3.2',

    // TTS
    ttsEngine: 'piper', // piper | clone
    emitEmotionTags: false,
    cloneSpeakerWav: '',

    // Listening
    wakeWordEnabled: false,
    wakeWord: 'felix',

    // Barge-in
    bargeInEnabled: true,
    bargeInThreshold: 0.5,
    bargeInMinSpeechMs: 150,
    
    // Backend
    llmBackend: 'lmstudio',  // ollama, lmstudio, openai, openrouter
    ollamaUrl: 'http://localhost:11434',
    lmstudioUrl: 'http://localhost:1234',
    openaiUrl: 'https://api.openai.com',
    openrouterUrl: 'https://openrouter.ai/api/v1',
    openaiApiKey: '',
    
    // Behavior
    autoListen: true,
    showTimestamps: false,
    showPromptFeedback: true,
    pushToTalkKey: 'Space',

    // Status light overrides (null = auto/derived)
    statusOverrideChat: null,
    statusOverrideStt: null,
    statusOverrideTts: null,
};

// Valid options for validation
const VALID_OPTIONS = {
    theme: ['midnight', 'redroom', 'pink', 'babyblue', 'teal', 'emerald', 'sunset', 'cyberpunk', 'ocean', 'rose', 'tahoe-light', 'tahoe-dark'],
    llmBackend: ['ollama', 'lmstudio', 'openai', 'openrouter'],
    ttsEngine: ['piper', 'clone'],
};

// Voice options are now dynamic. Start with built-ins, then allow runtime updates
// from the backend (/api/voices) and disk discovery.
let VALID_VOICES = ['amy', 'lessac', 'ryan'];

const VALID_STATUS_OVERRIDE = [null, 'good', 'warn', 'bad', 'off'];

const STORAGE_KEY = 'voiceAgentSettings';

// Current settings (in memory)
let currentSettings = { ...DEFAULT_SETTINGS };

// Update the list of valid voices at runtime (from /api/voices or disk discovery).
// If the current voice is no longer valid, fallback to the first available.
export function setAvailableVoices(voices) {
    if (!Array.isArray(voices) || voices.length === 0) return VALID_VOICES;
    const deduped = Array.from(new Set(voices.filter(Boolean)));
    if (deduped.length === 0) return VALID_VOICES;
    VALID_VOICES = deduped;

    // Re-validate and persist current settings with the new voice list.
    currentSettings = validateSettings(currentSettings);
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(currentSettings));
    } catch (e) {
        console.error('Failed to persist settings after voice update:', e);
    }
    return VALID_VOICES;
}

export function getValidVoices() {
    return [...VALID_VOICES];
}

// ========================================
// Backend Settings Sync
// ========================================

/**
 * Sync settings with the server (load from backend if authenticated)
 * Call this after login or on page load when authenticated
 */
export async function syncSettingsFromServer() {
    try {
        const response = await fetch('/api/auth/settings', {
            credentials: 'include'  // Include cookies for session auth
        });
        if (response.ok) {
            const data = await response.json();
            if (data.settings && Object.keys(data.settings).length > 0) {
                // Merge server settings with local (server takes priority)
                currentSettings = validateSettings({ ...currentSettings, ...data.settings });
                localStorage.setItem(STORAGE_KEY, JSON.stringify(currentSettings));
                console.log('[Settings] Synced from server');
                return true;
            }
        }
    } catch (e) {
        console.warn('[Settings] Failed to sync from server:', e);
    }
    return false;
}

/**
 * Save settings to the server (call after local save when authenticated)
 */
export async function syncSettingsToServer() {
    try {
        const response = await fetch('/api/auth/settings', {
            method: 'PUT',
            credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ settings: currentSettings })
        });
        if (response.ok) {
            console.log('[Settings] Saved to server');
            return true;
        }
    } catch (e) {
        console.warn('[Settings] Failed to save to server:', e);
    }
    return false;
}

/**
 * Load settings from localStorage
 * @returns {object} Loaded settings
 */
export function loadSettings() {
    try {
        const saved = localStorage.getItem(STORAGE_KEY);
        if (saved) {
            const parsed = JSON.parse(saved);
            // Merge with defaults and validate
            currentSettings = validateSettings({ ...DEFAULT_SETTINGS, ...parsed });
        }
    } catch (e) {
        console.error('Failed to load settings:', e);
        currentSettings = { ...DEFAULT_SETTINGS };
    }
    return currentSettings;
}

/**
 * Save all settings to localStorage AND sync to server
 * @param {object} settings - Settings object to save
 * @param {boolean} syncToServer - Whether to sync to server (default: true)
 */
export function saveSettings(settings, syncToServer = true) {
    currentSettings = validateSettings({ ...currentSettings, ...settings });
    try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(currentSettings));
        // Also sync to server if authenticated (fire and forget)
        if (syncToServer) {
            syncSettingsToServer().catch(() => {});
        }
    } catch (e) {
        console.error('Failed to save settings:', e);
    }
    return currentSettings;
}

/**
 * Get a single setting value
 * @param {string} key - Setting key
 * @returns {any} Setting value
 */
export function getSetting(key) {
    return currentSettings[key] ?? DEFAULT_SETTINGS[key];
}

/**
 * Set a single setting value
 * @param {string} key - Setting key
 * @param {any} value - Setting value
 */
export function setSetting(key, value) {
    currentSettings[key] = value;
    saveSettings(currentSettings);
    return currentSettings[key];
}

/**
 * Get all current settings
 * @returns {object} All settings
 */
export function getAllSettings() {
    return { ...currentSettings };
}

/**
 * Reset settings to defaults
 */
export function resetSettings() {
    currentSettings = { ...DEFAULT_SETTINGS };
    saveSettings(currentSettings);
    return currentSettings;
}

/**
 * Validate settings object
 * @param {object} settings - Settings to validate
 * @returns {object} Validated settings
 */
function validateSettings(settings) {
    const validated = { ...settings };
    
    // Validate theme
    if (!VALID_OPTIONS.theme.includes(validated.theme)) {
        validated.theme = DEFAULT_SETTINGS.theme;
    }
    
    // Validate voice against dynamic list; fallback to first available or default
    if (!VALID_VOICES.includes(validated.voice)) {
        validated.voice = VALID_VOICES[0] || DEFAULT_SETTINGS.voice;
    }
    
    // Validate LLM backend
    if (!VALID_OPTIONS.llmBackend.includes(validated.llmBackend)) {
        validated.llmBackend = DEFAULT_SETTINGS.llmBackend;
    }

    // Validate TTS engine
    if (!VALID_OPTIONS.ttsEngine.includes(validated.ttsEngine)) {
        validated.ttsEngine = DEFAULT_SETTINGS.ttsEngine;
    }

    // Clone speaker wav path (server-provided; keep as string)
    if (typeof validated.cloneSpeakerWav !== 'string') {
        validated.cloneSpeakerWav = DEFAULT_SETTINGS.cloneSpeakerWav;
    }
    
    // Validate URLs (basic check)
    if (typeof validated.ollamaUrl !== 'string' || !validated.ollamaUrl.startsWith('http')) {
        validated.ollamaUrl = DEFAULT_SETTINGS.ollamaUrl;
    }
    if (typeof validated.lmstudioUrl !== 'string' || !validated.lmstudioUrl.startsWith('http')) {
        validated.lmstudioUrl = DEFAULT_SETTINGS.lmstudioUrl;
    }
    if (typeof validated.openaiUrl !== 'string' || !validated.openaiUrl.startsWith('http')) {
        validated.openaiUrl = DEFAULT_SETTINGS.openaiUrl;
    }
    
    // Clamp numeric values
    validated.volume = Math.min(100, Math.max(0, Number(validated.volume) || DEFAULT_SETTINGS.volume));
    validated.voiceSpeed = Math.min(200, Math.max(50, Number(validated.voiceSpeed) || DEFAULT_SETTINGS.voiceSpeed));

    {
        const thr = Number(validated.bargeInThreshold);
        validated.bargeInThreshold = Math.min(
            1,
            Math.max(0, Number.isFinite(thr) ? thr : DEFAULT_SETTINGS.bargeInThreshold)
        );

        // Keep this conservative: too low can be jittery, too high can miss speech.
        const ms = parseInt(validated.bargeInMinSpeechMs, 10);
        validated.bargeInMinSpeechMs = Math.min(
            2000,
            Math.max(50, Number.isFinite(ms) ? ms : DEFAULT_SETTINGS.bargeInMinSpeechMs)
        );
    }

    // Status overrides
    if (!VALID_STATUS_OVERRIDE.includes(validated.statusOverrideChat)) {
        validated.statusOverrideChat = DEFAULT_SETTINGS.statusOverrideChat;
    }
    if (!VALID_STATUS_OVERRIDE.includes(validated.statusOverrideStt)) {
        validated.statusOverrideStt = DEFAULT_SETTINGS.statusOverrideStt;
    }
    if (!VALID_STATUS_OVERRIDE.includes(validated.statusOverrideTts)) {
        validated.statusOverrideTts = DEFAULT_SETTINGS.statusOverrideTts;
    }
    
    // Ensure booleans
    validated.autoListen = Boolean(validated.autoListen);
    validated.showTimestamps = Boolean(validated.showTimestamps);
    validated.showPromptFeedback = Boolean(validated.showPromptFeedback);
    validated.reducedMotion = Boolean(validated.reducedMotion);
    validated.emitEmotionTags = Boolean(validated.emitEmotionTags);

    validated.wakeWordEnabled = Boolean(validated.wakeWordEnabled);
    validated.wakeWord = (typeof validated.wakeWord === 'string' && validated.wakeWord.trim())
        ? validated.wakeWord.trim()
        : DEFAULT_SETTINGS.wakeWord;

    validated.bargeInEnabled = (validated.bargeInEnabled === false) ? false : true;
    
    return validated;
}

/**
 * Get volume as a 0-1 float for audio API
 * @returns {number} Volume 0-1
 */
export function getVolumeFloat() {
    return currentSettings.volume / 100;
}

/**
 * Get voice speed as a multiplier (0.5 to 2.0)
 * @returns {number} Speed multiplier
 */
export function getVoiceSpeedMultiplier() {
    return currentSettings.voiceSpeed / 100;
}

/**
 * Export valid themes for use by theme module
 */
export const THEMES = VALID_OPTIONS.theme;

// Export dynamic voices helper (legacy compatibility)
export const VOICES = () => [...VALID_VOICES];

/**
 * Export valid LLM backends
 */
export const LLM_BACKENDS = VALID_OPTIONS.llmBackend;

/**
 * Get the active API URL based on current backend setting
 * @returns {string} The active API URL
 */
export function getActiveApiUrl() {
    const backend = currentSettings.llmBackend;
    switch (backend) {
        case 'lmstudio':
            return currentSettings.lmstudioUrl;
        case 'openai':
            return currentSettings.openaiUrl;
        case 'ollama':
        default:
            return currentSettings.ollamaUrl;
    }
}
