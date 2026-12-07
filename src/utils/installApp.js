/** Makes the whole site installable as the "OVD" app. The service worker only handles Voice pages and the share target. */
export function setupInstallableApp() {
  if (typeof document === 'undefined') return;
  const add = (sel, make) => { if (!document.head.querySelector(sel)) document.head.appendChild(make()); };
  add('link[rel="manifest"]', () => Object.assign(document.createElement('link'), { rel: 'manifest', href: '/voice.webmanifest' }));
  add('meta[name="apple-mobile-web-app-capable"]', () => Object.assign(document.createElement('meta'), { name: 'apple-mobile-web-app-capable', content: 'yes' }));
  add('meta[name="apple-mobile-web-app-title"]', () => Object.assign(document.createElement('meta'), { name: 'apple-mobile-web-app-title', content: 'OVD' }));
  if ('serviceWorker' in navigator && window.location.protocol === 'https:') {
    const register = () => navigator.serviceWorker.register('/voice-sw.js').catch(() => {});
    if (document.readyState === 'complete') register(); else window.addEventListener('load', register, { once: true });
  }
}
