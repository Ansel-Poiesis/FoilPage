# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Regression and query-plan tests for Backend Manual 0.4.0 upgrades."""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from unittest.mock import Mock
import zipfile

import pytest

from app.controller import AppController
from app.data_health import stale_browser_downloads
from app.maintenance import export_backup, export_diagnostics, import_backup
from backup_fixtures import refresh_backup_checksums
from engine import ed25519
from engine.device import device_id
from engine.download_store import DownloadStateError, DownloadStore
from engine.license import LicenseError, sign_license, verify_license
from engine.media_store import MediaStore
from engine.model_manager import ModelManager
from engine.postprocess_store import PostprocessStore
from engine.product_events import ProductEvents, notice_subject
from engine.queue_store import LeaseLostError, QueueStore, SCHEMA_VERSION as QUEUE_SCHEMA_VERSION
from engine.retention import FailedTaskRetention
from engine.settings import SettingsStore
from engine.video_catalog import VideoCatalog
from model_cache_fixture import create_model_cache
from test_queue_store import _job, _manifest


def _plan_text(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> str:
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return " | ".join(str(row[3]) for row in rows)


# ---------------------------------------------------------------------------
# BE-12: EXPLAIN QUERY PLAN index verification
# ---------------------------------------------------------------------------
def test_explain_query_plan_hits_all_high_frequency_indexes(tmp_path: Path) -> None:
    db = str(tmp_path / "library.db")
    with closing(QueueStore(db)) as queue, closing(DownloadStore(db)) as downloads, closing(
        MediaStore(db)
    ) as media, closing(PostprocessStore(db)) as postprocess:
        plan_source = _plan_text(
            queue._conn,
            "SELECT id FROM jobs WHERE source_path=? AND status=?",
            ("sample.mp4", "done"),
        )
        assert "idx_jobs_source_status" in plan_source

        plan_active = _plan_text(
            queue._conn,
            "SELECT 1 FROM jobs WHERE status IN ('queued', 'running', 'retryable') LIMIT 1",
        )
        assert "idx_jobs_active_status" in plan_active

        plan_url = _plan_text(
            downloads._conn,
            "SELECT * FROM download_jobs WHERE url=?",
            ("https://example.com/v1",),
        )
        assert "idx_download_jobs_url" in plan_url

        plan_status_updated = _plan_text(
            downloads._conn,
            "SELECT id FROM download_jobs WHERE status='awaiting_browser' AND updated_at < ? ORDER BY updated_at",
            ("2026-01-01T00:00:00",),
        )
        assert "idx_download_jobs_status_updated" in plan_status_updated

        plan_vpn_failed = _plan_text(
            downloads._conn,
            "SELECT 1 FROM download_jobs WHERE status='failed' AND requested_at >= ? "
            "AND julianday(requested_at) >= julianday(?) "
            "AND error IS NOT NULL AND error LIKE '%vpn_tunnel%' AND json_valid(error) "
            "AND COALESCE(json_extract(error, '$.diagnostic.vpn_tunnel'), '') <> '' "
            "AND (NOT json_valid(options) OR COALESCE(json_extract(options, '$.vpn_auto_retries'), 0) < 3) LIMIT 1",
            ("2026-01-01 00:00:00", "2026-01-01T00:00:00"),
        )
        assert "idx_download_jobs_status_requested" in plan_vpn_failed

        plan_media = _plan_text(
            media._conn,
            "SELECT * FROM media ORDER BY created_at DESC, filename",
        )
        assert "idx_media_created_filename" in plan_media
        assert "TEMP B-TREE" not in plan_media.upper()

        plan_postprocess = _plan_text(
            postprocess._conn,
            "SELECT subject, state_json FROM postprocess_runs WHERE kind=? AND status='running'",
            ("translation",),
        )
        assert "idx_postprocess_kind_status" in plan_postprocess


# ---------------------------------------------------------------------------
# BE-05: PRAGMA validation, read-only startup fast-path, and idle zero-write-lock
# ---------------------------------------------------------------------------
def test_stores_enforce_pragmas_and_fast_readonly_open(tmp_path: Path, monkeypatch) -> None:
    db = str(tmp_path / "pragmas.db")
    with closing(QueueStore(db)) as q, closing(DownloadStore(db)) as d, closing(
        MediaStore(db)
    ) as m, closing(PostprocessStore(db)) as p:
        for store in (q, d, m, p):
            assert store._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            assert store._conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

    # Retention connection must set busy_timeout=5000 and foreign_keys=ON.
    retention = FailedTaskRetention(db)
    with closing(retention._connect(write=False)) as rconn:
        assert rconn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert rconn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    # Reopening up-to-date DownloadStore / MediaStore / PostprocessStore while a
    # writer holds BEGIN IMMEDIATE must take the read-only fast path with zero DDL.
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        statements: list[str] = []
        orig_connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            conn = orig_connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        monkeypatch.setattr(sqlite3, "connect", traced_connect)
        with closing(DownloadStore(db, busy_timeout_ms=0)), closing(
            MediaStore(db, busy_timeout_ms=0)
        ), closing(PostprocessStore(db, busy_timeout_ms=0)):
            pass
        writer.rollback()

    mutating = [
        sql for sql in statements
        if sql.strip().upper().startswith(("BEGIN IMMEDIATE", "CREATE ", "ALTER ", "DROP "))
    ]
    assert mutating == []


def test_idle_claim_and_recover_take_zero_write_locks(tmp_path: Path) -> None:
    db = str(tmp_path / "idle.db")
    with closing(QueueStore(db)) as queue, closing(DownloadStore(db)) as downloads:
        q_sql: list[str] = []
        d_sql: list[str] = []
        queue._conn.set_trace_callback(q_sql.append)
        downloads._conn.set_trace_callback(d_sql.append)

        assert queue.claim_next("worker-idle") is None
        assert queue.recover_stale_jobs(60) == []
        assert downloads.claim_next() is None

        queue._conn.set_trace_callback(None)
        downloads._conn.set_trace_callback(None)

        assert not any("BEGIN IMMEDIATE" in s.upper() for s in q_sql)
        assert not any("BEGIN IMMEDIATE" in s.upper() for s in d_sql)


# ---------------------------------------------------------------------------
# BE-09: Worker lease epoch fencing + legacy v10 migration
# ---------------------------------------------------------------------------
def test_worker_lease_epoch_fencing_blocks_stale_worker_writes(tmp_path: Path) -> None:
    db = str(tmp_path / "epoch.db")
    with closing(QueueStore(db)) as store:
        item = _job("epochjob0001", max_attempts=3)
        store.enqueue(item)

        first = store.claim_next("worker-1")
        assert first is not None
        assert first["epoch"] == 1
        assert store.heartbeat(item["id"], "worker-1", epoch=1) is True
        assert store.update_progress(item["id"], 0.3, "worker-1", epoch=1)["progress"] == 0.3

        # Simulate worker-1 stall -> lease expiry -> worker-2 takeover (or same worker-1 re-claim).
        with store._conn:
            store._conn.execute(
                "UPDATE jobs SET heartbeat_at='2000-01-01T00:00:00' WHERE id=?",
                (item["id"],),
            )
        assert store.recover_stale_jobs(1) == [item["id"]]

        second = store.claim_next("worker-1")  # Same worker_id, newer epoch!
        assert second is not None
        assert second["epoch"] == 2

        # Stale worker holding epoch=1 is fenced out on EVERY mutating method.
        with pytest.raises(LeaseLostError):
            store.heartbeat(item["id"], "worker-1", epoch=1)
        with pytest.raises(LeaseLostError):
            store.update_progress(item["id"], 0.9, "worker-1", epoch=1)
        with pytest.raises(LeaseLostError):
            store.set_stage_metadata(
                item["id"], {"body_status": "failed"}, worker_id="worker-1", epoch=1,
            )
        with pytest.raises(LeaseLostError):
            store.set_source_title(item["id"], "STALE TITLE", worker_id="worker-1", epoch=1)
        with pytest.raises(LeaseLostError):
            store.update_status(item["id"], "failed", {"code": "old", "message": "stale"}, worker_id="worker-1", epoch=1)
        with pytest.raises(LeaseLostError):
            store.save_manifest(_manifest(item["id"]), worker_id="worker-1", epoch=1)

        # Worker-2's state is completely untouched.
        live = store.get_job(item["id"])
        assert live is not None
        assert live["status"] == "running"
        assert live["epoch"] == 2
        assert live["progress"] == 0.0
        assert live.get("body_status", "") != "failed"
        assert live.get("source_title", "") != "STALE TITLE"
        assert store.get_manifest(item["id"]) is None

        # Current epoch=2 owner succeeds normally (including post-manifest set_source_title).
        assert store.heartbeat(item["id"], "worker-1", epoch=2) is True
        assert store.update_progress(item["id"], 0.75, "worker-1", epoch=2)["progress"] == 0.75
        store.set_stage_metadata(
            item["id"], {"body_enabled_snapshot": True, "body_status": "running"},
            worker_id="worker-1", epoch=2,
        )
        store.save_manifest(_manifest(item["id"]), worker_id="worker-1", epoch=2)
        store.set_source_title(item["id"], "EPOCH-2 TITLE", worker_id="worker-1", epoch=2)
        done = store.get_job(item["id"])
        assert done is not None and done["status"] == "done" and done["epoch"] == 2
        assert done["source_title"] == "EPOCH-2 TITLE"
        # Stale epoch=1 is STILL rejected after epoch=2 completed.
        with pytest.raises(LeaseLostError):
            store.set_source_title(item["id"], "LATE STALE", worker_id="worker-1", epoch=1)
        assert store.get_job(item["id"])["source_title"] == "EPOCH-2 TITLE"


def test_legacy_v10_queue_migrates_epoch_and_new_indexes(tmp_path: Path) -> None:
    db = str(tmp_path / "v10.db")
    with closing(QueueStore(db)) as store:
        store.enqueue(_job("legacyjob001"))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("ALTER TABLE jobs DROP COLUMN epoch")
        conn.execute("DROP INDEX idx_jobs_source_status")
        conn.execute("DROP INDEX idx_jobs_active_status")
        conn.execute("PRAGMA user_version=10")
    with closing(QueueStore(db)) as upgraded:
        assert upgraded._conn.execute("PRAGMA user_version").fetchone()[0] == QUEUE_SCHEMA_VERSION
        assert upgraded._schema_is_current()
        job = upgraded.get_job("legacyjob001")
        assert job is not None and job["epoch"] == 0
        claimed = upgraded.claim_next("worker-v11")
        assert claimed is not None and claimed["epoch"] == 1


# ---------------------------------------------------------------------------
# BE-09: DownloadStore helpers, >500 scan, TOCTOU protection, stale_browser_downloads
# ---------------------------------------------------------------------------
def test_download_store_helpers_non_truncated_scan_and_toctou(tmp_path: Path) -> None:
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        store = controller.downloads
        now_iso = datetime.now().isoformat(timespec="seconds")
        old_iso = "2020-01-01T00:00:00"
        # Seed 620 newer 'done' rows + 5 stale 'awaiting_browser' rows older than 500-row UI limit.
        with store._conn:
            store._conn.executemany(
                "INSERT INTO download_jobs (id,url,title,source,platform_hint,requested_at,updated_at,options,status) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (f"done-{i:04d}", f"https://example.com/{i}", f"T{i}", "browser", "generic", now_iso, now_iso, "{}", "done")
                    for i in range(620)
                ]
                + [
                    (f"stale-{i:02d}", f"https://example.com/s/{i}", f"S{i}", "browser", "douyin", old_iso, old_iso, "{}", "awaiting_browser")
                    for i in range(5)
                ],
            )
        # list_all_by_statuses / iter_by_statuses / count_by_status have no 500 cap.
        all_done = store.list_all_by_statuses(["done"])
        assert len(all_done) == 620
        counts = store.count_by_status()
        assert counts["done"] == 620 and counts["awaiting_browser"] == 5

        # stale_browser_downloads finds all 5 stale rows hidden behind 620 newer done rows.
        stale = stale_browser_downloads(controller)
        assert {item["id"] for item in stale} == {f"stale-{i:02d}" for i in range(5)}

        # get_by_job_id point lookup.
        linked = store.create("https://example.com/linked", "Linked", "bilibili", {})
        store.transition(linked["id"], "resolving")
        store.transition(linked["id"], "downloading")
        store.transition(linked["id"], "imported")
        store.transition(linked["id"], "queued", job_id="job-point-01")
        assert store.get_by_job_id("job-point-01")["id"] == linked["id"]
        assert store.get_by_job_id("missing-job") is None

        # expected_status rejects stale transition.
        with pytest.raises(DownloadStateError):
            store.transition(linked["id"], "done", expected_status="resolving")

        # has_recent_vpn_failed aligns with retry_vpn_blocked_tasks():
        # requested_at within 48h, diagnostic.vpn_tunnel non-empty, vpn_auto_retries < 3.
        assert store.has_recent_vpn_failed(hours=48) is False
        # Error code mentioning vpn_tunnel WITHOUT diagnostic.vpn_tunnel must NOT match.
        code_only_dl = store.create("https://example.com/vpn-code-only", "VPN-code", "douyin", {})
        store.transition(code_only_dl["id"], "resolving")
        store.transition(
            code_only_dl["id"],
            "failed",
            error={"code": "vpn_tunnel_blocked", "message": "blocked", "retryable": True},
        )
        assert store.has_recent_vpn_failed(hours=48) is False

        vpn_dl = store.create("https://example.com/vpn", "VPN", "douyin", {"vpn_auto_retries": 2})
        store.transition(vpn_dl["id"], "resolving")
        store.transition(
            vpn_dl["id"],
            "failed",
            error={
                "code": "network_error",
                "message": "blocked",
                "retryable": True,
                "diagnostic": {"vpn_tunnel": "Clash"},
            },
        )
        assert store.has_recent_vpn_failed(hours=48) is True

        # Exhausted vpn_auto_retries >= 3 must NOT trigger VPN probing.
        store.transition(vpn_dl["id"], "failed", options={"vpn_auto_retries": 3})
        assert store.has_recent_vpn_failed(hours=48) is False
        store.transition(vpn_dl["id"], "failed", options={"vpn_auto_retries": 0})
        assert store.has_recent_vpn_failed(hours=48) is True

        # requested_at beyond 48 hours -> False even if updated_at is fresh.
        very_old = (datetime.now() - timedelta(hours=72)).isoformat(timespec="seconds")
        with store._conn:
            store._conn.execute("UPDATE download_jobs SET requested_at=? WHERE id=?", (very_old, vpn_dl["id"]))
        assert store.has_recent_vpn_failed(hours=48) is False


# ---------------------------------------------------------------------------
# BE-05 / R07: Backup import FK interception, legacy full migration, atomic diagnostics
# ---------------------------------------------------------------------------
def test_backup_import_rejects_broken_foreign_keys_before_replacing_live_db(tmp_path: Path) -> None:
    source = AppController(SettingsStore(base_dir=tmp_path / "src"))
    target = AppController(SettingsStore(base_dir=tmp_path / "dst"))
    try:
        target.queue.enqueue(_job("keep-live-01"))
        target.queue.request_cancel("keep-live-01")
        archive = tmp_path / "good.zip"
        assert export_backup(source, source.settings_store, str(archive))["ok"]

        with zipfile.ZipFile(archive) as zf:
            contents = {name: zf.read(name) for name in zf.namelist()}
        broken_db = tmp_path / "broken-fk.db"
        broken_db.write_bytes(contents["library.db"])
        with closing(sqlite3.connect(broken_db)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute(
                """INSERT INTO manifests
                   (job_id, source_path, backend, model, language, duration_sec,
                    raw_path, final_path, content_mode, prompt_version, created_at, metadata_json)
                   VALUES ('orphan-no-job', 'x.mp4', 'local', 'tiny', 'zh', 1.0,
                           '', '', 'raw', 'v1', '2026-01-01T00:00:00', '{}')"""
            )
        contents["library.db"] = broken_db.read_bytes()
        refresh_backup_checksums(contents)
        broken_zip = tmp_path / "broken-fk.zip"
        with zipfile.ZipFile(broken_zip, "w") as out:
            for name, payload in contents.items():
                out.writestr(name, payload)

        result = import_backup(target, target.settings_store, str(broken_zip))
        assert result["ok"] is False
        assert "外键" in result["error"]
        # Live DB stays completely intact.
        assert target.queue.get_job("keep-live-01") is not None
    finally:
        source.close()
        target.close()


def test_backup_import_migrates_legacy_schemas_across_all_four_stores(tmp_path: Path) -> None:
    source = AppController(SettingsStore(base_dir=tmp_path / "src"))
    target = AppController(SettingsStore(base_dir=tmp_path / "dst"))
    try:
        archive = tmp_path / "base.zip"
        assert export_backup(source, source.settings_store, str(archive))["ok"]
        with zipfile.ZipFile(archive) as zf:
            contents = {name: zf.read(name) for name in zf.namelist()}

        legacy_db = tmp_path / "legacy-all.db"
        legacy_db.write_bytes(contents["library.db"])
        with closing(sqlite3.connect(legacy_db)) as conn, conn:
            conn.execute("ALTER TABLE jobs DROP COLUMN epoch")
            conn.execute("DROP INDEX IF EXISTS idx_jobs_source_status")
            conn.execute("PRAGMA user_version=10")
            conn.execute("DROP INDEX IF EXISTS idx_media_created_filename")
            conn.execute("DROP INDEX IF EXISTS idx_download_jobs_url")
            conn.execute("DROP TABLE IF EXISTS postprocess_runs")
        contents["library.db"] = legacy_db.read_bytes()
        refresh_backup_checksums(contents)
        legacy_zip = tmp_path / "legacy-all.zip"
        with zipfile.ZipFile(legacy_zip, "w") as out:
            for name, payload in contents.items():
                out.writestr(name, payload)

        result = import_backup(target, target.settings_store, str(legacy_zip))
        assert result["ok"] is True, result
        with closing(sqlite3.connect(target.settings["database_path"])) as check:
            assert check.execute("PRAGMA user_version").fetchone()[0] == QUEUE_SCHEMA_VERSION
            assert check.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert check.execute("PRAGMA foreign_key_check").fetchall() == []
            tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "postprocess_runs" in tables
            indexes = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            assert {
                "idx_jobs_source_status",
                "idx_jobs_active_status",
                "idx_download_jobs_url",
                "idx_download_jobs_status_updated",
                "idx_media_created_filename",
                "idx_postprocess_kind_status",
            } <= indexes
    finally:
        source.close()
        target.close()


def test_export_diagnostics_respects_base_dir_logs_and_writes_atomically(tmp_path: Path) -> None:
    store = SettingsStore(base_dir=tmp_path / "diag-data")
    with closing(AppController(store)) as controller:
        logs_dir = store.base_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "desktop.log").write_text(
            "visit https://www.bilibili.com/video/BV1AbCdEf1234?token=secret\n",
            encoding="utf-8",
        )
        dest = tmp_path / "diagnostics.zip"
        res = export_diagnostics(controller, store, str(dest), app_version="0.1.9")
        assert res["ok"] is True, res
        assert not list(tmp_path.glob(".foilpage-diag-*"))
        with zipfile.ZipFile(dest) as zf:
            assert "logs/desktop.log" in zf.namelist()
            log_text = zf.read("logs/desktop.log").decode("utf-8")
            assert "token=secret" not in log_text
            assert "BV1AbCdEf1234" not in log_text


# ---------------------------------------------------------------------------
# BE-12: Caching (device_id, verify_license, ProductEvents, ModelManager, VideoCatalog)
# ---------------------------------------------------------------------------
def test_device_id_caches_and_invalidates_on_file_change(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "dev"
    first = device_id(data_dir)
    assert len(first) == 32

    read_calls = 0
    orig_read_text = Path.read_text

    def counted_read(self: Path, *args, **kwargs):
        nonlocal read_calls
        if self.name == "device.id":
            read_calls += 1
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read)
    assert device_id(data_dir) == first
    assert device_id(data_dir) == first
    assert read_calls == 0

    # External edit (new size & mtime) invalidates cache.
    dev_file = data_dir / "device.id"
    dev_file.write_text("custom-device-id-updated", encoding="utf-8")
    os.utime(dev_file, ns=(time.time_ns() + 10_000_000, time.time_ns() + 10_000_000))
    assert device_id(data_dir) == "custom-device-id-updated"
    assert read_calls == 1


def test_verify_license_caches_signature_and_enforces_live_exp_nbf_device(monkeypatch) -> None:
    seed = ed25519.generate_seed()
    seed_b64 = base64.b64encode(seed).decode("ascii")
    pub_b64 = base64.b64encode(ed25519.public_key(seed)).decode("ascii")
    token = sign_license(
        {
            "sub": "acct-cache-01",
            "device_id": "dev-1",
            "nbf": 1000,
            "exp": 2000,
            "entitlements": ["transcribe"],
        },
        signing_key=seed_b64,
        alg="EdDSA",
    )
    verifier = Mock(wraps=ed25519.verify)
    monkeypatch.setattr(ed25519, "verify", verifier)

    claims = verify_license(token, signing_key=pub_b64, device_id="dev-1", now=1500)
    claims["entitlements"].append("mutated")
    claims2 = verify_license(token, signing_key=pub_b64, device_id="dev-1", now=1600)
    assert claims2["entitlements"] == ["transcribe"]
    assert verifier.call_count == 1

    with pytest.raises(LicenseError, match="尚未生效"):
        verify_license(token, signing_key=pub_b64, device_id="dev-1", now=999)
    with pytest.raises(LicenseError, match="已过期"):
        verify_license(token, signing_key=pub_b64, device_id="dev-1", now=2000)
    with pytest.raises(LicenseError, match="设备不匹配"):
        verify_license(token, signing_key=pub_b64, device_id="dev-2", now=1500)
    assert verifier.call_count == 1


def test_product_events_caches_by_stat_and_invalidates_on_change(tmp_path: Path, monkeypatch) -> None:
    import engine.product_events as pe_mod

    now_dt = datetime(2026, 10, 9, tzinfo=timezone.utc)

    class FixedNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt

    monkeypatch.setattr(pe_mod, "datetime", FixedNow)
    path = tmp_path / "notices.json"
    inbox = ProductEvents(path)
    subject = notice_subject("https://pay.example.com", "acct-1")
    event = {
        "id": 1,
        "event_id": "a" * 64,
        "kind": "credits_granted",
        "title": "到账",
        "message": "100 积分",
        "created_at": "2026-10-08T23:00:00Z",
        "expires_at": "2026-10-10T00:00:00Z",
    }
    inbox.accept_account(subject, {"ok": True, "cursor": 1, "events": [event]}, now=now_dt.timestamp())

    # Prime cache once, then count subsequent disk reads.
    assert len(inbox.snapshot(subject, "stable")["events"]) == 1
    reads = 0
    orig_read = Path.read_text

    def counted(self: Path, *args, **kwargs):
        nonlocal reads
        if self == path:
            reads += 1
        return orig_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    assert inbox.cursor(subject) == 1
    assert len(inbox.snapshot(subject, "stable")["events"]) == 1
    assert reads == 0

    # External file update invalidates cache.
    raw = json.loads(orig_read(path, encoding="utf-8"))
    raw["subjects"][subject]["cursor"] = 7
    path.write_text(json.dumps(raw), encoding="utf-8")
    os.utime(path, ns=(time.time_ns() + 10_000_000, time.time_ns() + 10_000_000))
    assert inbox.cursor(subject) == 7
    assert reads == 1


def test_model_manager_verify_cache_and_fast_verify_false(tmp_path: Path, monkeypatch) -> None:
    snapshot = create_model_cache(tmp_path, "tiny")
    manager = ModelManager(str(tmp_path))

    # Fast verify=False must skip _verification_error completely while reporting size.
    monkeypatch.setattr(
        ModelManager,
        "_verification_error",
        staticmethod(lambda _p: pytest.fail("verify=False must not run _verification_error")),
    )
    fast_states = manager.list_models(verify=False)
    tiny_fast = next(s for s in fast_states if s.spec.name == "tiny")
    assert tiny_fast.installed is True and tiny_fast.verified is False and tiny_fast.bytes_on_disk > 0

    # Restore _verification_error and verify caching + invalidation on file corruption.
    monkeypatch.undo()
    calls = 0
    orig_uncached = ModelManager._verify_snapshot_uncached

    def counted_verify(path: Path) -> str:
        nonlocal calls
        calls += 1
        return orig_uncached(path)

    monkeypatch.setattr(ModelManager, "_verify_snapshot_uncached", staticmethod(counted_verify))
    assert manager.state("tiny").verified is True
    assert manager.state("tiny").verified is True
    assert calls == 1

    # Corrupt model.bin -> stat changes -> cache invalidates -> verified=False.
    (snapshot / "model.bin").write_bytes(b"corrupt")
    os.utime(snapshot / "model.bin", ns=(time.time_ns() + 10_000_000, time.time_ns() + 10_000_000))
    assert manager.state("tiny").verified is False
    assert calls == 2


def test_video_catalog_prunes_deleted_entries_from_seen(tmp_path: Path) -> None:
    dl = tmp_path / "downloads"
    dl.mkdir()
    v1 = dl / "one.mp4"
    v2 = dl / "two.mp4"
    for p, content in ((v1, b"video-1"), (v2, b"video-2")):
        p.write_bytes(content)
        os.utime(p, (time.time() - 10, time.time() - 10))
    with closing(MediaStore(str(tmp_path / "library.db"))) as store:
        catalog = VideoCatalog(store)
        try:
            catalog.request_scan({"download_dir": str(dl)}, force=True)
            deadline = time.monotonic() + 5
            while catalog.snapshot()["running"] and time.monotonic() < deadline:
                time.sleep(0.005)
            assert len(catalog._seen) == 2

            v1.unlink()
            catalog.request_scan({"download_dir": str(dl)}, force=True)
            deadline = time.monotonic() + 5
            while catalog.snapshot()["running"] and time.monotonic() < deadline:
                time.sleep(0.005)
            assert len(catalog._seen) == 1
        finally:
            catalog.close()


# ---------------------------------------------------------------------------
# BE-12: Single-transaction batch ops, get_task_row parity, and reclaim_memory
# ---------------------------------------------------------------------------
def test_single_tx_batch_ops_and_chunked_get_jobs_by_ids(tmp_path: Path) -> None:
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        out_dir = Path(controller.settings["output_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        done_ids: list[str] = []
        shell_ids: list[str] = []
        for idx in range(5):
            jid = f"donebatch00{idx}"
            jdir = out_dir / jid
            jdir.mkdir(parents=True, exist_ok=True)
            raw_p = jdir / "a_raw.md"
            final_p = jdir / "a.md"
            raw_p.write_text("raw", encoding="utf-8")
            final_p.write_text("final", encoding="utf-8")
            job = _job(jid)
            job["output_dir"] = str(out_dir)
            controller.queue.enqueue(job)
            controller.queue.claim_next("w")
            controller.queue.save_manifest(
                {**_manifest(jid), "raw_path": str(raw_p), "final_path": str(final_p)},
                worker_id="w",
            )
            done_ids.append(jid)
        for idx in range(3):
            jid = f"shelljob000{idx}"
            job = _job(jid)
            job["output_dir"] = str(out_dir)
            controller.queue.enqueue(job)
            controller.queue.claim_next("w")
            controller.queue.save_manifest(
                {**_manifest(jid), "raw_path": str(out_dir / jid / "gone_raw.md"), "final_path": str(out_dir / jid / "gone.md")},
                worker_id="w",
            )
            shell_ids.append(jid)

        # Single BEGIN IMMEDIATE for set_result_categories
        sql_log: list[str] = []
        controller.queue._conn.set_trace_callback(sql_log.append)
        updated = controller.set_result_categories(done_ids, "深度访谈")
        assert updated == done_ids
        assert sum(1 for s in sql_log if s.strip().upper() == "BEGIN IMMEDIATE") == 1

        # Single BEGIN IMMEDIATE for clear_completed
        sql_log.clear()
        assert controller.clear_completed(set(done_ids)) == len(done_ids)
        assert sum(1 for s in sql_log if s.strip().upper() == "BEGIN IMMEDIATE") == 1

        # Single BEGIN IMMEDIATE for clean_empty_shell_jobs
        sql_log.clear()
        assert controller.clean_empty_shell_jobs() == len(shell_ids)
        assert sum(1 for s in sql_log if s.strip().upper() == "BEGIN IMMEDIATE") == 1
        controller.queue._conn.set_trace_callback(None)

        # QueueStore.get_jobs_by_ids chunks >500 IDs cleanly.
        many_ids = [*done_ids, *(f"missing-{i}" for i in range(600))]
        fetched = controller.queue.get_jobs_by_ids(many_ids)
        assert set(fetched) == set(done_ids)


def test_get_task_row_matches_task_rows_without_full_scan(tmp_path: Path, monkeypatch) -> None:
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        src = tmp_path / "clip.mp4"
        src.write_bytes(b"video-content")
        media = controller.import_files([str(src)], display_names=["测试视频标题"])[0].item
        dl = controller.downloads.create("https://www.bilibili.com/video/BV1parity", "下载标题", "bilibili", {})
        controller.downloads.transition(dl["id"], "resolving")
        controller.downloads.transition(dl["id"], "downloading")
        controller.downloads.transition(
            dl["id"], "imported", downloaded_path=str(src), media_id=media["id"], cover_path=str(tmp_path / "c.jpg"),
        )
        jid = controller.enqueue_media([media["id"]]).created[0]
        controller.downloads.transition(dl["id"], "queued", job_id=jid)

        # Also add a failed job with linked download and a standalone download row.
        src_fail = tmp_path / "fail.mp4"
        src_fail.write_bytes(b"fail-video")
        media_fail = controller.import_files([str(src_fail)])[0].item
        dl_fail = controller.downloads.create("https://youtu.be/fail1", "失败下载", "youtube", {})
        controller.downloads.transition(dl_fail["id"], "resolving")
        controller.downloads.transition(dl_fail["id"], "downloading")
        controller.downloads.transition(
            dl_fail["id"], "imported", downloaded_path=str(src_fail), media_id=media_fail["id"],
        )
        jid_fail = controller.enqueue_media([media_fail["id"]]).created[0]
        controller.downloads.transition(dl_fail["id"], "queued", job_id=jid_fail)
        controller.queue.claim_next("w")
        controller.queue.claim_next("w")
        controller.queue.update_status(jid_fail, "failed", {"code": "err", "message": "boom"}, worker_id="w")

        standalone = controller.downloads.create("https://youtu.be/standalone", "独立下载", "youtube", {})

        expected_by_id = {row["task_id"]: row for row in controller.task_rows(include_archived=True)}

        # Ensure get_task_row does NOT call full-table scans list_jobs / list_media / downloads.list.
        monkeypatch.setattr(controller.queue, "list_jobs", lambda *_a, **_k: pytest.fail("must not scan jobs"))
        monkeypatch.setattr(controller.media, "list_media", lambda *_a, **_k: pytest.fail("must not scan media"))
        monkeypatch.setattr(controller.downloads, "list", lambda *_a, **_k: pytest.fail("must not scan downloads"))

        for target_id in (jid, jid_fail, standalone["id"]):
            assert controller.get_task_row(target_id) == expected_by_id[target_id]
        # Download merged into a live job is hidden just like in task_rows().
        assert controller.get_task_row(dl["id"]) is None
        assert controller.get_task_row("nonexistent") is None


def test_reclaim_memory_clears_document_index_and_checkpoints_once(tmp_path: Path) -> None:
    settings = SettingsStore(base_dir=tmp_path / "data")
    with closing(AppController(settings)) as controller:
        cleared = []

        class _FakeDocIndex:
            def clear(self) -> None:
                cleared.append(True)

        controller._document_index = _FakeDocIndex()
        stats = controller.reclaim_memory()
        assert cleared == [True]
        assert stats["wal_checkpointed"] == 1
        assert stats["connections_reclaimed"] == 3


# ---------------------------------------------------------------------------
# Round 3 Red-Team Regression Tests (P1-4, P1-6, P2-3, P2-4)
# ---------------------------------------------------------------------------
def test_product_events_transient_oserror_does_not_poison_cache_and_oversized_clears(
    tmp_path: Path, monkeypatch,
) -> None:
    import engine.product_events as pe_mod

    now_dt = datetime(2026, 10, 9, tzinfo=timezone.utc)

    class FixedNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt

    monkeypatch.setattr(pe_mod, "datetime", FixedNow)
    path = tmp_path / "notices.json"
    inbox = ProductEvents(path)
    subject = notice_subject("https://pay.example.com", "acct-transient")
    event = {
        "id": 1,
        "event_id": "b" * 64,
        "kind": "credits_granted",
        "title": "到账",
        "message": "50 积分",
        "created_at": "2026-10-08T23:00:00Z",
        "expires_at": "2026-10-10T00:00:00Z",
    }
    inbox.accept_account(subject, {"ok": True, "cursor": 5, "events": [event]}, now=now_dt.timestamp())

    # Simulate transient AV lock (PermissionError) on first read after cache invalidation.
    orig_read = Path.read_text
    fail_once = {"fail": True}

    def flaky_read(self: Path, *args, **kwargs):
        if self == path and fail_once["fail"]:
            fail_once["fail"] = False
            raise PermissionError("transient lock")
        return orig_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    assert inbox.cursor(subject) == 0
    assert inbox._cache_stat is None
    assert inbox._cache_parsed is None

    # Immediate retry on the exact same unchanged file must recover real data!
    assert inbox.cursor(subject) == 5
    assert inbox._cache_stat is not None and len(inbox._cache_stat) == 3

    # Oversized >1MB file must clear stale cached data rather than returning stale entries.
    path.write_text("x" * 1_000_005, encoding="utf-8")
    assert inbox.cursor(subject) == 0
    assert inbox._cache_stat is None
    assert inbox._cache_parsed is None


def test_model_manager_transient_oserror_does_not_poison_verify_cache(tmp_path: Path, monkeypatch) -> None:
    snapshot = create_model_cache(tmp_path, "tiny")
    manager = ModelManager(str(tmp_path))

    orig_read = Path.read_text
    fail_once = {"fail": True}

    def flaky_read(self: Path, *args, **kwargs):
        if self.name == "config.json" and fail_once["fail"]:
            fail_once["fail"] = False
            raise PermissionError("transient AV scan")
        return orig_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    first = manager.state("tiny")
    assert first.verified is False

    # Same unchanged files on next poll must succeed (error was NOT cached).
    second = manager.state("tiny")
    assert second.verified is True
    assert snapshot.is_dir()


def test_download_store_migrate_heals_missing_cover_path_even_at_v3(tmp_path: Path) -> None:
    db = str(tmp_path / "dl-heal.db")
    with closing(DownloadStore(db)):
        pass
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("ALTER TABLE download_jobs DROP COLUMN cover_path")
        assert conn.execute("SELECT version FROM app_schema WHERE component='downloads'").fetchone()[0] == 3
    with closing(DownloadStore(db)) as healed:
        cols = {row["name"] for row in healed._conn.execute("PRAGMA table_info(download_jobs)")}
        assert "cover_path" in cols
        assert healed._schema_is_current()


def test_import_backup_freezes_stores_if_post_publish_verification_fails(tmp_path: Path, monkeypatch) -> None:
    import app.maintenance as maintenance_mod

    source = AppController(SettingsStore(base_dir=tmp_path / "src"))
    target = AppController(SettingsStore(base_dir=tmp_path / "dst"))
    try:
        archive = tmp_path / "good.zip"
        assert export_backup(source, source.settings_store, str(archive))["ok"]

        orig_verify = maintenance_mod._verify_sqlite_integrity

        def fail_on_published(db_path: Path, *, check_foreign_keys: bool = True, label: str = "备份数据库") -> None:
            if label == "替换后数据库":
                raise OSError("simulated post-publish readback I/O error")
            orig_verify(db_path, check_foreign_keys=check_foreign_keys, label=label)

        monkeypatch.setattr(maintenance_mod, "_verify_sqlite_integrity", fail_on_published)
        res = import_backup(target, target.settings_store, str(archive))
        assert res["ok"] is False
        assert res["recovery_required"] is True
        assert res["restart_required"] is True
        assert getattr(target, "_backup_restore_blocked", False) is True
        for store in (target.media, target.queue, target.downloads):
            assert store._conn.execute("PRAGMA query_only").fetchone()[0] == 1
    finally:
        source.close()
        target.close()
