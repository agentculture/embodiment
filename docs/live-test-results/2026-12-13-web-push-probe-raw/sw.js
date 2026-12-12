// Throwaway service worker for the D5 web push probe. The server replaces the version.
const VERSION = '__SW_VERSION__';

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('message', (event) => {
  if (event.data === 'version') event.source.postMessage({ sw: VERSION });
});

self.addEventListener('push', (event) => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (e) { data = {}; }
  const count = Number(data.count) || 1;
  const body = `${count} ${data.level === 'urgent' ? 'waiting' : 'new'}`;
  event.waitUntil(
    self.registration.showNotification('Gwen probe', { body, tag: 'gwen-probe', data: { sw: VERSION, sent: data.sw } })
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow('/'));
});
