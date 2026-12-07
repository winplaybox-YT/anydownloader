"""Real output size for Meta CDN videos.

Instagram/Facebook often report the original upload size (e.g. 1080x1920) for every
`video_versions` entry, while the URL actually serves a smaller encode. The URL's `efg`
parameter is base64 JSON whose `vencode_tag` names the real encode, e.g.
`xpv_progressive.INSTAGRAM.CLIPS.C3.720.dash_baseline_1_v1` -> short side 720.
"""
import base64
import json
import re
import urllib.parse
from typing import Optional, Tuple


def encoded_short_side(url: str) -> Optional[int]:
    try:
        efg = urllib.parse.parse_qs(urllib.parse.urlparse(url or "").query).get("efg", [""])[0]
        if not efg:
            return None
        tag = json.loads(base64.urlsafe_b64decode(efg + "=" * (-len(efg) % 4))).get("vencode_tag", "")
    except Exception:
        return None
    m = re.search(r"\.(\d{3,4})\.", str(tag))
    return int(m.group(1)) if m else None


def real_dims(url: str, width: Optional[int], height: Optional[int]) -> Tuple[Optional[int], Optional[int]]:
    """(width, height) the URL really serves; unchanged when the URL doesn't say."""
    short = encoded_short_side(url)
    if not short or not width or not height or short >= min(width, height):
        return width, height
    scale = short / min(width, height)
    return round(width * scale / 2) * 2, round(height * scale / 2) * 2


def quality_label(width: Optional[int], height: Optional[int]) -> str:
    """'720p' for both 1280x720 and 720x1280: resolution names use the short side."""
    if width and height:
        return f"{min(width, height)}p"
    return f"{height}p" if height else "HD"
