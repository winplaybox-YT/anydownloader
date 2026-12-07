import pytest

from backend.services import auth_service as auth
from backend.services.billing import voice


@pytest.fixture(autouse=True)
def db(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setattr(auth, "_db_ready", False)
    monkeypatch.setattr(voice, "_ready", False)


def _user(plan="free", credits=0):
    auth._init_db()
    with auth._connect(immediate=True) as conn:
        conn.execute("INSERT INTO users (id, email, plan, credits, created_at, updated_at) VALUES (?,?,?,?,0,0)",
                     ("u1", "a@b.co", plan, credits))
    return {"authenticated": True, "user_id": "u1", "plan": plan, "plan_name": plan, "credits": credits}


def _credits():
    with auth._connect() as conn:
        return conn.execute("SELECT credits FROM users WHERE id='u1'").fetchone()["credits"]


def test_tiers_follow_live_plans():
    assert voice.tier({}, "1.2.3.4")["id"] == "guest"
    assert voice.tier({"authenticated": True, "user_id": "x", "plan": "free"})["max_minutes"] == 15
    creator = voice.tier({"authenticated": True, "user_id": "x", "plan": "plan2_yearly"})
    assert creator["paid"] and creator["max_minutes"] == 120 and creator["included"] == 900
    assert voice.tier({"entitlement": {"id": "v2_pro_monthly"}, "plan": "free"})["included"] == 1800
    assert voice.tier({"plan": "pack_100"})["paid"] is False
    assert voice.tier({"entitlement": {"unlimited": True}})["unlimited"]


def test_guest_daily_files_and_failed_jobs_are_returned():
    t = voice.tier({}, "1.2.3.4")
    for _ in range(t["daily"]):
        assert voice.start_file(t)[0] is None
    assert voice.start_file(t)[0][0] == "DailyLimit"
    voice.refund_file(t)
    assert voice.start_file(t)[0] is None
    assert voice.summary(t)["files_today"] == t["daily"]


def test_free_ai_cap_and_paid_only_translate():
    t = voice.tier({}, "5.6.7.8")
    assert voice.start_ai(t, "translate")[0] == "PaidFeature"
    for _ in range(t["ai_daily"]):
        assert voice.start_ai(t, "summary") is None
    assert voice.start_ai(t, "summary")[0] == "DailyLimit"
    paid = voice.tier({"plan": "plan1"}, "5.6.7.8")
    assert voice.start_ai(paid, "translate") is None


def test_paid_minutes_then_credits():
    t = voice.tier(_user("plan1", credits=5))
    assert voice.finish_file(t, 290 * 60, "j1") == 0
    assert voice.finish_file(t, 25 * 60, "j2") == 2  # 15 min over 300 -> 2 credits
    assert _credits() == 3
    assert voice.summary(t)["used_minutes"] == 315
    empty = dict(t, credits=0)
    assert voice.start_file(empty)[0][0] == "VoiceMinutesUsed"
    assert voice.start_file(dict(t, credits=3)) == (None, True)


def test_free_overflow_spends_credits_but_never_below_zero():
    t = voice.tier(_user("free", credits=1))
    for _ in range(t["daily"]):
        voice.start_file(t)
    assert voice.start_file(t, use_credits=False)[0][0] == "DailyLimit"  # Captions never spends credits
    assert voice.start_file(t) == (None, True)  # allowed: has a credit
    assert voice.finish_file(t, 25 * 60, "j4", overage=False) == 0  # an earlier, free job
    assert voice.finish_file(t, 25 * 60, "j3", overage=True) == 1  # would be 3, only 1 left
    assert _credits() == 0


def test_overage_job_is_free_when_an_earlier_job_failed():
    t = voice.tier(_user("free", credits=5))
    for _ in range(t["daily"]):
        voice.start_file(t)
    assert voice.start_file(t) == (None, True)
    voice.refund_file(t)  # an earlier free job failed
    assert voice.finish_file(t, 25 * 60, "j5", overage=True) == 0
    assert _credits() == 5


def test_job_settles_on_the_day_it_started(monkeypatch):
    t = voice.tier(_user("free", credits=5))
    for _ in range(t["daily"]):
        voice.start_file(t)
    assert voice.start_file(t) == (None, True)
    real = voice._period
    monkeypatch.setattr(voice, "_period", lambda kind, now=None: "d:tomorrow" if kind == "day" else real(kind, now))
    assert voice.finish_file(t, 5 * 60, "j6", overage=True) == 1
