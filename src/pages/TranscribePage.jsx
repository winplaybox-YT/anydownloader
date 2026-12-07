import React, { useEffect } from 'react';
import { Link } from 'react-router-dom';
import { ShieldCheck, Languages, Sparkles, Smartphone } from 'lucide-react';
import TranscribeTool from '../components/TranscribeTool.jsx';
import InstallAppButton from '../components/InstallAppButton.jsx';
import { TRANSCRIBE_TOOLS, TRANSCRIBE_GROUPS } from '../data/transcribeTools.js';
import { SITE } from '../seo/pageMeta.js';

const DEFAULT_STEPS = {
  record: [['Tap record', 'Allow the microphone and start speaking.'], ['Stop when done', 'OVD turns your speech into clean, punctuated text.'], ['Use it', 'Copy, export to Word, or summarize and translate with AI.']],
  upload: [['Choose a file', 'Pick any audio or video file from your phone or computer.'], ['Wait a moment', 'OVD detects the language and transcribes it.'], ['Export', 'Copy the text or download TXT, Word, SRT or VTT.']],
  link: [['Copy the link', 'Open the video, tap Share and copy the link.'], ['Paste it here', 'Paste the link in the box above and tap Transcribe.'], ['Get the text', 'Copy the transcript or summarize it with AI.']],
};

function headTag(sel, make) {
  let el = document.head.querySelector(sel);
  if (!el) { el = make(); el.dataset.ovdVoice = '1'; document.head.appendChild(el); }
  return el;
}

/** PWA bits are added only on OVD Voice pages so the downloader pages stay exactly as they are. */
function useVoiceApp() {
  useEffect(() => {
    headTag('link[rel="manifest"]', () => Object.assign(document.createElement('link'), { rel: 'manifest', href: '/voice.webmanifest' }));
    headTag('meta[name="apple-mobile-web-app-capable"]', () => Object.assign(document.createElement('meta'), { name: 'apple-mobile-web-app-capable', content: 'yes' }));
    headTag('meta[name="apple-mobile-web-app-title"]', () => Object.assign(document.createElement('meta'), { name: 'apple-mobile-web-app-title', content: 'OVD Voice' }));
    if ('serviceWorker' in navigator && window.location.protocol === 'https:') navigator.serviceWorker.register('/voice-sw.js').catch(() => {});
    return () => document.head.querySelectorAll('[data-ovd-voice]').forEach((el) => el.remove());
  }, []);
}

export default function TranscribePage({ tool }) {
  useVoiceApp();
  const steps = tool.steps || DEFAULT_STEPS[tool.mode];
  useEffect(() => {
    const el = document.getElementById('ld-voice') || Object.assign(document.createElement('script'), { id: 'ld-voice', type: 'application/ld+json' });
    el.text = JSON.stringify([
      { '@context': 'https://schema.org', '@type': 'WebApplication', name: tool.label, url: SITE + tool.path, applicationCategory: 'UtilitiesApplication', operatingSystem: 'Web, Android, iOS, Windows, macOS', offers: { '@type': 'Offer', price: '0', priceCurrency: 'USD' } },
      { '@context': 'https://schema.org', '@type': 'HowTo', name: tool.h1, step: steps.map(([name, text]) => ({ '@type': 'HowToStep', name, text })) },
      { '@context': 'https://schema.org', '@type': 'FAQPage', mainEntity: tool.faqs.map((f) => ({ '@type': 'Question', name: f.q, acceptedAnswer: { '@type': 'Answer', text: f.a } })) },
    ]);
    document.head.appendChild(el);
    return () => el.remove();
  }, [tool, steps]);

  return (
    <div className="max-w-4xl mx-auto px-4 sm:px-6 py-10">
      <p className="text-xs font-bold uppercase tracking-wider text-[var(--text-muted)]">OVD Voice</p>
      <h1 className="mt-2 text-3xl sm:text-4xl font-extrabold tracking-tight text-[var(--text)]" style={{ fontFamily: 'var(--font-display)' }}>{tool.h1}</h1>
      <p className="mt-3 text-[var(--text-muted)] leading-relaxed">{tool.intro}</p>
      <ul className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-sm text-[var(--text-muted)]">
        <li className="flex items-center gap-1.5"><Languages className="w-4 h-4" />90+ languages</li>
        <li className="flex items-center gap-1.5"><Sparkles className="w-4 h-4" />AI summary and translation</li>
        <li className="flex items-center gap-1.5"><ShieldCheck className="w-4 h-4" />Files deleted after transcription</li>
        <li className="flex items-center gap-1.5"><Smartphone className="w-4 h-4" />Works as a phone app</li>
      </ul>
      <div className="mt-4"><InstallAppButton /></div>
      <div className="mt-6"><TranscribeTool mode={tool.mode} accept={tool.accept} placeholder={tool.placeholder} /></div>

      <section className="mt-12">
        <h2 className="text-2xl font-bold text-[var(--text)]">How it works</h2>
        <ol className="mt-4 grid gap-4 sm:grid-cols-3">
          {steps.map(([name, text], i) => (
            <li key={name} className="rounded-xl border border-[var(--border)] p-4">
              <span className="text-sm font-bold text-[var(--text-muted)]">Step {i + 1}</span>
              <h3 className="mt-1 font-semibold text-[var(--text)]">{name}</h3>
              <p className="mt-1 text-sm text-[var(--text-muted)]">{text}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className="mt-12">
        <h2 className="text-2xl font-bold text-[var(--text)]">Frequently asked questions</h2>
        <div className="mt-4 divide-y divide-[var(--border)] rounded-xl border border-[var(--border)]">
          {tool.faqs.map((f) => (
            <details key={f.q} className="p-4 group">
              <summary className="font-semibold text-[var(--text)] cursor-pointer">{f.q}</summary>
              <p className="mt-2 text-sm text-[var(--text-muted)] leading-relaxed">{f.a}</p>
            </details>
          ))}
        </div>
      </section>

      <nav aria-label="More transcription tools" className="mt-12">
        <h2 className="text-2xl font-bold text-[var(--text)]">More free transcription tools</h2>
        <div className="mt-4 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          {TRANSCRIBE_GROUPS.map((g) => (
            <div key={g}>
              <h3 className="text-sm font-bold text-[var(--text)]">{g}</h3>
              <ul className="mt-2 space-y-1.5">
                {TRANSCRIBE_TOOLS.filter((t) => t.group === g && t.path !== tool.path).map((t) => (
                  <li key={t.path}><Link to={t.path} className="text-sm text-[var(--text-muted)] hover:text-[var(--accent)]">{t.label}</Link></li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </nav>
    </div>
  );
}
