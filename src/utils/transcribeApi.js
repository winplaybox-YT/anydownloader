import { BACKEND_BASE } from './resolveMedia.js';

// Same identity headers as the rest of OVD, so Voice limits follow the user's plan.
function authHeaders(extra = {}) {
  const h = { ...extra };
  try {
    const token = localStorage.getItem('wpb_token');
    const guest = localStorage.getItem('wpb_guest_id');
    if (token) h.Authorization = `Bearer ${token}`;
    if (guest) h['x-guest-id'] = guest;
  } catch { /* storage blocked */ }
  return h;
}

async function json(res) {
  let body = {};
  try { body = await res.json(); } catch { /* non-JSON error page */ }
  if (!res.ok || body.ok === false) {
    const err = new Error(body.error || (res.status === 413 ? 'That file is too large.' : `Server error (${res.status}). Please try again.`));
    err.code = body.code;
    err.upgrade = body.upgrade;
    throw err;
  }
  return body;
}

const UNAVAILABLE = 'Transcription is being updated on our server. Please try again in a few minutes.';
function jobOf(body) {
  if (!body?.job?.id) throw Object.assign(new Error(UNAVAILABLE), { code: 'Unavailable' });
  return body;
}

export async function startUpload(file, language, onUpload) {
  const fd = new FormData();
  fd.append('language', language || 'auto');
  fd.append('file', file, file.name || 'recording.webm');
  // XHR (not fetch) so we can show upload progress on slow mobile networks.
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${BACKEND_BASE}/api/transcribe/jobs`);
    Object.entries(authHeaders()).forEach(([k, v]) => xhr.setRequestHeader(k, v));
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onUpload) onUpload(e.loaded / e.total); };
    xhr.onload = () => json(new Response(xhr.responseText, { status: xhr.status })).then(jobOf).then(resolve, reject);
    xhr.onerror = () => reject(new Error('Upload failed. Check your connection and try again.'));
    xhr.send(fd);
  });
}

export async function startLink(url, language, media, { auto = false } = {}) {
  return jobOf(await json(await fetch(`${BACKEND_BASE}/api/transcribe/jobs`, {
    method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ url, language: language || 'auto', media_url: media?.mediaUrl || undefined, media_token: media?.mediaToken || undefined, auto: auto || undefined }),
  })));
}

export async function pollJob(id, token, { onProgress, signal } = {}) {
  for (;;) {
    if (signal?.aborted) throw new DOMException('aborted', 'AbortError');
    const { job } = jobOf(await json(await fetch(`${BACKEND_BASE}/api/transcribe/jobs/${id}`, { headers: { 'X-Job-Token': token }, signal })));
    onProgress?.(job);
    if (job.status === 'done') return job.result;
    if (job.status === 'error') throw new Error(job.error);
    await new Promise((r) => setTimeout(r, 1500));
  }
}

export async function runAi(text, action, targetLanguage) {
  const body = await json(await fetch(`${BACKEND_BASE}/api/transcribe/ai`, {
    method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ text, action, target_language: targetLanguage || undefined }),
  }));
  if (typeof body.result !== 'string') throw new Error(UNAVAILABLE);
  return body.result;
}

export async function getQuota() {
  try {
    const body = await json(await fetch(`${BACKEND_BASE}/api/transcribe/quota`, { headers: authHeaders(), cache: 'no-store' }));
    return body.quota || null;
  } catch { return null; }
}

// Our resolver returns signed variant tokens (served via /api/download?token=); the server turns them back into the CDN file.
export function findMedia(node, depth = 0) {
  if (!node || depth > 6 || typeof node !== 'object') return null;
  if (Array.isArray(node)) { for (const n of node) { const m = findMedia(n, depth + 1); if (m) return m; } return null; }
  const direct = (u) => {
    if (/^https:\/\//.test(u || '')) return u;
    try { const inner = new URL(u || '', 'https://x.invalid').searchParams.get('url') || ''; return /^https:\/\//.test(inner) ? inner : ''; } catch { return ''; }
  };
  const pick = (v) => (direct(v?.downloadUrl) ? { mediaUrl: direct(v.downloadUrl) } : v?.token ? { mediaToken: v.token } : null);
  const variant = (node.videos || []).find((v) => v && v.hasAudio !== false && !v.needsMerge) || (node.audios || [])[0]
    || (node.variants || []).find((v) => v?.kind === 'video' && v.hasAudio !== false) || (node.variants || []).find((v) => v?.kind === 'audio');
  if (variant) return pick(variant);
  for (const v of Object.values(node)) { const m = findMedia(v, depth + 1); if (m) return m; }
  return null;
}
