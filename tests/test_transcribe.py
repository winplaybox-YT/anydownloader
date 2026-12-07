import os
import io
import math
import struct
import time
import wave

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from backend import routes_transcribe as tr
from backend.services import auth_service as auth
from backend.services.billing import voice

WEB = {"Origin": "https://ovd.winplaybox.in"}


def _wav_bytes(seconds=1.0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 8))) for i in range(int(16000 * seconds))))
    return buf.getvalue()


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(tr, "DATA_DIR", str(tmp_path / "transcribe"))
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setattr(auth, "_db_ready", False)
    monkeypatch.setattr(voice, "_ready", False)
    monkeypatch.setattr(tr, "_identity", lambda request: {"plan": "plan2", "plan_name": "Creator", "credits": 0})
    monkeypatch.setattr(tr, "rate_limit", lambda *a: (True, 1))
    monkeypatch.setattr(tr, "_sem", None)
    seen = {}

    def fake_whisper(wav, language, duration, progress):
        seen["language"], seen["duration"] = language, duration
        progress(1.0)
        return {"language": "en", "segments": [{"s": 0.0, "e": 0.5, "t": "Hello there."},
                                               {"s": 0.5, "e": 1.0, "t": "General Kenobi."}]}

    monkeypatch.setattr(tr, "whisper", fake_whisper)
    with TestClient(Starlette(routes=tr.routes_transcribe)) as c:
        yield c, seen


def _poll(c, job_id, token):
    for _ in range(50):
        job = c.get(f"/api/transcribe/jobs/{job_id}", headers={"X-Job-Token": token}).json()["job"]
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_upload_is_transcribed_and_media_deleted(client):
    c, seen = client
    r = c.post("/api/transcribe/jobs", headers=WEB, data={"language": "en"},
               files={"file": ("note.ogg", _wav_bytes(), "audio/ogg")})
    assert r.status_code == 201, r.text
    body = r.json()
    job = _poll(c, body["job"]["id"], body["token"])
    assert job["status"] == "done"
    assert job["result"]["text"] == "Hello there. General Kenobi."
    assert job["result"]["words"] == 4
    assert seen["language"] == "en" and 0.9 < seen["duration"] < 1.1
    import os
    assert os.listdir(tr._dir(body["job"]["id"])) == ["meta.json"]


def test_job_needs_its_token(client):
    c, _ = client
    body = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("a.mp3", _wav_bytes(), "audio/mpeg")}).json()
    assert c.get(f"/api/transcribe/jobs/{body['job']['id']}", headers={"X-Job-Token": "nope"}).status_code == 404
    assert c.get("/api/transcribe/jobs/../../etc", headers={"X-Job-Token": body["token"]}).status_code == 404


def test_rejects_bad_files_and_links(client):
    c, _ = client
    r = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("x.exe", b"MZ" * 500, "application/octet-stream")})
    assert r.status_code == 400 and r.json()["code"] == "BadFile"
    r = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("x.mp3", b"tiny", "audio/mpeg")})
    assert r.status_code == 400
    r = c.post("/api/transcribe/jobs", headers=WEB, json={"url": "http://127.0.0.1/admin"})
    assert r.status_code == 400 and r.json()["code"] == "BadLink"
    r = c.post("/api/transcribe/jobs", headers=WEB, json={"url": "https://evil.example.com/v.mp4"})
    assert r.status_code == 400


def test_upload_size_limit(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(tr, "MAX_UPLOAD_MB", 1)
    r = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("big.wav", b"\0" * (1024 * 1024 + 10), "audio/wav")})
    assert r.status_code == 413


def test_unreadable_audio_reports_friendly_error(client):
    c, _ = client
    body = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("bad.mp3", b"not audio" * 100, "audio/mpeg")}).json()
    job = _poll(c, body["job"]["id"], body["token"])
    assert job["status"] == "error" and "audio" in job["error"]


def test_daily_limit(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(tr, "_identity", lambda request: {"plan": "free", "credits": 0})
    monkeypatch.setitem(voice.FREE, "guest", ("Guest", 10, 1, 10))
    ok = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("a.wav", _wav_bytes(), "audio/wav")}).json()
    _poll(c, ok["job"]["id"], ok["token"])
    r = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("a.wav", _wav_bytes(), "audio/wav")})
    assert r.status_code == 429 and r.json()["code"] == "DailyLimit" and r.json()["upgrade"] == "/pricing"


def test_old_jobs_are_cleaned_up(client, monkeypatch):
    c, _ = client
    body = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("a.wav", _wav_bytes(), "audio/wav")}).json()
    _poll(c, body["job"]["id"], body["token"])
    monkeypatch.setattr(tr, "RETENTION_MIN", -1)
    assert tr.cleanup() == 1
    assert c.get(f"/api/transcribe/jobs/{body['job']['id']}", headers={"X-Job-Token": body["token"]}).status_code == 404


def test_ai_actions(client, monkeypatch):
    c, _ = client
    calls = []

    async def fake_complete(system, user, **kw):
        calls.append((system, user))
        return {"result": "A short summary."}, type("R", (), {"provider": "test"})()

    monkeypatch.setattr(tr.llm_router, "complete_json", fake_complete)
    r = c.post("/api/transcribe/ai", headers=WEB, json={"text": "we met today", "action": "summary"})
    assert r.status_code == 200 and r.json()["result"] == "A short summary."
    assert "<transcript>\nwe met today\n</transcript>" in calls[0][1]
    r = c.post("/api/transcribe/ai", headers=WEB, json={"text": "hola", "action": "translate", "target_language": "Hindi"})
    assert r.status_code == 200 and "Hindi" in calls[1][0]
    assert c.post("/api/transcribe/ai", headers=WEB, json={"text": "x", "action": "translate"}).status_code == 400
    assert c.post("/api/transcribe/ai", headers=WEB, json={"text": "x", "action": "hack"}).status_code == 400
    assert c.post("/api/transcribe/ai", headers=WEB, json={"text": "", "action": "summary"}).status_code == 400


def test_health(client):
    c, _ = client
    body = c.get("/api/transcribe/health").json()
    assert body["ok"] and "summary" in body["actions"]


def test_routes_are_mounted_and_upload_body_limit_allows_audio():
    from backend import main
    paths = {getattr(r, "path", "") for r in main.app.routes}
    assert {"/api/transcribe/jobs", "/api/transcribe/ai"} <= paths


def test_resolver_token_is_used_before_ytdlp(client, monkeypatch):
    from backend.utils import security

    c, _ = client
    monkeypatch.setattr(security, "DOWNLOAD_SECRET", "test-secret")
    monkeypatch.setattr(security, "POSSIBLE_DOWNLOAD_SECRETS", ["test-secret"])
    cdn = "https://scontent.cdninstagram.com/v/t50/reel.mp4"
    got = {}

    def fake_media(url, workdir):
        got["url"] = url
        path = os.path.join(workdir, "source.media")
        with open(path, "wb") as f:
            f.write(_wav_bytes())
        return path

    def no_ytdlp(*a, **k):
        raise AssertionError("yt-dlp should be skipped")

    monkeypatch.setattr(tr, "_download_media_url", fake_media)
    monkeypatch.setattr(tr, "_download_link", no_ytdlp)
    r = c.post("/api/transcribe/jobs", json={"url": "https://www.instagram.com/reel/DfaGfXAivKv/?jplx=x",
                                              "media_token": security.sign_download_token(cdn, "reel.mp4")})
    assert r.status_code == 201, r.text
    job = _poll(c, r.json()["job"]["id"], r.json()["token"])
    assert job["status"] == "done" and got["url"] == cdn


def test_hls_playlist_media_falls_back_to_ytdlp(client, monkeypatch):
    c, _ = client

    def playlist(url, workdir):
        path = os.path.join(workdir, "source.media")
        with open(path, "wb") as f:
            f.write(b"#EXTM3U\n#EXTINF:4,\nseg0.ts\n")
        return path

    def ytdlp(url, workdir, progress, limit=0):
        path = os.path.join(workdir, "dl.wav")
        with open(path, "wb") as f:
            f.write(_wav_bytes())
        return {"path": path, "title": "reel"}

    monkeypatch.setattr(tr, "_download_media_url", playlist)
    monkeypatch.setattr(tr, "_download_link", ytdlp)
    r = c.post("/api/transcribe/jobs", json={"url": "https://www.instagram.com/reel/DfaGfXAivKv/",
                                              "media_url": "https://scontent.cdninstagram.com/v/x.m3u8"})
    assert r.status_code == 201, r.text
    assert _poll(c, r.json()["job"]["id"], r.json()["token"])["status"] == "done"


def test_html_page_media_falls_back_to_ytdlp(client, monkeypatch):
    c, _ = client

    def page(url, workdir):
        path = os.path.join(workdir, "source.media")
        with open(path, "wb") as f:
            f.write(b"\n<!DOCTYPE html><html><head><title>YouTube</title></head></html>")
        return path

    def ytdlp(url, workdir, progress, limit=0):
        assert not os.path.exists(os.path.join(workdir, "source.media"))
        path = os.path.join(workdir, "dl.wav")
        with open(path, "wb") as f:
            f.write(_wav_bytes())
        return {"path": path, "title": "video"}

    monkeypatch.setattr(tr, "_download_media_url", page)
    monkeypatch.setattr(tr, "_download_link", ytdlp)
    r = c.post("/api/transcribe/jobs", json={"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                                              "media_url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"})
    assert r.status_code == 201, r.text
    assert _poll(c, r.json()["job"]["id"], r.json()["token"])["status"] == "done"


def test_quota_and_paid_only_translate_for_guests(client, monkeypatch):
    c, _ = client
    q = c.get("/api/transcribe/quota", headers=WEB).json()["quota"]
    assert q["paid"] and q["max_minutes"] == 120 and q["included_minutes"] == 900
    monkeypatch.setattr(tr, "_identity", lambda request: {"plan": "free", "credits": 0})
    q = c.get("/api/transcribe/quota", headers=WEB).json()["quota"]
    assert q["id"] == "guest" and not q["features"]["translate"]
    r = c.post("/api/transcribe/ai", headers=WEB, json={"text": "hola", "action": "translate", "target_language": "Hindi"})
    assert r.status_code == 402 and r.json()["code"] == "PaidFeature"


def test_plan_file_length_limit(client, monkeypatch):
    c, _ = client
    monkeypatch.setitem(tr.voice.PAID, "plan2", (0.01, 900, "month"))
    body = c.post("/api/transcribe/jobs", headers=WEB, files={"file": ("a.wav", _wav_bytes(2.0), "audio/wav")}).json()
    job = _poll(c, body["job"]["id"], body["token"])
    assert job["status"] == "error" and "limit on your plan" in job["error"]


def _blocked_ytdlp(monkeypatch):
    import sys
    import types

    class YDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            raise RuntimeError("Sign in to confirm you're not a bot")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=YDL))


def test_youtube_block_uses_homepage_fallbacks(monkeypatch, tmp_path):
    _blocked_ytdlp(monkeypatch)
    monkeypatch.setattr(tr, "_youtube_rescue", lambda url, workdir: str(tmp_path / "media.mp3"))
    got = tr._download_link("https://www.youtube.com/watch?v=jNQXAC9IVRw", str(tmp_path), lambda f: None)
    assert got["path"].endswith("media.mp3")
    with pytest.raises(tr.UserError):  # other sites keep the friendly error
        tr._download_link("https://vimeo.com/1", str(tmp_path), lambda f: None)


def test_youtube_rescue_tries_pytubefix_then_worker(monkeypatch, tmp_path):
    import types
    calls = []

    def pytube_fails():
        def download_audio(url, q, d):
            calls.append("pytubefix")
            raise RuntimeError("blocked")
        return types.SimpleNamespace(download_audio=download_audio)

    async def no_worker(url, kind, quality="192"):
        calls.append(kind)
        return None

    monkeypatch.setattr(tr, "_main", lambda: types.SimpleNamespace(_yt_fb=pytube_fails, _download_via_worker=no_worker))
    assert tr._youtube_rescue("https://youtu.be/x", str(tmp_path)) == ""
    assert calls == ["pytubefix", "audio"]
    assert tr._is_youtube("https://m.youtube.com/watch?v=1") and not tr._is_youtube("https://notyoutube.com/x")


def test_youtube_rescue_rejects_oversized_audio(monkeypatch, tmp_path):
    import types
    big = tmp_path / "media.mp3"
    big.write_bytes(b"x" * 2048)
    monkeypatch.setattr(tr, "MAX_UPLOAD_MB", 0.001)
    fb = types.SimpleNamespace(download_audio=lambda url, q, d: str(big))
    monkeypatch.setattr(tr, "_main", lambda: types.SimpleNamespace(_yt_fb=lambda: fb))
    with pytest.raises(tr.UserError):
        tr._youtube_rescue("https://youtu.be/x", str(tmp_path))
    assert not big.exists()


def test_non_english_speech_uses_accurate_model(monkeypatch, tmp_path):
    import threading
    import types

    class Model:
        def __init__(self, name, lang):
            self.name, self.lang, self.calls = name, lang, []

        def transcribe(self, audio, language=None, **kw):
            self.calls.append(language)
            seg = types.SimpleNamespace(start=0.0, end=1.0, text=self.name, no_speech_prob=0.0)
            return iter([seg]), types.SimpleNamespace(language=language or self.lang)

    monkeypatch.setattr(tr._stt, "available", lambda: True)
    monkeypatch.setattr(tr._stt, "_lock", threading.Lock())
    monkeypatch.setattr(tr._stt, "load_wav16k", lambda p: p)
    for spoken, want in (("hi", "turbo"), ("en", "base")):
        base, turbo = Model("base", spoken), Model("turbo", spoken)
        monkeypatch.setattr(tr._stt, "_get_model", lambda: base)
        monkeypatch.setattr(tr, "_accurate_model", lambda: turbo)
        out = tr.whisper("x.wav", "auto", 1.0, lambda f: None)
        assert out["segments"][0]["t"] == want and out["language"] == spoken
        assert turbo.calls == ([spoken] if want == "turbo" else [])
    monkeypatch.setattr(tr, "_accurate_model", lambda: None)  # model can't load: keep base
    base = Model("base", "hi")
    monkeypatch.setattr(tr._stt, "_get_model", lambda: base)
    assert tr.whisper("x.wav", "hi", 1.0, lambda f: None)["segments"][0]["t"] == "base"


def test_accurate_model_skipped_when_memory_is_low(monkeypatch):
    monkeypatch.setattr(tr, "ACCURATE_MODEL", "large-v3-turbo")
    monkeypatch.setattr(tr, "_accurate", {})
    monkeypatch.setattr(tr, "_free_memory_mb", lambda: 500)
    assert tr._accurate_model() is None and "model" not in tr._accurate
