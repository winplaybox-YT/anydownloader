import base64
import json

from backend.utils.media_dims import encoded_short_side, quality_label, real_dims


def _url(tag):
    efg = base64.urlsafe_b64encode(json.dumps({"vencode_tag": tag}).encode()).decode()
    return f"https://instagram.fbom19-6.fna.fbcdn.net/v.mp4?_nc_cat=108&efg={efg.replace('=', '%3D')}&oh=x"


IG_720 = _url("xpv_progressive.INSTAGRAM.CLIPS.C3.720.dash_baseline_1_v1")


def test_reads_real_encode_from_cdn_url():
    assert encoded_short_side(IG_720) == 720
    assert real_dims(IG_720, 1080, 1920) == (720, 1280)
    assert real_dims(IG_720, 1920, 1080) == (1280, 720)


def test_keeps_reported_size_when_url_is_silent_or_bigger():
    assert real_dims("https://cdn.example/v.mp4", 1080, 1920) == (1080, 1920)
    assert real_dims(_url("xpv.INSTAGRAM.CLIPS.C3.1080.dash"), 1080, 1920) == (1080, 1920)
    assert real_dims("https://x/v.mp4?efg=!!notbase64", 1080, 1920) == (1080, 1920)


def test_label_uses_short_side():
    assert quality_label(720, 1280) == "720p"
    assert quality_label(1920, 1080) == "1080p"
    assert quality_label(None, 480) == "480p"
    assert quality_label(None, None) == "HD"
