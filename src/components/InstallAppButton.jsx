import React, { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { Download, Share, Smartphone, X } from 'lucide-react';

// Chrome fires this once, early; keep it so a button mounted later can still use it.
let deferred = null;
const listeners = new Set();
if (typeof window !== 'undefined') {
  window.addEventListener('beforeinstallprompt', (e) => { e.preventDefault(); deferred = e; listeners.forEach((fn) => fn()); });
  window.addEventListener('appinstalled', () => { deferred = null; listeners.forEach((fn) => fn()); });
}

const standalone = () => typeof window !== 'undefined'
  && (window.matchMedia?.('(display-mode: standalone)').matches || window.navigator.standalone === true);
const isIos = () => typeof navigator !== 'undefined'
  && (/iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1));

export default function InstallAppButton() {
  const [, rerender] = useState(0);
  const [help, setHelp] = useState(false);
  const [installed, setInstalled] = useState(standalone());
  const { hash, key } = useLocation();
  const btn = useRef(null);

  useEffect(() => {
    const fn = () => { rerender((n) => n + 1); if (!deferred && standalone()) setInstalled(true); };
    listeners.add(fn);
    return () => listeners.delete(fn);
  }, []);

  useEffect(() => {
    if (hash !== '#install-app') return;
    setHelp(!deferred);
    btn.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    btn.current?.focus({ preventScroll: true });
  }, [hash, key]);

  if (installed) return null;

  async function install() {
    if (!deferred) { setHelp((h) => !h); return; }
    deferred.prompt();
    const { outcome } = await deferred.userChoice.catch(() => ({}));
    if (outcome === 'accepted') setInstalled(true);
    deferred = null;
    rerender((n) => n + 1);
  }

  return (
    <div id="install-app" className="scroll-mt-24">
      <button type="button" ref={btn} onClick={install}
        className="inline-flex items-center gap-2 rounded-full bg-[var(--primary)] text-[var(--on-primary)] px-4 py-2 text-sm font-bold shadow-sm hover:opacity-90">
        {deferred ? <Download className="w-4 h-4" /> : <Smartphone className="w-4 h-4" />}
        Install the OVD Voice app
      </button>
      {help && (
        <div role="dialog" aria-label="How to install" className="mt-3 max-w-md rounded-2xl border border-[var(--border)] bg-[var(--surface)] p-4 text-sm text-[var(--text)]">
          <div className="flex items-start justify-between gap-3">
            <b>Install in 2 taps - free, no app store</b>
            <button type="button" aria-label="Close" onClick={() => setHelp(false)}><X className="w-4 h-4" /></button>
          </div>
          {isIos() ? (
            <ol className="mt-2 list-decimal pl-5 space-y-1 text-[var(--text-muted)]">
              <li>Open this page in <b>Safari</b>.</li>
              <li>Tap <Share className="inline w-4 h-4 align-[-3px]" /> <b>Share</b>, then <b>Add to Home Screen</b>.</li>
            </ol>
          ) : (
            <ol className="mt-2 list-decimal pl-5 space-y-1 text-[var(--text-muted)]">
              <li>Open this page in <b>Chrome</b> or <b>Edge</b>.</li>
              <li>Tap the menu <b>⋮</b>, then <b>Install app</b> (or <b>Add to Home screen</b>).</li>
            </ol>
          )}
          <p className="mt-2 text-xs text-[var(--text-muted)]">Then share WhatsApp or Telegram voice notes straight to OVD Voice to get the text.</p>
        </div>
      )}
    </div>
  );
}
