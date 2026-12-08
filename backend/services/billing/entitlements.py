"""Resolve new editor permissions without changing any legacy plan limits."""
import os

from backend.services import auth_service as auth
from backend.services.billing import plans_catalog


def is_owner(identity):
    owner = os.getenv("OVD_OWNER_EMAIL", "sagarsuthar530@gmail.com").strip().lower()
    return bool(owner and identity.get("authenticated") and identity.get("email_verified")
                and str(identity.get("email") or "").lower() == owner)


def for_user(user, legacy):
    baseline = dict(id=legacy.get("id", "free"), name=legacy.get("name", "Free"), max_res=legacy.get("max_res", 480),
                    max_duration=legacy.get("max_duration", 30), voices_tier="all", modern=False, watermark=False, concurrency=1)
    with auth._connect() as conn:
        intents = conn.execute("""SELECT i.offer_id, i.version FROM ovd_checkout_intents i
          LEFT JOIN subscriptions s ON s.subscription_id=i.subscription_id
          WHERE i.user_id=? AND (i.subscription_id IS NULL OR s.status IN ('active','past_due'))
          AND EXISTS (SELECT 1 FROM payment_grants p WHERE p.status='granted'
          AND (p.payment_id=i.initial_payment OR p.subscription_id=i.subscription_id))""",
                               (user["id"],)).fetchall()
        paid = [plans_catalog.read(conn, r["offer_id"], r["version"]) for r in intents]
    paid = [p for p in paid if p and p["cadence"] != "pack"]
    if baseline["id"] == "free" and plans_catalog.enabled():
        baseline.update(max_res=720, name="Free trial", voices_tier="standard", modern=True, watermark=True)
    if paid:
        best = max(paid, key=lambda p: (p["max_res"], p["max_duration"], p["voices_tier"] == "premium"))
        if baseline["id"] == "free":
            baseline.update(best, modern=True, watermark=False)
        baseline.update(max_res=max(baseline["max_res"], best["max_res"]),
                        max_duration=max([baseline["max_duration"], *(p["max_duration"] for p in paid)]),
                        concurrency=3 if any(p["id"].startswith("v2_studio_") for p in paid) else 1)
        if baseline["voices_tier"] == "standard" and any(p["voices_tier"] == "premium" for p in paid):
            baseline["voices_tier"] = "premium"
    if is_owner(dict(user, authenticated=True)):
        baseline.update(id="owner", name="Studio owner", max_res=4320, max_duration=300, voices_tier="all",
                        unlimited=True, modern=True, watermark=False, concurrency=None)
    return {k: baseline[k] for k in ("id","name","max_res","max_duration","voices_tier","modern","watermark","concurrency")
            } | {"unlimited": bool(baseline.get("unlimited"))}


def for_editor(identity):
    if identity.get("is_guest") and identity.get("plan") == "free" and plans_catalog.enabled():
        return dict(identity, max_resolution=720, plan_name="Guest trial",
                    entitlement=dict(modern=True, voices_tier="standard", watermark=True, concurrency=1))
    return identity


def editor_feature_tier(identity) -> str:
    entitlement = identity.get("entitlement") or {}
    if entitlement.get("unlimited") or str(entitlement.get("id") or "").startswith("v2_"):
        return "all"
    plan = auth.get_plan(identity.get("plan") or "free", default_to_free=True)
    tier = (plan or {}).get("captions_tier", "basic")
    return tier if tier in ("basic", "standard", "all") else "basic"


def voices():
    from backend.services.video_editor.options import VOICES
    auth._init_db()
    with auth._connect() as conn:
        overrides = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM ovd_voice_overrides")}
    return [v | {"tier": "standard" if v["lang"].split("-")[0] in ("en", "hi") else "premium",
                 "enabled": True, "credits": 1} | overrides.get(v["id"], {}) for v in VOICES]


def voice_rule(settings, identity):
    entitlement = identity.get("entitlement") or {}
    if not entitlement.get("modern") or settings.get("mode") not in ("ai_voiceover", "ai_mix", "ai_replace") or not settings.get("voice"):
        return 1, None
    choice = next((v for v in voices() if v["id"] == settings["voice"]), None)
    if not choice or not choice["enabled"] and not entitlement.get("unlimited"):
        return 1, "This voice is unavailable."
    if choice["tier"] == "premium" and entitlement.get("voices_tier") == "standard":
        return choice["credits"], "Upgrade to Creator or above to use this premium voice."
    return choice["credits"], None
