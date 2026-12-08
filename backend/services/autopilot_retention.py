import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List

log = logging.getLogger(__name__)

_TERMINAL_JOB_STATUSES = {"done", "failed", "canceled"}
_FINAL_PUBLISH_STATUSES = {"", "published", "done", "failed", "error", "canceled", "skipped"}
_BATCH_SIZE = 50


def retention_days(value: int | str | None = None) -> int:
    if value is None:
        value = os.environ.get("AUTOPILOT_RETENTION_DAYS", "14")
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = 14
    if days == 0:
        return 0
    if days < 0:
        return 14
    return min(365, max(3, days))


def _utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def expired_jobs(
    rows: Iterable[Dict[str, Any]],
    now_ts: Any,
    days: int | str,
    protected_ids: set[str] | None = None,
) -> List[Dict[str, Any]]:
    retention = retention_days(days)
    now = _utc_datetime(now_ts)
    if not retention or now is None:
        return []

    cutoff = now - timedelta(days=retention)
    protected = {str(job_id) for job_id in protected_ids or ()}
    expired: List[Dict[str, Any]] = []
    for row in rows:
        if str(row.get("id")) in protected:
            continue
        if str(row.get("status") or "").lower() not in _TERMINAL_JOB_STATUSES:
            continue
        finished_at = _utc_datetime(row.get("finished_at"))
        if finished_at is None or finished_at >= cutoff:
            continue
        if not row.get("video_path") and not row.get("thumb_path"):
            continue

        publish = row.get("publish")
        if publish is not None:
            if not isinstance(publish, dict):
                continue
            if any(
                not isinstance(platform, dict)
                or str(platform.get("status") or "").strip().lower() not in _FINAL_PUBLISH_STATUSES
                for platform in publish.values()
            ):
                continue
        expired.append(row)
    return expired


async def purge_expired(db: Any, now_ts: Any = None, days: int | str | None = None) -> int:
    if not db.configured:
        return 0
    retention = retention_days(days)
    if not retention:
        return 0

    now = _utc_datetime(now_ts) if now_ts is not None else datetime.now(timezone.utc)
    if now is None:
        raise ValueError("now_ts must be a timestamp or ISO datetime")
    cutoff = now - timedelta(days=retention)
    publish_rows = await db.select("ap_jobs", {
        "kind": "eq.publish",
        "status": "in.(queued,running)",
        "select": "source_job:spec->>source_job",
        "limit": "1000",
    })
    protected_ids = {str(row["source_job"]) for row in publish_rows if row.get("source_job")}
    rows = await db.select("ap_jobs", {
        "status": "in.(done,failed,canceled)",
        "finished_at": f"lt.{cutoff.isoformat()}",
        "or": "(video_path.not.is.null,thumb_path.not.is.null)",
        "select": "id,status,finished_at,video_path,thumb_path,publish",
        "limit": "200",
    })
    candidates = expired_jobs(rows, now, retention, protected_ids=protected_ids)
    purged = 0
    for start in range(0, len(candidates), _BATCH_SIZE):
        batch = candidates[start:start + _BATCH_SIZE]
        paths = [path for row in batch for path in (row.get("video_path"), row.get("thumb_path")) if path]
        ids = [str(row["id"]) for row in batch]
        await db.remove_files(paths)
        await db.update(
            "ap_jobs",
            {"id": f"in.({','.join(ids)})"},
            {"video_path": None, "thumb_path": None},
        )
        purged += len(batch)

    log.info("autopilot retention purged files for %d jobs", purged)
    return purged


async def retention_loop(db: Any) -> None:
    if retention_days() == 0:
        return
    await asyncio.sleep(10 * 60)
    while True:
        try:
            await purge_expired(db)
        except Exception:
            log.exception("autopilot retention failed")
        await asyncio.sleep(24 * 60 * 60)
