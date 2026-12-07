import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Mic, Square, Upload, Link2, Loader2, Copy, Check, FileText, FileType2, Captions, Share2, Sparkles, Languages,
  Trash2, History, ListChecks, Mail, Wand2, AlignLeft, Hash, Heading, X, ClipboardPaste, ChevronDown, Lock, Crown,
} from 'lucide-react';
import { Link } from 'react-router-dom';
import { startUpload, startLink, pollJob, runAi, findMedia, getQuota } from '../utils/transcribeApi.js';
import { resolveMedia } from '../utils/resolveMedia.js';
import { toSrt, toVtt, toTimestamped, toDocx, download, safeName, clock } from '../utils/transcriptExport.js';
import { SPOKEN_LANGUAGES, TRANSLATE_LANGUAGES } from '../data/transcribeTools.js';

const HISTORY_KEY = 'ovd_voice_history';
const RESOLVE_FIRST = /instagram\.com|tiktok\.com|facebook\.com|fb\.watch|threads\.(net|com)|(twitter|x)\.com|pinterest\.|pin\.it|reddit\.com|snapchat\.com/i;
const STAGES = { queued: 'Waiting in line', preparing: 'Preparing', downloading: 'Downloading', extracting: 'Reading audio', transcribing: 'Transcribing', uploading: 'Uploading' };
const AI = [
  ['summary', 'Summary', Sparkles], ['bullets', 'Notes', AlignLeft], ['action_items', 'Action items', ListChecks],
  ['clean', 'Clean up', Wand2], ['email', 'Email', Mail], ['social', 'Social post', Hash], ['title', 'Titles', Heading],
];

const loadHistory = () => { try { return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch { return []; } };
const saveHistory = (h) => { try { localStorage.setItem(HISTORY_KEY, JSON.stringify(h.slice(0, 30))); } catch { /* quota */ } };

function Btn({ onClick, icon: Icon, children, primary, disabled, title }) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} title={title}
      className={`inline-flex items-center gap-1.5 h-10 px-3.5 rounded-xl text-sm font-semibold transition-colors disabled:opacity-50 cursor-pointer ${
        primary ? 'bg-[var(--primary)] text-[var(--on-primary)] hover:opacity-90' : 'border border-[var(--border)] bg-[var(--surface)] text-[var(--text)] hover:bg-[var(--bg-alt)]'}`}>
      {Icon && <Icon className="w-4 h-4" />}{children}
    </button>
  );
}

const hrs = (m) => (m >= 60 ? `${+(m / 60).toFixed(1)} h` : `${Math.round(m)} min`);

function PlanStrip({ q }) {
  if (!q || q.unlimited) return null;
  const left = q.paid
    ? `${hrs(Math.max(0, q.included_minutes - q.used_minutes))} of ${hrs(q.included_minutes)} left ${q.period === 'day' ? 'today' : 'this month'}`
    : `${Math.max(0, q.daily - q.files_today)} of ${q.daily} free transcripts left today`;
  return (
    <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--bg-alt)] px-4 py-2.5 text-xs text-[var(--text-muted)]">
      <span><b className="text-[var(--text)]">{q.name}</b> · up to {hrs(q.max_minutes)} per file · {left}</span>
      {!q.paid && <Link to="/pricing" className="inline-flex items-center gap-1 font-bold text-[var(--accent)]"><Crown className="w-3.5 h-3.5" />Unlock hours, translation & Word</Link>}
    </div>
  );
}

function CopyBtn({ text, label = 'Copy' }) {
  const [done, setDone] = useState(false);
  return <Btn icon={done ? Check : Copy} onClick={async () => { try { await navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* denied */ } }}>{done ? 'Copied' : label}</Btn>;
}

export default function TranscribeTool({ mode = 'record', accept, placeholder }) {
  const [tab, setTab] = useState(mode);
  const [language, setLanguage] = useState('auto');
  const [busy, setBusy] = useState(null); // {stage, progress}
  const [error, setError] = useState('');
  const [upgradeFor, setUpgradeFor] = useState('');
  const [quota, setQuota] = useState(null);
  const [result, setResult] = useState(null);
  const [text, setText] = useState('');
  const [view, setView] = useState('text');
  const [link, setLink] = useState('');
  const [history, setHistory] = useState(loadHistory);
  const [ai, setAi] = useState({});
  const [aiBusy, setAiBusy] = useState('');
  const [target, setTarget] = useState('English');
  const [rec, setRec] = useState(null); // {start}
  const [elapsed, setElapsed] = useState(0);
  const [live, setLive] = useState('');
  const [drag, setDrag] = useState(false);
  const recorder = useRef(null);
  const speech = useRef(null);
  const fileInput = useRef(null);
  const resultRef = useRef(null);

  useEffect(() => { setTab(mode); setError(''); }, [mode]);
  useEffect(() => { getQuota().then(setQuota); }, []);
  const fail = (e) => { setBusy(null); setError(e.message); setUpgradeFor(e.upgrade ? e.message : ''); };
  const paid = !!quota?.paid;
  useEffect(() => {
    if (!rec) return undefined;
    const t = setInterval(() => setElapsed((Date.now() - rec.start) / 1000), 250);
    return () => clearInterval(t);
  }, [rec]);

  const finish = useCallback((res, title) => {
    if (!res?.text?.trim()) { setBusy(null); setError('No speech was found in this audio. Try a clip where someone is talking.'); return; }
    const entry = { id: Date.now().toString(36), title: res.title || title || 'Transcript', date: Date.now(), ...res };
    setResult(entry); setText(res.text); setAi({}); setView('text'); setBusy(null);
    setHistory((h) => { const n = [entry, ...h.filter((x) => x.id !== entry.id)]; saveHistory(n); return n; });
    requestAnimationFrame(() => resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
  }, []);

  const track = (job) => setBusy({ stage: job.stage || job.status, progress: job.progress || 0 });

  const transcribeFile = useCallback(async (file, title) => {
    if (!file) return;
    setError(''); setResult(null); setBusy({ stage: 'uploading', progress: 0 });
    try {
      const { job, token } = await startUpload(file, language, (f) => setBusy({ stage: 'uploading', progress: Math.round(f * 100) }));
      finish(await pollJob(job.id, token, { onProgress: track }), title || file.name);
    } catch (e) { fail(e); } finally { getQuota().then(setQuota); }
  }, [language, finish]);

  const transcribeLink = async () => {
    const url = link.trim();
    if (!url) { setError('Paste a link first.'); return; }
    setError(''); setResult(null); setBusy({ stage: 'preparing', progress: 2 });
    try {
      // Social posts: get the direct media file from our fast downloader first, so the server skips yt-dlp.
      let media = null;
      if (RESOLVE_FIRST.test(url) && !/(twitter|x)\.com\/.*\/video\/\d+/i.test(url)) { // indexed X posts: let yt-dlp pick the exact video
        const r = await resolveMedia(url).catch(() => null);
        media = findMedia(r?.data);
      }
      const { job, token } = await startLink(url, language, media);
      finish(await pollJob(job.id, token, { onProgress: track }), url);
    } catch (e) { fail(e); } finally { getQuota().then(setQuota); }
  };

  const pasteLink = async () => {
    try { const t = (await navigator.clipboard.readText()).trim(); if (t) { setLink(t); setError(''); } } catch { /* permission denied */ }
  };

  // Files shared to the installed app (Android share sheet) arrive via the service worker cache.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (!params.has('shared') || !('caches' in window)) return;
    (async () => {
      const cache = await caches.open('ovd-voice-share');
      const fileRes = await cache.match('/__share/file');
      const meta = await (await cache.match('/__share/meta'))?.json().catch(() => ({}));
      await cache.delete('/__share/file'); await cache.delete('/__share/meta');
      if (fileRes) {
        const blob = await fileRes.blob();
        setTab('upload');
        transcribeFile(new File([blob], meta?.name || 'shared-audio', { type: blob.type }), meta?.name);
      } else if (meta?.url) { setTab('link'); setLink(meta.url); }
    })().catch(() => {});
    window.history.replaceState(null, '', window.location.pathname);
  }, [transcribeFile]);

  const startRec = async () => {
    setError('');
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError('Recording is not supported in this browser. Upload a file instead.'); return;
    }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); } catch {
      setError('Microphone access was blocked. Allow the microphone in your browser settings and try again.'); return;
    }
    const type = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm', 'audio/ogg'].find((t) => MediaRecorder.isTypeSupported?.(t)) || '';
    const mr = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    const chunks = [];
    mr.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    mr.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      const mime = mr.mimeType || type || 'audio/webm';
      const ext = mime.includes('mp4') ? 'm4a' : mime.includes('ogg') ? 'ogg' : 'webm';
      const stamp = new Date().toLocaleString();
      transcribeFile(new File(chunks, `recording.${ext}`, { type: mime }), `Recording ${stamp}`);
    };
    mr.start(1000);
    recorder.current = mr;
    setLive(''); setElapsed(0); setRec({ start: Date.now() });
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (SR) {
      try {
        const s = new SR();
        s.continuous = true; s.interimResults = true;
        if (language !== 'auto') s.lang = language;
        let final = '';
        s.onresult = (e) => {
          let interim = '';
          for (let i = e.resultIndex; i < e.results.length; i++) {
            if (e.results[i].isFinal) final += e.results[i][0].transcript + ' '; else interim += e.results[i][0].transcript;
          }
          setLive(final + interim);
        };
        s.onend = () => { if (recorder.current?.state === 'recording') { try { s.start(); } catch { /* already */ } } };
        s.start();
        speech.current = s;
      } catch { speech.current = null; }
    }
  };

  const stopRec = () => {
    const mr = recorder.current;
    recorder.current = null;
    try { speech.current?.stop(); } catch { /* ignore */ }
    speech.current = null;
    setRec(null);
    if (mr && mr.state !== 'inactive') mr.stop();
  };
  useEffect(() => () => { try { recorder.current?.stop(); speech.current?.stop(); } catch { /* unmount */ } }, []);

  const doAi = async (action) => {
    if (action === 'translate' && quota && !paid) {
      setAi((a) => ({ ...a, translate: { label: 'Translation', text: 'Translation is part of the paid plans.', error: true, upgrade: true } }));
      return;
    }
    setAiBusy(action);
    try {
      const out = await runAi(text, action, action === 'translate' ? target : undefined);
      setAi((a) => ({ ...a, [action]: { label: action === 'translate' ? `Translation (${target})` : AI.find((x) => x[0] === action)?.[1], text: out } }));
    } catch (e) {
      setAi((a) => ({ ...a, [action]: { label: 'Error', text: e.message, error: true, upgrade: !!e.upgrade } }));
    } finally { setAiBusy(''); }
  };

  const segs = result?.segments || [];
  const name = safeName(result?.title);
  const paragraphs = text.split(/\n+/).filter(Boolean);
  const tabs = [['record', 'Record', Mic], ['upload', 'Upload', Upload], ['link', 'Link', Link2]];

  return (
    <div className="w-full">
      <div className="rounded-3xl border border-[var(--border)] bg-[var(--surface)] shadow-[var(--shadow-2)] p-3 sm:p-6">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div role="tablist" className="grid grid-cols-3 sm:inline-flex w-full sm:w-auto p-1 rounded-2xl bg-[var(--bg-alt)]">
            {tabs.map(([id, label, Icon]) => (
              <button key={id} role="tab" type="button" aria-selected={tab === id} onClick={() => { if (!rec) { setTab(id); setError(''); } }}
                className={`inline-flex items-center justify-center gap-1.5 h-11 px-2 sm:px-4 rounded-xl text-[13px] sm:text-sm font-semibold whitespace-nowrap transition-all cursor-pointer ${tab === id ? 'bg-[var(--primary)] text-[var(--on-primary)] shadow-[var(--shadow-1)]' : 'text-[var(--text-muted)] hover:text-[var(--text)]'}`}>
                <Icon className="w-4 h-4 shrink-0" />{label}
              </button>
            ))}
          </div>
          <label className="relative flex items-center w-full sm:w-56">
            <Languages className="absolute left-3 w-4 h-4 text-[var(--text-muted)] pointer-events-none" />
            <select value={language} onChange={(e) => setLanguage(e.target.value)} disabled={!!busy || !!rec} aria-label="Spoken language"
              className="w-full h-11 appearance-none rounded-xl border border-[var(--border)] bg-[var(--bg)] text-[var(--text)] pl-9 pr-8 text-sm font-medium cursor-pointer">
              {SPOKEN_LANGUAGES.map(([v, l]) => <option key={v} value={v}>{v === 'auto' ? 'Language: auto-detect' : l}</option>)}
            </select>
            <ChevronDown className="absolute right-3 w-4 h-4 text-[var(--text-muted)] pointer-events-none" />
          </label>
        </div>

        <div className="mt-5">
          {tab === 'record' && (
            <div className="flex flex-col items-center text-center py-6">
              <button type="button" onClick={rec ? stopRec : startRec} disabled={!!busy}
                aria-label={rec ? 'Stop recording' : 'Start recording'}
                className={`w-28 h-28 rounded-full grid place-items-center text-white transition-transform hover:scale-105 active:scale-95 disabled:opacity-50 cursor-pointer ring-8 ${rec ? 'bg-[var(--negative)] ring-[var(--negative-bg)] animate-pulse' : 'bg-[var(--primary)] ring-[var(--bg-alt)] shadow-[var(--shadow-2)]'}`}>
                {rec ? <Square className="w-9 h-9 text-white" fill="currentColor" /> : <Mic className="w-10 h-10 text-[var(--on-primary)]" />}
              </button>
              <p className="mt-3 font-semibold text-[var(--text)]">{rec ? `Recording ${clock(elapsed)} - tap to stop` : 'Tap to record'}</p>
              <p className="text-sm text-[var(--text-muted)]">Meetings, lectures, voice notes, ideas.{quota?.max_minutes ? ` Up to ${hrs(quota.max_minutes)} on your plan.` : ''}</p>
              {rec && (
                <div aria-live="polite" className="mt-4 w-full min-h-16 rounded-xl bg-[var(--bg-alt)] p-3 text-left text-sm text-[var(--text-muted)]">
                  {live || (window.SpeechRecognition || window.webkitSpeechRecognition ? 'Listening...' : 'Live preview is not available in this browser. The full transcript appears when you stop.')}
                </div>
              )}
            </div>
          )}

          {tab === 'upload' && (
            <div onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)}
              onDrop={(e) => { e.preventDefault(); setDrag(false); transcribeFile(e.dataTransfer.files?.[0]); }}
              className={`rounded-xl border-2 border-dashed p-8 text-center ${drag ? 'border-[var(--text)] bg-[var(--bg-alt)]' : 'border-[var(--border)]'}`}>
              <Upload className="w-8 h-8 mx-auto text-[var(--text-muted)]" />
              <p className="mt-2 font-semibold text-[var(--text)]">Drop an audio or video file here</p>
              <p className="text-sm text-[var(--text-muted)]">MP3, M4A, WAV, OGG/OPUS (WhatsApp, Telegram), MP4, MOV, WEBM. Up to 200 MB.</p>
              <input ref={fileInput} type="file" className="hidden" accept={accept || 'audio/*,video/*,.opus,.oga,.ogg,.amr,.m4a'}
                onChange={(e) => { transcribeFile(e.target.files?.[0]); e.target.value = ''; }} />
              <div className="mt-4"><Btn primary icon={Upload} disabled={!!busy} onClick={() => fileInput.current?.click()}>Choose file</Btn></div>
            </div>
          )}

          {tab === 'link' && (
            <form onSubmit={(e) => { e.preventDefault(); transcribeLink(); }} className="flex flex-col gap-3">
              <div className="flex items-center gap-2 rounded-2xl border-2 border-[var(--border)] bg-[var(--bg)] pl-4 pr-2 h-14 focus-within:border-[var(--text)] transition-colors">
                <Link2 className="w-5 h-5 shrink-0 text-[var(--text-muted)]" />
                <input type="url" inputMode="url" value={link} onChange={(e) => setLink(e.target.value)} required aria-label="Video link"
                  placeholder={placeholder || 'Paste a YouTube, Instagram, TikTok or X link'}
                  className="flex-1 min-w-0 h-full bg-transparent text-[15px] text-[var(--text)] outline-none placeholder:text-[var(--text-muted)]" />
                {link ? (
                  <button type="button" aria-label="Clear link" onClick={() => { setLink(''); setError(''); }} className="p-2 rounded-lg text-[var(--text-muted)] hover:bg-[var(--bg-alt)] cursor-pointer"><X className="w-4 h-4" /></button>
                ) : (
                  <button type="button" onClick={pasteLink} className="inline-flex items-center gap-1.5 h-10 px-3 rounded-xl bg-[var(--bg-alt)] text-sm font-semibold text-[var(--text)] cursor-pointer"><ClipboardPaste className="w-4 h-4" />Paste</button>
                )}
              </div>
              <button type="submit" disabled={!!busy} className="inline-flex items-center justify-center gap-2 h-14 rounded-2xl bg-[var(--primary)] text-[var(--on-primary)] text-base font-bold shadow-[var(--shadow-1)] hover:opacity-90 disabled:opacity-50 cursor-pointer">
                {busy ? <Loader2 className="w-5 h-5 animate-spin" /> : <Sparkles className="w-5 h-5" />}{busy ? 'Working...' : 'Transcribe'}
              </button>
            </form>
          )}
        </div>

        {busy && (
          <div className="mt-5 rounded-2xl bg-[var(--bg-alt)] p-4" aria-live="polite">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text)]"><Loader2 className="w-4 h-4 animate-spin" />{STAGES[busy.stage] || 'Working'}... {busy.progress}%</div>
            <div className="mt-2 h-2 rounded-full bg-[var(--bg-alt)] overflow-hidden"><div className="h-full bg-[var(--primary)] transition-all" style={{ width: `${Math.max(3, busy.progress)}%` }} /></div>
          </div>
        )}
        {error && <p role="alert" className="mt-4 flex items-start gap-2 rounded-2xl bg-[var(--negative-bg)] text-[var(--negative)] px-4 py-3 text-sm font-medium"><X className="w-4 h-4 mt-0.5 shrink-0" /><span>{error}{upgradeFor === error && <> <Link to="/pricing" className="underline font-bold">See plans</Link></>}</span></p>}
        <PlanStrip q={quota} />
      </div>

      {result && (
        <section ref={resultRef} aria-label="Transcript" className="mt-6 rounded-[var(--r-lg)] border border-[var(--border)] bg-[var(--surface)] p-4 sm:p-6 scroll-mt-24">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-lg font-bold text-[var(--text)] truncate">{result.title}</h2>
              <p className="text-xs text-[var(--text-muted)]">{clock(result.duration)} - {result.words} words - language: {result.language || 'auto'}</p>
            </div>
            <div className="inline-flex p-1 rounded-xl bg-[var(--bg-alt)] text-sm">
              {[['text', 'Text'], ['time', 'Timestamps']].map(([v, l]) => (
                <button key={v} type="button" onClick={() => setView(v)} className={`h-8 px-3 rounded-lg font-semibold cursor-pointer ${view === v ? 'bg-[var(--surface)] text-[var(--text)]' : 'text-[var(--text-muted)]'}`}>{l}</button>
              ))}
            </div>
          </div>
          {!result.text && <p className="mt-4 text-sm text-[var(--warning)]">No speech was detected in this file.</p>}
          {view === 'text' ? (
            <textarea value={text} onChange={(e) => setText(e.target.value)} rows={10} aria-label="Transcript text"
              className="mt-4 w-full rounded-xl border border-[var(--border)] bg-[var(--bg)] p-4 text-[var(--text)] leading-relaxed outline-none focus:shadow-[var(--glow)]" />
          ) : (
            <ol className="mt-4 max-h-96 overflow-auto space-y-2 text-sm">
              {segs.map((g, i) => <li key={i} className="flex gap-3"><span className="font-mono text-[var(--text-muted)] shrink-0">{clock(g.s)}</span><span className="text-[var(--text)]">{g.t}</span></li>)}
            </ol>
          )}
          <div className="mt-4 flex flex-wrap gap-2">
            <CopyBtn text={view === 'text' ? text : toTimestamped(segs)} />
            <Btn icon={FileText} onClick={() => download(`${name}.txt`, text)}>TXT</Btn>
            {quota && !paid
              ? <Link to="/pricing" title="Word export is in paid plans" className="inline-flex items-center gap-1.5 h-10 px-3.5 rounded-xl text-sm font-semibold border border-[var(--border)] bg-[var(--surface)] text-[var(--text-muted)]"><Lock className="w-4 h-4" />Word</Link>
              : <Btn icon={FileType2} onClick={() => download(`${name}.docx`, toDocx(result.title, paragraphs))}>Word</Btn>}
            <Btn icon={Captions} onClick={() => download(`${name}.srt`, toSrt(segs))} disabled={!segs.length}>SRT</Btn>
            <Btn icon={Captions} onClick={() => download(`${name}.vtt`, toVtt(segs), 'text/vtt')} disabled={!segs.length}>VTT</Btn>
            {typeof navigator !== 'undefined' && navigator.share && <Btn icon={Share2} onClick={() => navigator.share({ title: result.title, text }).catch(() => {})}>Share</Btn>}
          </div>

          <div className="mt-6 border-t border-[var(--border)] pt-5">
            <h3 className="font-bold text-[var(--text)] flex items-center gap-2"><Sparkles className="w-4 h-4" />AI actions</h3>
            <div className="mt-3 flex flex-wrap gap-2">
              {AI.map(([id, label, Icon]) => <Btn key={id} icon={aiBusy === id ? Loader2 : Icon} disabled={!!aiBusy || !text} onClick={() => doAi(id)}>{label}</Btn>)}
              <span className="inline-flex items-center gap-1">
                <select value={target} onChange={(e) => setTarget(e.target.value)} aria-label="Translate to"
                  className="h-10 rounded-xl border border-[var(--border)] bg-[var(--surface)] text-[var(--text)] px-2 text-sm">
                  {TRANSLATE_LANGUAGES.map((l) => <option key={l}>{l}</option>)}
                </select>
                <Btn icon={aiBusy === 'translate' ? Loader2 : quota && !paid ? Lock : Languages} disabled={!!aiBusy || !text} onClick={() => doAi('translate')}>Translate</Btn>
              </span>
            </div>
            {Object.entries(ai).map(([id, out]) => (
              <div key={id} className={`mt-4 rounded-xl p-4 ${out.error ? 'bg-[var(--negative-bg)] text-[var(--negative)]' : 'bg-[var(--bg-alt)] text-[var(--text)]'}`}>
                <div className="flex items-center justify-between gap-2">
                  <h4 className="font-semibold text-sm">{out.label}</h4>
                  <div className="flex gap-1">
                    {!out.error && <CopyBtn text={out.text} />}
                    <button type="button" aria-label="Close" onClick={() => setAi((a) => { const n = { ...a }; delete n[id]; return n; })} className="p-2 rounded-lg hover:bg-[var(--surface)] cursor-pointer"><X className="w-4 h-4" /></button>
                  </div>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed">{out.text}{out.upgrade && <> <Link to="/pricing" className="underline font-bold">See plans</Link></>}</p>
              </div>
            ))}
          </div>
        </section>
      )}

      {history.length > 0 && (
        <section aria-label="Your transcripts" className="mt-6 rounded-[var(--r-lg)] border border-[var(--border)] bg-[var(--surface)] p-4 sm:p-6">
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-bold text-[var(--text)] flex items-center gap-2"><History className="w-4 h-4" />Your transcripts <span className="text-xs font-normal text-[var(--text-muted)]">(saved only on this device)</span></h2>
            <Btn icon={Trash2} onClick={() => { if (window.confirm('Delete all saved transcripts from this device?')) { setHistory([]); saveHistory([]); } }}>Delete all</Btn>
          </div>
          <ul className="mt-3 divide-y divide-[var(--border)]">
            {history.map((h) => (
              <li key={h.id} className="flex items-center gap-3 py-2">
                <button type="button" onClick={() => { setResult(h); setText(h.text); setAi({}); requestAnimationFrame(() => resultRef.current?.scrollIntoView({ behavior: 'smooth' })); }}
                  className="flex-1 min-w-0 text-left cursor-pointer">
                  <span className="block truncate text-sm font-semibold text-[var(--text)]">{h.title}</span>
                  <span className="block truncate text-xs text-[var(--text-muted)]">{new Date(h.date).toLocaleString()} - {h.text?.slice(0, 90)}</span>
                </button>
                <button type="button" aria-label="Delete transcript" onClick={() => setHistory((x) => { const n = x.filter((y) => y.id !== h.id); saveHistory(n); return n; })}
                  className="p-2 rounded-lg text-[var(--text-muted)] hover:bg-[var(--bg-alt)] cursor-pointer"><Trash2 className="w-4 h-4" /></button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
