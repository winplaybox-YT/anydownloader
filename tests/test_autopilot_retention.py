import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from starlette.requests import Request
from backend.services.autopilot_retention import expired_jobs, purge_expired, retention_days


class FakeDB:
    def __init__(self, rows=None, configured=True, remove_error=None, publish_rows=None):
        self.rows = rows or []
        self.configured = configured
        self.remove_error = remove_error
        self.publish_rows = publish_rows or []
        self.select_calls = []
        self.removed_paths = []
        self.updates = []

    async def select(self, table, params):
        self.select_calls.append((table, params))
        if params.get("kind") == "eq.publish":
            return self.publish_rows
        return self.rows

    async def remove_files(self, paths):
        if self.remove_error:
            raise self.remove_error
        self.removed_paths.extend(paths)

    async def update(self, table, match, fields):
        self.updates.append((table, match, fields))


def _job(job_id, now, *, status="done", age_days=15, video_path="video.mp4", thumb_path=None, publish=None):
    finished_at = now - timedelta(days=age_days) if age_days is not None else None
    return {
        "id": job_id,
        "status": status,
        "finished_at": finished_at.isoformat() if finished_at else None,
        "video_path": video_path,
        "thumb_path": thumb_path,
        "publish": publish,
    }


def _request(path):
    body = b'{"platforms":{"youtube":{"privacy":"private"}}}'

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request({
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 443),
        "path_params": {"id": "expired"},
    }, receive)


class TestAutopilotRetention(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)

    def test_expired_jobs_only_selects_finished_unpublished_or_terminal_jobs(self):
        rows = [
            _job("old-video", self.now),
            _job("recent", self.now, age_days=13),
            _job("running", self.now, status="running"),
            _job("queued", self.now, status="queued"),
            _job("unfinished", self.now, age_days=None),
            _job("no-files", self.now, video_path=None),
            _job("queued-publish", self.now, publish={"youtube": {"status": "queued"}}),
            _job("terminal-publish", self.now, publish={
                "youtube": {"status": "published", "url": "https://example.test/video"},
                "instagram": {"status": "failed"},
            }),
        ]

        self.assertEqual(
            [row["id"] for row in expired_jobs(rows, self.now, 14)],
            ["old-video", "terminal-publish"],
        )

    def test_unknown_publish_status_keeps_job(self):
        row = _job("scheduled", self.now, publish={"youtube": {"status": "scheduled"}})
        self.assertEqual(expired_jobs([row], self.now, 14), [])

    async def test_purge_removes_expired_paths_and_nulls_only_expired_ids(self):
        rows = [
            _job("expired-video", self.now, video_path="renders/old.mp4", thumb_path="renders/old.jpg"),
            _job("expired-thumb", self.now, video_path=None, thumb_path="renders/old-thumb.jpg"),
            _job("recent", self.now, age_days=13, video_path="renders/recent.mp4"),
            _job("pending-publish", self.now, publish={"youtube": {"status": "pending"}}),
        ]
        db = FakeDB(rows)

        count = await purge_expired(db, now_ts=self.now, days=14)

        self.assertEqual(count, 2)
        self.assertEqual(db.removed_paths, [
            "renders/old.mp4", "renders/old.jpg", "renders/old-thumb.jpg",
        ])
        self.assertEqual(db.updates, [(
            "ap_jobs",
            {"id": "in.(expired-video,expired-thumb)"},
            {"video_path": None, "thumb_path": None},
        )])
        self.assertEqual(db.select_calls, [
            ("ap_jobs", {
                "kind": "eq.publish",
                "status": "in.(queued,running)",
                "select": "source_job:spec->>source_job",
                "limit": "1000",
            }),
            ("ap_jobs", {
                "status": "in.(done,failed,canceled)",
                "finished_at": f"lt.{(self.now - timedelta(days=14)).isoformat()}",
                "or": "(video_path.not.is.null,thumb_path.not.is.null)",
                "select": "id,status,finished_at,video_path,thumb_path,publish",
                "limit": "200",
            }),
        ])

    async def test_purge_does_nothing_when_db_is_not_configured(self):
        db = FakeDB(configured=False)
        self.assertEqual(await purge_expired(db, now_ts=self.now, days=14), 0)
        self.assertEqual(db.select_calls, [])
        self.assertEqual(db.removed_paths, [])
        self.assertEqual(db.updates, [])

    async def test_zero_days_disables_purge(self):
        db = FakeDB([_job("old", self.now)])
        self.assertEqual(await purge_expired(db, now_ts=self.now, days=0), 0)
        self.assertEqual(db.select_calls, [])

    async def test_storage_delete_failure_prevents_path_update(self):
        db = FakeDB([_job("old", self.now)], remove_error=RuntimeError("storage delete failed"))

        with self.assertRaisesRegex(RuntimeError, "storage delete failed"):
            await purge_expired(db, now_ts=self.now, days=14)

        self.assertEqual(db.updates, [])
        self.assertEqual(db.removed_paths, [])

    async def test_queued_publish_protects_its_source_from_purge(self):
        db = FakeDB(
            [
                _job("queued-source", self.now, video_path="renders/queued-source.mp4"),
                _job("unreferenced", self.now, video_path="renders/unreferenced.mp4"),
            ],
            publish_rows=[{"source_job": "queued-source"}],
        )

        count = await purge_expired(db, now_ts=self.now, days=14)

        self.assertEqual(count, 1)
        self.assertEqual(db.removed_paths, ["renders/unreferenced.mp4"])
        self.assertEqual(db.updates, [(
            "ap_jobs",
            {"id": "in.(unreferenced)"},
            {"video_path": None, "thumb_path": None},
        )])

    def test_retention_days_default_disable_and_clamp(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(retention_days(), 14)
        self.assertEqual(retention_days(0), 0)
        self.assertEqual(retention_days(-1), 14)
        self.assertEqual(retention_days(1), 3)
        self.assertEqual(retention_days(3), 3)
        self.assertEqual(retention_days(365), 365)
        self.assertEqual(retention_days(500), 365)
        with patch.dict(os.environ, {"AUTOPILOT_RETENTION_DAYS": "0"}):
            self.assertEqual(retention_days(), 0)

    async def test_studio_publish_returns_gone_for_expired_video(self):
        from backend import routes_studio

        db = FakeDB([_job("expired", self.now, video_path=None)])
        request = _request("/api/v1/studio/jobs/expired/publish")
        with (
            patch.object(routes_studio, "db", db),
            patch.object(routes_studio, "load_settings", new=AsyncMock()),
            patch.object(routes_studio, "caller", new=AsyncMock(return_value={
                "id": None, "email": "admin-key", "role": "admin", "admin": True, "profile": None,
            })),
        ):
            response = await routes_studio.job_publish(request)

        self.assertEqual(response.status_code, 410)
        body = json.loads(response.body)
        self.assertEqual(body["error"]["message"], "This video's file has expired")
        self.assertEqual(db.updates, [])

    async def test_admin_autopilot_publish_returns_gone_for_expired_video(self):
        from backend import routes_autopilot

        db = FakeDB([_job("expired", self.now, video_path=None)])
        request = _request("/admin/autopilot/jobs/expired/publish")
        with (
            patch.object(routes_autopilot, "db", db),
            patch.object(routes_autopilot, "authenticate_admin", return_value=True),
            patch.object(routes_autopilot, "rate_limit", return_value=(True, 0)),
        ):
            response = await routes_autopilot.job_publish(request)

        self.assertEqual(response.status_code, 410)
        self.assertIn(b"This video's file has expired", response.body)
        self.assertEqual(db.updates, [])


if __name__ == "__main__":
    unittest.main()
