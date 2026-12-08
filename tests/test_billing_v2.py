import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import time
import uuid

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from backend.main import app
from backend.routes_admin_ops import routes_admin_ops
from backend.routes_editor import calculate_quote
from backend.routes_payments import payments_routes
from backend.services import auth_service as auth, dodo_service
from backend.services.billing import checkout, credit_ledger, entitlements, plans_catalog
from backend.services.video_editor import pipeline


@pytest.fixture
def account(monkeypatch, tmp_path):
    monkeypatch.setattr(auth, "DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setattr(auth, "_db_ready", False)
    monkeypatch.setenv("OVD_BILLING_V2_ENABLED", "1")
    monkeypatch.setenv("WPB_ENABLE_MOCK_CHECKOUT", "1")
    monkeypatch.setattr(dodo_service, "DODO_API_KEY", "")
    auth._init_db(force=True)
    user = "v2-user"
    with auth._connect(immediate=True) as conn:
        conn.execute("""INSERT INTO users (id,email,name,credits,last_daily_reset,email_verified)
            VALUES (?,?,?,0,?,1)""", (user, "customer@example.test", "Customer", time.time()))
    return {"authenticated": True, "user_id": user, "email": "customer@example.test"}


def intent(account, plan):
    version = next(offer["version"] for offer in plans_catalog.offers() if offer["id"] == plan)
    return asyncio.run(checkout.create(plan, "INR", account, None, offer_version=version))["checkout_url"].split("/")[-1]


def event(ref, payment, kind="payment.succeeded", **data):
    return {"type": kind, "data": {"payment_id": payment, "metadata": {"app": "ovd_editor_v2", "checkout_ref": ref}, **data}}


def balance():
    with auth._connect() as conn:
        return conn.execute("SELECT credits FROM users WHERE id='v2-user'").fetchone()["credits"]


def owner_billing_client(monkeypatch, account):
    identity = dict(account, email="sagarsuthar530@gmail.com", email_verified=True)
    monkeypatch.setattr(auth, "resolve_request_identity", lambda *args, **kwargs: identity)
    return TestClient(Starlette(routes=routes_admin_ops))


def test_mock_checkout_confirmation_works_with_origin_middleware(account, monkeypatch):
    ref = intent(account, "v2_pack_5")
    client = TestClient(app, follow_redirects=False)
    path = f"/api/billing/mock/{ref}"
    assert client.get(path).status_code == 200
    response = client.post(path)
    assert response.status_code == 303
    assert response.headers["location"].endswith("/dashboard/billing")
    assert balance() == 5
    monkeypatch.delenv("WPB_ENABLE_MOCK_CHECKOUT")
    assert client.post(path).status_code == 404


def test_existing_v2_subscription_blocks_legacy_recurring_checkout(account, monkeypatch):
    from unittest.mock import AsyncMock

    ref = intent(account, "v2_mini_monthly")
    assert checkout.apply(event(ref, "monthly"), mock=True)["ok"]
    monkeypatch.setattr(auth, "resolve_request_identity", lambda _: account)
    legacy = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(dodo_service, "create_checkout_session", legacy)
    client = TestClient(Starlette(routes=payments_routes))
    for plan in ("plan1", "plan1_yearly"):
        assert client.post("/api/payments/dodo/checkout", json={"plan_id": plan}).status_code == 400
    legacy.assert_not_awaited()
    assert client.post("/api/payments/dodo/checkout", json={"plan_id": "pack_100"}).status_code == 200
    legacy.assert_awaited_once()


def test_auth_session_exposes_effective_v2_account_plan_and_balance(account):
    client = TestClient(app, headers={"Authorization": f"Bearer {auth.issue_session_jwt(account)}"})
    assert client.get("/api/auth/session").json()["identity"]["entitlement"]["id"] == "free"
    for plan in ("v2_mini_monthly", "v2_pack_20"):
        assert checkout.apply(event(intent(account, plan), plan), mock=True)["ok"]
    identity = client.get("/api/auth/session").json()["identity"]
    assert identity["plan"] == "free"
    assert identity["entitlement"]["id"] == "v2_mini_monthly"
    assert identity["entitlement"]["name"] == "Mini"
    assert identity["entitlement"]["max_res"] == 720
    assert identity["credits"] == 28


@pytest.mark.parametrize(("status", "source", "skipped", "style", "expected_cost", "expected_refund"), [
    ("done", "fallback:script_builder", False, "none", 3, 1),
    ("done", "provider:model", False, "none", 3, 0),
    ("failed", "fallback:script_builder", False, "none", 3, 3),
    ("done", "fallback:script_builder", True, "pop", 4, 3),
    ("done", "fallback:script_builder", True, "none", 3, 2),
])
def test_ai_mix_script_fee_settlement(account, monkeypatch, tmp_path, status, source, skipped, style,
                                     expected_cost, expected_refund):
    assert checkout.apply(event(intent(account, "v2_pack_20"), "pack"), mock=True)["ok"]
    monkeypatch.setattr(pipeline, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(pipeline, "queue_mode", lambda: "inline")
    finishes = []
    monkeypatch.setattr(pipeline, "start", lambda job, src, finish: finishes.append(finish))
    client = TestClient(app, headers={"Origin": "https://ovd.winplaybox.in",
                                      "Authorization": f"Bearer {auth.issue_session_jwt(account)}"})
    response = client.post("/api/editor/jobs", data={"mode": "ai_mix", "brief": "Studio lighting",
                            "caption_style": style, "overlays": "0"}, files={"file": ("clip.mp4", b"video", "video/mp4")})
    assert response.status_code == 202, response.text
    body = response.json()
    cost = body["quote"]["total_cost"]
    assert cost == expected_cost
    assert balance() == 20 - cost
    job = pipeline.load_job(body["job"]["id"])
    job.update(status=status, result={"llm": source, "voiceover_skipped": skipped})
    asyncio.run(finishes[0](job))
    asyncio.run(finishes[0](job))
    assert balance() == 20 - cost + expected_refund


def test_checkout_rejects_stale_displayed_version(account, monkeypatch):
    offer = next(row for row in plans_catalog.offers(admin=True) if row["id"] == "v2_pack_5")
    plans_catalog.save(dict(offer, credits=6), "owner@example.test")
    monkeypatch.setattr(auth, "resolve_request_identity", lambda _: account)
    client = TestClient(Starlette(routes=payments_routes))
    for version in (None, offer["version"]):
        assert client.post("/api/payments/dodo/checkout", json={"plan_id": offer["id"], "offer_version": version}).status_code == 409
    with auth._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ovd_checkout_intents").fetchone()[0] == 0
    assert client.post("/api/payments/dodo/checkout", json={"plan_id": offer["id"], "offer_version": offer["version"] + 1}).status_code == 200


def test_offer_maximum_resolution_must_match_render_preset(account):
    offer = next(row for row in plans_catalog.offers(admin=True) if row["id"] == "v2_mini_monthly")
    with pytest.raises(ValueError, match="render preset"):
        plans_catalog.save(dict(offer, max_res=1000), "owner@example.test")
    assert plans_catalog.save(dict(offer, max_res=1080), "owner@example.test")["max_res"] == 1080


def test_mock_subscription_exposes_renewal_date(account, monkeypatch):
    from backend.routes_dashboard import routes_dashboard

    ref = intent(account, "v2_mini_monthly")
    assert checkout.apply(event(ref, "monthly"), mock=True)["ok"]
    monkeypatch.setattr(auth, "resolve_request_identity", lambda *args, **kwargs: account)
    client = TestClient(Starlette(routes=routes_dashboard))
    rows = client.get("/api/dashboard/billing").json()["subscriptions"]
    assert rows[0]["next_billing_at"] > time.time()
    with auth._connect(immediate=True) as conn:
        conn.execute("UPDATE subscriptions SET next_billing_at=NULL")
    assert client.get("/api/dashboard/billing").json()["subscriptions"][0]["next_billing_at"] == rows[0]["next_billing_at"]


@pytest.mark.parametrize("lifecycle_first", [False, True])
def test_monthly_expiry_matches_provider_billing_date(account, lifecycle_first):
    from datetime import datetime, timezone

    ref = intent(account, "v2_mini_monthly")
    payment_at = int(time.time()) - 60
    boundary = payment_at + 20 * 86400
    billing_date = datetime.fromtimestamp(boundary, timezone.utc).isoformat()
    paid = event(ref, "monthly", subscription_id="sub_live", total_amount=4900, currency="INR")
    paid["timestamp"] = datetime.fromtimestamp(payment_at, timezone.utc).isoformat()
    lifecycle = event(ref, None, "subscription.active", subscription_id="sub_live", next_billing_date=billing_date)
    lifecycle["timestamp"] = datetime.fromtimestamp(payment_at + 30, timezone.utc).isoformat()
    for update in (lifecycle, paid) if lifecycle_first else (paid, lifecycle):
        assert checkout.apply(update)["ok"]
    with auth._connect(immediate=True) as conn:
        lot = conn.execute("SELECT starts_at, ends_at FROM ovd_credit_lots WHERE id='monthly:0'").fetchone()
        assert tuple(lot) == (payment_at, boundary)
        credit_ledger.refresh(conn, account["user_id"], boundary)
    assert balance() == 0


@pytest.mark.parametrize("lifecycle_first", [False, True])
@pytest.mark.parametrize("reports_period_start", [False, True])
@pytest.mark.parametrize("early", [False, True])
def test_monthly_renewal_does_not_roll_over_credits(account, monkeypatch, lifecycle_first, reports_period_start, early):
    from datetime import datetime, timezone

    ref = intent(account, "v2_mini_monthly")
    start = int(time.time())
    boundary = start + 20 * 86400
    following = boundary + 28 * 86400

    def iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()

    payment_fields = {"subscription_id": "sub_live", "total_amount": 4900, "currency": "INR"}
    initial = event(ref, "monthly-initial", next_billing_date=iso(boundary), **payment_fields)
    assert checkout.apply(initial)["action"] == "granted"
    credits = balance()
    assert credits > 0
    monkeypatch.setattr(checkout.time, "time", lambda: boundary - 86400 if early else boundary)
    renewed = event(ref, None, "subscription.renewed", subscription_id="sub_live", next_billing_date=iso(following))
    if reports_period_start:
        renewed["data"]["previous_billing_date"] = iso(boundary)
    paid = event(ref, "monthly-renewal", charge_type="renewal", **payment_fields)
    for update in (renewed, paid, renewed, paid) if lifecycle_first else (paid, renewed, paid, renewed):
        assert checkout.apply(update)["ok"]
    assert balance() == credits
    with auth._connect(immediate=True) as conn:
        if early:
            assert [tuple(row) for row in conn.execute("SELECT starts_at, ends_at, state FROM ovd_credit_lots WHERE id='monthly-renewal:0'")] == [
                (boundary, following, "pending"),
            ]
        credit_ledger.refresh(conn, account["user_id"], boundary)
        assert [tuple(row) for row in conn.execute("SELECT ends_at, state FROM ovd_credit_lots ORDER BY starts_at")] == [
            (boundary, "expired"), (following, "active"),
        ]
    assert balance() == credits


def test_parallel_holds_and_refund_only_unspent_payment_credits(account):
    first, second = intent(account, "v2_pack_5"), intent(account, "v2_pack_5")
    checkout.apply(event(first, "first"), mock=True)
    checkout.apply(event(second, "second"), mock=True)
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda job: auth.deduct_credit_for_job(account, 7, job), ("job-a", "job-b")))
    assert outcomes.count(True) == 1
    assert balance() == 3
    assert checkout.apply(event(first, "first", "refund.succeeded"), mock=True)["action"] == "reversed"
    assert balance() == 3
    job = ("job-a", "job-b")[outcomes.index(True)]
    assert auth.refund_credit_for_job(account, 7, job)
    assert not auth.refund_credit_for_job(account, 7, job)
    assert balance() == 5


def test_yearly_monthly_reset_keeps_packs_and_paid_snapshot(account):
    checkout.apply(event(intent(account, "v2_pack_5"), "pack"), mock=True)
    yearly = intent(account, "v2_mini_yearly")
    v1 = next(p for p in plans_catalog.offers(admin=True) if p["id"] == "v2_mini_yearly")
    plans_catalog.save(dict(v1, credits=99), "owner@example.test")
    checkout.apply(event(yearly, "year"), mock=True)
    assert balance() == 13
    now = time.time()
    with auth._connect(immediate=True) as conn:
        credit_ledger.refresh(conn, account["user_id"], credit_ledger.add_months(now, 1) + 1)
    assert balance() == 13
    assert checkout.apply(event(yearly, "year", "refund.succeeded"), mock=True)["action"] == "reversed"
    assert balance() == 5


def test_signed_webhook_payment_replayed_once(account, monkeypatch):
    ref = intent(account, "v2_pack_5")
    body = json.dumps(event(ref, "live-example", total_amount=2900, currency="INR")).encode()
    secret = b"test-only-v2-webhook-secret"
    monkeypatch.setenv("DODO_PAYMENTS_WEBHOOK_SECRET", "whsec_" + base64.b64encode(secret).decode())
    client = TestClient(Starlette(routes=payments_routes))

    def send(webhook_id):
        ts = str(int(time.time()))
        signature = hmac.new(secret, f"{webhook_id}.{ts}.".encode() + body, hashlib.sha256).digest()
        return client.post("/api/payments/dodo/webhook", content=body, headers={
            "webhook-id": webhook_id, "webhook-timestamp": ts, "webhook-signature": "v1," + base64.b64encode(signature).decode(),
        })

    webhook_id = uuid.uuid4().hex
    assert send(webhook_id).status_code == 200
    assert send(webhook_id).json()["duplicate"] is True
    assert send(uuid.uuid4().hex).status_code == 200
    assert balance() == 5


def test_entitlements_quote_and_owner_only_admin(account):
    guest = entitlements.for_editor({"is_guest": True, "plan": "free", "credits": 20})
    assert guest["max_resolution"] == 720 and guest["entitlement"]["watermark"]
    quote = calculate_quote({"resolution": 720, "mode": "ai_replace", "voice": "em_alex"}, guest)
    assert not quote["can_render"] and "premium" in quote["reason"]
    owner = dict(id=account["user_id"], email="sagarsuthar530@gmail.com", email_verified=True)
    entitlement = entitlements.for_user(owner, auth.get_plan("free"))
    assert entitlement["unlimited"] and entitlement["max_res"] == 4320 and not entitlement["watermark"]
    assert calculate_quote({"resolution": 4320}, {"max_resolution": 4320, "entitlement": entitlement})["total_cost"] == 0
    client = TestClient(Starlette(routes=routes_admin_ops))
    for tab in ("plans", "payments", "users", "voices", "audit"):
        assert client.get("/api/admin/billing/" + tab).status_code == 403
        assert client.post("/api/admin/billing/" + tab, json={}).status_code == 403


def test_editor_feature_tiers_gate_styles_and_audio_features(account):
    free = {"plan": "free", "credits": 100, "max_resolution": 720}
    starter = {"plan": "plan1", "credits": 100, "max_resolution": 720}
    creator = {"plan": "plan2", "credits": 100, "max_resolution": 1080}
    day_pass = {"plan": "day_pass", "credits": 100, "max_resolution": 1080}

    assert entitlements.editor_feature_tier(free) == "basic"
    assert entitlements.editor_feature_tier(starter) == "standard"
    assert entitlements.editor_feature_tier({"plan": "free", "entitlement": {"id": "v2_creator"}}) == "all"
    assert entitlements.editor_feature_tier({"plan": "free", "entitlement": {"unlimited": True}}) == "all"

    quote = calculate_quote({"mode": "original", "caption_style": "neon", "overlays": False}, free)
    assert not quote["can_render"]
    assert quote["reason"] == "Upgrade to Starter or above to use the Neon Glow caption style."
    assert quote["feature_tier"] == "basic"
    assert calculate_quote({"mode": "original", "caption_style": "neon", "overlays": False}, starter)["can_render"]

    quote = calculate_quote({"mode": "ai_mix", "voice_style": "cricket", "overlays": False}, starter)
    assert not quote["can_render"]
    assert quote["reason"] == "Upgrade to Creator or above to use the Cricket voice style."
    assert calculate_quote({"mode": "ai_mix", "voice_style": "cricket", "overlays": False}, creator)["can_render"]
    assert calculate_quote({"mode": "ai_mix", "voice_style": "cricket", "overlays": False}, day_pass)["can_render"]

    quote = calculate_quote({"mode": "original", "audio_cleanup": True, "overlays": False}, free)
    assert not quote["can_render"]
    assert quote["reason"] == "Upgrade to Starter or above to use audio cleanup and silence cut."
    clean_quote = calculate_quote({"mode": "original", "audio_cleanup": True, "overlays": False}, starter)
    plain_quote = calculate_quote({"mode": "original", "overlays": False}, starter)
    assert clean_quote["can_render"]
    assert clean_quote["total_cost"] == plain_quote["total_cost"] + 1
    assert next(item for item in clean_quote["breakdown"] if item["key"] == "audio_cleanup")["credits"] == 1
    replaced = calculate_quote({"mode": "ai_replace", "audio_cleanup": True, "overlays": False}, starter)
    assert next(item for item in replaced["breakdown"] if item["key"] == "audio_cleanup")["credits"] == 0

    owner = {"plan": "free", "credits": 0, "max_resolution": 4320,
             "entitlement": {"unlimited": True}}
    quote = calculate_quote({"mode": "ai_mix", "caption_style": "neon", "voice_style": "cricket",
                             "audio_cleanup": True, "silence_cut": True}, owner)
    assert quote["can_render"] and quote["feature_tier"] == "all"


def test_unapplied_silence_cut_credit_is_refunded_once(account):
    assert checkout.apply(event(intent(account, "v2_pack_20"), "pack"), mock=True)["ok"]
    job_id = "unapplied-silence-cut"
    assert auth.deduct_credit_for_job(account, cost=1, job_id=job_id)
    job = {
        "id": job_id,
        "status": "done",
        "billing": {"entity_type": "user", "entity_id": account["user_id"],
                    "silence_cut_cost": 1, "audio_cleanup_cost": 0},
        "result": {"llm": "provider:model", "silence_cut_applied": False, "audio_cleanup_applied": True},
    }
    assert balance() == 19
    pipeline.refund_unapplied_audio_features(job)
    assert balance() == 20
    pipeline.refund_unapplied_audio_features(job)
    assert balance() == 20


def test_billing_users_get_includes_plan_options_and_expiry_fields(account, monkeypatch):
    response = owner_billing_client(monkeypatch, account).get("/api/admin/billing/users")
    assert response.status_code == 200
    body = response.json()
    assert {"free", "plan2"} <= {plan["id"] for plan in body["plans"]}
    assert not any(plan["id"].startswith("pack") for plan in body["plans"])
    assert {"id", "email", "username", "plan", "credits", "plan_status",
            "plan_renews_at", "plan_admin_expires_at"} <= set(body["rows"][0])


def test_owner_sets_plan_with_expiry_credits_and_audit(account, monkeypatch):
    client = owner_billing_client(monkeypatch, account)
    initial = balance()
    started = time.time()
    response = client.post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "plan2", "days": 30,
        "grant_credits": True, "reason": "customer upgrade",
    })
    assert response.status_code == 200, response.text
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_admin_expires_at, credits FROM users WHERE id='v2-user'").fetchone()
        audit = conn.execute("SELECT action, target FROM ovd_billing_audit WHERE action='plan_change'").fetchone()
    assert user["plan"] == "plan2" and user["plan_status"] == "active"
    assert abs(user["plan_admin_expires_at"] - (started + 30 * 86400)) < 2
    assert user["credits"] == initial + auth.get_plan("plan2")["credits"]
    assert audit["action"] == "plan_change"
    assert audit["target"] == "v2-user: free -> plan2 (30 days, credits +75) customer upgrade"


def test_payment_plan_clears_admin_expiry(account, monkeypatch):
    started = time.time()
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "plan1", "days": 7,
        "grant_credits": False, "reason": "temporary admin plan",
    })
    assert response.status_code == 200, response.text
    with auth._connect() as conn:
        expiry = conn.execute("SELECT plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()[0]
    assert abs(expiry - (started + 7 * 86400)) < 2

    paid = auth.grant_payment("paid-plan2-after-admin", ("user", account["user_id"]),
                             auth.get_plan("plan2"), subscription_id="sub-after-admin")
    assert paid["ok"]
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert user["plan"] == "plan2" and user["plan_admin_expires_at"] is None

    token = auth.issue_session_jwt(account)
    class FutureClock:
        @staticmethod
        def time():
            return expiry + 1

    monkeypatch.setattr(auth, "time", FutureClock)
    identity = auth.get_user_from_jwt(token)
    assert identity["plan"] == "plan2"
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert user["plan"] == "plan2" and user["plan_admin_expires_at"] is None


def test_owner_free_plan_clears_admin_expiry(account, monkeypatch):
    with auth._connect(immediate=True) as conn:
        conn.execute("UPDATE users SET plan='plan2', plan_admin_expires_at=? WHERE id='v2-user'",
                     (time.time() + 86400,))
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "free", "days": None,
        "grant_credits": False, "reason": "return to free",
    })
    assert response.status_code == 200, response.text
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert tuple(user) == ("free", "active", None)


@pytest.mark.parametrize(("subscription_status", "expected_subscription_id"), [
    ("cancelled", None),
    ("active", "sub-owner-plan-change"),
])
def test_owner_plan_change_clears_only_ended_subscription_id(account, monkeypatch, subscription_status, expected_subscription_id):
    subscription_id = "sub-owner-plan-change"
    with auth._connect(immediate=True) as conn:
        conn.execute("UPDATE users SET dodo_subscription_id=? WHERE id='v2-user'", (subscription_id,))
        conn.execute("""INSERT INTO subscriptions
            (subscription_id, entity_type, entity_id, plan_id, status, updated_at)
            VALUES (?, 'user', 'v2-user', 'plan1', ?, ?)""",
                     (subscription_id, subscription_status, time.time()))
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "plan2", "days": 30,
        "grant_credits": False, "reason": "customer plan change",
    })
    assert response.status_code == 200, response.text
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, dodo_subscription_id FROM users WHERE id='v2-user'").fetchone()
    assert user["plan"] == "plan2"
    assert user["dodo_subscription_id"] == expected_subscription_id


def test_owner_day_pass_uses_its_default_renewal(account, monkeypatch):
    started = time.time()
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "day_pass", "days": None,
        "grant_credits": False, "reason": "temporary pass",
    })
    assert response.status_code == 200, response.text
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_renews_at, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert user["plan"] == "day_pass" and user["plan_status"] == "active"
    assert abs(user["plan_renews_at"] - (started + auth.DAY_PASS_SECONDS)) < 2
    assert user["plan_admin_expires_at"] is None


@pytest.mark.parametrize("plan_id", ["unknown_plan", "pack_100"])
def test_owner_set_plan_rejects_unknown_and_pack_plans(account, monkeypatch, plan_id):
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": plan_id, "days": 30,
        "grant_credits": False, "reason": "invalid plan",
    })
    assert response.status_code == 400


def test_non_owner_cannot_access_billing_admin(account, monkeypatch):
    identity = dict(account, email="visitor@example.test", email_verified=True)
    monkeypatch.setattr(auth, "resolve_request_identity", lambda *args, **kwargs: identity)
    response = TestClient(Starlette(routes=routes_admin_ops)).get("/api/admin/billing/users")
    assert response.status_code == 403


def test_users_post_without_action_still_grants_credits(account, monkeypatch):
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "user": "v2-user", "amount": 11, "reason": "support grant",
    })
    assert response.status_code == 200, response.text
    assert balance() == 11


def test_expired_admin_plan_reverts_on_identity_load(account):
    token = auth.issue_session_jwt(account)
    with auth._connect(immediate=True) as conn:
        conn.execute("""UPDATE users SET plan='plan2', plan_status='active', plan_admin_expires_at=?,
                        last_daily_reset=? WHERE id='v2-user'""", (time.time() - 1, time.time()))
    identity = auth.get_user_from_jwt(token)
    assert identity["plan"] == "free" and identity["plan_status"] == "expired"
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert tuple(user) == ("free", "expired", None)


@pytest.mark.parametrize(("subscription_status", "expected_plan", "expected_status"), [
    ("active", "plan1", "active"),
    ("cancelled", "free", "expired"),
    ("on_hold", "free", "expired"),
])
def test_admin_plan_expiry_restores_paid_subscription(account, monkeypatch, subscription_status, expected_plan, expected_status):
    subscription_id = "sub-existing-plan1"
    started = time.time()
    with auth._connect(immediate=True) as conn:
        conn.execute("""UPDATE users SET plan='plan1', plan_status='active', dodo_subscription_id=?
            WHERE id='v2-user'""", (subscription_id,))
        conn.execute("""INSERT INTO subscriptions
            (subscription_id, entity_type, entity_id, plan_id, status, updated_at)
            VALUES (?, 'user', 'v2-user', 'plan1', ?, ?)""",
                     (subscription_id, subscription_status, started))
        conn.execute("""INSERT INTO payment_grants
            (payment_id, entity_type, entity_id, plan_id, credits, subscription_id, status, created_at, updated_at)
            VALUES ('grant-existing-plan1', 'user', 'v2-user', 'plan1', 0, ?, 'granted', ?, ?)""",
                     (subscription_id, started, started))
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "plan3", "days": 7,
        "grant_credits": False, "reason": "temporary admin plan",
    })
    assert response.status_code == 200, response.text
    with auth._connect(immediate=True) as conn:
        conn.execute("""UPDATE users SET plan_admin_expires_at=?, dodo_subscription_id=?
            WHERE id='v2-user'""", (time.time() - 1, subscription_id))

    identity = auth.get_user_from_jwt(auth.issue_session_jwt(account))
    assert identity["plan"] == expected_plan and identity["plan_status"] == expected_status
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert tuple(user) == (expected_plan, expected_status, None)


def test_admin_plan_expiry_does_not_restore_reversed_subscription(account, monkeypatch):
    subscription_id = "sub-reversed-plan1"
    started = time.time()
    with auth._connect(immediate=True) as conn:
        conn.execute("""UPDATE users SET plan='plan1', plan_status='active', dodo_subscription_id=?
            WHERE id='v2-user'""", (subscription_id,))
        conn.execute("""INSERT INTO subscriptions
            (subscription_id, entity_type, entity_id, plan_id, status, updated_at)
            VALUES (?, 'user', 'v2-user', 'plan1', 'active', ?)""", (subscription_id, started))
        conn.execute("""INSERT INTO payment_grants
            (payment_id, entity_type, entity_id, plan_id, credits, subscription_id, status, created_at, updated_at)
            VALUES ('grant-reversed-plan1', 'user', 'v2-user', 'plan1', 0, ?, 'reversed:refund', ?, ?)""",
                     (subscription_id, started, started))
    response = owner_billing_client(monkeypatch, account).post("/api/admin/billing/users", json={
        "action": "set_plan", "user": "v2-user", "plan": "plan3", "days": 7,
        "grant_credits": False, "reason": "temporary admin plan",
    })
    assert response.status_code == 200, response.text
    with auth._connect(immediate=True) as conn:
        conn.execute("""UPDATE users SET plan_admin_expires_at=?, dodo_subscription_id=?
            WHERE id='v2-user'""", (time.time() - 1, subscription_id))

    identity = auth.get_user_from_jwt(auth.issue_session_jwt(account))
    assert identity["plan"] == "free" and identity["plan_status"] == "expired"
    with auth._connect() as conn:
        user = conn.execute("SELECT plan, plan_status, plan_admin_expires_at FROM users WHERE id='v2-user'").fetchone()
    assert tuple(user) == ("free", "expired", None)
