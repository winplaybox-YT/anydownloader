"""Admin operations for OVD: integration service tokens, audited credit grants, payment visibility.

All routes require admin auth (X-Admin-Key break-glass key, or a signed-in OVD/Supabase account
whose verified email is in WPB_ADMIN_EMAILS). Every mutation is logged with the acting admin.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from backend.services.billing import entitlements, plans_catalog

try:
    from backend.security.zero_trust import admin_locked, authenticate_admin, client_ip, record_admin_failure
    from backend.services import auth_service
except (ModuleNotFoundError, ImportError):  # pragma: no cover
    from security.zero_trust import admin_locked, authenticate_admin, client_ip, record_admin_failure  # type: ignore
    from services import auth_service  # type: ignore

log = logging.getLogger("wpb.admin_ops")
NO_STORE = {"Cache-Control": "no-store"}


def _admin(request: Request):
    ip = client_ip(request)
    if admin_locked(ip):
        return None, JSONResponse({"ok": False, "error": "Too many failed admin attempts."}, status_code=429, headers=NO_STORE)
    who = authenticate_admin(request)
    if not who:
        record_admin_failure(ip)
        return None, JSONResponse({"ok": False, "error": "Admin authentication required."}, status_code=401, headers=NO_STORE)
    return who, None


async def _json(request: Request) -> Dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 16 * 1024:
            raise ValueError("Request body too large.")
    import json
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise ValueError("JSON object expected.")
    return body


async def tokens_list(request: Request) -> Response:
    who, err = _admin(request)
    if err:
        return err
    tokens = await asyncio.to_thread(auth_service.list_service_tokens)
    return JSONResponse({"ok": True, "tokens": tokens, "scopes": list(auth_service.SERVICE_SCOPES)}, headers=NO_STORE)


async def tokens_create(request: Request) -> Response:
    who, err = _admin(request)
    if err:
        return err
    try:
        body = await _json(request)
        scopes = body.get("scopes") or []
        if not isinstance(scopes, list):
            raise ValueError("scopes must be a list")
        ttl = body.get("ttl_days")
        ttl = int(ttl) if ttl not in (None, "") else None
        if ttl is not None and not 1 <= ttl <= 730:
            raise ValueError("ttl_days must be between 1 and 730")
        created = await asyncio.to_thread(auth_service.create_service_token, str(body.get("name") or ""), scopes, who, ttl)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400, headers=NO_STORE)
    log.warning("AUDIT %s created service token %s (%s) scopes=%s", who, created["id"], created["name"], created["scopes"])
    return JSONResponse({"ok": True, "token": created,
                         "notice": "Copy this token now. It is stored hashed and cannot be shown again."}, headers=NO_STORE)


async def tokens_revoke(request: Request) -> Response:
    who, err = _admin(request)
    if err:
        return err
    tid = request.path_params["id"]
    ok = await asyncio.to_thread(auth_service.revoke_service_token, tid)
    log.warning("AUDIT %s revoked service token %s -> %s", who, tid, ok)
    return JSONResponse({"ok": ok}, status_code=200 if ok else 404, headers=NO_STORE)


async def credits_grant(request: Request) -> Response:
    """Audited manual credit grant (support, promotions). Requires a reason."""
    who, err = _admin(request)
    if err:
        return err
    try:
        body = await _json(request)
        amount = int(body.get("amount") or 0)
        reason = str(body.get("reason") or "").strip()
        if not 1 <= amount <= 100000 or len(reason) < 4:
            raise ValueError("amount (1-100000) and a reason are required")
        target = str(body.get("user") or "").strip().lower()
        if not target:
            raise ValueError("user (email, username or user id) is required")
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400, headers=NO_STORE)

    def _find():
        with auth_service._connect() as conn:
            row = conn.execute("SELECT id FROM users WHERE id = ? OR email = ? OR username = ?", (target, target, target)).fetchone()
            return row["id"] if row else None
    user_id = await asyncio.to_thread(_find)
    if not user_id:
        return JSONResponse({"ok": False, "error": "User not found."}, status_code=404, headers=NO_STORE)
    ok = await asyncio.to_thread(auth_service.add_credits_to_identity,
                                 {"authenticated": True, "user_id": user_id}, amount, f"Admin grant by {who}: {reason}"[:300])
    log.warning("AUDIT %s granted %s credits to %s: %s", who, amount, user_id, reason)
    return JSONResponse({"ok": ok, "user_id": user_id}, headers=NO_STORE)


async def payments_recent(request: Request) -> Response:
    who, err = _admin(request)
    if err:
        return err

    def _load():
        with auth_service._connect() as conn:
            grants = [dict(r) for r in conn.execute(
                "SELECT * FROM payment_grants ORDER BY created_at DESC LIMIT 100").fetchall()]
            events = [dict(r) for r in conn.execute(
                "SELECT * FROM payment_webhook_events ORDER BY received_at DESC LIMIT 100").fetchall()]
            subs = [dict(r) for r in conn.execute(
                "SELECT * FROM subscriptions ORDER BY updated_at DESC LIMIT 100").fetchall()]
        return grants, events, subs
    grants, events, subs = await asyncio.to_thread(_load)
    return JSONResponse({"ok": True, "grants": grants, "webhook_events": events, "subscriptions": subs}, headers=NO_STORE)


async def billing_admin(request: Request) -> Response:
    identity = auth_service.resolve_request_identity(request, create_guest=False)
    if not entitlements.is_owner(identity):
        return JSONResponse({"error": "Verified owner access required."}, status_code=403, headers=NO_STORE)
    tab = request.path_params["tab"]
    actor = identity["email"]
    try:
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
                raise ValueError("Send application/json.")
            body = await _json(request)
            if tab == "plans":
                return JSONResponse({"ok": True, "offer": plans_catalog.save(body, actor)}, headers=NO_STORE)
            with auth_service._connect(immediate=True) as conn:
                if tab == "users":
                    action = body.get("action")
                    if action == "set_plan":
                        target = str(body.get("user", "")).strip().lower()
                        plan_id = str(body.get("plan") or "").strip()
                        days = body.get("days")
                        grant_credits = body.get("grant_credits")
                        reason_value = body.get("reason")
                        reason = reason_value.strip() if isinstance(reason_value, str) else ""
                        if days is not None and (type(days) is not int or not 1 <= days <= 3650):
                            raise ValueError("Days must be null or an integer from 1 to 3650.")
                        if type(grant_credits) is not bool or not 4 <= len(reason) <= 180:
                            raise ValueError("Provide a credit choice and a reason (4–180 characters).")
                        plan_spec = auth_service.get_plan(plan_id)
                        if not plan_spec or auth_service.plan_kind(plan_spec["id"]) == "pack":
                            raise ValueError("Select a known non-pack plan.")
                        plan_id = plan_spec["id"]
                        row = conn.execute("SELECT id, plan, dodo_subscription_id FROM users WHERE id=? OR email=? OR username=?",
                                           (target, target, target)).fetchone()
                        if not row:
                            raise ValueError("User not found.")
                        user_id = row["id"]
                        old_plan = row["plan"] or "free"
                        subscription_id = row["dodo_subscription_id"]
                        active_subscription = conn.execute("""SELECT 1 FROM subscriptions
                            WHERE subscription_id=? AND status NOT IN ('cancelled', 'expired', 'failed')""",
                                                           (subscription_id,)).fetchone() if subscription_id else None
                        clear_subscription_id = bool(subscription_id and not active_subscription)
                        now = time.time()
                        if plan_id == "free":
                            conn.execute("""UPDATE users SET plan='free', plan_status='active',
                                plan_admin_expires_at=NULL,
                                dodo_subscription_id=CASE WHEN ? THEN NULL ELSE dodo_subscription_id END,
                                updated_at=? WHERE id=?""", (clear_subscription_id, now, user_id))
                        elif auth_service.plan_kind(plan_id) == "pass":
                            renews_at = now + (days * 86400 if days is not None else auth_service.DAY_PASS_SECONDS)
                            conn.execute("""UPDATE users SET plan=?, plan_status='active', plan_renews_at=?,
                                plan_admin_expires_at=NULL,
                                dodo_subscription_id=CASE WHEN ? THEN NULL ELSE dodo_subscription_id END,
                                updated_at=? WHERE id=?""",
                                         (plan_id, renews_at, clear_subscription_id, now, user_id))
                        else:
                            expires_at = now + days * 86400 if days is not None else None
                            conn.execute("""UPDATE users SET plan=?, plan_status='active',
                                plan_admin_expires_at=?,
                                dodo_subscription_id=CASE WHEN ? THEN NULL ELSE dodo_subscription_id END,
                                updated_at=? WHERE id=?""",
                                         (plan_id, expires_at, clear_subscription_id, now, user_id))
                        credits = int(plan_spec.get("credits") or 0)
                        if grant_credits and credits > 0:
                            auth_service._change_balance(conn, "user", user_id, credits, "admin_grant", None,
                                                        f"Plan change to {plan_id}: {reason}")
                        days_label = days if days is not None else "no expiry"
                        credits_label = f"+{credits}" if grant_credits and credits > 0 else "none"
                        plans_catalog.audit(conn, actor, "plan_change",
                                            f"{user_id}: {old_plan} -> {plan_id} ({days_label} days, "
                                            f"credits {credits_label}) {reason}")
                    elif action is not None:
                        raise ValueError("Unknown users action.")
                    else:
                        target, amount, reason = str(body.get("user", "")).strip().lower(), body.get("amount"), str(body.get("reason", "")).strip()
                        if type(amount) is not int or not 0 < amount <= 100_000 or not 4 <= len(reason) <= 180:
                            raise ValueError("Provide a positive grant and a reason (4–180 characters).")
                        row = conn.execute("SELECT id FROM users WHERE id=? OR email=? OR username=?", (target,target,target)).fetchone()
                        if not row:
                            raise ValueError("User not found.")
                        auth_service._change_balance(conn, "user", row["id"], amount, "admin_grant", None, reason)
                        plans_catalog.audit(conn, actor, "credit_grant", f"{row['id']}: +{amount} ({reason})")
                elif tab == "voices":
                    vid, tier, active, cost = (body.get(key) for key in ("id", "tier", "enabled", "credits"))
                    from backend.services.video_editor.options import VOICE_BY_ID
                    if vid not in VOICE_BY_ID or tier not in ("standard", "premium") or type(active) is not bool or type(cost) is not int or not 1 <= cost <= 50:
                        raise ValueError("Invalid voice settings.")
                    conn.execute("""INSERT INTO ovd_voice_overrides VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE
                       SET tier=excluded.tier, enabled=excluded.enabled, credits=excluded.credits""", (vid,tier,active,cost))
                    plans_catalog.audit(conn, actor, "voice_updated", vid)
                else:
                    return JSONResponse({"error": "Read-only section."}, status_code=405, headers=NO_STORE)
            return JSONResponse({"ok": True}, headers=NO_STORE)
        user_plans = None
        if tab == "plans":
            rows = plans_catalog.offers(admin=True)
        elif tab == "voices":
            rows = entitlements.voices()
        else:
            with auth_service._connect() as conn:
                if tab == "users":
                    query = request.query_params.get("q", "").strip().lower()[:120]
                    rows = conn.execute("""SELECT id,email,username,plan,credits,plan_status,plan_renews_at,plan_admin_expires_at FROM users
                       WHERE instr(lower(email),?)>0 OR instr(username,?)>0 ORDER BY created_at DESC LIMIT 50""", (query,query))
                    available = {}
                    for plan in [*auth_service.DEFAULT_PLANS, *auth_service.get_all_plans()]:
                        if plan.get("id"):
                            available[plan["id"]] = plan
                    user_plans = []
                    for plan_id, fallback in available.items():
                        plan = auth_service.get_plan(plan_id) or fallback
                        if auth_service.plan_kind(plan_id) != "pack":
                            user_plans.append({"id": plan_id, "name": plan.get("name") or plan_id,
                                               "credits": int(plan.get("credits") or 0)})
                elif tab == "payments":
                    rows = conn.execute("SELECT * FROM payment_grants ORDER BY created_at DESC LIMIT 100")
                elif tab == "audit":
                    rows = conn.execute("SELECT * FROM ovd_billing_audit ORDER BY id DESC LIMIT 100")
                else:
                    return JSONResponse({"error": "Unknown admin section."}, status_code=404, headers=NO_STORE)
                rows = [dict(row) for row in rows]
        result = {"ok": True, "rows": rows}
        if user_plans is not None:
            result["plans"] = user_plans
        return JSONResponse(result, headers=NO_STORE)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=NO_STORE)


routes_admin_ops = [
    Route("/api/admin/billing/{tab}", billing_admin, methods=["GET", "POST"]),
    Route("/admin/ovd/service-tokens", tokens_list, methods=["GET"]),
    Route("/admin/ovd/service-tokens", tokens_create, methods=["POST"]),
    Route("/admin/ovd/service-tokens/{id}/revoke", tokens_revoke, methods=["POST"]),
    Route("/admin/ovd/credits/grant", credits_grant, methods=["POST"]),
    Route("/admin/ovd/payments", payments_recent, methods=["GET"]),
]
