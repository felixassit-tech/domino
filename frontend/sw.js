/**
 * Voice Agent Service Worker
 * Provides offline caching for the PWA shell
 */

const CACHE_NAME = 'voice-agent-v8';
const STATIC_ASSETS = [
    '/',
    '/admin.html',           // admin dashboard
    '/static/style.css',
    '/static/admin.js',      // admin UI
    '/static/app.module.js',
    '/static/audio.module.js',
    '/static/utils.js',
    '/static/settings.js',
    '/static/theme.js',
    '/static/avatar.js',
    '/static/notifications.js',
];

// Dev-mode: on localhost/127.0.0.1 we prefer correctness over offline caching.
// Service workers can keep serving stale JS/CSS even after a hard reload.
// By disabling runtime caching in dev, every refresh pulls the latest assets.
const IS_DEV = (() => {
    try {
        const host = self.location?.hostname;
        // NOTE: 0.0.0.0 is not a routable client hostname in most setups,
        // but some local/proxy environments do use it. Treat it as dev.
        return host === 'localhost' || host === '127.0.0.1' || host === '0.0.0.0';
    } catch {
        return false;
    }
})();

function isVersionedStaticAsset(requestUrl) {
    try {
        const url = new URL(requestUrl);
        return url.pathname.startsWith('/static/') && url.searchParams.has('v');
    } catch {
        return false;
    }
}

// Install - cache static assets
self.addEventListener('install', (event) => {
    // In dev, don't pre-cache (it creates "why didn't my refresh update?" confusion).
    if (IS_DEV) {
        event.waitUntil(self.skipWaiting());
        return;
    }

    event.waitUntil(
        caches.open(CACHE_NAME)
            .then((cache) => {
                console.log('Service Worker: Caching static assets');
                return cache.addAll(STATIC_ASSETS);
            })
            .then(() => self.skipWaiting())
    );
});

// Activate - clean old caches
self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys()
            .then((cacheNames) => {
                return Promise.all(
                    cacheNames
                        .filter((name) => name !== CACHE_NAME)
                        .map((name) => caches.delete(name))
                );
            })
            .then(() => {
                // In dev, also delete our own cache to ensure we never serve stale assets.
                if (IS_DEV) {
                    return caches.delete(CACHE_NAME);
                }
            })
            .then(() => self.clients.claim())
    );
});

// Fetch - serve from cache first, network fallback
self.addEventListener('fetch', (event) => {
    // Skip WebSocket requests and POST
    if (
        event.request.url.includes('/ws') ||
        event.request.method !== 'GET'
    ) {
        return;
    }

    // In dev, always go to network for static assets and avoid caching.
    // (We still allow the SW to exist for installability, but it shouldn't interfere.)
    if (IS_DEV) {
        if (new URL(event.request.url).pathname.startsWith('/static/')) {
            event.respondWith(fetch(event.request, { cache: 'no-store' }));
            return;
        }
    }

    // If the page requested a versioned static asset (e.g. style.css?v=19), prefer the network.
    // This avoids serving stale assets from the SW cache after a deploy/update.
    if (isVersionedStaticAsset(event.request.url)) {
        event.respondWith(
            fetch(event.request)
                .then((response) => {
                    if (response && response.status === 200) {
                        const responseToCache = response.clone();
                        caches.open(CACHE_NAME)
                            .then((cache) => cache.put(event.request, responseToCache));
                    }
                    return response;
                })
                .catch(() => caches.match(event.request))
        );
        return;
    }
    
    event.respondWith(
        caches.match(event.request)
            .then((cachedResponse) => {
                if (cachedResponse) {
                    // Return cache hit
                    return cachedResponse;
                }
                
                // Fetch from network
                return fetch(event.request)
                    .then((response) => {
                        // Don't cache non-ok responses or opaque responses
                        if (!response || response.status !== 200) {
                            return response;
                        }
                        
                        // Cache successful responses for static assets
                        const url = new URL(event.request.url);
                        if (url.pathname.startsWith('/static/')) {
                            const responseToCache = response.clone();
                            caches.open(CACHE_NAME)
                                .then((cache) => {
                                    cache.put(event.request, responseToCache);
                                });
                        }
                        
                        return response;
                    });
            })
            .catch(() => {
                // Return offline page if available
                return caches.match('/');
            })
    );
});
