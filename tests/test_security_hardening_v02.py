# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Round 2 Track 2A comprehensive security hardening regression suite (v0.2)."""
from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from app import backup_restore, maintenance, network_diagnostics, process_manager
from app.bridge import Bridge, _allowed_update_redirect_url, _update_redirect_handler
from app.controller import AppController
from app.corpus_export import export_document_to_corpus
from app.folder_watcher import FolderWatcher
from app.local_api import LocalApiServer, _allowed_douyin_redirect_url, canonicalize_douyin_share_url
from app.media_preview import MediaPreviewServer
from engine import downloader, podcast, service_http
from engine.agent_protocol import DocumentRevisionConflict
from engine.downloader import (
    DownloadAdapterError,
    YtDlpAdapter,
    _open_media,
    _validated_redirect_handler,
    sanitize_download_filename,
    validate_supported_url,
)
from engine.library_location import (
    has_link_or_reparse_ancestor,
    is_link_or_reparse,
    is_unc_or_device_path,
    is_windows_reserved_name,
)
from engine.podcast import (
    _is_safe_public_url,
    _safe_podcast_stem,
    download_podcast_audio,
    parse_rss_latest_episode,
)
from engine.service_http import is_public_ip, validate_public_http_url
from engine.settings import SettingsStore, SettingsValidationError

ORIGIN = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def _make_junction(link_path: Path, target_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows NTFS Junction test only")
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout


def _raw_http_exchange(host: str, port: int, raw_request: bytes) -> tuple[int, dict[str, list[str]], bytes]:
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(raw_request)
        chunks = bytearray()
        while True:
            part = sock.recv(65536)
            if not part:
                break
            chunks.extend(part)
    head, _, body = bytes(chunks).partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.setdefault(k.strip().lower(), []).append(v.strip())
    return status, headers, body


def _make_desktop(tmp_path: Path):
    store = SettingsStore(base_dir=tmp_path / "profile")
    controller = AppController(store)
    bridge = Bridge(
        controller,
        mock.Mock(running=False),
        store,
        window_provider=lambda: None,
        on_quit=lambda: None,
    )
    return store, controller, bridge


def _seed_done_job(controller: AppController, job_id: str = "112233445566", text: str = "正文V1"):
    out_root = Path(controller.settings["output_dir"])
    job_dir = out_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    source = controller.settings_store.base_dir / f"{job_id}.mp4"
    source.write_bytes(b"fixture-media")
    raw = job_dir / "sample_raw.md"
    final = job_dir / "sample.md"
    segs = job_dir / "sample_segments.json"
    raw.write_text("原始转写", encoding="utf-8")
    final.write_text(text, encoding="utf-8")
    segs.write_text(json.dumps([{"start": 0.0, "end": 1.0, "text": "字幕第一句"}], ensure_ascii=False), encoding="utf-8")
    now = datetime.now().isoformat(timespec="seconds")
    controller.queue.enqueue({
        "id": job_id,
        "source_path": str(source),
        "output_dir": str(out_root),
        "status": "queued",
        "whisper_model": "tiny",
        "device": "cpu",
        "language": "zh",
        "content_mode": "raw",
        "source_title": "测试文稿",
        "created_at": now,
        "updated_at": now,
        "raw_path": str(raw),
        "final_path": str(final),
    })
    controller.queue.claim_next("test-worker")
    controller.queue.save_manifest({
        "job_id": job_id,
        "source_path": str(source),
        "source_sha256": "a" * 64,
        "backend": "local",
        "model": "tiny",
        "language": "zh",
        "duration_sec": 2.0,
        "raw_path": str(raw),
        "final_path": str(final),
        "segments_path": str(segs),
        "content_mode": "raw",
        "prompt_version": "v1",
        "created_at": now,
        "source_title": "测试文稿",
    }, worker_id="test-worker")
    return job_id, final, segs


# ------------------------------------------------------------------ R1B-P0-02
# NTFS Junction & Windows reserved device names

@pytest.mark.parametrize("name", [
    "CON", "con", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    "COM1", "COM9", "LPT1", "LPT9",
    "CON.txt", "nul.mp4", "COM1.foo.bar", "LPT9 .log", "CON ", "AUX.",
])
def test_windows_reserved_names_detected(name: str) -> None:
    assert is_windows_reserved_name(name) is True


@pytest.mark.parametrize("name", ["", "CONSOLE", "COM0", "LPT0", "normal.txt", "CON1.txt", "my_nul.mp4"])
def test_windows_non_reserved_names_allowed(name: str) -> None:
    assert is_windows_reserved_name(name) is False


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS Junction verification")
def test_ntfs_junction_detected_across_backup_corpus_watcher_and_bridge(tmp_path: Path) -> None:
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    out_root = tmp_path / "output_root"
    out_root.mkdir()
    sub_junc = out_root / "sub_junc"
    _make_junction(sub_junc, outside)

    # Primitive must catch real NTFS Junction via lstat + FILE_ATTRIBUTE_REPARSE_POINT.
    assert is_link_or_reparse(sub_junc) is True
    assert is_link_or_reparse(outside) is False
    assert is_link_or_reparse(tmp_path / "nonexistent") is False

    # backup_restore._is_link and _text_target must reject Junction traversal.
    assert backup_restore._is_link(sub_junc) is True
    with pytest.raises(backup_restore.BackupRestoreError):
        backup_restore._text_target(out_root, "sub_junc/evil_overwrite.md")

    # corpus_export must reject Junction BEFORE resolve() dereferences it.
    with pytest.raises(ValueError, match="符号链接|重解析"):
        export_document_to_corpus(sub_junc, title="leak", markdown="# body")
    assert list(outside.iterdir()) == []

    # FolderWatcher must ignore a Junction watch directory.
    (outside / "clip.mp4").write_bytes(b"video-data")
    watcher = FolderWatcher(poll_interval_seconds=1.0)
    fake_ctrl = mock.Mock()
    settings = {"auto_watch_enabled": True, "auto_watch_dir": str(sub_junc)}
    assert watcher.poll_if_due(fake_ctrl, settings, now=10.0) == 0
    assert watcher.poll_if_due(fake_ctrl, settings, now=30.0) == 0
    fake_ctrl.import_files.assert_not_called()

    # Bridge open_directory / open_path must reject Junctions and UNC paths.
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        assert bridge.open_directory(str(sub_junc))["ok"] is False
        assert bridge.open_directory(r"\\attacker\share\folder")["ok"] is False
        assert bridge.open_path(r"\\attacker\share\video.mp4")["ok"] is False
        assert bridge.open_path("//attacker/share/video.mp4")["ok"] is False
        assert bridge.open_path(str(sub_junc / "clip.mp4"))["ok"] is False
    finally:
        controller.close()


# ------------------------------------------------------------------ R1B-P0-01
# MCP settings.update allowlist blocks trust roots, proxy, paths & SSRF switch

@pytest.mark.parametrize("key,value", [
    ("subscription_license_public_key", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="),
    ("subscription_server_url", "https://evil.example"),
    ("subscription_checkout_url", "https://evil.example/pay"),
    ("allow_any_url", True),
    ("local_api_enabled", False),
    ("local_api_port", 19999),
    ("hf_endpoint", "https://evil.example"),
    ("download_proxy_url", "http://127.0.0.1:9999"),
    ("download_proxy_policy", "custom"),
    ("ci_runner_wakeup", True),
    ("launch_at_startup", True),
    ("output_dir", "C:/Windows/Temp"),
    ("download_dir", "C:/Windows/Temp"),
    ("browser_download_dir", "C:/Windows/Temp"),
    ("model_dir", "C:/Windows/Temp"),
    ("knowledge_archive_dir", "C:/Windows/Temp"),
    ("auto_watch_dir", "C:/Windows/Temp"),
    ("auto_watch_enabled", True),
    ("video_scan_directories", ["C:/Windows/Temp"]),
    ("js_runtime_path", "C:/evil.exe"),
    ("database_path", "C:/Windows/Temp/evil.db"),
])
def test_agent_settings_allowlist_blocks_sensitive_keys(tmp_path: Path, key: str, value: object) -> None:
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        assert key not in bridge._agent_editable_settings()
        snapshot = bridge.get_agent_settings()
        assert key not in snapshot["settings"]
        before = dict(controller.settings)
        res = bridge.save_agent_settings({key: value}, snapshot["revision"])
        assert res["ok"] is False
        assert res["code"] == "protected_setting"
        assert controller.settings == before
    finally:
        controller.close()


# ------------------------------------------------------------------ R1B-P0-03
# install_gpu_pack bomb / symlink / exe / reserved name / Junction hardening

def _gpu_pack_bridge(internal: Path) -> Bridge:
    bridge = object.__new__(Bridge)
    bridge._lock = threading.RLock()
    bridge._worker_internal_dir = lambda: internal
    return bridge


def _base_gpu_dlls() -> dict[str, bytes]:
    return {
        "nvidia/cublas/bin/cublas64_12.dll": b"cublas",
        "nvidia/cuda_nvrtc/bin/nvrtc64_120_0.dll": b"nvrtc",
        "nvidia/cudnn/bin/cudnn64_9.dll": b"cudnn",
    }


def test_install_gpu_pack_blocks_zip_bomb_exe_symlink_and_reserved_names(tmp_path: Path, monkeypatch) -> None:
    internal = tmp_path / "worker" / "_internal"
    internal.mkdir(parents=True)
    bridge = _gpu_pack_bridge(internal)

    # 1) ~13 KB compressed zero bomb (12 MiB uncompressed) rejected against streaming total cap.
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in _base_gpu_dlls().items():
            zf.writestr(name, data)
        zf.writestr("nvidia/cublas/bin/bomb.dll", b"\x00" * (12 * 1024 * 1024))
    assert bomb_zip.stat().st_size < 32 * 1024
    monkeypatch.setattr("app.bridge._MAX_GPU_PACK_TOTAL_BYTES", 4 * 1024 * 1024)
    res_bomb = bridge.install_gpu_pack(str(bomb_zip))
    assert res_bomb["ok"] is False and "上限" in res_bomb["error"]
    assert not (internal / "nvidia").exists()

    # 2) Arbitrary executable / script planting rejected.
    for bad_name in ("nvidia/cublas/bin/payload.exe", "nvidia/run.bat", "nvidia/hook.ps1", "nvidia/evil.py"):
        exe_zip = tmp_path / f"{Path(bad_name).stem}.zip"
        with zipfile.ZipFile(exe_zip, "w") as zf:
            for name, data in _base_gpu_dlls().items():
                zf.writestr(name, data)
            zf.writestr(bad_name, b"MZ-payload")
        res = bridge.install_gpu_pack(str(exe_zip))
        assert res["ok"] is False and "文件类型" in res["error"]

    # 3) Unix S_IFLNK symlink entry rejected.
    sym_zip = tmp_path / "symlink.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        for name, data in _base_gpu_dlls().items():
            zf.writestr(name, data)
        info = zipfile.ZipInfo("nvidia/cublas/bin/link.dll")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "C:/Windows/System32/cmd.exe")
    res_sym = bridge.install_gpu_pack(str(sym_zip))
    assert res_sym["ok"] is False and "符号链接" in res_sym["error"]

    # 4) ADS / Windows reserved name rejected.
    for tricky in ("nvidia/cublas/bin/CON.dll", "nvidia/cublas/bin/x.dll:ads"):
        bad_zip = tmp_path / "tricky.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            for name, data in _base_gpu_dlls().items():
                zf.writestr(name, data)
            zf.writestr(tricky, b"data")
        assert bridge.install_gpu_pack(str(bad_zip))["ok"] is False

    # 5) Member count overflow (>500) rejected.
    many_zip = tmp_path / "many.zip"
    with zipfile.ZipFile(many_zip, "w") as zf:
        for name, data in _base_gpu_dlls().items():
            zf.writestr(name, data)
        for idx in range(505):
            zf.writestr(f"nvidia/meta/f_{idx}.txt", b"x")
    res_many = bridge.install_gpu_pack(str(many_zip))
    assert res_many["ok"] is False and "数量" in res_many["error"]

    # 6) Valid pack with allowed doc/dll extensions succeeds.
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        for name, data in _base_gpu_dlls().items():
            zf.writestr(name, data)
        zf.writestr("nvidia/LICENSE.txt", b"NVIDIA EULA")
        zf.writestr("nvidia/manifest.json", b"{}")
    res_good = bridge.install_gpu_pack(str(good_zip))
    assert res_good["ok"] is True and res_good["installed"] is True


# ------------------------------------------------------------------ Patch 02+
# Updater SHA/cache/redirect/junction, play_media & export guards

def test_updater_requires_sha256_enforces_cache_and_blocks_bad_redirects(tmp_path: Path, monkeypatch) -> None:
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        good_url = "https://github.com/Ansel-Poiesis/FoilPage/releases/download/v0.2.1/FoilPage-Setup-0.2.1.exe"
        # Missing SHA-256 rejected.
        assert bridge.download_and_launch_update(good_url, "")["ok"] is False
        # Deprecated FoilPage-source prefix rejected.
        old_repo_url = "https://github.com/Ansel-Poiesis/FoilPage-source/releases/download/v0.2.1/FoilPage-Setup-0.2.1.exe"
        assert bridge.download_and_launch_update(old_repo_url, "a" * 64)["ok"] is False
        # Path traversal rejected (raw & percent-encoded).
        trav_url = "https://github.com/Ansel-Poiesis/FoilPage/releases/download/v0.2.1/%2e%2e/FoilPage-Setup-0.2.1.exe"
        assert bridge.download_and_launch_update(trav_url, "a" * 64)["ok"] is False

        # check_update caches official (installer_url, installer_sha256).
        official_sha = hashlib.sha256(b"official-installer").hexdigest()
        release_payload = json.dumps({
            "tag_name": "v0.2.1",
            "html_url": "https://github.com/Ansel-Poiesis/FoilPage/releases/tag/v0.2.1",
            "assets": [{
                "name": "FoilPage-Setup-0.2.1.exe",
                "browser_download_url": good_url,
                "digest": f"sha256:{official_sha}",
            }],
        }).encode("utf-8")

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        bridge._fetch_announcements = mock.Mock()
        bridge.get_product_notifications = mock.Mock(return_value={"updates": []})
        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=6: _Resp(release_payload))
        checked = bridge.check_update()
        assert checked["ok"] is True and checked["installer_sha256"] == official_sha

        # Tampered SHA or alternate URL rejected when cache is populated.
        tampered_sha = bridge.download_and_launch_update(good_url, "b" * 64)
        assert tampered_sha["ok"] is False and "不一致" in tampered_sha["error"]
        alt_url = "https://foilpage.keeppoiesis.com/releases/FoilPage-Setup-0.2.1.exe"
        tampered_url = bridge.download_and_launch_update(alt_url, official_sha)
        assert tampered_url["ok"] is False and "不一致" in tampered_url["error"]

        # Redirect guard blocks untrusted redirect targets.
        assert _allowed_update_redirect_url("https://evil.example/FoilPage-Setup-0.2.1.exe", resolve_dns=False) is False
        assert _allowed_update_redirect_url("http://github.com/Ansel-Poiesis/FoilPage/releases/download/v0.2.1/a.exe", resolve_dns=False) is False
        guard = _update_redirect_handler()
        req = urllib.request.Request(good_url, headers={"Authorization": "Bearer secret", "Cookie": "a=b"})
        with pytest.raises(ValueError, match="未授权"):
            guard.redirect_request(req, None, 302, "Found", {}, "https://evil.example/payload.exe")

        # Update cache directory Junction rejected.
        if os.name == "nt":
            fake_temp = tmp_path / "fake_temp"
            fake_temp.mkdir()
            ext_dir = tmp_path / "ext_update"
            ext_dir.mkdir()
            _make_junction(fake_temp / "FoilPage-Update", ext_dir)
            monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake_temp))
            junc_res = bridge.download_and_launch_update(good_url, official_sha)
            assert junc_res["ok"] is False and "重解析" in junc_res["error"]
    finally:
        controller.close()


def test_play_media_and_open_path_hardening(tmp_path: Path, monkeypatch) -> None:
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        exe = tmp_path / "evil.exe"
        exe.write_bytes(b"MZ")
        res = bridge.play_media({"kind": "transcription", "source_path": str(exe)})
        assert res["ok"] is False and "音视频" in res["error"]

        txt = tmp_path / "note.txt"
        txt.write_text("hello", encoding="utf-8")
        assert bridge.play_media({"kind": "transcription", "source_path": str(txt)})["ok"] is False

        launched: list[list[str]] = []
        monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.append(list(cmd)))
        if os.name == "nt":
            ok = bridge.open_path(str(txt))
            assert ok["ok"] is True
            assert Path(launched[-1][0]).is_absolute()
            assert launched[-1][0].lower().endswith("explorer.exe")
    finally:
        controller.close()


def test_export_subtitles_documents_zip_and_diagnostics_guards(tmp_path: Path) -> None:
    store, controller, bridge = _make_desktop(tmp_path)
    try:
        job_id, _final, _segs = _seed_done_job(controller)
        # Disallow overwriting settings.json and library.db*.
        for protected in (
            store.path,
            Path(controller.settings["database_path"]),
            Path(controller.settings["database_path"] + "-wal"),
            tmp_path / "library.db",
            tmp_path / "settings.json",
            tmp_path / "CON.zip",
            tmp_path / "out.zip:ads",
        ):
            assert bridge.export_documents_zip([f"job:{job_id}"], str(protected))["ok"] is False
            assert bridge.export_subtitles(f"job:{job_id}", "srt", str(protected))["ok"] is False
            assert maintenance.export_diagnostics(controller, store, str(protected))["ok"] is False

        # Disallow writing outside output_dir when manifest is tampered to point to an external file.
        outside_md = tmp_path / "secret.md"
        outside_md.write_text("SECRET_DATA", encoding="utf-8")
        controller.queue._conn.execute(
            "UPDATE manifests SET final_path=?, raw_path=? WHERE job_id=?",
            (str(outside_md), str(outside_md), job_id),
        )
        controller.queue._conn.commit()
        bridge._cached_manifests_token = None
        bridge._cached_manifests_map = None
        res_zip = bridge.export_documents_zip([f"job:{job_id}"], str(tmp_path / "stolen.zip"))
        assert res_zip["ok"] is False
        assert not (tmp_path / "stolen.zip").exists()
    finally:
        controller.close()


# ------------------------------------------------------------------ Patch 03+
# maintenance._verify_archive bomb, _safe_extract & _redact_line

def test_maintenance_verify_archive_and_safe_extract_block_bombs_and_links(tmp_path: Path, monkeypatch) -> None:
    # 1) >8 MiB manifest bomb rejected by _verify_archive.
    big_manifest_zip = tmp_path / "big_manifest.zip"
    with zipfile.ZipFile(big_manifest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("backup_manifest.json", " " * (9 * 1024 * 1024))
    with zipfile.ZipFile(big_manifest_zip) as zf, pytest.raises(ValueError, match="8 MiB"):
        maintenance._verify_archive(zf)

    # 2) Streaming member bomb rejected inside _verify_archive BEFORE extraction.
    bomb_payload = b"\x00" * (4 * 1024 * 1024)
    bomb_sha = hashlib.sha256(bomb_payload).hexdigest()
    bomb_manifest = {
        "format_version": maintenance.BACKUP_FORMAT_VERSION,
        "kind": "document_backup",
        "complete": True,
        "includes_media": False,
        "library_id": "a" * 32,
        "files": {"output/bomb.txt": {"size_bytes": len(bomb_payload), "sha256": bomb_sha}},
        "output_roots": [],
        "references": {},
    }
    member_bomb = tmp_path / "member_bomb.zip"
    with zipfile.ZipFile(member_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("output/bomb.txt", bomb_payload)
        zf.writestr("backup_manifest.json", json.dumps(bomb_manifest))
    monkeypatch.setattr(maintenance, "_MAX_BACKUP_TOTAL_BYTES", 1 * 1024 * 1024)
    with zipfile.ZipFile(member_bomb) as zf, pytest.raises(ValueError, match="安全上限|摘要无效"):
        maintenance._verify_archive(zf)
    with zipfile.ZipFile(member_bomb) as zf, pytest.raises(ValueError, match="安全上限"):
        maintenance._safe_extract(zf, tmp_path / "extract_bomb")

    # 3) Symlink and Windows reserved name in zip rejected.
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("output/link.md")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "C:/Windows/win.ini")
    with zipfile.ZipFile(sym_zip) as zf, pytest.raises(ValueError, match="符号链接"):
        maintenance._verify_archive(zf)
    with zipfile.ZipFile(sym_zip) as zf, pytest.raises(ValueError, match="符号链接"):
        maintenance._safe_extract(zf, tmp_path / "extract_sym")

    con_zip = tmp_path / "con.zip"
    with zipfile.ZipFile(con_zip, "w") as zf:
        zf.writestr("output/CON.txt", "boom")
    with zipfile.ZipFile(con_zip) as zf, pytest.raises(ValueError, match="不安全路径"):
        maintenance._safe_extract(zf, tmp_path / "extract_con")


def test_maintenance_redact_line_masks_secrets_and_emails() -> None:
    r_bearer = maintenance._redact_line("Authorization: Bearer eyJhbGciOi.secret123 ok")
    assert "eyJhbGciOi" not in r_bearer and "Authorization: [redacted]" in r_bearer
    r_cookie = maintenance._redact_line("Cookie: sessionid=abc; ttwid=xyz")
    assert "sessionid=abc" not in r_cookie and "Cookie: [redacted]" in r_cookie
    r_misc = maintenance._redact_line("key=sk-proj-abc123456789 token=dpapi:v1:AQAAANCMnd8BFdERjHoAwE= user=alice@example.com")
    assert "sk-proj-abc123456789" not in r_misc and "sk-[redacted]" in r_misc
    assert "AQAAANCMnd8BFdERjHoAwE=" not in r_misc and "dpapi:v1:[redacted]" in r_misc
    assert "alice@example.com" not in r_misc and "[email]" in r_misc


# ------------------------------------------------------------------ R1B-P0-04 / P1-01 / P2-02
# Podcast SSRF, XXE, 302 redirect, Downloader Cookie strip, Proxy policy & Reserved names

@pytest.mark.parametrize("url", [
    "http://example.com/feed.xml",
    "https://user:pass@example.com/feed.xml",
    "https://example.com:8443/feed.xml",
    "https://127.0.0.1/feed.xml",
    "https://127.1/feed.xml",
    "https://0x7f.0.0.1/feed.xml",
    "https://0177.0.0.1/feed.xml",
    "https://2130706433/feed.xml",
    "https://10.0.0.1/feed.xml",
    "https://172.16.0.1/feed.xml",
    "https://192.168.1.1/feed.xml",
    "https://100.64.0.1/feed.xml",
    "https://100.100.100.200/latest/meta-data/",
    "https://198.18.0.1/feed.xml",
    "https://169.254.169.254/latest/meta-data/",
    "https://[::1]/feed.xml",
    "https://[::ffff:127.0.0.1]/feed.xml",
    "https://[::ffff:169.254.169.254]/feed.xml",
    "https://localhost/feed.xml",
    "https://service.internal/feed.xml",
])
def test_public_url_and_podcast_ssrf_blocks_nonstandard_and_private_targets(url: str) -> None:
    assert _is_safe_public_url(url) is False
    with pytest.raises(ValueError):
        validate_public_http_url(url, allow_http=False, resolve_dns=False)


@pytest.mark.parametrize("bad_ip", ["127.0.0.1", "10.0.0.5", "100.64.0.1", "100.100.100.200", "198.18.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
def test_validate_public_http_url_rejects_private_dns_resolution(monkeypatch, bad_ip: str) -> None:
    assert is_public_ip(bad_ip) is False
    family = socket.AF_INET6 if ":" in bad_ip else socket.AF_INET
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, type=0: [(family, socket.SOCK_STREAM, 6, "", (bad_ip, port))],
    )
    with pytest.raises(ValueError, match="非公网"):
        validate_public_http_url("https://rebind.example.com/feed.xml", allow_http=False, resolve_dns=True)


def test_service_http_open_public_blocks_302_to_loopback_and_strips_auth_cross_origin(monkeypatch) -> None:
    seen_headers: list[dict[str, str]] = []

    def fake_getaddrinfo(host, port, type=0):
        if host == "public1.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        if host == "public2.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(service_http, "getproxies", lambda: {})

    # Case 1: 302 redirect to loopback/private IP is blocked before hitting target.
    class _OpenerRedirectToLoopback:
        def open(self, req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 302, "Found",
                {"Location": "https://127.0.0.1/internal-secret"},
                io.BytesIO(b""),
            )

    monkeypatch.setattr(service_http, "build_opener", lambda *handlers: _OpenerRedirectToLoopback())
    req = urllib.request.Request("https://public1.example.com/feed.xml", headers={"Cookie": "s=1", "Authorization": "Bearer secret"})
    with pytest.raises(ValueError, match="非公网|本地"):
        service_http.open_response(req, timeout=5.0, require_public_url=True, allow_http=False, max_redirects=5)

    # Case 2: Cross-origin 302 to another public host strips Cookie & Authorization.
    class _OpenerCrossOrigin:
        def open(self, req, timeout=None):
            seen_headers.append(dict(req.header_items()))
            if "public1.example.com" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 302, "Found",
                    {"Location": "https://public2.example.com/ep.mp3"},
                    io.BytesIO(b""),
                )
            resp = io.BytesIO(b"ok")
            resp.geturl = lambda: req.full_url  # type: ignore[attr-defined]
            return resp

    monkeypatch.setattr(service_http, "build_opener", lambda *handlers: _OpenerCrossOrigin())
    with service_http.open_response(req, timeout=5.0, require_public_url=True, allow_http=False, max_redirects=5) as resp:
        assert resp.read() == b"ok"
    assert len(seen_headers) == 2
    second_lower = {k.lower() for k in seen_headers[1]}
    assert "cookie" not in second_lower and "authorization" not in second_lower

    # Case 3: DNS pinning connects directly to the validated public IP (zero second DNS lookup).
    connected_targets: list[tuple[str, int]] = []

    def fake_create_connection(address, timeout=None, source_address=None):
        connected_targets.append((str(address[0]), int(address[1])))
        raise ConnectionRefusedError("captured pinned target")

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    monkeypatch.setattr(service_http, "build_opener", urllib.request.build_opener)
    pin_req = urllib.request.Request("https://public1.example.com/feed.xml")
    with pytest.raises((OSError, urllib.error.URLError)):
        service_http.open_response(pin_req, timeout=5.0, proxy_route="", require_public_url=True, allow_http=False)
    assert connected_targets == [("93.184.216.34", 443)]


def test_podcast_blocks_xxe_size_limit_and_junction_destination(tmp_path: Path, monkeypatch) -> None:
    xxe = '<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///C:/Windows/win.ini">]><rss><channel></channel></rss>'
    with pytest.raises(ValueError, match="实体"):
        parse_rss_latest_episode(xxe)

    # Size cap enforced on streaming audio download.
    monkeypatch.setattr(podcast, "_MAX_AUDIO_BYTES", 1024)

    class _BigStream(io.BytesIO):
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(service_http, "open_response", lambda *a, **kw: _BigStream(b"A" * 4096))
    with pytest.raises(ValueError, match="512 MiB"):
        download_podcast_audio("https://cdn.example.com/ep.mp3", tmp_path / "dl", title="ep")

    # NTFS Junction download destination rejected.
    if os.name == "nt":
        real_dir = tmp_path / "real_dl"
        real_dir.mkdir()
        junc_dir = tmp_path / "junc_dl"
        _make_junction(junc_dir, real_dir)
        with pytest.raises(ValueError, match="符号链接|重解析"):
            download_podcast_audio("https://cdn.example.com/ep.mp3", junc_dir, title="ep")


@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1:18765/health",
    "http://169.254.169.254/latest/meta-data/",
    "http://100.64.0.1/internal",
    "http://100.100.100.200/latest/meta-data/",
    "http://198.18.0.1/tun",
    "http://[::1]/health",
    "http://[::ffff:127.0.0.1]/health",
    "http://127.1/health",
    "http://0x7f.0.0.1/health",
    "http://0177.0.0.1/health",
    "http://2130706433/health",
    "http://10.0.0.1/router",
    "http://localhost/admin",
    "https://example.com:8443/video.mp4",
])
def test_validate_supported_url_allow_any_still_blocks_ssrf(bad_url: str) -> None:
    with pytest.raises(DownloadAdapterError) as exc_info:
        validate_supported_url(bad_url, allow_any_url=True)
    assert exc_info.value.code == "invalid_url"


def test_downloader_cross_domain_302_strips_cookie_and_respects_custom_proxy(monkeypatch) -> None:
    # 1) Cross-domain 302 strips Cookie and Authorization from headers and unredirected_hdrs.
    handler = _validated_redirect_handler(lambda target: target.startswith("https://"))
    req = urllib.request.Request(
        "https://www.douyin.com/aweme/v1/play/?video_id=1",
        headers={"Cookie": "sessionid=secret", "Authorization": "Bearer secret", "User-Agent": "UA"},
    )
    req.add_unredirected_header("Cookie", "sessionid=secret")
    req.add_unredirected_header("Authorization", "Bearer secret")
    redirected = handler.redirect_request(
        req, None, 302, "Found", {},
        "https://v26-web.douyinvod.com/video/tos/clip.mp4",
    )
    assert redirected is not None
    assert redirected.get_header("Cookie") is None
    assert redirected.get_header("Authorization") is None
    assert not any(k.lower() in ("cookie", "authorization") for k in redirected.headers)
    assert not any(k.lower() in ("cookie", "authorization") for k in redirected.unredirected_hdrs)

    # 2) Unauthorized redirect target denied immediately.
    strict_handler = _validated_redirect_handler(downloader.is_direct_media_url)
    with pytest.raises(DownloadAdapterError) as err:
        strict_handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/a.mp4")
    assert err.value.code == "media_redirect_denied"

    # 3) Custom and system proxy policies must NEVER fall back to _no_proxy_opener().
    no_proxy = mock.Mock(side_effect=AssertionError("must not bypass explicit proxy"))
    monkeypatch.setattr(downloader, "_no_proxy_opener", no_proxy)

    class _FailingProxyOpener:
        def open(self, request, timeout=30):
            raise urllib.error.URLError("proxy refused")

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: _FailingProxyOpener())
    with pytest.raises(urllib.error.URLError):
        _open_media(
            "https://v26-web.douyinvod.com/video/clip.mp4",
            {},
            proxy_route="http://127.0.0.1:9",
            proxy_policy="custom",
        )
    no_proxy.assert_not_called()

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=30: (_ for _ in ()).throw(urllib.error.URLError("sys proxy down")))
    with pytest.raises(urllib.error.URLError):
        _open_media(
            "https://v26-web.douyinvod.com/video/clip.mp4",
            {},
            proxy_route=None,
            proxy_policy="system",
        )
    no_proxy.assert_not_called()


def test_ytdlp_custom_proxy_policy_does_not_fallback_to_direct(tmp_path: Path, monkeypatch) -> None:
    seen_proxies: list[object] = []

    class _StubYDL:
        def __init__(self, opts):
            self.opts = opts
            seen_proxies.append(opts.get("proxy", "<unset>"))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            raise RuntimeError("Connection timed out")

    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _StubYDL)
    monkeypatch.setattr(downloader, "install_dns_fallback", lambda: None)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:7890"})
    with pytest.raises(DownloadAdapterError):
        YtDlpAdapter().download(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            tmp_path,
            audio_only=False,
            rate_limit_bps=None,
            progress=lambda *_: None,
            cancel_check=lambda: False,
            proxy_policy="custom",
            proxy_url="http://127.0.0.1:7890",
        )
    assert "" not in seen_proxies
    assert seen_proxies == ["http://127.0.0.1:7890"]


def test_reserved_filename_sanitization_with_extensions() -> None:
    assert sanitize_download_filename("CON.txt") == "_CON.txt"
    assert sanitize_download_filename("NUL.mp4") == "_NUL.mp4"
    assert sanitize_download_filename("COM1.foo") == "_COM1.foo"
    assert _safe_podcast_stem("CON") == "_CON"
    assert _safe_podcast_stem("NUL.m4a") == "_NUL.m4a"
    assert _safe_podcast_stem("COM1.foo") == "_COM1.foo"


# ------------------------------------------------------------------ R1B-P1-02 / P2-01 / P2-03
# LocalApiServer Host / multi-Origin / /v1/show / /v1/imports / rate limit / legacy origin

def test_local_api_hardening_host_origin_show_imports_and_rate_limit(tmp_path: Path) -> None:
    store = SettingsStore(base_dir=tmp_path / "data")
    controller = AppController(store)
    shown: list[str] = []

    class _StubCoord:
        def start(self):
            pass

        def stop(self, timeout=3.0):
            pass

        def list(self, **_kw):
            return []

        def get(self, _id):
            return {"id": _id, "status": "awaiting_browser", "options": {"mode": "browser"}}

        def submit_local_file(self, path, **_kw):
            return {"path": path}

    server = LocalApiServer(
        controller,
        _StubCoord(),
        port=0,
        show_callback=shown.append,
        desktop_login_callback=lambda req_id: {"ok": True, "request_id": req_id, "approval_token": "x" * 64},
    )
    server._auth_rate_limit = 3
    server.start()
    host, port = server.address
    token = controller.settings["local_api_token"]
    try:
        # 1) DNS rebinding Host header rejected on all routes.
        for req_line in (
            "GET /health HTTP/1.1",
            "GET /v1/downloads HTTP/1.1",
            "POST /v1/pair HTTP/1.1",
            "POST /v1/show HTTP/1.1",
        ):
            raw = (
                f"{req_line}\r\n"
                f"Host: evil.rebind.attacker:{port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                "Content-Length: 0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            status, _hdrs, body = _raw_http_exchange(host, port, raw)
            assert status == 403, (req_line, status, body)
            assert json.loads(body)["error"]["code"] == "host_denied"

        # 2) Duplicate Origin headers rejected with 403 and no CORS echo.
        server.begin_pairing(60)
        dup_origin_req = (
            "POST /v1/pair HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Origin: {ORIGIN}\r\n"
            "Origin: https://evil.example\r\n"
            "Content-Length: 2\r\n"
            "Connection: close\r\n\r\n{}"
        ).encode("ascii")
        status, hdrs, body = _raw_http_exchange(host, port, dup_origin_req)
        assert status == 403 and json.loads(body)["error"]["code"] == "origin_denied"
        assert "access-control-allow-origin" not in hdrs

        # 3) Cross-site /v1/show blocked (both http/https Origin and Sec-Fetch-Site: cross-site).
        for extra_header in ("Origin: https://evil.website.example\r\n", "Sec-Fetch-Site: cross-site\r\n"):
            show_req = (
                "POST /v1/show HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"{extra_header}"
                "Content-Type: text/plain\r\n"
                "Content-Length: 0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            status, _hdrs, body = _raw_http_exchange(host, port, show_req)
            assert status == 403 and json.loads(body)["error"]["code"] == "origin_denied"
        assert shown == []

        # 4) Legacy preview origin decommissioned on /v1/desktop-login/proof.
        legacy_body = json.dumps({"request_id": "desktop-" + "a" * 64}).encode("utf-8")
        legacy_req = (
            "POST /v1/desktop-login/proof HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Origin: https://foilpage.early-snipe-7202.chatgpt.site\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(legacy_body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + legacy_body
        status, hdrs, _ = _raw_http_exchange(host, port, legacy_req)
        assert status == 403 and "access-control-allow-origin" not in hdrs

        # 5) /v1/imports blocks UNC, Junction, and app profile FoilPage folder bypass.
        def post_import(payload: dict, origin: str = ORIGIN) -> int:
            conn = http.client.HTTPConnection(host, port, timeout=5)
            try:
                hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
                if origin:
                    hdr["Origin"] = origin
                conn.request("POST", "/v1/imports", body=json.dumps(payload), headers=hdr)
                return conn.getresponse().status
            finally:
                conn.close()

        # Pin ORIGIN first via a normal request.
        assert post_import({"path": r"\\attacker.invalid\share\FoilPage\evil.mp4", "browser_download": True, "download_id": "a" * 12}) == 400
        assert post_import({"path": "//attacker.invalid/share/FoilPage/evil.mp4", "browser_download": True, "download_id": "a" * 12}) == 400
        # Inside profile base_dir with parent named FoilPage must be rejected.
        in_profile = store.base_dir / "FoilPage"
        in_profile.mkdir(parents=True)
        (in_profile / "sneak.mp4").write_bytes(b"mp4")
        assert post_import({"path": str(in_profile / "sneak.mp4"), "browser_download": True, "download_id": "a" * 12}) == 400
        # Non-extension caller cannot use owned_browser_file bypass.
        ext_root = tmp_path / "arbitrary" / "FoilPage"
        ext_root.mkdir(parents=True)
        (ext_root / "outside.mp4").write_bytes(b"mp4")
        assert post_import({"path": str(ext_root / "outside.mp4"), "browser_download": True, "download_id": "a" * 12}, origin="") == 400
        # NTFS Junction inside download_dir rejected BEFORE resolve().
        if os.name == "nt":
            dl_dir = Path(controller.settings["download_dir"])
            dl_dir.mkdir(parents=True, exist_ok=True)
            ext_target = tmp_path / "outside_junc_media"
            ext_target.mkdir()
            (ext_target / "secret.mp4").write_bytes(b"secret")
            junc_in_dl = dl_dir / "junc_link"
            _make_junction(junc_in_dl, ext_target)
            assert post_import({"path": str(junc_in_dl / "secret.mp4")}) == 400

        # 6) Rate limit triggers 429 on /v1/pair and /v1/agent/call bursts.
        server._pairing_until = 0.0
        statuses_pair = []
        for _ in range(4):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request("POST", "/v1/pair", body="{}", headers={"Origin": ORIGIN, "Content-Type": "application/json"})
            statuses_pair.append(conn.getresponse().status)
            conn.close()
        assert statuses_pair[:3] == [403, 403, 403]
        assert statuses_pair[3] == 429

        statuses_agent = []
        for _ in range(4):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(
                "POST", "/v1/agent/call", body='{"method":"info","params":{}}',
                headers={"Authorization": "Bearer wrong", "Content-Type": "application/json"},
            )
            statuses_agent.append(conn.getresponse().status)
            conn.close()
        assert statuses_agent[:3] == [401, 401, 401]
        assert statuses_agent[3] == 429
    finally:
        server.stop()
        controller.close()


def test_douyin_share_canonicalize_rejects_bad_schemes_ports_and_non_douyin_redirects(monkeypatch) -> None:
    for bad in ("ftp://v.douyin.com/abc", "https://user:pass@v.douyin.com:8443/abc", "https://v.douyin.com:8080/abc"):
        with pytest.raises(DownloadAdapterError) as err:
            canonicalize_douyin_share_url(bad)
        assert err.value.code == "douyin_share_unresolvable"
    assert _allowed_douyin_redirect_url("https://www.douyin.com/video/123456789012") is True
    assert _allowed_douyin_redirect_url("https://evil.example/video/123456789012") is False
    assert _allowed_douyin_redirect_url("https://127.0.0.1/video/123456789012") is False
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))],
    )
    assert _allowed_douyin_redirect_url("https://v.douyin.com/abc", resolve_dns=True) is False


def test_media_preview_exclusive_port_binding(tmp_path: Path) -> None:
    preview = MediaPreviewServer(mock.Mock(), tmp_path / "cache")
    preview.start()
    try:
        assert preview._server is not None
        assert preview._server.allow_reuse_address is False
        port = preview._server.server_address[1]
        if os.name == "nt":
            conflict = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                with pytest.raises(OSError):
                    conflict.bind(("127.0.0.1", port))
            finally:
                conflict.close()
    finally:
        preview.stop()


def test_bridge_account_decommissions_legacy_origin_and_caps_response_size(tmp_path: Path, monkeypatch) -> None:
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        controller.save_settings({"subscription_server_url": "https://pay.example.com"})
        bridge._local_api_provider = lambda: SimpleNamespace(running=True, address=("127.0.0.1", 18765))
        req_id = "desktop-" + "a" * 64
        poll_id = "poll-" + "b" * 64
        bridge._account_request = lambda base, path, payload: (
            {
                "ok": True,
                "session_id": poll_id,
                "request_id": req_id,
                "automatic": True,
                "authorize_url": f"https://foilpage.early-snipe-7202.chatgpt.site/app.html#desktop-login={req_id}",
            }
            if path.endswith("/start") else {"ok": True}
        )
        res = bridge.web_login_start()
        assert res["ok"] is False

        # Oversized (>1 MiB) account HTTP response is rejected.
        oversized = b'{"ok":true,"pad":"' + (b"x" * (1024 * 1024 + 64)) + b'"}'
        monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=15: io.BytesIO(oversized))
        start_res = bridge.wechat_login_start()
        assert start_res["ok"] is False
    finally:
        controller.close()


@pytest.mark.parametrize("field", ["subscription_server_url", "agent_base_url", "hf_endpoint"])
@pytest.mark.parametrize("bad_url", ["file:///C:/Windows/win.ini", "javascript:alert(1)", "ftp://example.com", "https://", "not-a-url"])
def test_settings_validate_service_urls_scheme_and_host(tmp_path: Path, field: str, bad_url: str) -> None:
    store = SettingsStore(base_dir=tmp_path)
    with pytest.raises(SettingsValidationError):
        store.update(**{field: bad_url})
    # Empty string and valid https remain accepted.
    assert store.update(**{field: ""})[field] == ""
    assert store.update(**{field: "https://service.example.com/v1"})[field] == "https://service.example.com/v1"


# ------------------------------------------------------------------ R1B-P1-04 / P2-05
# Document revision enforcement & system executables / monitor backoff

def test_update_reader_text_requires_revision_and_controller_rejects_empty_string(tmp_path: Path) -> None:
    _, controller, bridge = _make_desktop(tmp_path)
    try:
        job_id, final, _ = _seed_done_job(controller, text="原始内容")
        missing = bridge.update_reader_text(f"job:{job_id}", "final", "篡改内容", expected_revision=None)
        assert missing["ok"] is False and missing["code"] == "revision_required"
        empty = bridge.update_reader_text(f"job:{job_id}", "final", "篡改内容", expected_revision="")
        assert empty["ok"] is False and empty["code"] == "revision_required"
        assert final.read_text(encoding="utf-8") == "原始内容"

        with pytest.raises(DocumentRevisionConflict):
            controller.update_document_text(job_id, "final", "篡改内容", expected_revision="")
        assert final.read_text(encoding="utf-8") == "原始内容"

        # Valid revision succeeds.
        reader = bridge.get_reader(f"job:{job_id}", "final")
        saved = bridge.update_reader_text(f"job:{job_id}", "final", "合法更新", expected_revision=reader["revision"])
        assert saved["ok"] is True
        assert final.read_text(encoding="utf-8") == "合法更新"
    finally:
        controller.close()


def test_absolute_system_binaries_and_interruptible_worker_backoff() -> None:
    ps_exe = network_diagnostics._find_net_route_command[0]
    assert Path(ps_exe).is_absolute() and ps_exe.lower().endswith("powershell.exe")
    tk_exe = process_manager._TASKKILL_EXE
    assert Path(tk_exe).is_absolute() and tk_exe.lower().endswith("taskkill.exe")

    # Long backoff wait must wake immediately upon stop() rather than sleeping 60 seconds.
    crashed = threading.Event()
    manager = process_manager.WorkerProcessManager(
        [sys.executable, "-c", "pass"],
        state_callback=lambda s: crashed.set() if s == "crashed" else None,
        auto_restart=True,
    )
    manager._RESTART_BACKOFF = (60.0,)
    manager._MAX_CONSECUTIVE_RESTARTS = 3
    try:
        manager.start()
        assert crashed.wait(5.0)
        monitor = manager._monitor
        assert monitor is not None
        started = time.monotonic()
        manager.stop(timeout=1.0)
        monitor.join(timeout=2.0)
        assert not monitor.is_alive()
        assert (time.monotonic() - started) < 2.0
    finally:
        manager.stop(timeout=1.0)


# ================================================================== Round 3
# R3-A P0-1 / P0-2 / P0-3 / P1-1 / P1-2 / P1-3 / P2-1 / P2-3 regressions


def test_r3_p0_1_bilibili_412_custom_proxy_never_falls_back_to_direct(tmp_path: Path, monkeypatch) -> None:
    """Explicit custom proxy must never bypass proxy on Bilibili 412, while system keeps 1-shot rescue."""
    calls: list[dict] = []

    class _StubYDL:
        def __init__(self, opts):
            calls.append(dict(opts))

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def extract_info(self, *_args, **_kwargs):
            raise RuntimeError("HTTP Error 412: Precondition Failed")

    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _StubYDL)
    monkeypatch.setattr(downloader, "install_dns_fallback", lambda: None)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"https": "http://127.0.0.1:7890"})

    with pytest.raises(DownloadAdapterError) as err:
        YtDlpAdapter().download(
            "https://www.bilibili.com/video/BV1custom412",
            tmp_path,
            audio_only=False,
            rate_limit_bps=None,
            progress=lambda *_: None,
            cancel_check=lambda: False,
            proxy_policy="custom",
            proxy_url="http://127.0.0.1:7890",
        )
    assert err.value.code == "source_rate_limited"
    assert len(calls) == 1
    assert calls[0]["proxy"] == "http://127.0.0.1:7890"


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS Junction verification")
def test_r3_p0_2_nested_junction_ancestors_blocked_across_all_nine_surfaces(
    tmp_path: Path, monkeypatch,
) -> None:
    """Real mklink /J nested ancestor (junc\\sub\\file & junc\\..\\other) blocked before resolve()."""
    victim = tmp_path / "victim_outside"
    victim_sub = victim / "sub"
    victim_sub.mkdir(parents=True)
    host_dir = tmp_path / "host"
    host_dir.mkdir()
    junc = host_dir / "junc"
    _make_junction(junc, victim)

    nested_dir = junc / "sub"
    nested_file = nested_dir / "target.txt"
    dotdot_escape = junc / ".." / "host"

    # Primitive catches self, nested child, nonexistent descendant, and unnormalized .. traversal.
    assert has_link_or_reparse_ancestor(junc) is True
    assert has_link_or_reparse_ancestor(nested_dir) is True
    assert has_link_or_reparse_ancestor(nested_file) is True
    assert has_link_or_reparse_ancestor(junc / "missing" / "deep.srt") is True
    assert has_link_or_reparse_ancestor(dotdot_escape) is True
    assert has_link_or_reparse_ancestor(victim_sub / "normal.txt") is False

    # 1) backup_restore: apply_backup_import + _text_target + _recovery_directory BEFORE resolve().
    store, controller, bridge = _make_desktop(tmp_path / "s1")
    try:
        incoming_db = tmp_path / "incoming.db"
        incoming_db.write_bytes(b"db")
        incoming_out = tmp_path / "incoming_out"
        incoming_out.mkdir()
        (incoming_out / "pwned.md").write_text("evil", encoding="utf-8")
        with pytest.raises(backup_restore.BackupRestoreError):
            backup_restore.apply_backup_import(
                store, Path(controller.settings["database_path"]), junc,
                incoming_db, incoming_out, dict(controller.settings),
            )
        with pytest.raises(backup_restore.BackupRestoreError):
            backup_restore.apply_backup_import(
                store, Path(controller.settings["database_path"]), nested_dir,
                incoming_db, incoming_out, dict(controller.settings),
            )
        with pytest.raises(backup_restore.BackupRestoreError):
            backup_restore._text_target(nested_dir, "pwned.md")
        with pytest.raises(backup_restore.BackupRestoreError):
            backup_restore._recovery_directory(SimpleNamespace(base_dir=nested_dir))
        assert not (victim / "pwned.md").exists()
        assert not (victim_sub / "pwned.md").exists()

        # 2) bridge: _validate_export_destination -> export_subtitles & export_documents_zip.
        job_id, _, _ = _seed_done_job(controller)
        sub_res = bridge.export_subtitles(f"job:{job_id}", "srt", str(nested_dir / "pwned.srt"))
        assert sub_res["ok"] is False
        assert not (victim_sub / "pwned.srt").exists()
        zip_res = bridge.export_documents_zip([f"job:{job_id}"], str(nested_dir / "pwned_docs.zip"))
        assert zip_res["ok"] is False
        assert not (victim_sub / "pwned_docs.zip").exists()

        # 3) maintenance: export_diagnostics, export_backup, import_backup.
        diag_res = maintenance.export_diagnostics(controller, store, str(nested_dir / "pwned_diag.zip"))
        assert diag_res["ok"] is False
        assert not (victim_sub / "pwned_diag.zip").exists()
        bak_res = maintenance.export_backup(controller, store, str(nested_dir / "pwned_backup.zip"))
        assert bak_res["ok"] is False
        assert not (victim_sub / "pwned_backup.zip").exists()
        fake_bak = victim_sub / "incoming_bak.zip"
        with zipfile.ZipFile(fake_bak, "w") as zf:
            zf.writestr("settings.json", "{}")
        imp_res = maintenance.import_backup(controller, store, str(nested_dir / "incoming_bak.zip"))
        assert imp_res["ok"] is False

        # 4) bridge: install_gpu_pack (nested source & nested internal).
        gpu_zip_real = victim_sub / "gpu.zip"
        with zipfile.ZipFile(gpu_zip_real, "w") as zf:
            for name, data in _base_gpu_dlls().items():
                zf.writestr(name, data)
        valid_internal = tmp_path / "gpu_internal_ok"
        valid_internal.mkdir()
        gpu_bridge_ok = _gpu_pack_bridge(valid_internal)
        assert gpu_bridge_ok.install_gpu_pack(str(nested_dir / "gpu.zip"))["ok"] is False
        assert not (valid_internal / "nvidia").exists()

        gpu_zip_local = tmp_path / "gpu_local.zip"
        with zipfile.ZipFile(gpu_zip_local, "w") as zf:
            for name, data in _base_gpu_dlls().items():
                zf.writestr(name, data)
        gpu_bridge_junc = _gpu_pack_bridge(nested_dir / "nested_internal")
        assert gpu_bridge_junc.install_gpu_pack(str(gpu_zip_local))["ok"] is False
        assert not (victim_sub / "nested_internal" / "nvidia").exists()

        # 5) bridge: open_path, play_media, open_directory, download_and_launch_update.
        (victim_sub / "secret.txt").write_text("secret", encoding="utf-8")
        (victim_sub / "clip.mp4").write_bytes(b"mp4-bytes")
        popen_spy = mock.Mock()
        startfile_spy = mock.Mock()
        monkeypatch.setattr("app.bridge.subprocess.Popen", popen_spy)
        monkeypatch.setattr("app.bridge.os.startfile", startfile_spy, raising=False)
        assert bridge.open_path(str(nested_dir / "secret.txt"))["ok"] is False
        assert bridge.play_media({"kind": "job", "source_path": str(nested_dir / "clip.mp4")})["ok"] is False
        assert bridge.open_directory(str(nested_dir))["ok"] is False
        popen_spy.assert_not_called()
        startfile_spy.assert_not_called()

        monkeypatch.setattr("app.bridge.tempfile.gettempdir", lambda: str(nested_dir))
        upd = bridge.download_and_launch_update(
            "https://github.com/Ansel-Poiesis/FoilPage/releases/download/v1.0.0/FoilPage-Setup-1.0.0.exe",
            expected_sha256="a" * 64,
        )
        assert upd["ok"] is False and "符号链接" in upd["error"]

        # 6) folder_watcher: nested junction watch_dir never imports across 2 polls.
        watcher = FolderWatcher(poll_interval_seconds=1.0)
        fake_ctrl = mock.Mock()
        watch_cfg = {"auto_watch_enabled": True, "auto_watch_dir": str(nested_dir)}
        assert watcher.poll_if_due(fake_ctrl, watch_cfg, now=10.0) == 0
        assert watcher.poll_if_due(fake_ctrl, watch_cfg, now=20.0) == 0
        fake_ctrl.import_files.assert_not_called()

        # 7) media_preview: _source, transcript_clip, _register_task_files, _serve.
        (victim_sub / "cover.jpg").write_bytes(b"\xff\xd8\xff\xd9")
        fake_media = mock.Mock()
        fake_media.get_media.return_value = {
            "id": "a" * 16,
            "media_type": "video",
            "source_path": str(nested_dir / "clip.mp4"),
            "content_sha256": hashlib.sha256(b"mp4-bytes").hexdigest(),
        }
        preview = MediaPreviewServer(fake_media, tmp_path / "preview_cache")
        with pytest.raises(FileNotFoundError):
            preview._source("a" * 16)
        clip_res = preview.transcript_clip(
            "", hashlib.sha256(b"mp4-bytes").hexdigest(), 0.0, 1.0,
            registered_source=nested_dir / "clip.mp4",
        )
        assert clip_res["ok"] is False and clip_res["code"] == "missing_source"
        with pytest.raises(FileNotFoundError):
            preview.task_cover_url("b" * 16, nested_dir / "cover.jpg")
        # Even if a path were injected directly into _task_covers, _serve blocks it with 404.
        preview.start()
        try:
            preview._task_covers["c" * 16] = [nested_dir / "cover.jpg"]
            p_host, p_port = preview._server.server_address
            conn = http.client.HTTPConnection(p_host, p_port, timeout=5)
            conn.request("GET", f"/taskcover/{'c' * 16}?key={preview._token}")
            assert conn.getresponse().status == 404
            conn.close()
        finally:
            preview.stop()

        # 8) podcast: download_podcast_audio rejects nested junction destination.
        monkeypatch.setattr(
            socket, "getaddrinfo",
            lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        )
        with pytest.raises(ValueError, match="符号链接|重解析"):
            download_podcast_audio(
                "https://cdn.example.com/ep.m4a",
                nested_dir,
                title="pwned_ep",
            )
        assert not (victim_sub / "pwned_ep.m4a").exists()

        # 9) corpus_export: rejects nested junction destination.
        with pytest.raises(ValueError, match="符号链接|重解析"):
            export_document_to_corpus(nested_dir, title="leak", markdown="# body")
    finally:
        controller.close()


def test_r3_p0_3_mixed_slash_unc_and_device_paths_blocked_with_zero_smb_touch(
    tmp_path: Path, monkeypatch,
) -> None:
    """Mixed-slash UNC (\\/host\\share, /\\host\\share) and NT device prefixes rejected before any stat/lexists."""
    bad_paths = (
        r"\\192.0.2.1\share\evil.mp4",
        "//192.0.2.1/share/evil.mp4",
        r"\/192.0.2.1\share\evil.mp4",
        r"/\192.0.2.1\share\evil.mp4",
        r"\\?\C:\Windows\win.ini",
        r"\\.\CON",
        r"\??\C:\Windows\win.ini",
        "/??/C:/Windows/win.ini",
    )
    for bad in bad_paths:
        assert is_unc_or_device_path(bad) is True, bad
    assert is_unc_or_device_path(r"C:\Users\demo\video.mp4") is False
    assert is_unc_or_device_path("C:/Users/demo/video.mp4") is False

    touched_unc: list[str] = []
    real_lstat = os.lstat
    real_lexists = os.path.lexists

    def spy_lstat(path, *args, **kwargs):
        text = os.fspath(path)
        if "192.0.2.1" in text or text.startswith(("\\\\", "\\??\\")):
            touched_unc.append(f"lstat:{text}")
            raise AssertionError(f"UNC/device path reached os.lstat: {text!r}")
        return real_lstat(path, *args, **kwargs)

    def spy_lexists(path):
        text = os.fspath(path)
        if "192.0.2.1" in text or text.startswith(("\\\\", "\\??\\")):
            touched_unc.append(f"lexists:{text}")
            raise AssertionError(f"UNC/device path reached os.path.lexists: {text!r}")
        return real_lexists(path)

    monkeypatch.setattr(os, "lstat", spy_lstat)
    monkeypatch.setattr(os.path, "lexists", spy_lexists)

    store, controller, bridge = _make_desktop(tmp_path)

    class _StubCoord:
        def start(self):
            pass

        def stop(self, timeout=3.0):
            pass

        def list(self, **_kw):
            return []

        def get(self, _id):
            return None

        def submit_local_file(self, path, **_kw):
            return {"path": path}

    server = LocalApiServer(controller, _StubCoord(), port=0)
    server.start()
    host, port = server.address
    token = controller.settings["local_api_token"]
    try:
        for mixed in (r"\/192.0.2.1\share\evil.mp4", r"/\192.0.2.1\share\evil.mp4", r"\??\C:\evil.mp4"):
            # local_api POST /v1/imports
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(
                "POST", "/v1/imports",
                body=json.dumps({"path": mixed}),
                headers={"Authorization": f"Bearer {token}", "Origin": ORIGIN, "Content-Type": "application/json"},
            )
            assert conn.getresponse().status == 400
            conn.close()

            # corpus_export
            with pytest.raises(ValueError, match="网络共享|非法"):
                export_document_to_corpus(mixed, title="x", markdown="# body")

            # maintenance: export_diagnostics, export_backup, import_backup
            assert maintenance.export_diagnostics(controller, store, mixed)["ok"] is False
            assert maintenance.export_backup(controller, store, mixed)["ok"] is False
            assert maintenance.import_backup(controller, store, mixed)["ok"] is False

            # bridge: _validate_export_destination, save_agent_settings model_dir, install_gpu_pack, open_*
            with pytest.raises(ValueError):
                bridge._validate_export_destination(mixed)
            rev = bridge._agent_settings_snapshot()["revision"]
            res_mdir = bridge.save_agent_settings({"whisper_model": "tiny", "model_dir": mixed}, rev)
            assert res_mdir["ok"] is False and res_mdir["code"] == "protected_setting"
            assert bridge.install_gpu_pack(mixed)["ok"] is False
            assert bridge.open_path(mixed)["ok"] is False
            assert bridge.play_media({"kind": "job", "source_path": mixed})["ok"] is False
            assert bridge.open_directory(mixed)["ok"] is False

            # settings: video_scan_directories
            with pytest.raises(SettingsValidationError):
                store.update(video_scan_directories=[mixed])

            # folder_watcher
            watcher = FolderWatcher(poll_interval_seconds=1.0)
            assert watcher.poll_if_due(mock.Mock(), {"auto_watch_enabled": True, "auto_watch_dir": mixed}, now=10.0) == 0

            # podcast
            with pytest.raises(ValueError):
                download_podcast_audio("https://cdn.example.com/ep.m4a", Path(mixed))

        assert touched_unc == []
    finally:
        server.stop()
        controller.close()


@pytest.mark.parametrize(
    "url,proxies,expected_port",
    [
        ("http://rebind.example.com/feed", {"no": "localhost,127.0.0.1"}, 80),
        ("https://rebind.example.com/feed", {"http": "http://127.0.0.1:7890"}, 443),
        ("https://rebind.example.com/feed", {"https": "http://127.0.0.1:7890", "no": "rebind.example.com"}, 443),
    ],
)
def test_r3_p1_1_service_http_dns_pinning_enforced_with_no_proxy_or_single_scheme_proxy(
    monkeypatch, url: str, proxies: dict[str, str], expected_port: int,
) -> None:
    """DNS pinning must stay active under NO_PROXY-only, mismatched-scheme, or bypassed system proxies."""
    dns_calls = 0

    def rebinding_getaddrinfo(host, port, type=0):
        nonlocal dns_calls
        dns_calls += 1
        ip = "93.184.216.34" if dns_calls == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    dialed: list[tuple[str, int]] = []

    def fake_create_connection(address, timeout=None, source_address=None):
        dialed.append((address[0], int(address[1])))
        raise ConnectionRefusedError("captured pinned dial")

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)
    monkeypatch.setattr(service_http, "getproxies", lambda: dict(proxies))
    monkeypatch.setattr(service_http, "proxy_bypass", lambda _host: False)
    monkeypatch.setattr(socket, "create_connection", fake_create_connection)

    req = urllib.request.Request(url, method="GET")
    with pytest.raises((urllib.error.URLError, ConnectionRefusedError)):
        service_http.open_response(
            req, timeout=5.0, proxy_route=None, require_public_url=True, allow_http=True,
        )
    assert dns_calls == 1
    assert dialed == [("93.184.216.34", expected_port)]


@pytest.mark.parametrize(
    "bad_ip",
    [
        "::127.0.0.1",
        "::169.254.169.254",
        "::10.0.0.1",
        "::ffff:0:127.0.0.1",
        "::ffff:0:169.254.169.254",
        "::ffff:0:10.0.0.1",
        "100::1",
        "64:ff9b:1::127.0.0.1",
    ],
)
def test_r3_p1_2_ipv6_compatible_and_translated_addresses_blocked(bad_ip: str) -> None:
    """IPv4-compatible (::/96) and IPv4-translated (::ffff:0:0:0/96) must be blocked everywhere."""
    assert is_public_ip(bad_ip) is False
    with pytest.raises(ValueError):
        validate_public_http_url(f"https://[{bad_ip}]/x", allow_http=True, resolve_dns=False)
    assert _is_safe_public_url(f"https://[{bad_ip}]/ep.m4a", require_audio=True, resolve_dns=False) is False
    with pytest.raises(DownloadAdapterError):
        validate_supported_url(f"http://[{bad_ip}]/video.mp4", allow_any_url=True)

    # Legitimate global IPv6 and public IPv4-mapped IPv6 stay allowed.
    assert is_public_ip("2606:2800:220:1:248:1893:25c8:1946") is True
    assert is_public_ip("::ffff:93.184.216.34") is True


def test_r3_p1_3_custom_socks_and_unsupported_proxy_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Custom SOCKS or invalid proxy schemes must fail-closed in downloader and account bridge."""
    urlopen_spy = mock.Mock(side_effect=AssertionError("must never fall back to direct/system urlopen"))
    no_proxy_spy = mock.Mock(side_effect=AssertionError("must never fall back to direct no_proxy"))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen_spy)
    monkeypatch.setattr(downloader, "_no_proxy_opener", no_proxy_spy)

    for bad_proxy in ("socks5://127.0.0.1:1080", "socks4://127.0.0.1:1080", "socks5h://127.0.0.1:1080", "ftp://127.0.0.1:21"):
        with pytest.raises(DownloadAdapterError) as err:
            _open_media(
                "https://v1.douyinvod.com/clip.mp4",
                {},
                proxy_route=bad_proxy,
                proxy_policy="custom",
            )
        assert err.value.code == "proxy_unsupported"

    _, controller, bridge = _make_desktop(tmp_path)
    try:
        controller.settings["subscription_server_url"] = "https://pay.example.com"
        for bad_proxy in ("socks5://127.0.0.1:1080", "socks5h://127.0.0.1:1080", "ftp://127.0.0.1:21"):
            controller.settings["download_proxy_policy"] = "custom"
            controller.settings["download_proxy_url"] = bad_proxy
            with pytest.raises(service_http.ServiceHttpError) as acc_err:
                bridge._account_proxy_route()
            assert acc_err.value.code == "proxy_unsupported"
            res = bridge.wechat_login_start()
            assert res["ok"] is False
        urlopen_spy.assert_not_called()
        no_proxy_spy.assert_not_called()
    finally:
        controller.close()


def test_r3_p2_1_gpu_pack_blocks_high_compression_ratio_zero_bomb_at_default_limits(tmp_path: Path) -> None:
    """~16 KiB 1000:1 zero-bomb is rejected immediately under default limits without hurting real DLLs."""
    internal = tmp_path / "worker" / "_internal"
    internal.mkdir(parents=True)
    bridge = _gpu_pack_bridge(internal)

    bomb_zip = tmp_path / "ratio_bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("nvidia/cublas/bin/cublas64_12.dll", b"\x00" * (16 * 1024 * 1024))
        zf.writestr("nvidia/cuda_nvrtc/bin/nvrtc64_120_0.dll", b"nvrtc")
        zf.writestr("nvidia/cudnn/bin/cudnn64_9.dll", b"cudnn")
    assert bomb_zip.stat().st_size < 25 * 1024

    res = bridge.install_gpu_pack(str(bomb_zip))
    assert res["ok"] is False
    assert "压缩比" in res["error"] and "上限" in res["error"]
    assert not (internal / "nvidia").exists()

    # Realistic incompressible DLL payload (>1 MiB, ratio ~1:1) still installs cleanly.
    real_zip = tmp_path / "real_pack.zip"
    rng_payload = os.urandom(2 * 1024 * 1024)
    with zipfile.ZipFile(real_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("nvidia/cublas/bin/cublas64_12.dll", rng_payload)
        zf.writestr("nvidia/cuda_nvrtc/bin/nvrtc64_120_0.dll", b"nvrtc")
        zf.writestr("nvidia/cudnn/bin/cudnn64_9.dll", b"cudnn")
    ok_res = bridge.install_gpu_pack(str(real_zip))
    assert ok_res["ok"] is True
    assert (internal / "nvidia" / "cublas" / "bin" / "cublas64_12.dll").stat().st_size == len(rng_payload)


def test_r3_p2_3_local_api_extension_authorized_and_websocket_rate_limited(tmp_path: Path) -> None:
    """_authorized() and /v1/extension-events return 429 after consecutive auth failures and reset on success."""
    store = SettingsStore(base_dir=tmp_path / "profile")
    controller = AppController(store)

    class _StubCoord:
        def start(self):
            pass

        def stop(self, timeout=3.0):
            pass

        def list(self, **_kw):
            return []

    server = LocalApiServer(controller, _StubCoord(), port=0)
    server._auth_rate_limit = 3
    server.start()
    host, port = server.address
    token = controller.settings["local_api_token"]
    try:
        # 2 bad attempts + 1 good attempt resets counter (no false 429 for legitimate retry).
        for _ in range(2):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request("GET", "/v1/downloads", headers={"Authorization": "Bearer wrong", "Origin": ORIGIN})
            assert conn.getresponse().status == 401
            conn.close()
        conn = http.client.HTTPConnection(host, port, timeout=5)
        conn.request("GET", "/v1/downloads", headers={"Authorization": f"Bearer {token}", "Origin": ORIGIN})
        assert conn.getresponse().status == 200
        conn.close()

        # 3 consecutive invalid/missing token attempts -> 4th returns 429.
        statuses: list[int] = []
        for auth in ("", "Bearer bad1", "Bearer bad2", "Bearer bad3"):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            hdrs = {"Origin": ORIGIN}
            if auth:
                hdrs["Authorization"] = auth
            conn.request("GET", "/v1/downloads", headers=hdrs)
            statuses.append(conn.getresponse().status)
            conn.close()
        assert statuses == [401, 401, 401, 429]

        # Clear bucket and verify WebSocket /v1/extension-events also rate-limits at 429.
        server._clear_auth_failures("extension")
        ws_statuses: list[int] = []
        for _ in range(4):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(
                "GET", "/v1/extension-events",
                headers={
                    "Origin": ORIGIN,
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                    "Sec-WebSocket-Version": "13",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Protocol": "shengjian-v1, wrong-token",
                },
            )
            ws_statuses.append(conn.getresponse().status)
            conn.close()
        assert ws_statuses == [401, 401, 401, 429]
    finally:
        server.stop()
        controller.close()
