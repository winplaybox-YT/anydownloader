"""OVD Voice allowances: free daily use, plus included minutes per paid plan; extra minutes spend credits."""
import datetime as dt
import hashlib
import math

from backend.services import auth_service as auth

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MINUTES_PER_CREDIT = 10
PAID_AI_DAILY = 300  # abuse cap only

# tier id -> (name, max minutes per file, files per day, AI actions per day)
FREE = {"guest": ("Guest", 10, 5, 10), "free": ("Free", 15, 10, 20)}
# plan id -> (max minutes per file, included minutes, period)
PAID = {
    "day_pass": (90, 180, "day"),
    "plan1": (60, 300, "month"), "plan2": (120, 900, "month"), "plan3": (180, 1800, "month"),
    "plan4": (240, 3600, "month"), "plan5": (300, 7200, "month"), "plan6": (300, 15000, "month"),
    "v2_mini": (30, 180, "month"), "v2_starter": (60, 300, "month"), "v2_creator": (120, 900, "month"),
    "v2_pro": (180, 1800, "month"), "v2_studio": (240, 3600, "month"), "v2_creator_pass": (120, 900, "month"),
}
_ready = False


def _db():
    global _ready
    auth._init_db()
    if not _ready:
        with auth._connect(immediate=True) as c:
            c.execute("""CREATE TABLE IF NOT EXISTS ovd_voice_usage (
                owner TEXT NOT NULL, period TEXT NOT NULL, files INTEGER NOT NULL DEFAULT 0,
                ai INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0, PRIMARY KEY (owner, period))""")
        _ready = True
    return auth._connect(immediate=True)


def _plan_key(plan_id):
    pid = str(plan_id or "").lower()
    if pid.endswith("_yearly"):
        pid = pid[:-7]
    for suffix in ("_monthly", "_yearly"):
        if pid.startswith("v2_") and pid.endswith(suffix):
            pid = pid[: -len(suffix)]
    return pid


def tier(identity, ip=""):
    """What this caller may do. `owner` keys the usage counters (accounts by id, guests by IP)."""
    ent = identity.get("entitlement") or {}
    entity = auth._entity(identity)
    if identity.get("authenticated") and identity.get("user_id"):
        owner = f"user:{identity['user_id']}"
    else:
        owner = "ip:" + hashlib.sha256(f"ovd-voice:{ip}".encode()).hexdigest()[:24]
    base = dict(owner=owner, entity=entity, credits=int(identity.get("credits") or 0))
    if ent.get("unlimited"):
        return dict(base, id="owner", name="Owner", paid=True, unlimited=True, max_minutes=None, daily=None,
                    ai_daily=None, included=None, period=None)
    key = next((k for k in (_plan_key(ent.get("id")), _plan_key(identity.get("plan"))) if k in PAID), None)
    if key:
        per_file, included, period = PAID[key]
        return dict(base, id=key, name=identity.get("plan_name") or key, paid=True, unlimited=False,
                    max_minutes=per_file, daily=None, ai_daily=PAID_AI_DAILY, included=included, period=period)
    tid = "free" if identity.get("authenticated") else "guest"
    name, per_file, daily, ai_daily = FREE[tid]
    return dict(base, id=tid, name=name, paid=False, unlimited=False, max_minutes=per_file, daily=daily,
                ai_daily=ai_daily, included=None, period=None)


def _period(kind, now=None):
    now = now or dt.datetime.now(IST)
    return f"m:{now:%Y%m}" if kind == "month" else f"d:{now:%Y%m%d}"


def _row(conn, owner, period):
    r = conn.execute("SELECT files, ai, seconds FROM ovd_voice_usage WHERE owner=? AND period=?", (owner, period)).fetchone()
    return dict(r) if r else {"files": 0, "ai": 0, "seconds": 0.0}


def _bump(conn, owner, period, **delta):
    conn.execute("INSERT OR IGNORE INTO ovd_voice_usage (owner, period) VALUES (?, ?)", (owner, period))
    sets = ", ".join(f"{k} = {k} + ?" for k in delta)
    conn.execute(f"UPDATE ovd_voice_usage SET {sets} WHERE owner=? AND period=?", (*delta.values(), owner, period))


def summary(t):
    """Public quota for the UI."""
    out = {k: t[k] for k in ("id", "name", "paid", "unlimited", "max_minutes", "daily", "ai_daily", "credits")}
    out.update(minutes_per_credit=MINUTES_PER_CREDIT, included_minutes=t["included"], period=t["period"],
               features={"translate": t["paid"], "docx": t["paid"]})
    with _db() as conn:
        day = _row(conn, t["owner"], _period("day"))
        used = _row(conn, t["owner"], _period(t["period"]))["seconds"] if t["period"] else 0
    out.update(files_today=day["files"], ai_today=day["ai"], used_minutes=round(used / 60, 1))
    return out


def start_file(t, use_credits=True):
    """Count a new transcription. Returns (denial, overage): denial is None or (code, message);
    overage means this file is beyond the allowance and will be paid with credits."""
    if t["unlimited"]:
        return None, False
    can_pay = use_credits and t["credits"] >= 1
    t["day"] = _period("day")  # stored on the job, so a job that ends after midnight settles on its own day
    with _db() as conn:
        if t["paid"]:
            used = _row(conn, t["owner"], _period(t["period"]))["seconds"] / 60
            overage = used >= t["included"]
            if overage and not can_pay:
                return ("VoiceMinutesUsed", f"You've used your {t['included'] // 60} voice hours. "
                        f"Top up credits (1 credit = {MINUTES_PER_CREDIT} min) or upgrade your plan."), True
        else:
            overage = _row(conn, t["owner"], t["day"])["files"] >= t["daily"]
            if overage and not can_pay:
                return ("DailyLimit", f"The free limit is {t['daily']} transcriptions per day. "
                        "Upgrade for hours of transcription every month, or come back tomorrow."), True
        _bump(conn, t["owner"], t["day"], files=1)
    return None, overage


def refund_file(t):
    """A failed transcription doesn't use up a daily file."""
    if t["unlimited"]:
        return
    with _db() as conn:
        conn.execute("UPDATE ovd_voice_usage SET files = MAX(0, files - 1) WHERE owner=? AND period=?",
                     (t["owner"], t.get("day") or _period("day")))


def start_ai(t, action):
    if action == "translate" and not t["paid"]:
        return ("PaidFeature", "Translation is part of the paid plans. Upgrade to translate into 27 languages.")
    if t["unlimited"]:
        return None
    with _db() as conn:
        if _row(conn, t["owner"], _period("day"))["ai"] >= t["ai_daily"]:
            return ("DailyLimit", f"You've used today's {t['ai_daily']} free AI actions. Upgrade for unlimited AI.")
        _bump(conn, t["owner"], _period("day"), ai=1)
    return None


def finish_file(t, seconds, job_id, overage=False, use_credits=True):
    """Record minutes after a successful transcript; anything beyond the allowance spends credits.
    `overage` is what start_file said for this job (free tiers: the file was past the daily count)."""
    if t["unlimited"] or seconds <= 0:
        return 0
    with _db() as conn:
        if t["paid"]:
            period = _period(t["period"])
            used = _row(conn, t["owner"], period)["seconds"]
            _bump(conn, t["owner"], period, seconds=seconds)
            extra = max(0.0, used + seconds - t["included"] * 60) - max(0.0, used - t["included"] * 60)
        else:
            # Still past the count: a slot freed by a failed earlier job makes this one free again.
            over = overage and _row(conn, t["owner"], t.get("day") or _period("day"))["files"] > t["daily"]
            extra = seconds if over else 0.0
        cost = math.ceil(extra / 60 / MINUTES_PER_CREDIT) if extra > 0 and use_credits else 0
        if cost and t["entity"]:
            et, eid = t["entity"]
            if et == "user":
                from backend.services.billing import credit_ledger
                credit_ledger.refresh(conn, eid)
            cost = min(cost, max(0, int(conn.execute(
                f"SELECT credits FROM {auth._table(et)[0]} WHERE {auth._table(et)[1]}=?", (eid,)).fetchone()["credits"] or 0)))
            if cost and auth._change_balance(conn, et, eid, -cost, "voice_minutes", job_id,
                                              f"Voice to Text {extra / 60:.0f} extra min") is not None and et == "user":
                credit_ledger.allocate(conn, eid, job_id, cost)
        return cost
