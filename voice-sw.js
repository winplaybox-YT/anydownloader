// OVD app service worker. It only touches OVD Voice pages and the share target;
// every other request (downloader pages, assets, API) goes straight to the network untouched.
const SHELL = 'ovd-voice-shell-v1';
const VOICE = /^\/(voice-to-text|speech-to-text|mp3-to-text|video-to-text|audio-to-text|m4a-to-text|audio-to-word|meeting-transcription|voice-memo-to-text|teams-meeting-transcript|lecture-transcription|youtube-to-text|instagram-reel-to-text|instagram-video-transcript|translate-voice-message|whatsapp-voice-to-text|telegram-voice-to-text)\/?$/;

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

async function share(request) {
  const form = await request.formData();
  const file = form.get('file');
  const cache = await caches.open('ovd-voice-share');
  const text = `${form.get('url') || ''} ${form.get('text') || ''}`;
  const url = (text.match(/https?:\/\/\S+/) || [''])[0];
  if (file && typeof file !== 'string') await cache.put('/__share/file', new Response(file, { headers: { 'Content-Type': file.type || 'application/octet-stream' } }));
  await cache.put('/__share/meta', new Response(JSON.stringify({ name: file && file.name, url })));
  if (file && typeof file !== 'string') return Response.redirect('/audio-to-text?shared=1', 303);
  return Response.redirect(url ? `/?url=${encodeURIComponent(url)}` : '/voice-to-text?shared=1', 303); // links open in the downloader
}

async function page(request) {
  const cache = await caches.open(SHELL);
  try {
    const res = await fetch(request);
    if (res.ok) cache.put('/voice-to-text', res.clone());
    return res;
  } catch {
    return (await cache.match('/voice-to-text')) || Response.error();
  }
}

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;
  if (e.request.method === 'POST' && url.pathname === '/voice-share') return e.respondWith(share(e.request));
  if (e.request.mode === 'navigate' && VOICE.test(url.pathname)) e.respondWith(page(e.request));
});
