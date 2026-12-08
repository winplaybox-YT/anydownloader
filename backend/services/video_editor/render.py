"""ffmpeg helpers: probe, frame/audio extraction and the final render + audio mastering."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional, Tuple

FONTS_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "assets", "fonts"))
X264_PRESET = os.environ.get("EDITOR_X264_PRESET", "veryfast")
X264_CRF = os.environ.get("EDITOR_X264_CRF", "21")
LONG_SIDE = int(os.environ.get("EDITOR_OUTPUT_LONG_SIDE", "1920"))
FFMPEG_THREADS = os.environ.get("EDITOR_FFMPEG_THREADS", "0")


class RenderError(Exception):
    pass


def _bin(name: str) -> str:
    p = shutil.which(name)
    if p:
        return p
    try:  # static-ffmpeg is already a dependency of the job manager
        import static_ffmpeg

        static_ffmpeg.add_paths()
        p = shutil.which(name)
    except Exception:
        p = None
    if not p:
        raise RenderError(f"{name} not found on server")
    return p


def run(cmd: List[str], timeout: int = 900) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if r.returncode != 0:
        tail = r.stderr.decode(errors="ignore").strip().splitlines()[-6:]
        raise RenderError("ffmpeg failed: " + " | ".join(tail))
    return r


def probe(path: str) -> Dict[str, Any]:
    r = run([_bin("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], 60)
    info = json.loads(r.stdout or b"{}")
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        raise RenderError("No video stream found in the upload.")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    rot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    rot = rot or int(float((v.get("tags") or {}).get("rotate", 0) or 0))
    if abs(rot) % 180 == 90:
        w, h = h, w
    dur = float(info.get("format", {}).get("duration") or v.get("duration") or 0)
    num, _, den = str(v.get("avg_frame_rate") or "30/1").partition("/")
    try:
        fps = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    return {"duration": round(dur, 3), "width": w, "height": h, "fps": round(fps, 2), "has_audio": a is not None,
            "codec": v.get("codec_name")}


def output_size(src_w: int, src_h: int, fmt: str, target_res: int = 480) -> Tuple[int, int]:
    """Calculates clean even output dimensions based on target resolution and orientation.
    Free tier defaults to 480p SD (below 720p). Plan 1=720, Plan 2=1080, Plan 3=1440, etc.
    """
    try:
        res = int(target_res or 480)
    except (ValueError, TypeError):
        res = 480

    if fmt == "vertical":
        w = max(2, res // 2 * 2)
        h = max(2, int(round(w * 16 / 9)) // 2 * 2)
        return w, h

    # Landscape / Original aspect ratio
    h = max(2, res // 2 * 2)
    aspect = (src_w / max(1, src_h)) if (src_w and src_h) else (16.0 / 9.0)
    w = max(2, int(round(h * aspect)) // 2 * 2)
    return w, h


def extract_frames(path: str, out_dir: str, duration: float, n: int = 8) -> List[Tuple[float, bytes]]:
    os.makedirs(out_dir, exist_ok=True)
    n = max(3, min(n, 12))
    times = [round(duration * (i + 0.5) / n, 2) for i in range(n)]
    frames = []
    for i, t in enumerate(times):
        dst = os.path.join(out_dir, f"f{i:02d}.jpg")
        try:
            run([_bin("ffmpeg"), "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                 "-vf", "scale='if(gt(iw,ih),640,-2)':'if(gt(iw,ih),-2,640)'", "-q:v", "5", dst], 60)
            with open(dst, "rb") as f:
                frames.append((t, f.read()))
        except (RenderError, OSError):
            continue
    return frames


def make_analysis_proxy(path: str, out_path: str, duration: float) -> Optional[str]:
    try:
        has_audio = probe(path)["has_audio"]
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        cmd = [_bin("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", path, "-t", str(min(duration, 180.0)),
               "-map", "0:v:0", "-vf", "scale='if(gt(iw,ih),-2,360)':'if(gt(iw,ih),360,-2)'", "-r", "5",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "32"]
        if has_audio:
            cmd += ["-map", "0:a:0?", "-c:a", "aac", "-ac", "1", "-b:a", "32k"]
        else:
            cmd += ["-an"]
        cmd += ["-movflags", "+faststart", out_path]
        run(cmd, timeout=600)
        # Gemini inline requests cap at 20 MB after base64 encoding.
        if os.path.exists(out_path) and os.path.getsize(out_path) <= 10 * 1024 * 1024:
            return out_path
    except Exception:
        return None
    return None


def extract_audio_16k(path: str, dst: str) -> str:
    run([_bin("ffmpeg"), "-v", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", "16000", dst], 300)
    return dst


def cut_silence(src_path: str, out_path: str, info: Dict[str, Any]) -> Optional[str]:
    if not info.get("has_audio"):
        return None
    duration = float(info.get("duration") or 0)
    if duration <= 0:
        return None
    try:
        detected = run([_bin("ffmpeg"), "-hide_banner", "-nostats", "-i", src_path, "-map", "0:a:0",
                        "-af", "silencedetect=noise=-35dB:d=0.6", "-f", "null", "-"], timeout=600)
    except Exception:
        return None

    intervals = []
    silence_start = None
    for line in detected.stderr.decode(errors="ignore").splitlines():
        start = re.search(r"silence_start:\s*(-?\d+(?:\.\d+)?)", line)
        end = re.search(r"silence_end:\s*(-?\d+(?:\.\d+)?)", line)
        if start:
            silence_start = float(start.group(1))
        elif end and silence_start is not None:
            intervals.append((silence_start, float(end.group(1))))
            silence_start = None
    if silence_start is not None:
        intervals.append((silence_start, duration))

    padding = 0.15
    cuts = []
    for start, end in intervals:
        start = max(0.0, min(duration, start))
        end = max(start, min(duration, end))
        cut_start, cut_end = start + padding, end - padding
        if cut_end - cut_start >= 0.3:
            cuts.append((cut_start, cut_end))
    if not cuts:
        return None

    while len(cuts) > 149:
        shortest = min(range(len(cuts)), key=lambda i: cuts[i][1] - cuts[i][0])
        cuts.pop(shortest)
    cuts.sort()

    segments = []
    cursor = 0.0
    removed = 0.0
    for start, end in cuts:
        if start > cursor:
            segments.append((cursor, start))
        removed += end - start
        cursor = end
    if cursor < duration:
        segments.append((cursor, duration))
    kept_duration = sum(end - start for start, end in segments)
    if removed < 0.5 or kept_duration < max(1.0, duration * 0.25):
        return None

    segment_count = len(segments)
    video_inputs = "".join(f"[vsrc{index}]" for index in range(segment_count))
    audio_inputs = "".join(f"[asrc{index}]" for index in range(segment_count))
    filters = [
        f"[0:v:0]split={segment_count}{video_inputs}",
        f"[0:a:0]aresample=async=1:first_pts=0,asplit={segment_count}{audio_inputs}",
    ]
    concat_inputs = []
    for index, (start, end) in enumerate(segments):
        filters.append(f"[vsrc{index}]trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v{index}]")
        filters.append(f"[asrc{index}]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a{index}]")
        concat_inputs.extend((f"[v{index}]", f"[a{index}]"))
    filters.append(f"{''.join(concat_inputs)}concat=n={len(segments)}:v=1:a=1[outv][outa]")
    graph = ";".join(filters)
    try:
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        run([_bin("ffmpeg"), "-hide_banner", "-nostats", "-y", "-i", src_path,
             "-filter_complex", graph, "-map", "[outv]", "-map", "[outa]",
             "-c:v", "libx264", "-preset", X264_PRESET, "-crf", "18",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", out_path], timeout=1800)
    except Exception:
        try:
            os.remove(out_path)
        except OSError:
            pass
        return None
    return out_path if os.path.isfile(out_path) and os.path.getsize(out_path) else None


def _filter_path(p: str) -> str:
    # escape for use inside an ffmpeg filter argument
    return p.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _video_chain(src: Dict[str, Any], out_w: int, out_h: int, fmt: str) -> str:
    sw, sh = src["width"], src["height"]
    polish = []
    if max(sw, sh) < 1500:  # low-res phone/WhatsApp clip being upscaled: clean noise then sharpen
        polish = ["hqdn3d=1.5:1.5:3:3"]
    sharpen = "unsharp=5:5:0.5:5:5:0.0" if max(sw, sh) < 1500 else "unsharp=3:3:0.25:3:3:0.0"
    grade = "eq=contrast=1.04:saturation=1.07:gamma=1.02"
    src_ar, out_ar = sw / max(1, sh), out_w / max(1, out_h)
    if fmt == "vertical" and abs(src_ar - out_ar) > 0.12:
        # different shape (e.g. landscape into 9:16): blurred fill behind the full frame
        fg_w = out_w
        fg_h = int(round(out_w / src_ar)) // 2 * 2
        if fg_h > out_h:
            fg_h = out_h
            fg_w = int(round(out_h * src_ar)) // 2 * 2
        return (f"[0:v]{','.join(polish + ['fps=30', 'split=2'])}[a][b];"
                f"[a]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},"
                f"boxblur=24:3,eq=brightness=-0.08:saturation=1.1[bg];"
                f"[b]scale={fg_w}:{fg_h}:flags=lanczos,{sharpen},{grade}[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
    return (f"[0:v]{','.join(polish + ['fps=30'])},scale={out_w}:{out_h}:force_original_aspect_ratio=increase:"
            f"flags=lanczos,crop={out_w}:{out_h},{sharpen},{grade}")


def _audio_chain(mode: str, has_orig: bool, has_vo: bool, cleanup: bool = False) -> Tuple[str, str]:
    """Returns (filtergraph, output label). Input 0 = video file, input 1 = voiceover wav (if any)."""
    if mode in ("ai_mix", "ai_replace") and has_vo:
        vo = "[1:a]aresample=48000,highpass=f=70,acompressor=threshold=-20dB:ratio=3:attack=5:release=80,asplit=2[vo][sc]"
        if mode == "ai_mix" and has_orig:
            orig_filters = ("highpass=f=80,lowpass=f=12000,afftdn=nr=12:nf=-30:tn=1"
                            if cleanup else "highpass=f=100")
            return (vo + f";[0:a]aresample=48000,{orig_filters},volume=0.35[bg];"
                    "[bg][sc]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=350[duck];"
                    "[vo][duck]amix=inputs=2:normalize=0:duration=longest[mix]", "[mix]")
        return vo + ";[sc]anullsink;[vo]anull[mix]", "[mix]"
    if has_orig and mode != "ai_replace":
        orig_filters = (",lowpass=f=12000,afftdn=nr=12:nf=-30:tn=1" if cleanup else "")
        return f"[0:a]aresample=48000,highpass=f=80{orig_filters}[mix]", "[mix]"
    return "anullsrc=r=48000:cl=stereo[mix]", "[mix]"


def _loudnorm_measure(inputs: List[str], graph: str, label: str, duration: float) -> Optional[Dict[str, str]]:
    cmd = [_bin("ffmpeg"), "-hide_banner", "-nostats", "-y"]
    for i in inputs:
        cmd += ["-i", i]
    cmd += ["-filter_complex", graph + f";{label}loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json[o]",
            "-map", "[o]", "-t", f"{duration:.3f}", "-f", "null", "-"]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr.decode(errors="ignore"), re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        float(d["input_i"])
        if d["input_i"] in ("-inf", "inf"):
            return None
        return d
    except (ValueError, KeyError):
        return None


def render(*, src_path: str, src: Dict[str, Any], out_path: str, ass_path: Optional[str], vo_path: Optional[str],
           mode: str, fmt: str, duration: float, target_res: int = 480,
           progress: Optional[Callable[[float], None]] = None, watermark: bool = False,
           audio_cleanup: bool = False) -> Dict[str, Any]:
    out_w, out_h = output_size(src["width"], src["height"], fmt, target_res=target_res)
    has_vo = bool(vo_path and os.path.exists(vo_path))
    inputs = [src_path] + ([vo_path] if has_vo else [])
    a_graph, a_label = _audio_chain(mode, src["has_audio"], has_vo, cleanup=audio_cleanup)

    m = _loudnorm_measure(inputs, a_graph, a_label, duration)
    if m:
        ln = (f"loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
              f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}")
    else:
        ln = "anull"
    v_graph = _video_chain(src, out_w, out_h, fmt)
    if ass_path:
        v_graph += f",ass='{_filter_path(ass_path)}':fontsdir='{_filter_path(FONTS_DIR)}'"
    if watermark:
        v_graph += ",drawtext=text='OVD Trial':fontsize=h/30:fontcolor=white:box=1:boxcolor=black@0.65:boxborderw=8:x=w-tw-w/25:y=h-th-h/22"
    v_graph += ",format=yuv420p[v]"
    graph = f"{v_graph};{a_graph};{a_label}{ln},aresample=48000[a]"

    cmd = [_bin("ffmpeg"), "-hide_banner", "-nostats", "-y"]
    for i in inputs:
        cmd += ["-i", i]
    cmd += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", X264_PRESET, "-crf", X264_CRF, "-profile:v", "high",
            "-threads", FFMPEG_THREADS, "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", "-progress", "pipe:1", out_path]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    err_tail: List[str] = []
    import threading

    def _drain():
        for line in proc.stderr:  # type: ignore[union-attr]
            err_tail.append(line)
            del err_tail[:-8]

    t = threading.Thread(target=_drain, daemon=True)
    t.start()
    for line in proc.stdout:  # type: ignore[union-attr]
        if line.startswith("out_time_us=") and progress and duration > 0:
            try:
                progress(min(1.0, int(line.split("=", 1)[1]) / 1e6 / duration))
            except ValueError:
                pass
    proc.wait(timeout=3600)
    t.join(timeout=5)
    if proc.returncode != 0 or not os.path.exists(out_path):
        raise RenderError("Render failed: " + " | ".join(x.strip() for x in err_tail[-4:]))
    return {"width": out_w, "height": out_h, "loudness_measured": bool(m)}


def measure_loudness(path: str) -> Dict[str, Optional[float]]:
    r = subprocess.run([_bin("ffmpeg"), "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true",
                        "-f", "null", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    txt = r.stderr.decode(errors="ignore")
    summ = txt[txt.rfind("Summary:"):] if "Summary:" in txt else txt
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", summ)
    p = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summ)
    return {"lufs": float(i.group(1)) if i else None, "true_peak": float(p.group(1)) if p else None}
