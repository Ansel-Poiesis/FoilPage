# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""pywebview/WebView2 js_api bridge for FoilPage 0.8.

Exposes the AppController data model to the HTML frontend as plain JSON.
All methods are serialized behind a lock because pywebview invokes js_api
methods on a background thread while the controller uses shared SQLite
connections.

Python -> JS push happens through window.evaluate_js("window.__onState(...)").
"""
from __future__ import annotations

import json
import logging
import hashlib
import hmac
import secrets
import stat
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from app.controller import AppController
from app.bridge_account import AccountBridgeMixin
from app.bridge_postprocess import PostprocessBridgeMixin, _prefixed_ids
from engine.agent_protocol import document_revision
from engine.library_location import (
    LibraryLocationError,
    has_link_or_reparse_ancestor,
    is_unc_or_device_path,
    is_windows_reserved_name,
    validate_storage_path,
)
from app.data_health import reconcile
from app.maintenance import (
    export_backup as _export_backup,
    export_diagnostics as _export_diagnostics,
    import_backup as _import_backup,
)
from engine.media import find_external_media_player, probe_video_codecs
from engine import service_http
from engine.service_http import payment_service_headers
from engine.subscription import activate_local, checkout, plans, status as subscription_status

log = logging.getLogger(__name__)


def _has_real_method(obj: object, name: str) -> bool:
    """Return True if ``obj`` defines ``name`` explicitly (not a dynamic Mock child)."""
    if obj is None:
        return False
    if callable(getattr(type(obj), name, None)):
        return True
    inst_dict = getattr(obj, "__dict__", None)
    if isinstance(inst_dict, dict) and name in inst_dict and callable(inst_dict[name]):
        return True
    mock_children = getattr(obj, "_mock_children", None)
    return isinstance(mock_children, dict) and name in mock_children


ACTIVE_STATUSES = {"queued", "running", "retryable", "received", "resolving", "awaiting_browser", "downloading", "imported", "transcribing"}
TERMINAL_STATUSES = {"done", "failed", "cancelled"}

APP_VERSION = "0.4.2"
RELEASE_CHANNEL = "formal"
UPDATE_URL = "https://api.github.com/repos/Ansel-Poiesis/FoilPage/releases/latest"
_DEFAULT_URLOPEN = urllib.request.urlopen
_TRUSTED_UPDATE_PREFIXES = (
    "https://github.com/Ansel-Poiesis/FoilPage/releases/download/",
    "https://foilpage.keeppoiesis.com/releases/",
)
_TRUSTED_UPDATE_CDN_HOSTS = frozenset({
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
_EXPLORER_EXE = os.path.join(
    os.environ.get("SystemRoot", r"C:\Windows"),
    "explorer.exe",
)
_PROTECTED_EXPORT_NAMES = frozenset({
    "settings.json", "library.db", "library.db-wal", "library.db-shm",
})
_MAX_GPU_PACK_MEMBERS = 500
_MAX_GPU_PACK_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
_MAX_GPU_PACK_FILE_BYTES = 2 * 1024 * 1024 * 1024
_GPU_PACK_RATIO_CHECK_MIN_BYTES = 1 * 1024 * 1024
_MAX_GPU_PACK_COMPRESSION_RATIO = 200
_GPU_PACK_ALLOWED_EXTS = frozenset({".dll", ".txt", ".json", ".license", ".md"})
_AGENT_EDITABLE_SETTINGS_ALLOWLIST = frozenset({
    # ASR / transcription preferences
    "whisper_model", "device", "language",
    "asr_initial_prompt", "asr_hotwords", "asr_batched_enabled",
    "asr_word_timestamps_enabled", "asr_glossary_enabled", "asr_glossary",
    "subtitle_anchor_enabled", "speaker_diarization_enabled",
    # Worker / concurrency / resource curb preferences
    "poll_seconds", "heartbeat_seconds", "lease_timeout_seconds",
    "max_attempts", "worker_stop_timeout", "worker_concurrency",
    "asr_concurrency", "download_concurrency", "worker_auto_start",
    "worker_auto_restart", "idle_curb_minutes", "idle_curb_mode",
    # UI / notification / theme preferences
    "ui_language", "close_to_tray", "tray_hide_notified",
    "task_notifications", "notify_on_download_complete",
    "notify_on_transcribe_complete", "notify_on_postprocess_complete",
    "notification_sound_pack", "theme", "background_style", "accent",
    "font_scale", "animations", "task_sort_order", "setup_completed",
    "onboarding_completed_version", "onboarding_chapter_progress",
    # Download quality / behavior preferences (no proxy, no allow_any_url, no paths)
    "download_rate_limit_kib", "download_min_free_gib", "download_quality",
    "transcribe_after_download", "download_covers", "video_combing_policy",
    "download_pending_timeout_minutes",
    # Agent / postprocess preferences
    "agent_enabled", "agent_billing_mode", "agent_hosted_model",
    "agent_provider", "agent_base_url", "agent_model", "agent_api_key",
    "agent_profile", "agent_editing_level", "reorganize_no_remind",
    "reorganize_last_mode", "reorganize_last_level", "agent_temperature",
    "agent_timeout_seconds", "agent_byok_chunk_chars", "agent_vision_enabled",
    "agent_vision_model", "agent_vision_frame_count", "agent_verify_enabled",
    "agent_custom_profiles",
    # Title / deletion / retention preferences
    "update_title_after_transcribe", "title_optimization_enabled",
    "title_model", "title_skill_prompt", "delete_source_after_translation",
    "confirm_delete", "delete_to_recycle_bin", "residue_cleanup_default",
    "confirm_residue_cleanup", "delete_video_after_transcribe",
    "delete_process_files_after_transcribe", "failed_task_retention_days",
    "failed_task_cleanup_interval_hours", "superseded_failure_retention_hours",
    "auto_clean_videos_days", "auto_clean_videos_scope",
    "auto_clean_downloads_max_gib", "auto_clean_cache_days",
    "auto_clean_orphans_enabled", "auto_clean_documents_days",
    "auto_cleanup_interval_hours",
})


def _allowed_update_redirect_url(candidate: str, *, resolve_dns: bool = True) -> bool:
    raw = str(candidate or "").strip()
    if not raw or "\\" in raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        decoded_path = urllib.parse.unquote(parsed.path)
        service_http.validate_public_http_url(raw, allow_http=False, resolve_dns=resolve_dns)
    except ValueError:
        return False
    if ".." in decoded_path.split("/"):
        return False
    if any(raw.startswith(prefix) for prefix in _TRUSTED_UPDATE_PREFIXES):
        return True
    host = (parsed.hostname or "").lower().rstrip(".")
    return host in _TRUSTED_UPDATE_CDN_HOSTS


def _update_redirect_handler():
    class _GuardedUpdateRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = str(newurl)
            if not _allowed_update_redirect_url(target, resolve_dns=True):
                raise ValueError("更新安装包重定向到未授权地址，已拒绝下载")
            redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
            if redirected is not None:
                orig = urllib.parse.urlsplit(req.full_url)
                dest = urllib.parse.urlsplit(target)
                if (orig.scheme, orig.hostname, orig.port) != (dest.scheme, dest.hostname, dest.port):
                    for header_map in (redirected.headers, redirected.unredirected_hdrs):
                        for key in list(header_map):
                            if key.lower() in ("cookie", "authorization"):
                                header_map.pop(key, None)
            return redirected

    return _GuardedUpdateRedirect()

_GPU_RUNTIME_DLLS = {
    "cublas": "cublas64_*.dll",
    "cuda_nvrtc": "nvrtc64_*.dll",
    "cudnn": "cudnn64_*.dll",
}


def _gpu_runtime_components(runtime_root: Path) -> list[str]:
    return sorted(component for component, pattern in _GPU_RUNTIME_DLLS.items()
                  if any(path.is_file() and path.stat().st_size > 0
                         for path in (runtime_root / component / "bin").glob(pattern)))


def _subscription_session_rejected(value: object) -> bool:
    """Only an explicit account-service rejection invalidates offline login.

    A platform/WAF 403 or a concurrent-license 409 is not a session verdict.
    Keep compatibility with the Python service's exact legacy error messages.
    """
    if (not isinstance(value, dict) or value.get("ok") is not False
            or set(value) - {"ok", "status", "error"}
            or any(key in value and not isinstance(value[key], str) for key in ("status", "error"))):
        return False
    if value.get("status") == "device_limit":
        return True
    if "status" in value and value["status"] != "invalid":
        return False
    return value.get("error") in {
        "未登录，请重新登录", "登录已过期，请重新登录", "登录已失效，请重新登录",
        "设备已解绑，请重新登录", "请先完成设备管理并重新登录", "未登录，无法刷新许可证",
    }


def _parse_version(value: object) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not match:
        return ()
    return tuple(int(part) for part in match.groups())


def _strip_markdown_plain(text: str) -> str:
    """Convert Markdown text into clean copy-ready plain text without formatting syntax."""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"```[^\n]*\n([\s\S]*?)```", lambda m: m.group(1).strip("\n"), s)
    s = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s{0,3}>\s?", "", s)
    s = re.sub(r"(?m)^\s{0,3}[-*+]\s+", "• ", s)
    s = re.sub(r"(?m)^\s*(?:[-*_]\s*){3,}$", "", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"~~([^~]+)~~", r"\1", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _public_subscription_catalog(value: object) -> list[dict]:
    """Accept bounded public prices, never provider IDs or arbitrary health fields."""
    if not isinstance(value, list):
        return []
    catalog = []
    seen = set()
    labels = {"missing_plan": "暂未开放", "missing_price": "金额待配置",
              "ambiguous_price": "方案待确认", "unsupported_period": "暂未开放", "missing_credits": "积分额度待确认",
              "merchant_limit": "超过单笔支付限额"}
    for item in value[:10]:
        if not isinstance(item, dict) or item.get("id") not in ("standard", "advanced"):
            continue
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        offers = []
        for offer in (item.get("offers") if isinstance(item.get("offers"), list) else [])[:12]:
            if not isinstance(offer, dict):
                continue
            period, months = offer.get("period"), offer.get("months")
            if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= 120:
                continue
            if period not in ("month", "year", "months") or (period == "month" and months != 1) or (period == "year" and months != 12):
                continue
            state = str(offer.get("status") or "missing_price")
            amount = None
            ready = False
            blocked_price = state == "merchant_limit" and offer.get("purchasable") is False
            if (state == "ready" and offer.get("purchasable") is True or blocked_price) and period in ("month", "year") and offer.get("currency") == "CNY":
                raw = offer.get("amount")
                if isinstance(raw, str) and re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", raw):
                    try:
                        numeric = Decimal(raw)
                        if numeric > 0 and (not blocked_price or numeric <= Decimal("100000000.00")):
                            amount = format(numeric.quantize(Decimal("0.01")), "f")
                            ready = not blocked_price
                    except InvalidOperation:
                        pass
            credits = offer.get("credits")
            credits = credits if isinstance(credits, int) and not isinstance(credits, bool) and 0 < credits <= 2**53-1 else None
            if blocked_price and (amount is None or credits is None):
                state = "missing_price" if amount is None else "missing_credits"
                amount = None
            if ready and credits is None:
                ready = False
                state = "missing_credits"
            if not ready and state not in labels:
                state = "missing_price"
            suffix = "月" if period == "month" else "年" if period == "year" else f"{months}个月"
            display_amount = amount.rstrip("0").rstrip(".") if amount and "." in amount else amount
            offers.append({"period": period, "months": months, "amount": amount, "currency": "CNY", "credits": credits,
                           "price": f"¥{display_amount}/{suffix}" if ready or state == "merchant_limit" and amount is not None else labels.get(state, "金额待配置"),
                           "status": "ready" if ready else state, "purchasable": ready})
        # Duplicate offers for a period make the advertised price ambiguous.
        for period in ("month", "year"):
            matching = [offer for offer in offers if offer["period"] == period]
            if len(matching) > 1:
                for offer in matching:
                    offer.update(amount=None, price="金额待确认", status="ambiguous_price", purchasable=False)
        month = next((offer for offer in offers if offer["period"] == "month"), None)
        year = next((offer for offer in offers if offer["period"] == "year"), None)
        purchasable = item.get("purchasable") is True and any(offer["purchasable"] for offer in offers)
        catalog.append({"id": item["id"], "price": month["price"] if month else "月付暂未开放",
                        "annual_price": year["price"] if year else "年付暂未开放",
                        "offers": offers, "purchasable": purchasable,
                        "status": "ready" if purchasable else "unavailable"})
    return catalog


def _public_manual_payment_contract(value: object) -> dict:
    """A separate, explicit collection capability; never infer it from Afdian."""
    value = value if isinstance(value, dict) else {}
    configured = value.get("configured") is True and value.get("provider") == "alipay_personal"
    return {"configured": configured,
            "enabled": configured and value.get("enabled") is True,
            "provider": "alipay_personal", "catalog": _public_subscription_catalog(value.get("catalog")) if configured else []}


def _public_manual_payment_request(value: object) -> dict | None:
    """Only a bounded payment snapshot reaches the WebView, never account data."""
    if not isinstance(value, dict):
        return None
    request_id, association = value.get("request_id"), value.get("association_code")
    revision, state, quote = value.get("revision"), value.get("status"), value.get("snapshot")
    if (not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id)
            or not isinstance(association, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", association)
            or isinstance(revision, bool) or not isinstance(revision, int) or revision < 0
            or state not in ("pending_payment", "pending_review", "credited", "cancelled", "rejected", "expired")
            or not isinstance(quote, dict)):
        return None
    period, months, amount, credits = quote.get("period"), quote.get("months"), quote.get("amount"), quote.get("credits")
    if (quote.get("plan_id") not in ("standard", "advanced") or period not in ("month", "year")
            or isinstance(months, bool) or months != (1 if period == "month" else 12) or quote.get("currency") != "CNY"
            or not isinstance(amount, str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", amount)
            or Decimal(amount) <= 0 or isinstance(credits, bool) or not isinstance(credits, int) or not 0 < credits <= 2**53-1):
        return None
    result = {"request_id": request_id, "association_code": association, "status": state, "revision": revision,
              "snapshot": {"plan_id": quote["plan_id"], "period": period, "months": months,
                           "amount": amount, "credits": credits, "currency": "CNY"},
              "created_at": str(value.get("created_at") or "")[:64], "expires_at": str(value.get("expires_at") or "")[:64]}
    last = value.get("receipt_last4")
    if isinstance(last, str) and re.fullmatch(r"[0-9]{4}", last):
        result["receipt_last4"] = last
    return result


_PACK_PLANS = {"light": (600, 100), "regular": (2400, 500)}  # offer v1: CNY minor units, credits


def _pack_offer(quote: object) -> dict | None:
    if not isinstance(quote, dict):
        return None
    plan = quote.get("plan_id")
    if (not isinstance(plan, str) or plan not in _PACK_PLANS or quote.get("period") != "once"
            or quote.get("product_kind") != "credit_pack" or quote.get("currency") != "CNY"
            or type(quote.get("months")) is not int or quote["months"] != 0
            or quote.get("id") != f"alipay-{plan}-once-v1"
            or type(quote.get("credits")) is not int or type(quote.get("amount_minor")) is not int
            or (quote["amount_minor"], quote["credits"]) != _PACK_PLANS[plan]
            or quote.get("amount") != format(Decimal(quote["amount_minor"]) / 100, ".2f")):
        return None
    return {key: quote[key] for key in ("id", "plan_id", "product_kind", "period", "months",
                                        "currency", "credits", "amount_minor", "amount")}


def _public_pack_catalog(value: object, enabled: bool, limit: int | None) -> list[dict]:
    if not isinstance(value, list) or len(value) > 10:
        return []
    catalog = []
    for plan in _PACK_PLANS:
        items = [p for p in value if isinstance(p, dict) and p.get("id") == plan]
        if len(items) != 1:
            continue
        offers = items[0].get("offers")
        if not isinstance(offers, list) or len(offers) != 1:
            continue
        offer = _pack_offer(offers[0])
        if offer is None or offer["plan_id"] != plan:
            continue
        ready = (enabled and items[0].get("purchasable") is True and offers[0].get("purchasable") is True
                 and offers[0].get("status") == "ready")
        if limit is None:
            state, reason = "unverified_limit", "单笔额度尚未核实"
        elif offer["amount_minor"] > limit:
            state, reason = "merchant_limit", "超过当前单笔收款额度"
        elif ready:
            state, reason = "ready", ""
        else:
            state, reason = "sales_closed", "购买暂未开放"
        public = {"price": "¥" + offer["amount"], "status": state, "purchasable": state == "ready"}
        catalog.append({"id": plan, **public, "offers": [{**offer, **public, "unavailable_reason": reason}]})
    return catalog


def _public_alipay_contract(value: object) -> dict:
    value = value if isinstance(value, dict) else {}
    maximum = value.get("max_order_amount_minor")
    maximum = maximum if isinstance(maximum, int) and not isinstance(maximum, bool) and 0 < maximum <= 10000000000 else None
    configured = value.get("configured") is True and value.get("provider") == "alipay_page_pay" and maximum is not None
    result = {"configured": configured, "enabled": configured and value.get("enabled") is True,
            "processing_enabled": value.get("provider") == "alipay_page_pay" and value.get("processing_enabled") is True,
            "max_order_amount_minor": maximum,
            "provider": "alipay_page_pay", "catalog": _public_subscription_catalog(value.get("catalog")) if configured else []}
    if type(value.get("billing_version")) is int and value["billing_version"] == 2:
        result["billing_version"] = 2
        result["enabled"] = result["enabled"] and result["processing_enabled"]
        result["catalog"] = _public_pack_catalog(value.get("catalog"), result["enabled"], maximum)
    return result


def _public_alipay_order(value: object) -> dict | None:
    """An order is only a public snapshot, never a license or payment proof."""
    if not isinstance(value, dict):
        return None
    identifier, quote, revision = value.get("order_id"), value.get("snapshot"), value.get("revision")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", identifier)
            or value.get("status") not in ("pending_payment", "waiting", "closed", "credited", "refund_review")
            or isinstance(revision, bool) or not isinstance(revision, int) or revision < 0 or not isinstance(quote, dict)):
        return None
    amount, minor, credits, period = quote.get("amount"), quote.get("amount_minor"), quote.get("credits"), quote.get("period")
    pack = _pack_offer(quote)
    if not pack and (quote.get("plan_id") not in ("standard", "advanced") or period not in ("month", "year")
            or quote.get("product_kind", "cloud_credits") != "cloud_credits"
            or isinstance(quote.get("months"), bool) or quote.get("months") != (1 if period == "month" else 12)
            or quote.get("currency") != "CNY" or not isinstance(amount, str)
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})\.[0-9]{2}", amount)
            or isinstance(minor, bool) or not isinstance(minor, int) or not 0 < minor <= 10000000000
            or Decimal(amount) * 100 != minor or isinstance(credits, bool) or not isinstance(credits, int)
            or not 0 < credits <= 2**53-1):
        return None
    result = {"order_id": identifier, "status": value["status"], "revision": revision,
              "snapshot": {"plan_id": quote["plan_id"], "period": period, "months": quote["months"],
                           "amount": amount, "amount_minor": minor, "credits": credits, "currency": "CNY"},
              "created_at": str(value.get("created_at") or "")[:64], "updated_at": str(value.get("updated_at") or "")[:64]}
    if pack:
        result["snapshot"] = pack
    elif quote.get("product_kind") == "cloud_credits":
        result["snapshot"]["product_kind"] = "cloud_credits"
    if isinstance(value.get("receipt_last4"), str) and re.fullmatch(r"[0-9]{4}", value["receipt_last4"]):
        result["receipt_last4"] = value["receipt_last4"]
    return result


def _alipay_cashier_expiry(base: str, url: object, expires: object) -> float | None:
    """Only a short capability at the configured HTTPS service can be opened."""
    if (not isinstance(url, str) or len(url) > 2048 or re.search(r"[\x00-\x20\x7f\\]", url + base)
            or not isinstance(expires, str) or len(expires) > 64):
        return None
    try:
        source, target = urllib.parse.urlsplit(base), urllib.parse.urlsplit(url)
        if (source.scheme != "https" or target.scheme != "https" or not source.hostname
                or source.username or source.password or target.username or target.password
                or source.hostname != target.hostname or source.port != target.port
                or target.path != "/v1/alipay/cashier" or target.fragment
                or not re.fullmatch(r"token=cap_alipay_[0-9a-f]{64}", target.query)):
            return None
        deadline = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        if deadline.tzinfo is None:
            return None
        seconds = deadline.timestamp()
        remaining = seconds - datetime.now(timezone.utc).timestamp()
        return seconds if 0 < remaining <= 660 else None
    except (ValueError, OverflowError):
        return None



def _safe_task_error_details(error: object) -> dict[str, Any] | None:
    """Expose structured failure data to the UI without leaking signed media URLs."""
    if not isinstance(error, dict):
        return None

    def clean(value: object, depth: int = 0) -> object:
        if depth > 3:
            return "…"
        if isinstance(value, dict):
            result = {}
            for raw_key, child in list(value.items())[:32]:
                key = str(raw_key)[:64]
                if re.search(r"url|cookie|authorization|token|signature|header", key, re.IGNORECASE):
                    continue
                result[key] = clean(child, depth + 1)
            return result
        if isinstance(value, (list, tuple)):
            return [clean(child, depth + 1) for child in value[:10]]
        if isinstance(value, str):
            text = re.sub(r"https?://[^\s<>\"']+", "[URL 已脱敏]", value, flags=re.IGNORECASE)
            text = re.sub(
                r"(?i)(cookie|authorization|token|signature|x-bogus|mstoken|verifyfp)\s*[:=]\s*[^\s,;&]+",
                r"\1=[已脱敏]", text,
            )
            return text[:1000]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return str(value)[:200]

    result = {
        "code": clean(error.get("code", "")),
        "message": clean(error.get("message", "")),
        "retryable": bool(error.get("retryable", False)),
    }
    if error.get("code") == "model_missing" and isinstance(error.get("model"), str):
        result["model"] = clean(error["model"])
    diagnostic = error.get("diagnostic")
    if isinstance(diagnostic, dict):
        result["diagnostic"] = clean(diagnostic)
    reports = error.get("incident_reports")
    if isinstance(reports, list):
        result["incident_reports"] = clean(reports)
    return result


_PASTED_URL_PATTERN = re.compile(
    r"https?://[^\s<>\"'\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+",
    re.IGNORECASE,
)


def _extract_pasted_url(value: object) -> str:
    """A desktop or Agent request must represent exactly one link."""
    text = str(value or "").strip()
    match = _PASTED_URL_PATTERN.search(text)
    if not match:
        return text
    if _PASTED_URL_PATTERN.search(text, match.start() + 1):
        from engine.downloader import DownloadAdapterError
        raise DownloadAdapterError("multiple_urls", "检测到多个链接。请在链接下载页每行粘贴一个链接。")
    return match.group(0).rstrip(".,;:!?)]}）】》」』")


def _safe_progress(value: object) -> float:
    try:
        num = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if num != num or num in (float("inf"), float("-inf")):
        return 0.0
    return round(max(0.0, min(1.0, num)), 4)


def _task_progress_text(task: dict) -> str:
    status = task.get("status", "")
    error = task.get("error")
    if status == "queued" and isinstance(error, dict) and error.get("code") == "model_missing":
        return "等待模型"
    if task.get("kind") == "download":
        if status == "done":
            return "已下载" if not (task.get("final_path") or task.get("raw_path")) else "已完成"
        return {
            "received": "等待浏览器提交", "resolving": "解析链接",
            "awaiting_browser": "等待浏览器下载",
            "downloading": f"正在下载 {_safe_progress(task.get('progress')):.0%}",
            "imported": "正在入库", "queued": "等待转写",
            "transcribing": f"正在转写 {_safe_progress(task.get('progress')):.0%}",
            "running": f"正在转写 {_safe_progress(task.get('progress')):.0%}",
            "failed": "失败", "retryable": "等待重试",
            "cancelled": "已取消",
        }.get(status, "处理中")
    return {
        "done": "已完成", "failed": "失败", "cancelled": "已取消",
        "queued": "等待中", "retryable": "等待重试",
        "transcribing": f"正在转写 {_safe_progress(task.get('progress')):.0%}",
        "running": f"正在转写 {_safe_progress(task.get('progress')):.0%}",
    }.get(status, "-")


def _compact_title(value: object, limit: int = 62) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _task_media_meta(task: dict) -> tuple[str, str]:
    kind = task.get("kind")
    if kind == "download":
        return "↓", "浏览器下载"
    return "▶", f"媒体（{task.get('device', '')}）"


def _settings_view(controller, settings_store, account_revision: int = 0) -> dict:
    """Settings dict enriched with runtime-only fields for the frontend."""
    view = dict(controller.settings)
    view["data_dir"] = str(settings_store.base_dir)
    from engine.account_access import account_access
    from engine.device import device_id
    current_device = device_id(str(settings_store.base_dir)) if view.get("account_login_token") else ""
    view["account_access"] = account_access(view, device_id=current_device)
    view["account_access"]["revision"] = account_revision
    return view


def _browser_extension_dir() -> Path:
    """Bundled MV3 browser extension directory (dev source or frozen install)."""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[1]
    return base / "browser-extension"


class Bridge(AccountBridgeMixin, PostprocessBridgeMixin):
    def __init__(
        self,
        controller: AppController,
        worker: Any,
        settings_store: Any,
        window_provider: Callable[[], Any],
        on_quit: Callable[[], None],
        local_api_provider: Callable[[], Any] | None = None,
        native_theme_applier: Callable[[str], None] | None = None,
        notifier: Callable[[str, str], bool] | None = None,
        launch_context_provider: Callable[[], dict] | None = None,
        native_drag_provider: Callable[[], bool] | None = None,
        postprocess_store=None,
        resource_guard=None,
        beeper: Callable[[str], None] | None = None,
    ) -> None:
        self.controller = controller
        self.worker = worker
        self.settings_store = settings_store
        self._window = window_provider
        self._on_quit = on_quit
        self._local_api_provider = local_api_provider or (lambda: None)
        self._api_enabled_at_start = controller.settings.get("local_api_enabled", True)
        self._native_theme_applier = native_theme_applier
        self._notifier = notifier
        self._beeper = beeper
        self._pending_notifications: list[dict] = []
        self._launch_context = launch_context_provider or (lambda: {"mode": "manual", "sequence": 0})
        self._native_drag = native_drag_provider or (lambda: False)
        self._media_drop_element = None
        self._lock = threading.RLock()
        self._resource_guard = resource_guard
        self._init_postprocessing(postprocess_store)
        self._log: list[str] = []
        self._model_download = {
            "name": "",
            "message": "",
            "progress": None,
            "error": "",
        }
        self._subscription_acceptance: dict | None = None
        self._subscription_service: dict | None = None
        self._subscription_service_base = ""
        self._subscription_service_checked = 0.0
        self._subscription_sync_at = 0.0
        self._license_selfheal_at = 0.0
        # A verified identity waiting for a free device slot is not an account
        # session. Keep its short-lived management token out of settings/disk.
        self._account_management: dict | None = None
        self._google_login_pending: dict | None = None
        self._account_revision = 0
        self._profile_revision = 0
        self._video_catalog_revision = 0
        self._profile_busy = False
        self._buyer_verification: dict | None = None
        self._buyer_revision = 0
        self._media_preview = None
        self._product_sync_busy = False
        self._product_sync_at = 0.0
        self._announcement_sync_at = 0.0
        self._push_lock = threading.Lock()
        self._last_push_digest: str | None = None
        self._last_push_fast_key: tuple | None = None
        self._cached_tasks_token: tuple[int, int, int] | None = None
        self._cached_tasks_view: tuple[list[dict], dict] | None = None
        self._cached_notification_token: tuple[int, int, int] | None = None
        self._cached_notification_rows: list[dict] | None = None
        self._cached_all_tasks_token: tuple[int, int, int] | None = None
        self._cached_all_tasks_rows: list[dict] | None = None
        self._cached_manifests_token: tuple[int, int, int] | None = None
        self._cached_manifests_map: dict[str, dict] | None = None
        self._doc_preview_cache: dict[tuple[str, str, str, str], tuple[int, int, str]] = {}


    # ---------------------------------------------------------------- state
    def _work_entry_error(self) -> dict | None:
        if error := self._restore_entry_error():
            return error
        from engine.account_access import AccountLoginRequired, require_account_access
        try:
            require_account_access(dict(self.controller.settings), self.settings_store.base_dir)
        except AccountLoginRequired as exc:
            return {"ok": False, "code": exc.code, "error": str(exc)}
        return None

    def _processing_entry_error(self) -> dict | None:
        # 2026-11-29：开放游客本地使用能力——本地导入、公开下载、Whisper 转写与 BYOK 整理
        # 均无需登录，仅保留备份恢复门禁；云端托管/支付/卡密仍走 _work_entry_error() 严格鉴权。
        return self._restore_entry_error()

    def _restore_entry_error(self) -> dict | None:
        if getattr(self.controller, "_backup_restore_blocked", False) is True:
            return {"ok": False, "code": "recovery_required", "error": "备份恢复尚未完成，请重启 FoilPage 继续恢复后再操作"}
        return None


    def agent_operations_facade(self) -> dict:
        """Bind only the explicitly reviewed Agent operation registry."""
        from app.agent_operations import AGENT_BRIDGE_METHODS
        facade = {name: getattr(self, name) for name in AGENT_BRIDGE_METHODS
                if callable(getattr(self, name, None))}
        facade["quit_app"] = self._agent_request_quit
        # Setting history belongs to the local desktop, not the loopback API.
        facade["get_resource_status"] = self._service_resource_status
        return facade

    def _agent_request_quit(self) -> dict:
        """Let the loopback response complete before normal application exit."""
        timer = threading.Timer(0.25, self.quit_app)
        timer.daemon = True
        timer.start()
        return {"ok": True, "accepted": True}

    def _settings_revision(self) -> str:
        if not hasattr(self, "_agent_settings_revision_key"):
            self._agent_settings_revision_key = secrets.token_bytes(32)
        content = json.dumps(self.controller.settings, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hmac.new(self._agent_settings_revision_key, content, hashlib.sha256).hexdigest()

    def _frontend_settings_view(self) -> dict:
        view = _settings_view(self.controller, self.settings_store, getattr(self, "_account_revision", 0))
        view["agent_settings_revision"] = self._settings_revision()
        return view

    def _db_change_token(self) -> tuple[int, int, int] | None:
        token_fn = getattr(self.controller, "db_change_token", None)
        if not callable(token_fn):
            return None
        token = token_fn()
        if isinstance(token, tuple) and len(token) == 3 and all(isinstance(v, int) for v in token):
            return token
        return None

    def set_resource_guard(self, guard: Any) -> None:
        with self._lock:
            self._resource_guard = guard

    def _notify_work_enqueued(self, kind: str = "transcription") -> None:
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            try:
                guard.on_work_enqueued(kind=kind)
            except Exception:
                log.exception("resource guard work-enqueued hook failed")

    def _has_active_postprocessing(self) -> bool:
        return bool(
            getattr(self, "_batch_agent", {}).get("running")
            or getattr(self, "_translation", {}).get("running")
            or getattr(self, "_distill", {}).get("running")
            or getattr(self, "_verify", {}).get("running")
            or getattr(self, "_synthesis", {}).get("running")
            or getattr(self, "_deinterlace_active", None)
            or getattr(self, "_combing_pending", None)
        )

    def media_preview_running(self) -> bool:
        preview = getattr(self, "_media_preview", None)
        return bool(preview is not None and getattr(preview, "running", False))

    def is_video_playback_active(self) -> bool:
        preview = getattr(self, "_media_preview", None)
        probe = getattr(preview, "is_playback_active", None) if preview is not None else None
        return bool(callable(probe) and probe())

    def _note_video_playback_activity(self) -> None:
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            try:
                guard.note_activity(wake_local_api=False, wake_worker=False)
            except Exception:
                pass

    def reclaim_postprocess_memory(self) -> None:
        store = getattr(self, "_postprocess", None)
        conn = getattr(store, "_conn", None)
        if conn is not None:
            lock = getattr(store, "_lock", None)
            try:
                if lock is not None:
                    with lock:
                        conn.execute("PRAGMA shrink_memory")
                else:
                    conn.execute("PRAGMA shrink_memory")
            except Exception:
                pass
        with self._lock:
            if hasattr(self, "_doc_preview_cache") and isinstance(self._doc_preview_cache, dict):
                self._doc_preview_cache.clear()
            self._cached_tasks_token = None
            self._cached_tasks_view = None
            self._cached_notification_token = None
            self._cached_notification_rows = None
            self._cached_all_tasks_token = None
            self._cached_all_tasks_rows = None
            self._cached_manifests_token = None
            self._cached_manifests_map = None
            if hasattr(self, "_postprocess_threads") and isinstance(self._postprocess_threads, list):
                self._postprocess_threads = [t for t in self._postprocess_threads if t.is_alive()]

    def reclaim_memory(self) -> None:
        """Clear Bridge in-memory caches and reclaim postprocess/search memory."""
        self.reclaim_postprocess_memory()
        doc_index = getattr(self.controller, "__dict__", {}).get("_document_index")
        if doc_index is not None and callable(getattr(doc_index, "clear", None)):
            doc_index.clear()

    def _fallback_resource_status(self) -> dict:
        settings = self.controller.settings
        try:
            idle_minutes = max(0, min(int(settings.get("idle_curb_minutes", 15)), 1440))
        except (TypeError, ValueError):
            idle_minutes = 15
        idle_mode = str(settings.get("idle_curb_mode") or "standard")
        if idle_mode not in ("standard", "deep"):
            idle_mode = "standard"
        api_provider = getattr(self, "_local_api", None)
        api = api_provider() if callable(api_provider) else None
        worker = getattr(self, "worker", None)
        worker_running = bool(worker is not None and getattr(worker, "running", False))
        local_api_running = bool(api is not None and getattr(api, "running", False))
        return {
            "state": "active",
            "curbed": False,
            "curb_level": "",
            "idle_curb_minutes": idle_minutes,
            "idle_curb_mode": idle_mode,
            "worker_running": worker_running,
            "worker_idle_suspended": False,
            "local_api_running": local_api_running,
            "local_api_idle_suspended": False,
            "media_preview_running": self.media_preview_running(),
            "busy": False,
            "busy_reasons": [],
            "pending_curb": False,
            "pending_curb_mode": "",
            "window_minutes": 0,
            "window_remaining_minutes": 0,
            "window_mode": "",
            "last_curbed_at": None,
            "last_curb_actions": [],
            "curb_count": 0,
            "label": "正常待命",
            "summary": (
                f"空闲 {idle_minutes} 分钟后自动收束"
                if idle_minutes > 0
                else "自动收束已关闭（可在下方开启闲置收束或临时限时）"
            ),
        }

    def _resource_push_snapshot(self) -> dict:
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            return guard.push_snapshot()
        return self._fallback_resource_status()

    def get_bootstrap(self) -> dict:
        worker_state = self._worker_state()
        resources_state = self._resource_push_snapshot()
        with self._lock:
            self._last_push_digest = None
            self._last_push_fast_key = None
            self._cached_tasks_token = None
            self._cached_tasks_view = None
            self._cached_all_tasks_token = None
            self._cached_all_tasks_rows = None
            self._cached_manifests_token = None
            self._cached_manifests_map = None
            rows = self.controller.task_rows()
            return {
                "settings": self._frontend_settings_view(),
                "tasks": self._tasks(rows),
                "summary": self._summary(rows),
                "worker": worker_state,
                "resources": resources_state,
                "version": APP_VERSION,
                "release_channel": RELEASE_CHANNEL,
                "window_chrome": self.get_window_chrome(),
                "launch_context": dict(self._launch_context()),
            }

    def get_tasks(self) -> list[dict]:
        with self._lock:
            return self._tasks()

    def get_notification_tasks(self) -> list[dict]:
        """Include linked downloads so their completion is not hidden by ASR."""
        with self._lock:
            token = self._db_change_token()
            if (
                token is not None
                and token == self._cached_notification_token
                and self._cached_notification_rows is not None
            ):
                return self._cached_notification_rows
            rows = []
            for job in self.controller.job_rows(include_archived=True):
                rows.append({
                    "task_id": f"job:{job['id']}", "kind": "transcription",
                    "status": job["status"], "updated_at": job.get("updated_at", ""),
                    "display_title": job.get("display_title") or job.get("source_title") or "转写任务",
                    "progress": job.get("progress"),
                    **{name: job.get(name) for name in (
                        "body_enabled_snapshot", "title_enabled_snapshot", "body_status", "title_status",
                        "body_quota_exceeded", "title_quota_exceeded",
                        "original_source_title", "optimized_source_title",
                    ) if name in job},
                })
            for download in self.controller.downloads.list(limit=None):
                downloaded = bool(download.get("downloaded_path"))
                rows.append({
                    "task_id": f"dl:{download['id']}", "kind": "download",
                    "linked_task_id": f"job:{download['job_id']}" if download.get("job_id") else "",
                    "status": "done" if downloaded else download["status"],
                    "updated_at": download.get("updated_at", ""),
                    "display_title": download.get("title") or "下载任务",
                    # 下载进度里程碑 toast 依赖该字段；缺失则只报开始/终态。
                    "progress": download.get("progress"),
                })
            if token is not None:
                self._cached_notification_token = token
                self._cached_notification_rows = rows
            return rows

    def get_summary(self) -> dict:
        with self._lock:
            return self._summary()

    def get_settings(self) -> dict:
        with self._lock:
            return self._frontend_settings_view()

    # ------------------------------------------------------------ subscription
    def _manual_payment_request(self, path: str, fields: dict | None = None) -> dict:
        """Bind manual requests to the verified full session, ignoring stale replies.

        A request or a submitted receipt never grants local entitlements. Only the
        existing signed subscription refresh may apply confirmed ledger changes.
        """
        from engine.device import device_id

        with self._lock:
            base, token, management = self._account_context()
            if not base or not token or management is not None:
                return {"ok": False, "code": "login_required", "error": "请先登录 FoilPage"}
            if error := self._work_entry_error():
                return error
            revision = self._account_revision
            user = str(self.controller.settings.get("account_user_id") or "")
            payload = {**(fields or {}), "login_token": token,
                       "device_id": device_id(str(self.settings_store.base_dir))}
        result = self._account_request(base, "/v1/manual-payments/" + path, payload)
        with self._lock:
            if (revision != self._account_revision or not self._account_context_current(base, token, management)
                    or user != str(self.controller.settings.get("account_user_id") or "")
                    or self._work_entry_error() is not None):
                return {"ok": False, "code": "stale_account", "error": "登录已变更，请重新打开支付申请"}
        if result.get("ok") is not True:
            return {"ok": False, "error": str(result.get("error") or "支付申请未完成")[:300],
                    **({"status": "invalid"} if result.get("status") == "invalid" else {})}
        if path == "config":
            return result
        if path == "list":
            if not isinstance(result.get("requests"), list):
                return {"ok": False, "error": "支付申请响应无效"}
            return {"ok": True, "requests": [public for item in result["requests"][:20]
                    if (public := _public_manual_payment_request(item)) is not None]}
        public = _public_manual_payment_request(result.get("request"))
        if public is None or (fields and fields.get("request_id") and public["request_id"] != fields["request_id"]):
            return {"ok": False, "error": "支付申请响应无效"}
        if path == "create" and (public["snapshot"]["plan_id"] != fields["plan_id"] or public["snapshot"]["period"] != fields["period"]):
            return {"ok": False, "error": "支付报价与所选套餐不一致"}
        return {"ok": True, "request": public, "repeated": result.get("repeated") is True}

    def get_manual_payment_config(self) -> dict:
        result = self._manual_payment_request("config")
        if result.get("ok") is not True:
            return result
        contract = _public_manual_payment_contract(result)
        qr = result.get("qr_data_url")
        # No remote image requests or active SVG supplied through payment config.
        safe_qr = ""
        if isinstance(qr, str) and len(qr) <= 131072:
            match = re.fullmatch(r"data:image/(png|jpeg);base64,([A-Za-z0-9+/]+={0,2})", qr)
            if match:
                import base64
                try:
                    pixels = base64.b64decode(match[2], validate=True)
                    if ((match[1] == "png" and pixels.startswith(b"\x89PNG\r\n\x1a\n"))
                            or (match[1] == "jpeg" and pixels.startswith(b"\xff\xd8\xff"))):
                        safe_qr = qr
                except ValueError:
                    pass
        return {"ok": True, **contract, "qr_data_url": safe_qr,
                "instructions": str(result.get("instructions") or "")[:2000],
                "recipient_label": str(result.get("recipient_label") or "")[:100]}

    def list_manual_payment_requests(self) -> dict:
        return self._manual_payment_request("list", {"limit": 20})

    def create_manual_payment_request(self, plan_id: str, period: str, client_request_id: str) -> dict:
        if plan_id not in ("standard", "advanced") or period not in ("month", "year"):
            return {"ok": False, "error": "请选择已开放的套餐与周期"}
        if not isinstance(client_request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", client_request_id):
            return {"ok": False, "error": "支付申请编号无效"}
        return self._manual_payment_request("create", {"plan_id": plan_id, "period": period,
                                                       "client_request_id": client_request_id})

    def submit_manual_payment_request(self, request_id: str, transaction_id: str) -> dict:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id):
            return {"ok": False, "error": "支付申请编号无效"}
        receipt = str(transaction_id or "").strip()
        if not re.fullmatch(r"[0-9]{16,64}", receipt):
            return {"ok": False, "error": "请填写支付宝账单中的完整交易号"}
        return self._manual_payment_request("submit", {"request_id": request_id, "transaction_id": receipt})

    def get_manual_payment_request(self, request_id: str) -> dict:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id):
            return {"ok": False, "error": "支付申请编号无效"}
        return self._manual_payment_request("status", {"request_id": request_id})

    def cancel_manual_payment_request(self, request_id: str) -> dict:
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", request_id):
            return {"ok": False, "error": "支付申请编号无效"}
        return self._manual_payment_request("cancel", {"request_id": request_id})

    def get_subscription_plans(self) -> list[dict]:
        return plans()

    def _alipay_order_request(self, action: str, fields: dict | None = None) -> dict:
        from engine.device import device_id
        with self._lock:
            base, token, management = self._account_context()
            if not base or not token or management is not None:
                return {"ok": False, "code": "login_required", "error": "请先登录 FoilPage"}
            if error := self._work_entry_error():
                return error
            context = (base, token, str(self.controller.settings.get("account_user_id") or ""), self._account_revision)
            payload = {**(fields or {}), "login_token": token, "device_id": device_id(str(self.settings_store.base_dir))}
            version = subscription_status(self.controller.settings, device_id=payload["device_id"])["billing_version"]
            if action == "create" and (fields["period"] == "once") != (version == 2):
                return {"ok": False, "error": "报价版本已变化，请刷新后重新选择"}
        response = self._account_request(base, f"/v{version}/alipay/orders/" + action, payload)
        with self._lock:
            if (not self._account_context_current(base, token, management)
                    or context[2:] != (str(self.controller.settings.get("account_user_id") or ""), self._account_revision)
                    or self._work_entry_error() is not None):
                self._alipay_cashiers = {}
                return {"ok": False, "code": "stale_account", "error": "登录已变更，请重新打开支付宝"}
            if response.get("ok") is not True:
                return {"ok": False, "error": str(response.get("error") or "支付操作未完成")[:300]}
            if action == "config":
                if response.get("billing_version", 1) != version:
                    return {"ok": False, "error": "请先同步账户，再重新获取报价"}
                return {"ok": True, **_public_alipay_contract(response)}
            if action == "list":
                if not isinstance(response.get("orders"), list):
                    return {"ok": False, "error": "订单响应无效"}
                return {"ok": True, "orders": [public for item in response["orders"][:20]
                        if (public := _public_alipay_order(item)) is not None]}
            order = _public_alipay_order(response.get("order"))
            if (order is None or (fields and fields.get("order_id") and fields["order_id"] != order["order_id"])
                    or (action == "create" and (order["snapshot"]["plan_id"] != fields["plan_id"]
                                               or order["snapshot"]["period"] != fields["period"]))):
                return {"ok": False, "error": "订单响应与所选套餐不一致"}
            cache = {identifier: value for identifier, value in getattr(self, "_alipay_cashiers", {}).items()
                     if value["context"] == context and value["deadline"] > datetime.now(timezone.utc).timestamp()}
            if order["status"] in ("closed", "credited", "refund_review"):
                cache.pop(order["order_id"], None)
            elif "cashier_url" in response:
                deadline = _alipay_cashier_expiry(base, response.get("cashier_url"), response.get("cashier_expires_at"))
                if deadline is None:
                    cache.pop(order["order_id"], None)
                    self._alipay_cashiers = cache
                    return {"ok": False, "error": "收银台地址无效，请重新获取订单"}
                cache[order["order_id"]] = {"context": context, "url": response["cashier_url"], "deadline": deadline}
                if len(cache) > 20:
                    cache.pop(next(iter(cache)))
            self._alipay_cashiers = cache
            cached = cache.get(order["order_id"])
            available = bool(cached and cached["context"] == context
                             and cached["deadline"] > datetime.now(timezone.utc).timestamp())
            result = {"ok": True, "order": order, "repeated": response.get("repeated") is True,
                      "cashier_available": available, "query_pending": response.get("query_pending") is True}
            if available:
                result["cashier_expires_at"] = datetime.fromtimestamp(cached["deadline"], timezone.utc).isoformat()
            delay = response.get("retry_after")
            if isinstance(delay, int) and not isinstance(delay, bool) and 0 < delay <= 300:
                result["retry_after"] = delay
            return result

    def get_alipay_payment_config(self) -> dict:
        return self._alipay_order_request("config")

    def list_alipay_orders(self) -> dict:
        return self._alipay_order_request("list", {"limit": 20})

    def create_alipay_order(self, plan_id: str, period: str, client_request_id: str) -> dict:
        if not ((plan_id in ("standard", "advanced") and period in ("month", "year"))
                or (isinstance(plan_id, str) and plan_id in _PACK_PLANS and period == "once")):
            return {"ok": False, "error": "请选择已开放的套餐与周期"}
        if not isinstance(client_request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", client_request_id):
            return {"ok": False, "error": "订单申请编号无效"}
        return self._alipay_order_request("create", {"plan_id": plan_id, "period": period, "client_request_id": client_request_id})

    def get_alipay_order(self, order_id: str, resume_payment: bool = False) -> dict:
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", order_id):
            return {"ok": False, "error": "订单编号无效"}
        if not isinstance(resume_payment, bool):
            return {"ok": False, "error": "支付操作无效"}
        return self._alipay_order_request("status", {"order_id": order_id,
                                                  **({"resume_payment": True} if resume_payment else {})})

    def query_alipay_order(self, order_id: str) -> dict:
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", order_id):
            return {"ok": False, "error": "订单编号无效"}
        return self._alipay_order_request("query", {"order_id": order_id})

    def open_alipay_cashier(self, order_id: str) -> dict:
        import webbrowser
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", order_id):
            return {"ok": False, "error": "订单编号无效"}
        with self._lock:
            base, token, management = self._account_context()
            context = (base, token, str(self.controller.settings.get("account_user_id") or ""), self._account_revision)
            cached = getattr(self, "_alipay_cashiers", {}).get(order_id) if isinstance(order_id, str) else None
            if (not token or management is not None or self._work_entry_error() is not None
                    or (cached and cached["context"] != context)):
                self._alipay_cashiers = {}
                return {"ok": False, "error": "请重新打开订单获取收银台"}
            if not cached:
                return {"ok": False, "error": "请重新打开订单获取收银台"}
            if cached["deadline"] <= datetime.now(timezone.utc).timestamp():
                self._alipay_cashiers.pop(order_id, None)
                return {"ok": False, "error": "收银台已过期，请重新获取"}
            # The page supplies an order ID, never an arbitrary browser URL.
            try:
                opened = webbrowser.open(cached["url"])
            except Exception:
                opened = False
            return {"ok": bool(opened), **({"error": "无法打开浏览器，请重试"} if not opened else {})}

    def get_subscription_status(self) -> dict:
        result = self._subscription_status_locked()
        # 自愈（2026-11-02）：本地 license 过期/校验失败但登录令牌仍有效时，
        # 先同步续期一次再复评——登录会话有 30 天，掉的只是 license 时
        # 不应把用户顶到登录墙。
        if result.get("license_verified") is False and str(
                self.controller.settings.get("account_login_token") or "").strip():
            import time as _time
            with self._lock:
                due = _time.monotonic() - self._license_selfheal_at >= 60
                if due:
                    self._license_selfheal_at = _time.monotonic()
            if due:
                log.info("本地 license 失效但登录令牌存在，尝试同步续期自愈")
                self.refresh_subscription()
                result = self._subscription_status_locked()
        return result

    def _subscription_status_locked(self) -> dict:
        from engine.device import device_id
        with self._lock:
            current_device = device_id(getattr(self.settings_store, "base_dir", "") or ".") if self.controller.settings.get("subscription_license_public_key") else None
            result = subscription_status(self.controller.settings, device_id=current_device)
            base = str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/")
            service = self._subscription_service if self._subscription_service_base == base else None
            raw_relay = (service or {}).get("agent_relay")
            relay = raw_relay if isinstance(raw_relay, dict) else {}
            # 托管模型目录（1.3.12；2026-11-16 目录驱动）：服务端 /v1/health
            # 下发的已复核模型含中文标签与积分倍率，直接驱动设置页下拉——
            # 服务端加档客户端零改动；旧服务端无 label/multiplier 时优雅降级。
            hosted_models = [
                {
                    "model": str(item.get("model") or ""),
                    "policy_version": str(item.get("policy_version") or ""),
                    **({"label": str(item["label"])} if item.get("label") else {}),
                    **({"cost_multiplier": item["cost_multiplier"]} if isinstance(item.get("cost_multiplier"), (int, float)) else {}),
                }
                for item in (relay.get("models") if isinstance(relay.get("models"), list) else [])
                if isinstance(item, dict) and item.get("model")
            ]
            if not hosted_models and isinstance(relay.get("model"), str) and relay["model"]:
                legacy = {"model": relay["model"], "policy_version": ""}
                if type(relay.get("cost_multiplier")) in (int, float):
                    legacy["cost_multiplier"] = relay["cost_multiplier"]
                hosted_models.append(legacy)
            preferred = str(self.controller.settings.get("agent_hosted_model") or "").strip()
            if result["order_review"]["paused"]:
                code, reason = "order_review_paused", "订单权益正在复核，托管已暂停"
            elif self._work_entry_error():
                code, reason = "login_required", "云端托管 AI 需要先登录 FoilPage 账号"
            elif not base:
                code, reason = "service_unconfigured", "尚未配置托管服务地址"
            elif not (result["active"] or result["unlimited_credits"] or result["billing_version"] == 2):
                code, reason = "subscription_required", "当前账号没有有效的云端托管权益"
            elif not result["unlimited_credits"] and result["agent_usage_remaining"] <= 0:
                code, reason = "quota_exceeded", "可用积分为零，请到订阅页同步余额"
            elif not service:
                code, reason = "service_unchecked", "尚未检查托管服务，首次使用时将自动检查"
            elif relay.get("configured") is not True or relay.get("stage_protocol") != "v1":
                code, reason = "service_unavailable", "托管服务暂不可用，请重新检查服务"
            elif preferred and not any(item["model"] == preferred for item in hosted_models):
                code, reason = "model_unavailable", "所选托管模型不可用，请在设置中重新选择"
            else:
                code, reason = "ready", ""
            result.update(hosted_agent_ready=code == "ready", hosted_agent_state=code,
                          hosted_agent_reason=reason, hosted_agent_models=hosted_models)
            return result

    def _prepare_hosted_service(self) -> dict | None:
        """Probe only on explicit AI actions. Never hold the bridge lock during HTTP."""
        def selection():
            settings = self.controller.settings
            return (self._account_revision, settings.get("account_user_id"), settings.get("subscription_server_url"),
                    settings.get("agent_billing_mode"), settings.get("agent_hosted_model"))

        with self._lock:
            if self.controller.settings.get("agent_billing_mode") != "hosted":
                return None
            state = self._subscription_status_locked()["hosted_agent_state"]
            if state not in {"service_unchecked", "service_unavailable", "model_unavailable", "ready"}:
                return None
            if state == "ready" and time.monotonic() - self._subscription_service_checked < 300:
                return None
            request = selection()
        self.check_subscription_service()
        with self._lock:
            if selection() != request:
                return {"ok": False, "code": "selection_changed", "error": "账户或托管模型已改变，请重新确认任务"}
        return None

    def _hosted_entry_error(self) -> dict | None:
        # Recheck current account and selected model after the asynchronous probe.
        status = self._subscription_status_locked()
        if not status["hosted_agent_ready"]:
            return {"ok": False, "code": status["hosted_agent_state"], "error": status["hosted_agent_reason"]}
        return None

    # ---------------------------------------------------- local video / chrome
    def _preview_server(self):
        from app.media_preview import MediaPreviewServer
        if self._media_preview is None:
            base = Path(str(self.settings_store.base_dir))
            self._media_preview = MediaPreviewServer(
                self.controller.media,
                base / "cache" / "video-covers",
                ffmpeg_path=str(self.controller.settings.get("ffmpeg_path") or ""),
                on_playback_activity=self._note_video_playback_activity,
            )
        return self._media_preview

    @staticmethod
    def _video_display_title(media: dict, downloads: list[dict] | None) -> str:
        if downloads:
            for row in downloads:
                title = str(row.get("title") or "").strip()
                if title:
                    return title
        return os.path.splitext(str(media.get("filename") or ""))[0]

    def _default_managed_download_roots(self) -> tuple[Path, ...]:
        roots: list[Path] = []
        dl_dir = self.controller.settings.get("download_dir") if isinstance(getattr(self.controller, "settings", None), dict) else None
        if dl_dir:
            roots.append(Path(str(dl_dir)).expanduser().resolve())
        store = getattr(self.controller, "settings_store", None)
        base_dir = getattr(store, "base_dir", None) if store is not None else None
        if base_dir:
            roots.append((Path(str(base_dir)) / "downloads").expanduser().resolve())
        return tuple(roots)

    def _build_downloaded_videos_locked(self, *, force_scan: bool = False, skip_scan: bool = False) -> dict:
        jobs = self.controller.queue.list_jobs()
        # Import and enqueue persist canonical paths. Build the history
        # index lexically so offline sources stay cheap to list.
        source_keys: dict[str, str] = {}

        def source_key(source: str) -> str:
            if source not in source_keys:
                source_keys[source] = os.path.normcase(os.path.abspath(os.path.expanduser(source)))
            return source_keys[source]

        jobs_by_source: dict[str, list[str]] = {}
        for job in jobs:
            jobs_by_source.setdefault(source_key(job["source_path"]), []).append(f"job:{job['id']}")
        if skip_scan:
            scan = self.controller.video_catalog.snapshot()
        else:
            excluded = [row['source_path'] for row in jobs
                        if row['status'] in {'queued', 'running', 'retryable'}]
            excluded.extend(self.controller.downloads.active_paths())
            scan = self.controller.video_catalog.request_scan(self.controller.settings, force=force_scan, exclude_paths=excluded)
        videos = self.controller.media.list_media(media_type="video")
        grouped = self.controller.downloads.by_media(media["id"] for media in videos)
        active_paths = self._active_job_paths(jobs)
        resolved_roots = self._default_managed_download_roots()
        root_cache: dict[str, Path] = {}
        dir_cache: dict[str, bool] = {}
        preview = self._preview_server()
        from app.media_preview import MediaPreviewServer
        fast_thumb = type(preview) is MediaPreviewServer and "thumbnail_url" not in preview.__dict__
        combing_lookup = getattr(preview, "combing_status", None)
        running_deint = getattr(self, "_deinterlace_active", None)
        active_deint = running_deint if isinstance(running_deint, set) else set()
        # Index non-derived videos by (parent_dir, stem) so legacy or unmanaged
        # repaired copies without explicit source_media_id can still pair cleanly.
        origin_by_dir_stem: dict[tuple[str, str], str] = {}
        for media in videos:
            rel_rows = grouped.get(media["id"], [])
            if self._is_derived_decomb_media(media, rel_rows):
                continue
            src_path = str(media.get("source_path") or "")
            if not src_path:
                continue
            dir_key = os.path.normcase(os.path.dirname(src_path))
            stem_key = Path(src_path).stem.casefold()
            if stem_key:
                origin_by_dir_stem.setdefault((dir_key, stem_key), media["id"])
        items = []
        for media in videos:
            related = grouped.get(media["id"], [])
            download = related[0] if related else {}
            source = media["source_path"]
            links = list(jobs_by_source.get(source_key(source), []))
            for row in related:
                links.append(f"dl:{row['id']}")
                if row.get("job_id"):
                    links.append(f"job:{row['job_id']}")
            task_ids = list(dict.fromkeys(links))
            parent = os.path.dirname(source)
            if parent:
                parent_ok = dir_cache.get(parent)
                if parent_ok is None:
                    parent_ok = os.path.isdir(parent)
                    dir_cache[parent] = parent_ok
                available = parent_ok and os.path.isfile(source)
            else:
                available = os.path.isfile(source)
            if available:
                try:
                    thumbnail = (
                        preview.thumbnail_url_for_verified_video(media["id"])
                        if fast_thumb
                        else preview.thumbnail_url(media["id"])
                    )
                except (FileNotFoundError, OSError, ValueError):
                    thumbnail, available = "", False
            else:
                thumbnail = ""
            action = self._video_delete_policy(
                media, related, active_paths,
                resolved_roots=resolved_roots, is_available=available, root_cache=root_cache,
            )
            duration_sec = media.get("duration_sec")
            if available and duration_sec is None:
                from engine.media_store import mp4_duration_sec

                probed_dur = mp4_duration_sec(Path(source))
                if probed_dur is not None:
                    duration_sec = probed_dur
                    updater = getattr(self.controller.media, "update_duration_if_missing", None)
                    if callable(updater):
                        try:
                            updater(media["id"], probed_dur)
                        except Exception:
                            pass
            combing = combing_lookup(media["id"]) if available and callable(combing_lookup) else None
            combing_detected = bool(isinstance(combing, dict) and combing.get("detected"))
            raw_issues = combing.get("issues") if isinstance(combing, dict) and isinstance(combing.get("issues"), list) else []
            video_issues = list(raw_issues)
            if combing_detected and "combing" not in video_issues:
                video_issues.insert(0, "combing")
            hdr_info = combing.get("hdr") if isinstance(combing, dict) and isinstance(combing.get("hdr"), dict) else {}
            bars_info = combing.get("black_bars") if isinstance(combing, dict) and isinstance(combing.get("black_bars"), dict) else {}
            aud_info = combing.get("audio") if isinstance(combing, dict) and isinstance(combing.get("audio"), dict) else {}
            video_health = {
                "checked": isinstance(combing, dict),
                "combing": combing_detected,
                "combing_kind": str(combing.get("kind") or "") if combing_detected else "",
                "combing_period_px": float(combing.get("period_px") or 0.0) if combing_detected else 0.0,
                "hdr": bool(hdr_info.get("detected")),
                "hdr_transfer": str(hdr_info.get("transfer") or ""),
                "black_bars": bool(bars_info.get("detected")),
                "crop_rect": str(bars_info.get("crop") or ""),
                "audio_one_sided": bool(aud_info.get("one_sided")),
                "audio_channel": str(aud_info.get("active_channel") or ""),
                "audio_low_volume": bool(aud_info.get("low_volume")),
                "lufs": aud_info.get("lufs"),
            }
            display_title = self._video_display_title(media, related)
            explicit_source_id = ""
            explicit_repair_label = ""
            preserved_source_url = ""
            for row in related:
                opts = row.get("options") if isinstance(row.get("options"), dict) else {}
                if not explicit_source_id and opts.get("source_media_id"):
                    explicit_source_id = str(opts.get("source_media_id") or "").strip()
                if not explicit_repair_label and opts.get("repair_label"):
                    explicit_repair_label = str(opts.get("repair_label") or "").strip()
                if not preserved_source_url and opts.get("original_source_url"):
                    preserved_source_url = str(opts.get("original_source_url") or "").strip()
            if isinstance(combing, dict):
                if not explicit_source_id and combing.get("source_media_id"):
                    explicit_source_id = str(combing.get("source_media_id") or "").strip()
                if not explicit_repair_label and combing.get("repair_label"):
                    explicit_repair_label = str(combing.get("repair_label") or "").strip()
            if explicit_source_id == media["id"]:
                explicit_source_id = ""
            is_repaired_copy = bool(
                self._is_derived_decomb_media(media, related)
                or (isinstance(combing, dict) and combing.get("derived_from_repair"))
                or explicit_source_id
            )
            repair_source_id = explicit_source_id
            if is_repaired_copy and not repair_source_id:
                base_stem = self._strip_repair_stem_suffix(Path(source).stem)
                if base_stem:
                    candidate_id = origin_by_dir_stem.get(
                        (os.path.normcase(parent), base_stem.casefold()),
                        "",
                    )
                    if candidate_id and candidate_id != media["id"]:
                        repair_source_id = candidate_id
            repair_label = (
                explicit_repair_label or self._infer_repair_label(source, display_title)
                if is_repaired_copy
                else ""
            )
            raw_source_url = str(download.get("url") or "")
            if raw_source_url.startswith(("foilpage://repair/", "foilpage://deinterlace/")):
                effective_source_url = preserved_source_url
            else:
                effective_source_url = raw_source_url
            items.append({"id": media["id"], "title": display_title,
                          "source": download.get("platform_hint") or "本地导入", "source_url": effective_source_url,
                          "downloaded_at": download.get("updated_at") or media.get("created_at"),
                          "duration_seconds": duration_sec, "available": available,
                          "source_path": source, "task_ids": task_ids,
                          "thumbnail_url": thumbnail,
                          "combing_detected": combing_detected,
                          "combing_kind": str(combing.get("kind") or "") if combing_detected else "",
                          "combing_period_px": float(combing.get("period_px") or 0.0) if combing_detected else 0.0,
                          "video_issues": video_issues,
                          "video_health": video_health,
                          "deinterlacing": media["id"] in active_deint,
                          "is_repaired_copy": is_repaired_copy,
                          "repair_source_id": repair_source_id,
                          "repair_label": repair_label,
                          **action})
        # Inherit original webpage URL onto repaired copies when their own download
        # record only carries an internal foilpage://repair/... URI.
        items_by_id = {entry["id"]: entry for entry in items}
        for entry in items:
            if not entry["is_repaired_copy"] or entry["source_url"]:
                continue
            cursor = entry["repair_source_id"]
            seen: set[str] = {entry["id"]}
            while cursor and cursor not in seen:
                seen.add(cursor)
                ancestor = items_by_id.get(cursor)
                if ancestor is None:
                    break
                if ancestor.get("source_url"):
                    entry["source_url"] = ancestor["source_url"]
                    break
                cursor = ancestor.get("repair_source_id") or ""
        return {"ok": True, "items": items, "total": len(items), "scan": scan}

    def get_downloaded_videos(self, force_scan: bool = False) -> dict:
        if type(force_scan) is not bool:
            return {"ok": False, "error": "视频刷新参数无效"}
        with self._lock:
            return self._build_downloaded_videos_locked(force_scan=force_scan, skip_scan=False)

    def get_video_scan_status(self) -> dict:
        scan = self.controller.video_catalog.snapshot()
        return {"ok": True, "scan": scan, "catalog_revision": scan['revision']}

    def cancel_video_scan(self) -> dict:
        scan = self.controller.video_catalog.cancel_scan()
        return {"ok": True, "scan": scan, "catalog_revision": scan['revision']}

    def get_failed_task_retention(self) -> dict:
        return self.controller.failed_task_retention.preview(self.controller.settings)

    @staticmethod
    def _resolved_video_path(path: Path) -> Path:
        try:
            return path.resolve()
        except (OSError, RuntimeError, ValueError):
            return path

    def _active_job_paths(self, jobs: list[dict]) -> set[Path]:
        paths = set()
        for job in jobs:
            if job["status"] in {"queued", "running", "retryable"}:
                path = Path(job["source_path"])
                paths.add(path)
                paths.add(self._resolved_video_path(path))
        return paths

    def _video_delete_policy(
        self, media: dict, downloads: list[dict], active_paths: set[Path], *,
        resolved_roots: tuple[Path, ...] | None = None,
        is_available: bool | None = None,
        root_cache: dict[str, Path] | None = None,
    ) -> dict:
        if any(row["status"] not in TERMINAL_STATUSES for row in downloads):
            return {"deletable": False, "delete_label": "删除视频", "deletion_note": "视频正在转写，请在任务结束或取消后删除。"}
        path: Path | None = None
        if active_paths:
            path = Path(media["source_path"]).expanduser().absolute()
            if path in active_paths or self._resolved_video_path(path) in active_paths:
                return {"deletable": False, "delete_label": "删除视频", "deletion_note": "视频正在转写，请在任务结束或取消后删除。"}
        available = (
            (path if path is not None else Path(media["source_path"]).expanduser().absolute()).is_file()
            if is_available is None
            else is_available
        )
        if not available:
            return {
                "deletable": True,
                "delete_label": "移除记录",
                "deletion_note": "文件已不在原位置，仅移除视频库记录，保留转写任务与文本结果。",
                "delete_file": False,
            }
        owned = False
        if downloads:
            if path is None:
                path = Path(media["source_path"]).expanduser().absolute()
            if not path.is_symlink():
                path_resolved = path.resolve()
                if path_resolved == path:
                    owned = any(
                        self.controller.is_managed_download(
                            path, media, row,
                            resolved_roots=resolved_roots,
                            path_resolved=path_resolved,
                            root_cache=root_cache,
                        )
                        for row in downloads
                    )
        label = "删除视频" if owned else "从视频库移除"
        note = ("删除下载的视频文件，保留转写任务与文本结果。" if owned else
                "从视频库移除，保留本地原文件、转写任务与文本结果。")
        return {"deletable": True, "delete_label": label, "deletion_note": note, "delete_file": owned}

    def open_video_location(self, media_id: str) -> dict:
        from engine.media_store import MediaStoreError
        with self._lock:
            try:
                media = self.controller.media.get_media(str(media_id))
                if media["media_type"] != "video":
                    raise ValueError("not a video")
                return self.open_path(media["source_path"])
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "视频文件已移走或不存在。"}

    def _bump_video_catalog_revision(self, *, push: bool = True) -> int:
        with self._lock:
            rev = int(getattr(self, "_video_catalog_revision", 0)) + 1
            self._video_catalog_revision = rev
        if push and self._window() is not None and not self._postprocess_stop.is_set():
            threading.Thread(target=self.push_state, name="foilpage-video-rev-push", daemon=True).start()
        return rev

    @staticmethod
    def _strip_repair_stem_suffix(stem: str) -> str:
        match = re.match(
            r"^(?P<base>.+?)-(?:去拉丝|去横纹|已修复)(?:-(?:\d+|[a-f0-9]{8}))?$",
            str(stem or ""),
        )
        return match.group("base") if match else ""

    @staticmethod
    def _repair_actions_from_options(opts: dict | None) -> list[str]:
        if not isinstance(opts, dict):
            return []
        actions: list[str] = []
        if opts.get("decomb"):
            actions.append("combing")
        if opts.get("hdr_to_sdr"):
            actions.append("hdr")
        if opts.get("crop_bars") and opts.get("crop_rect"):
            actions.append("black_bars")
        if opts.get("audio_mono_fix"):
            actions.append("audio_one_sided")
        if opts.get("audio_loudnorm"):
            actions.append("audio_low_volume")
        if int(opts.get("rotate") or 0) in (90, 180, 270) or opts.get("flip_h") or opts.get("aspect"):
            actions.append("geometry")
        return actions

    @classmethod
    def _repair_label_from_options(cls, opts: dict | None) -> str:
        actions = cls._repair_actions_from_options(opts)
        if not actions:
            return "已修复"
        action_set = set(actions)
        if action_set == {"combing"}:
            return "已去横纹"
        if action_set == {"hdr"}:
            return "已转 SDR"
        if action_set == {"black_bars"}:
            return "已裁黑边"
        if action_set <= {"audio_one_sided", "audio_low_volume"}:
            return "已修音频"
        if action_set == {"geometry"}:
            return "已调画面"
        return "已修复"

    @staticmethod
    def _infer_repair_label(source_path: str, title: str = "") -> str:
        stem = Path(str(source_path or "")).stem
        if stem.endswith(("-去拉丝", "-去横纹")) or re.search(
            r"-(?:去拉丝|去横纹)-(?:\d+|[a-f0-9]{8})$", stem,
        ):
            return "已去横纹"
        if str(title or "").endswith(("（去横纹）", "（去拉丝）")):
            return "已去横纹"
        return "已修复"

    @staticmethod
    def _is_derived_decomb_media(media: dict, downloads: list[dict]) -> bool:
        stem = Path(str(media.get("source_path") or media.get("filename") or "")).stem
        if stem.endswith(("-去拉丝", "-去横纹", "-已修复")) or re.search(
            r"-(?:去拉丝|去横纹|已修复)-(?:\d+|[a-f0-9]{8})$", stem,
        ):
            return True
        for row in downloads:
            url = str(row.get("url") or "")
            opts = row.get("options") if isinstance(row.get("options"), dict) else {}
            if (
                url.startswith(("foilpage://deinterlace/", "foilpage://repair/"))
                or opts.get("derived_from_deinterlace")
                or opts.get("derived_from_repair")
            ):
                return True
        return False

    @staticmethod
    def _format_video_issue_labels(issues: list[str]) -> str:
        mapping = {
            "combing": "横纹",
            "hdr": "HDR 泛白",
            "black_bars": "黑边",
            "audio_one_sided": "单边声道",
            "audio_low_volume": "音量偏小",
        }
        labels = [mapping[k] for k in issues if k in mapping]
        return "、".join(labels) if labels else "画质异常"

    def detect_video_combing(self, media_id: str, force: bool = False) -> dict:
        """Detect native interlacing or rescaled baked horizontal stripes on a registered video."""
        from engine.media_store import MediaStoreError

        item_key = str(media_id or "").strip()
        if not item_key:
            return {"ok": False, "error": "缺少视频标识。"}
        with self._lock:
            try:
                media = self.controller.media.get_media(item_key)
                if media["media_type"] != "video":
                    return {"ok": False, "error": "仅支持视频文件横纹检测。"}
                source = Path(media["source_path"]).expanduser()
                if not source.is_file():
                    return {"ok": False, "error": "视频文件已移走或不存在。"}
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "视频文件不存在或未登记。"}
            preview = self._preview_server()
            prev = preview.combing_status(item_key, source)
        report = preview.detect_combing(media, source, force=bool(force))
        prev_issues = list(prev.get("issues") or []) if isinstance(prev, dict) else []
        curr_issues = list(report.get("issues") or [])
        if (
            (prev is None and (report.get("detected") or curr_issues))
            or (
                isinstance(prev, dict)
                and (
                    bool(prev.get("detected")) != bool(report.get("detected"))
                    or prev_issues != curr_issues
                )
            )
        ):
            self._bump_video_catalog_revision()
        return {"ok": True, "media_id": item_key, **report}

    def schedule_video_combing_check(self, media_id: str) -> None:
        """Run lightweight background combing detection after download or local import."""
        from engine.media_store import MediaStoreError

        item_key = str(media_id or "").strip()
        if not item_key or self._postprocess_stop.is_set():
            return
        with self._lock:
            policy = str(self.controller.settings.get("video_combing_policy") or "auto_repair")
            if policy not in ("auto_repair", "detect_only"):
                return
            try:
                media = self.controller.media.get_media(item_key)
                if media["media_type"] != "video":
                    return
                source = Path(media["source_path"]).expanduser()
                if not source.is_file():
                    return
                downloads = self.controller.downloads.by_media([item_key]).get(item_key, [])
                if self._is_derived_decomb_media(media, downloads):
                    return
            except (OSError, ValueError, MediaStoreError):
                return
            pending = getattr(self, "_combing_pending", None)
            if pending is None:
                pending = set()
                self._combing_pending = pending
            if item_key in pending:
                return
            pending.add(item_key)
            sem = getattr(self, "_combing_sem", None)
            if sem is None:
                sem = threading.BoundedSemaphore(1)
                self._combing_sem = sem
            preview = self._preview_server()
            raw_title = self._video_display_title(media, downloads) or source.stem

        def _probe_worker() -> None:
            from engine.video_combing import auto_repair_options_from_health, has_any_repair

            try:
                with sem:
                    if self._postprocess_stop.is_set():
                        return
                    report = preview.detect_combing(media, source)
                issues = list(report.get("issues") or [])
                if report.get("detected") and "combing" not in issues:
                    issues.insert(0, "combing")
                if self._postprocess_stop.is_set() or not issues:
                    return
                self._bump_video_catalog_revision()
                with self._lock:
                    current_policy = str(self.controller.settings.get("video_combing_policy") or "auto_repair")
                auto_opts = auto_repair_options_from_health(report)
                if current_policy == "auto_repair" and has_any_repair(auto_opts):
                    self._start_repair(item_key, options=auto_opts, auto_triggered=True)
                elif current_policy in ("auto_repair", "detect_only"):
                    issue_text = self._format_video_issue_labels(issues)
                    self._emit_notification(
                        "检测到视频画质问题",
                        f"「{raw_title[:48]}」检测到{issue_text}，播放时已提供一键修复预览与导出",
                        kind="deinterlace",
                        task_id=item_key,
                        failed=False,
                        target_view="videos",
                        system_category="postprocess",
                    )
            except Exception:
                log.exception("background combing detection failed for %s", item_key)
            finally:
                with self._lock:
                    pend = getattr(self, "_combing_pending", None)
                    if isinstance(pend, set):
                        pend.discard(item_key)

        thread = threading.Thread(target=_probe_worker, name=f"foilpage-comb-{item_key[:8]}", daemon=True)
        with self._lock:
            self._register_postprocess_thread(thread)
            thread.start()

    def deinterlace_video(self, media_id: str, mode: str = "auto") -> dict:
        """Create a de-combed MP4 copy next to the source video without touching the original."""
        return self._start_deinterlace(media_id, mode=mode, auto_triggered=False)

    def repair_video(self, media_id: str, options: dict | None = None) -> dict:
        """Create a single-pass repaired MP4 copy (decomb/HDR/crop/audio/rotate/flip/aspect)."""
        if options is not None and not isinstance(options, dict):
            return {"ok": False, "error": "视频修复参数无效。"}
        return self._start_repair(media_id, options=options or {}, auto_triggered=False)

    def _start_deinterlace(self, media_id: str, *, mode: str = "auto", auto_triggered: bool = False) -> dict:
        from engine.video_combing import normalize_decomb_mode

        norm_mode = normalize_decomb_mode(mode)
        return self._start_repair(
            media_id,
            options={"decomb": True, "decomb_mode": norm_mode},
            auto_triggered=auto_triggered,
        )

    def _start_repair(self, media_id: str, *, options: dict, auto_triggered: bool = False) -> dict:
        from engine.media_store import MediaStoreError
        from engine.video_combing import (
            auto_repair_options_from_health,
            build_repair_plan,
            empty_combing_report,
            has_any_repair,
            normalize_repair_options,
        )
        from app.media_preview import repair_video_file

        item_key = str(media_id or "").strip()
        if self._postprocess_stop.is_set():
            return {"ok": False, "error": "应用正在退出，请重新打开后再执行。"}

        with self._lock:
            try:
                media = self.controller.media.get_media(item_key)
                if media["media_type"] != "video":
                    return {"ok": False, "error": "仅支持视频文件画质修复。"}
                source = Path(media["source_path"]).expanduser()
                if not source.is_file():
                    return {"ok": False, "error": "视频文件已移走或不存在。"}
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "视频文件不存在或未登记。"}

            preview = self._preview_server()
            cached_health = preview.combing_status(item_key, source)
            raw_opts = dict(options) if isinstance(options, dict) else {}
            if not raw_opts and isinstance(cached_health, dict):
                raw_opts = auto_repair_options_from_health(cached_health)
                if not has_any_repair(raw_opts) and (cached_health.get("black_bars") or {}).get("detected"):
                    raw_opts = {"crop_bars": True, "crop_rect": (cached_health.get("black_bars") or {}).get("crop", "")}
            norm_opts = normalize_repair_options(raw_opts, health=cached_health)
            if not has_any_repair(norm_opts):
                return {"ok": False, "error": "请至少选择一项修复操作。"}

            active = getattr(self, "_deinterlace_active", None)
            if active is None:
                active = set()
                self._deinterlace_active = active
            if item_key in active:
                return {
                    "ok": True,
                    "already_running": True,
                    "message": "该视频正在修复中，完成后将通知你",
                }
            active.add(item_key)
            sem = getattr(self, "_deinterlace_sem", None)
            if sem is None:
                sem = threading.BoundedSemaphore(1)
                self._deinterlace_sem = sem
            ffmpeg_path = str(self.controller.settings.get("ffmpeg_path") or "")
            source_downloads = self.controller.downloads.by_media([item_key]).get(item_key, [])
            raw_title = self._video_display_title(media, source_downloads) or source.stem
            duration_sec = float(media.get("duration_sec") or 0.0)
            existing_rotation = int((cached_health or {}).get("rotation_deg") or 0) if isinstance(cached_health, dict) else 0
            resolved_roots = self._default_managed_download_roots()
            source_managed = any(
                self.controller.is_managed_download(source, media, row, resolved_roots=resolved_roots)
                for row in source_downloads
            )
            source_platform = str(source_downloads[0].get("platform_hint") or "generic") if source_downloads else "generic"
            original_source_url = ""
            for row in source_downloads:
                row_url = str(row.get("url") or "").strip()
                if row_url.startswith(("http://", "https://")):
                    original_source_url = row_url
                    break
                row_opts = row.get("options") if isinstance(row.get("options"), dict) else {}
                opt_url = str(row_opts.get("original_source_url") or "").strip()
                if opt_url.startswith(("http://", "https://")):
                    original_source_url = opt_url
                    break

            plan_preview = build_repair_plan(norm_opts, source_suffix=source.suffix, existing_rotation=existing_rotation)
            file_suffix = plan_preview["suffix"]
            display_tag = plan_preview["display_tag"]
            only_decomb = file_suffix == "-去横纹"
            need_probe_for_decomb = bool(
                norm_opts["decomb"]
                and norm_opts["decomb_mode"] == "auto"
                and norm_opts["decomb_period_px"] <= 0.0
                and cached_health is None
            )

            base_stem = source.stem
            candidate_stem = (
                base_stem
                if base_stem.endswith(("-去横纹", "-去拉丝", "-已修复"))
                else f"{base_stem}{file_suffix}"
            )
            reserved = getattr(self, "_deinterlace_targets", None)
            if reserved is None:
                reserved = set()
                self._deinterlace_targets = reserved
            target = source.parent / f"{candidate_stem}.mp4"
            counter = 2
            while (target.exists() or str(target).casefold() in reserved) and counter < 100:
                target = source.parent / f"{candidate_stem}-{counter}.mp4"
                counter += 1
            if target.exists() or str(target).casefold() in reserved:
                target = source.parent / f"{candidate_stem}-{uuid.uuid4().hex[:8]}.mp4"
            target_key = str(target).casefold()
            reserved.add(target_key)

        display_stem = (
            raw_title
            if raw_title.endswith(("（去横纹）", "（去拉丝）", "（已修复）"))
            else f"{raw_title}{display_tag}"
        )
        self._bump_video_catalog_revision()

        def _worker() -> None:
            ok = False
            imported_ok = False
            try:
                effective_opts = dict(norm_opts)
                effective_rot = existing_rotation
                with sem:
                    if self._postprocess_stop.is_set():
                        return
                    if need_probe_for_decomb:
                        probed = preview.detect_combing(media, source)
                        if self._postprocess_stop.is_set():
                            return
                        effective_rot = int(probed.get("rotation_deg") or 0)
                        effective_opts = normalize_repair_options(raw_opts, health=probed)
                    ok = repair_video_file(
                        source,
                        target,
                        options=effective_opts,
                        ffmpeg_path=ffmpeg_path,
                        duration_sec=duration_sec,
                        existing_rotation=effective_rot,
                        cancel_check=self._postprocess_stop.is_set,
                    )
                if ok and target.is_file() and not self._postprocess_stop.is_set():
                    repair_actions = self._repair_actions_from_options(effective_opts)
                    repair_label = self._repair_label_from_options(effective_opts)
                    with self._lock, self.controller.media_action_lock:
                        repaired = self.controller.media.import_file(str(target), display_name=display_stem)
                        imported_ok = True
                        cache_obj = getattr(preview, "combing_cache", None)
                        if cache_obj is not None:
                            derived_report = empty_combing_report("derived_repaired")
                            derived_report.update({
                                "derived_from_repair": True,
                                "source_media_id": item_key,
                                "repair_label": repair_label,
                                "repair_actions": repair_actions,
                            })
                            cache_obj.put(repaired.item["id"], target, derived_report)
                        if source_managed:
                            dl_opts = {
                                "quality": "best-available",
                                "audio_only": False,
                                "transcribe_after_download": False,
                                "derived_from_deinterlace": True,
                                "derived_from_repair": True,
                                "source_media_id": item_key,
                                "repair_label": repair_label,
                                "repair_actions": repair_actions,
                                "managed_download_root": str(target.parent),
                            }
                            if original_source_url:
                                dl_opts["original_source_url"] = original_source_url
                            dl_row = self.controller.downloads.create(
                                f"foilpage://repair/{repaired.item['id']}",
                                display_stem,
                                source_platform,
                                dl_opts,
                            )
                            self.controller.downloads.transition(dl_row["id"], "resolving")
                            self.controller.downloads.transition(dl_row["id"], "downloading")
                            self.controller.downloads.transition(
                                dl_row["id"], "imported",
                                downloaded_path=str(target),
                                media_id=repaired.item["id"],
                            )
                            self.controller.downloads.transition(
                                dl_row["id"], "done",
                                downloaded_path=str(target),
                                media_id=repaired.item["id"],
                            )
                    self._bump_video_catalog_revision(push=False)
                    ok_title = (
                        ("已自动去横纹" if only_decomb else "已自动修复视频")
                        if auto_triggered
                        else ("去横纹修复完成" if only_decomb else "视频修复完成")
                    )
                    self._emit_notification(
                        ok_title,
                        (
                            f"检测到画质问题，已导出修复副本：{target.name}（原视频已保留）"
                            if auto_triggered
                            else f"已导出修复副本：{target.name}"
                        ),
                        kind="deinterlace",
                        task_id=repaired.item["id"],
                        failed=False,
                        target_view="videos",
                        system_category="postprocess",
                    )
                elif not self._postprocess_stop.is_set():
                    self._emit_notification(
                        "去横纹修复失败" if only_decomb else "视频修复失败",
                        f"「{raw_title[:48]}」修复处理未完成，原视频未受影响",
                        kind="deinterlace",
                        task_id=item_key,
                        failed=True,
                        target_view="videos",
                        system_category="postprocess",
                    )
            except Exception:
                log.exception("repair_video failed for %s", item_key)
                if ok and not imported_ok:
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not self._postprocess_stop.is_set():
                    self._emit_notification(
                        "去横纹修复失败" if only_decomb else "视频修复失败",
                        f"「{raw_title[:48]}」修复处理异常，原视频未受影响",
                        kind="deinterlace",
                        task_id=item_key,
                        failed=True,
                        target_view="videos",
                        system_category="postprocess",
                    )
            finally:
                with self._lock:
                    running = getattr(self, "_deinterlace_active", None)
                    if isinstance(running, set):
                        running.discard(item_key)
                    res_set = getattr(self, "_deinterlace_targets", None)
                    if isinstance(res_set, set):
                        res_set.discard(target_key)
                self._bump_video_catalog_revision()

        thread = threading.Thread(target=_worker, name=f"foilpage-rep-{item_key[:8]}", daemon=True)
        with self._lock:
            self._register_postprocess_thread(thread)
            thread.start()
        return {
            "ok": True,
            "started": True,
            "output_name": target.name,
            "message": (
                "已开始去横纹修复，完成后将自动加入视频库并通知你"
                if only_decomb
                else "已开始视频修复，完成后将自动加入视频库并通知你"
            ),
        }

    def active_deinterlace_media_ids(self) -> frozenset[str]:
        with self._lock:
            running = getattr(self, "_deinterlace_active", None)
            return frozenset(running) if isinstance(running, set) else frozenset()

    def _delete_single_video_locked(
        self, media_id: str, *, active_paths: set[Path], resolved_roots: tuple[Path, ...],
    ) -> dict:
        from engine.media_store import MediaStoreError, media_file_matches_record
        try:
            running_deint = getattr(self, "_deinterlace_active", None)
            if isinstance(running_deint, set) and str(media_id) in running_deint:
                return {"ok": False, "error": "该视频正在去横纹修复，请完成后再删除。"}
            media = self.controller.media.get_media(str(media_id))
            if media["media_type"] not in ("video", "audio"):
                raise ValueError("not a video")
            downloads = self.controller.downloads.by_media([media["id"]]).get(media["id"], [])
            policy = self._video_delete_policy(media, downloads, active_paths, resolved_roots=resolved_roots)
            if media["media_type"] != "video" and not policy["delete_file"]:
                raise ValueError("not a video")
            if not policy["deletable"]:
                return {"ok": False, "error": policy["deletion_note"]}
            size = 0
            recycle = False
            if policy["delete_file"]:
                from engine.trash import remove_path

                path = Path(media["source_path"])
                if not media_file_matches_record(path, media):
                    return {"ok": False, "error": "文件内容已改变，请重新导入后再处理。"}
                size = path.stat().st_size
                recycle = bool(self.controller.settings.get("delete_to_recycle_bin", True))
                if not remove_path(path, use_recycle_bin=recycle):
                    if recycle:
                        return {"ok": False, "error": "视频无法移入回收站，已保留文件与记录。"}
                    raise OSError("video removal did not complete")
            self.controller.media.delete_media(media["id"])
            if self._media_preview is not None:
                self._media_preview.evict(media["id"])
            for row in downloads:
                self.controller.downloads.transition(
                    row["id"], row["status"], media_id=None,
                    downloaded_path=None if policy["delete_file"] else row.get("downloaded_path"),
                    options={**row["options"], "video_library_removed": True},
                )
            return {
                "ok": True,
                "delete_file": policy["delete_file"],
                "recycled": recycle,
                "freed_bytes": 0 if recycle else size,
                "message": "视频已删除" if policy["delete_file"] else "已从视频库移除",
            }
        except (OSError, ValueError, MediaStoreError):
            return {"ok": False, "error": "无法删除视频，请关闭播放器后重试。"}

    def delete_video(self, media_id: str) -> dict:
        with self._lock, self.controller.media_action_lock:
            active_paths = self._active_job_paths(self.controller.queue.list_jobs())
            resolved_roots = self._default_managed_download_roots()
            outcome = self._delete_single_video_locked(
                str(media_id), active_paths=active_paths, resolved_roots=resolved_roots,
            )
            if not outcome.get("ok"):
                return outcome
            result = self._build_downloaded_videos_locked(skip_scan=True)
            return {
                "ok": True,
                "removed_id": str(media_id),
                "items": result["items"],
                "tasks": self._tasks(),
                "message": outcome["message"],
            }

    def remove_missing_videos(self) -> dict:
        """Batch-remove video index records whose files no longer exist on disk.

        Strictly index-only: never deletes local files, transcription tasks, or
        generated texts in the library.
        """
        from engine.media_store import MediaStoreError
        with self._lock, self.controller.media_action_lock:
            videos = self.controller.media.list_media(media_type="video")
            grouped = self.controller.downloads.by_media(media["id"] for media in videos)
            active_paths = self._active_job_paths(self.controller.queue.list_jobs())
            removed = 0
            skipped = 0
            for media in videos:
                downloads = grouped.get(media["id"], [])
                if Path(media["source_path"]).is_file():
                    continue
                policy = self._video_delete_policy(media, downloads, active_paths)
                if not policy["deletable"] or policy["delete_file"]:
                    skipped += 1
                    continue
                try:
                    self.controller.media.delete_media(media["id"])
                except (OSError, ValueError, MediaStoreError):
                    skipped += 1
                    continue
                removed += 1
                for row in downloads:
                    self.controller.downloads.transition(
                        row["id"], row["status"], media_id=None,
                        downloaded_path=row.get("downloaded_path"),
                        options={**row["options"], "video_library_removed": True},
                    )
            result = self._build_downloaded_videos_locked(skip_scan=True)
            message = (
                f"已清理 {removed} 条失效视频记录（文本库与任务已保留）"
                if removed else "没有可清理的失效视频记录"
            )
            return {
                "ok": True, "removed": removed, "skipped": skipped,
                "items": result["items"], "tasks": self._tasks(), "message": message,
            }

    def relink_video(self, media_id: str, candidate_path: str) -> dict:
        """Relink a missing video record to its relocated file after SHA-256 verification."""
        from engine.media_relink import MediaRelinkError, MediaRelinker
        if not isinstance(candidate_path, str) or not candidate_path.strip() or "\x00" in candidate_path:
            return {"ok": False, "error": "请选择有效的本地视频文件"}
        with self._lock, self.controller.media_action_lock:
            relinker = MediaRelinker(self.controller.media.db_path)
            try:
                preview = relinker.preview(str(media_id), candidate_path)
                applied = relinker.apply(
                    str(media_id), candidate_path,
                    expected_revision=preview["expected_revision"],
                )
            except MediaRelinkError as exc:
                return {"ok": False, "code": exc.code, "error": str(exc)}
            except OSError as exc:
                return {"ok": False, "error": f"无法读取所选文件：{exc}"}
            if self._media_preview is not None:
                self._media_preview.evict(str(media_id))
            self._bump_video_catalog_revision(push=False)
            result = self.get_downloaded_videos()
            return {
                "ok": True, "media_id": str(media_id),
                "old_path": applied["old_path"], "new_path": applied["new_path"],
                "items": result["items"], "tasks": self._tasks(),
                "message": "已重新关联原视频文件",
            }

    def transcribe_video(self, media_id: str) -> dict:
        """Queue an available video library item for transcription."""
        from engine.media_store import MediaStoreError
        with self._lock:
            if error := self._processing_entry_error():
                return error
            try:
                media = self.controller.media.get_media(str(media_id))
                if media["media_type"] != "video":
                    return {"ok": False, "error": "该记录不是视频文件"}
                if not Path(media["source_path"]).is_file():
                    return {"ok": False, "error": "视频文件已移走或不存在，无法转写"}
                result = self.controller.enqueue_media([media["id"]])
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "无法开始转写，请刷新视频列表后重试"}
            if result.created:
                self._notify_work_enqueued("transcription")
            already = not result.created and bool(result.skipped)
            return {
                "ok": bool(result.created),
                "created": [f"job:{j}" for j in result.created],
                "skipped": len(result.skipped),
                "already": already,
                "tasks": self._tasks(),
                **({"error": "该视频已在转写队列中"} if already else {}),
            }

    def batch_transcribe_videos(self, media_ids: list[str]) -> dict:
        """Queue multiple available video library items for transcription."""
        from engine.media_store import MediaStoreError
        if not isinstance(media_ids, list) or not media_ids or len(media_ids) > 500:
            return {"ok": False, "error": "请选择要转写的视频（单次最多 500 条）"}
        with self._lock:
            if error := self._processing_entry_error():
                return error
            valid_ids: list[str] = []
            failed = 0
            seen: set[str] = set()
            for raw_id in media_ids:
                mid = str(raw_id or "").strip()
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                try:
                    media = self.controller.media.get_media(mid)
                    if media["media_type"] != "video" or not Path(media["source_path"]).is_file():
                        failed += 1
                        continue
                    valid_ids.append(media["id"])
                except (OSError, ValueError, MediaStoreError):
                    failed += 1
            if not valid_ids:
                return {"ok": False, "created": [], "skipped": 0, "failed": failed,
                        "error": "选中的视频均不可用或文件已移走，无法加入转写"}
            result = self.controller.enqueue_media(valid_ids)
            if result.created:
                self._notify_work_enqueued("transcription")
            created = [f"job:{j}" for j in result.created]
            skipped = len(result.skipped)
            return {
                "ok": bool(created) or skipped > 0,
                "created": created,
                "skipped": skipped,
                "failed": failed,
                "tasks": self._tasks(),
                "message": (
                    f"已加入转写队列 {len(created)} 条"
                    + (f"，{skipped} 条已在队列中" if skipped else "")
                    + (f"，{failed} 条文件不可用已跳过" if failed else "")
                ) if created else f"所选 {skipped} 条视频已在转写队列中",
            }

    def batch_delete_videos(self, media_ids: list[str]) -> dict:
        """Safely delete/remove multiple video library items via single-pass guards."""
        if not isinstance(media_ids, list) or not media_ids or len(media_ids) > 500:
            return {"ok": False, "error": "请选择要删除的视频（单次最多 500 条）"}
        removed = 0
        recycled = 0
        freed_bytes = 0
        skipped = 0
        errors: list[str] = []
        seen: set[str] = set()
        with self._lock, self.controller.media_action_lock:
            active_paths = self._active_job_paths(self.controller.queue.list_jobs())
            resolved_roots = self._default_managed_download_roots()
            for raw_id in media_ids:
                mid = str(raw_id or "").strip()
                if not mid or mid in seen:
                    continue
                seen.add(mid)
                res = self._delete_single_video_locked(
                    mid, active_paths=active_paths, resolved_roots=resolved_roots,
                )
                if res.get("ok"):
                    removed += 1
                    recycled += int(res["recycled"])
                    freed_bytes += res["freed_bytes"]
                else:
                    skipped += 1
                    if len(errors) < 5 and res.get("error"):
                        errors.append(str(res["error"]))
            catalog = self._build_downloaded_videos_locked(skip_scan=True)
            tasks = self._tasks()
        return {
            "ok": removed > 0,
            "removed": removed,
            "recycled": recycled,
            "freed_bytes": freed_bytes,
            "skipped": skipped,
            "errors": errors,
            "items": catalog.get("items", []),
            "tasks": tasks,
            "message": (
                f"已移除 {removed} 条视频" + (f"，{skipped} 条因正在转写或受保护已跳过" if skipped else "")
                if removed else (errors[0] if errors else "所选视频当前无法移除")
            ),
            **({"error": errors[0] if errors else "所选视频当前无法移除"} if removed == 0 else {}),
        }

    def get_video_preview(self, media_id: str) -> dict:
        from engine.media_store import MediaStoreError
        import mimetypes
        with self._lock:
            try:
                media = self.controller.media.get_media(str(media_id))
                dl_store = getattr(self.controller, "downloads", None)
                related = (
                    dl_store.by_media([media["id"]]).get(media["id"], [])
                    if dl_store is not None and callable(getattr(dl_store, "by_media", None))
                    else []
                )
                urls = self._preview_server().urls(str(media_id))
                return {"ok": True, "title": self._video_display_title(media, related),
                        "mime_type": mimetypes.guess_type(media["filename"])[0] or "video/mp4", **urls}
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "视频文件已移走或无法播放，请在任务中重新下载。"}

    def _download_by_job_id(self, job_id: str):
        downloads = self.controller.downloads
        if _has_real_method(downloads, "get_by_job_id"):
            return downloads.get_by_job_id(job_id)
        conn = getattr(downloads, "_conn", None)
        if isinstance(conn, sqlite3.Connection) and hasattr(downloads, "_from_row"):
            lock = getattr(downloads, "_lock", None)
            sql = "SELECT * FROM download_jobs WHERE job_id=? ORDER BY requested_at DESC, id DESC LIMIT 1"
            if lock is not None:
                with lock:
                    row = conn.execute(sql, (job_id,)).fetchone()
            else:
                row = conn.execute(sql, (job_id,)).fetchone()
            return downloads._from_row(row) if row else None
        for item in downloads.list(limit=None):
            if item.get("job_id") == job_id:
                return item
        return None

    def _downloads_by_job_id(self, job_id: str) -> list[dict]:
        downloads = self.controller.downloads
        if _has_real_method(downloads, "get_by_job_id"):
            row = downloads.get_by_job_id(job_id)
            return [row] if row is not None else []
        conn = getattr(downloads, "_conn", None)
        if isinstance(conn, sqlite3.Connection) and hasattr(downloads, "_from_row"):
            lock = getattr(downloads, "_lock", None)
            sql = "SELECT * FROM download_jobs WHERE job_id=? ORDER BY requested_at DESC, id DESC"
            if lock is not None:
                with lock:
                    rows = conn.execute(sql, (job_id,)).fetchall()
            else:
                rows = conn.execute(sql, (job_id,)).fetchall()
            return [downloads._from_row(row) for row in rows]
        return [item for item in downloads.list(limit=None) if item.get("job_id") == job_id]

    def _gallery_source_row(self, task_id: str):
        raw = str(task_id or "")
        if raw.startswith("dl:"):
            return self.controller.downloads.get(raw[3:])
        if raw.startswith("job:"):
            return self._download_by_job_id(raw[4:])
        return None

    def get_task_cover(self, task_id: str) -> dict:
        """工作台任务卡封面（TASK-8.17）：只服务下载库登记的 cover_path。

        转写行经关联下载行取同一封面；URL 由本地预览服务器带会话 token
        签发，不暴露文件路径。
        """
        from engine.media_store import MediaStoreError
        with self._lock:
            row = self._gallery_source_row(task_id)
            cover_path = str((row or {}).get("cover_path") or "")
            if not row or not cover_path:
                return {"ok": False, "error": "该任务没有封面"}
            try:
                url = self._preview_server().task_cover_url(str(row["id"]), Path(cover_path))
                return {"ok": True, "url": url}
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "封面文件已移走或无法读取。"}

    def get_task_gallery(self, task_id: str) -> dict:
        """检查器图集缩略网格（TASK-8.18）：列任务目录内已落盘的图片。"""
        from engine.media_store import MediaStoreError
        with self._lock:
            row = self._gallery_source_row(task_id)
            if not row or not (row.get("options") or {}).get("gallery_images"):
                return {"ok": False, "error": "该任务不是图集"}
            gallery_dir = row.get("downloaded_path")
            if not gallery_dir:
                return {"ok": False, "error": "图集尚未下载"}
            directory = Path(str(gallery_dir))
            if not directory.is_dir():
                return {"ok": False, "error": "图集目录已移走。"}
            files = sorted(
                (item for item in directory.iterdir()
                 if item.is_file() and item.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif"}
                 and item.name != "cover.jpg"),
                key=lambda item: item.name,
            )[:60]
            if not files:
                return {"ok": False, "error": "图集目录为空"}
            try:
                urls = self._preview_server().gallery_image_urls(str(row["id"]), files)
                return {"ok": True, "count": len(files), "urls": urls}
            except (OSError, ValueError, MediaStoreError):
                return {"ok": False, "error": "图集图片无法读取。"}

    def close_media_preview(self) -> None:
        server, self._media_preview = self._media_preview, None
        if server:
            server.stop()

    def get_window_chrome(self) -> dict:
        window = self._window()
        enabled = bool(window is not None and getattr(window, "frameless", False) is True)
        maximized = False
        if enabled:
            try:
                import ctypes
                native = getattr(window, "native", None)
                if native is not None:
                    user = ctypes.windll.user32
                    user.IsZoomed.argtypes = [ctypes.c_void_p]
                    maximized = bool(user.IsZoomed(int(native.Handle.ToInt64())))
            except (AttributeError, OSError, TypeError):
                pass
        return {"enabled": enabled, "maximized": maximized, "native_drag": enabled and bool(self._native_drag())}

    def get_agent_setup_guide(self) -> dict:
        from app.agent_setup_guide import build_agent_setup_guide
        return build_agent_setup_guide(
            self.controller.settings, data_dir=self.settings_store.base_dir,
            app_version=APP_VERSION,
        )

    def get_agent_control_config(self, allow_write: bool = False) -> dict:
        from app.agent_control_config import build_agent_control_config
        return build_agent_control_config(self.settings_store.base_dir, allow_write=allow_write)

    def minimize_window(self) -> dict:
        window = self._window()
        if window is None:
            return {"ok": False}
        window.minimize()
        return {"ok": True}

    def toggle_maximize_window(self) -> dict:
        window = self._window()
        if window is None:
            return {"ok": False, "maximized": False}
        state = self.get_window_chrome()
        window.restore() if state["maximized"] else window.maximize()
        return {"ok": True, "maximized": not state["maximized"]}

    def hide_window(self) -> dict:
        window = self._window()
        if window is None:
            return {"ok": False}
        # destroy() raises the existing closing event; it may hide to tray.
        window.destroy()
        return {"ok": True}

    def start_window_resize(self, edge: str) -> dict:
        from app.window_chrome import RESIZE_EDGE_HITS, begin_window_resize

        key = str(edge or "").strip().lower()
        if key not in RESIZE_EDGE_HITS:
            return {"ok": False, "error": "invalid resize edge"}
        window = self._window()
        if window is None or getattr(window, "frameless", False) is not True:
            return {"ok": False}
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None) if native is not None else None
        if handle is None:
            return {"ok": False}
        try:
            hwnd = int(handle.ToInt64())
        except (AttributeError, TypeError, ValueError):
            return {"ok": False}
        if not hwnd:
            return {"ok": False}
        begin_invoke = getattr(native, "BeginInvoke", None)
        if callable(begin_invoke):
            try:
                import System.Windows.Forms as WinForms

                begin_invoke(WinForms.MethodInvoker(lambda: begin_window_resize(hwnd, key)))
                return {"ok": True}
            except Exception:
                pass
        return {"ok": bool(begin_window_resize(hwnd, key))}

    def begin_subscription(self, plan_id: str, period: str = "month") -> dict:
        plan_id = str(plan_id or "").strip()
        if period != "month":
            return {"ok": False, "error": "购买周期暂未开放", "message": "购买周期暂未开放"}
        contract = self.check_subscription_service()
        if not contract.get("checkout_ready") or plan_id not in contract.get("available_plans", []):
            return {"ok": False, "error": "该套餐暂未开放购买", "message": "该套餐暂未开放购买"}
        catalog_item = next((item for item in contract.get("public_catalog", []) if item["id"] == plan_id), None)
        matching = [offer for offer in (catalog_item or {}).get("offers", []) if offer.get("period") == period]
        if len(matching) != 1 or matching[0].get("status") != "ready" or matching[0].get("purchasable") is not True:
            return {"ok": False, "error": "该购买周期暂未开放", "message": "该购买周期暂未开放"}
        offer = matching[0]
        with self._lock:
            base = str(self.controller.settings.get("subscription_checkout_url") or self.controller.settings.get("subscription_server_url") or "")
            result = checkout(plan_id, checkout_base_url=base, period=period)
            if result.get("ok"):
                result["plan"].update(price=offer["price"], annual_price=catalog_item["annual_price"],
                                      period=period, credits=offer["credits"], months=offer["months"])
                result["message"] = "订阅支付接口尚未配置" if not result.get("checkout_url") else "正在打开支付页面"
            return result

    def activate_subscription_demo(self, plan_id: str) -> dict:
        with self._lock:
            updated = activate_local(self.controller.settings, str(plan_id or "").strip())
            self.controller.save_settings({k: updated[k] for k in ("subscription_plan", "subscription_active", "subscription_expires_at", "credit_balance")})
            return self.get_subscription_status()

    def redeem_beta_card(self, card_code: str, client_request_id: str = "") -> dict:
        """Redeem a shared beta card without trusting an unsigned grant or balance."""
        import urllib.error
        from engine.device import device_id

        if not isinstance(card_code, str) or not re.fullmatch(r"sjbeta_[a-f0-9]{64}", card_code.strip()):
            return {"ok": False, "code": "invalid_beta_card", "error": "请输入完整卡密"}
        if (not isinstance(client_request_id, str) or client_request_id
                and not re.fullmatch(r"[A-Za-z0-9_.:-]{16,128}", client_request_id)):
            return {"ok": False, "code": "invalid_request", "error": "兑换请求标识无效"}
        card = card_code.strip()
        request_id = client_request_id or secrets.token_hex(16)
        with self._lock:
            settings = dict(self.controller.settings)
            session = str(settings.get("account_login_token") or "").strip()
            user = str(settings.get("account_user_id") or "").strip()
            base = str(settings.get("subscription_server_url") or "").strip().rstrip("/")
            revision, profile_revision = self._account_revision, self._profile_revision
        if not session or not user:
            return {"ok": False, "code": "login_required", "error": "请先登录 FoilPage"}
        target = urllib.parse.urlsplit(base)
        if (target.scheme != "https" or not target.hostname or target.username or target.password
                or target.query or target.fragment or target.path not in ("", "/")):
            return {"ok": False, "code": "invalid_service", "error": "请先配置安全的 FoilPage 服务地址"}
        if not str(settings.get("subscription_license_public_key") or "").strip():
            return {"ok": False, "code": "verification_required", "error": "请先检查 FoilPage 服务连接"}
        body = {"login_token": session, "device_id": device_id(str(self.settings_store.base_dir)),
                "card_code": card, "client_request_id": request_id}
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        try:
            request = urllib.request.Request(base + "/v1/account/beta/redeem", data=json.dumps(body).encode("utf-8"),
                                             headers=payment_service_headers(), method="POST")
            with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("beta response too large")
            result = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            messages = {"beta_card_invalid": "卡密无效或已失效，请核对后重试", "beta_already_redeemed": "当前账户已兑换过卡密",
                        "login_required": "请重新登录 FoilPage", "beta_disabled": "卡密兑换暂不可用",
                        "rate_limited": "兑换过于频繁，请稍后重试", "beta_access_broken": "卡密权益暂不可用，请联系支持"}
            code = "beta_redeem_failed"
            try:
                failure = json.loads(exc.read(65536).decode("utf-8"))
                remote_code = (failure.get("status") or failure.get("code")) if isinstance(failure, dict) else None
                if remote_code in messages:
                    code = remote_code
            except (TypeError, ValueError, OSError):
                pass
            return {"ok": False, "code": code, "error": messages.get(code, "暂时无法兑换卡密，请稍后重试")}
        except Exception:
            return {"ok": False, "code": "beta_redeem_failed", "error": "暂时无法兑换卡密，请稍后重试"}
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("status") not in {"active", "revoked", "expired"}:
            return {"ok": False, "code": "beta_redeem_failed", "error": "卡密兑换响应无效，请稍后重试"}
        applied = self._apply_remote_account(result, expected_session=session, expected_base=base,
            expected_revision=revision, expected_profile_revision=profile_revision, expected_user_id=user,
            expected_beta_status=result["status"])
        if not applied.get("ok"):
            return applied
        return {**self.get_subscription_status(), "ok": True, "repeated": result.get("repeated") is True,
                "redemption_status": result["status"]}

    def redeem_subscription_order(self, order_no: str) -> dict:
        """兑换爱发电订单：核销由付费服务反查完成，本地只验签与入账。

        subscription_server_url 指向付费服务；subscription_verify_key 为
        本地联调密钥（生产构建内嵌服务端公钥，不随设置下发）。
        """
        import urllib.request

        from engine.device import device_id

        order = str(order_no or "").strip()
        if not order:
            return {"ok": False, "error": "订单号不能为空"}
        settings = self.controller.settings
        base = str(settings.get("subscription_server_url") or "").strip().rstrip("/")
        if not base:
            return {"ok": False, "error": "尚未配置付费服务地址（subscription_server_url）"}
        device = device_id(getattr(self.settings_store, "base_dir", "") or ".")
        existing_session = str(settings.get("account_login_token") or "")
        profile_revision = self._profile_revision
        body = json.dumps({"order_no": order, "device_id": device, "login_token": existing_session}, ensure_ascii=False).encode("utf-8")
        try:
            request = urllib.request.Request(
                base + "/v1/redeem",
                data=body,
                headers=payment_service_headers(),
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # 网络错误/非 200 响应都归为服务不可达
            return {"ok": False, "error": f"兑换服务不可达: {exc}"}
        if not isinstance(result, dict) or not result.get("ok"):
            return {"ok": False, "error": str((result or {}).get("error") or "订单核销失败")}
        applied = self._apply_remote_account(result, order_no=order, expected_session=existing_session,
            expected_base=base, expected_profile_revision=profile_revision)
        if not applied.get("ok"):
            return applied
        with self._lock:
            status = self.get_subscription_status()
        status["ok"] = True
        status["repeated"] = bool(result.get("repeated"))
        return status

    # ---------------------------------------------- 订阅服务端合同

    def refresh_subscription(self) -> dict:
        """Synchronize repeat purchases and rolling licenses; never trust unsigned status."""
        import urllib.request
        settings = self.controller.settings
        base = str(settings.get("subscription_server_url") or "").strip().rstrip("/")
        token = str(settings.get("account_login_token") or "").strip()
        profile_revision = self._profile_revision
        if not base or not token:
            return {"ok": False, "error": "登录后可同步积分"}

        def rejected_session():
            # A late failure from another service/session cannot clear the new
            # account. _clear_account also checks the captured session under
            # this same reentrant lock.
            with self._lock:
                current_base = str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/")
                current_session = str(self.controller.settings.get("account_login_token") or "")
                if current_base != base or current_session != token:
                    return {"ok": False, "error": "登录状态已变更，已忽略旧响应"}
                self._clear_account(expected_session=token)
            return {"ok": False, "error": "登录已失效，请重新登录"}

        temporary_failure = {"ok": False, "error": "暂时无法同步，已保留本机登录；请稍后重试"}
        def temporary(reason: str) -> dict:
            # 此前完全静默：license 同步连续失败一小时无任何日志（2026-11-02）。
            log.warning("订阅同步失败（保留本机登录）：%s", reason)
            return temporary_failure
        try:
            body = json.dumps({"login_token": token}).encode("utf-8")
            request = urllib.request.Request(base + "/v1/license/refresh", data=body,
                headers=payment_service_headers(), method="POST")
            result = service_http.request_json(
                request,
                timeout=12,
                service="account",
                operation="license_refresh",
                opener=urllib.request.urlopen,
            )
            if not isinstance(result, dict) or result.get("ok") is not True:
                return rejected_session() if _subscription_session_rejected(result) else temporary("响应不是成功 JSON")
            applied = self._apply_remote_account(result, expected_session=token, expected_base=base,
                expected_profile_revision=profile_revision)
            return {**applied, "status": self.get_subscription_status()} if applied.get("ok") else applied
        except service_http.ServiceHttpError as exc:
            if exc.status == 401 or _subscription_session_rejected(exc.payload):
                return rejected_session()
            return temporary(f"HTTP {exc.status}" if exc.status is not None else exc.code)
        except Exception as exc:
            return temporary(type(exc).__name__)

    def sync_subscription_in_background(self) -> None:
        import time
        with self._lock:
            settings = self.controller.settings
            if not settings.get("subscription_server_url") or not settings.get("account_login_token"):
                return
            if time.monotonic() - self._subscription_sync_at < 300:
                return
            self._subscription_sync_at = time.monotonic()
        threading.Thread(target=self.refresh_subscription, name="subscription-sync", daemon=True).start()

    def _notice_context(self):
        from engine.product_events import notice_subject
        settings = self.controller.settings
        base = str(settings.get('subscription_server_url') or '').strip().rstrip('/')
        token, user = str(settings.get('account_login_token') or ''), str(settings.get('account_user_id') or '')
        valid = bool(token and user and self._work_entry_error() is None)
        return base, token, user, self._account_revision, notice_subject(base, user) if valid else ''

    @staticmethod
    def _product_request(base, path, payload=None):
        # Never redirect a credential-bearing request or accept an unbounded
        # public feed. Production notices come from the configured HTTPS service.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        target = urllib.parse.urlparse(base)
        if target.scheme != 'https' or not target.hostname or target.username or target.password or target.query or target.fragment:
            return {'ok': False, 'error': '更新服务地址无效'}
        try:
            request = urllib.request.Request(base + path,
                data=json.dumps(payload).encode('utf-8') if payload is not None else None,
                headers=payment_service_headers(), method='POST' if payload is not None else 'GET')
            with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('notice response too large')
            value = json.loads(raw.decode('utf-8'))
            return value if isinstance(value, dict) else {'ok': False}
        except Exception:
            return {'ok': False, 'error': '暂时无法读取通知'}

    def get_product_notifications(self) -> dict:
        with self._lock:
            context = self._notice_context()
            inbox = getattr(self.controller, 'product_events', None)
            return inbox.snapshot(context[-1], 'test' if RELEASE_CHANNEL == 'test' else 'stable', APP_VERSION) if inbox else {'ok': True, 'events': [], 'updates': []}

    def sync_product_notifications_in_background(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._product_sync_busy or (self._product_sync_at > 0 and now - self._product_sync_at < 60):
                return
            context = self._notice_context()
            if not context[0]:
                return
            self._product_sync_busy, self._product_sync_at = True, now
            fetch_announcements = self._announcement_sync_at == 0 or now - self._announcement_sync_at >= 21600
            if fetch_announcements:
                self._announcement_sync_at = now
        def run():
            fresh = []
            try:
                base, token, user, revision, subject = context
                if subject:
                    from engine.device import device_id
                    result = self._product_request(base, '/v1/account/notifications', {
                        'login_token': token, 'device_id': device_id(str(self.settings_store.base_dir)),
                        'after': self.controller.product_events.cursor(subject), 'limit': 50})
                    with self._lock:
                        if context != self._notice_context():
                            return
                        if result.get('ok') is True:
                            fresh.extend(self.controller.product_events.accept_account(subject, result))
                    if fresh:
                        self.refresh_subscription()  # Rights come only from the signed license.
                if fetch_announcements:
                    fresh.extend(self._fetch_announcements(base))
                with self._lock:
                    if context != self._notice_context():
                        return
                    if self._notifier and self.controller.settings.get('task_notifications', True):
                        for event in fresh:
                            self._notifier(event['title'], event['message'])
            except (ValueError, OSError):
                pass  # Notices cannot invalidate a session or grant entitlements.
            finally:
                with self._lock:
                    self._product_sync_busy = False
        threading.Thread(target=run, name='product-notifications', daemon=True).start()

    def _fetch_announcements(self, base):
        channel = 'test' if RELEASE_CHANNEL == 'test' else 'stable'
        response = self._product_request(base, '/v1/announcements?channel=' + channel)
        return self.controller.product_events.accept_announcements(channel, response, APP_VERSION) if response.get('ok') is True else []

    def check_subscription_service(self) -> dict:
        import urllib.request
        base = str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/")
        if not base:
            return self.get_subscription_contract()
        try:
            request = urllib.request.Request(base + "/v1/health", headers=payment_service_headers())
            with urllib.request.urlopen(request, timeout=10) as response:
                value = json.loads(response.read().decode("utf-8"))
            if not isinstance(value, dict) or value.get("service") != "shengjian-payment" or value.get("ok") is not True:
                raise ValueError("服务响应异常")
            with self._lock:
                if str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/") == base:
                    self._subscription_service = value
                    self._subscription_service_base = base
                    self._subscription_service_checked = time.monotonic()
        except Exception:
            with self._lock:
                if str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/") == base:
                    self._subscription_service = {"readiness": {"ready": False, "blocking": ["服务暂时不可达"]}}
                    self._subscription_service_base = base
        return self.get_subscription_contract()

    def get_subscription_contract(self) -> dict:
        """Configuration readiness is distinct from an actual paid-order acceptance."""
        with self._lock:
            settings = self.controller.settings
            server_url = str(settings.get("subscription_server_url") or "").strip()
            gates = []
            if not server_url:
                gates.append("配置服务地址")
            if not settings.get("subscription_license_public_key"):
                gates.append("配置许可证公钥")
            else:
                import base64
                public = str(settings["subscription_license_public_key"]).strip()
                try:
                    if len(base64.b64decode(public + "=" * (-len(public) % 4), altchars=b"-_", validate=True)) != 32:
                        raise ValueError
                except ValueError:
                    gates.append("检查许可证公钥格式")
            service = self._subscription_service if self._subscription_service_base == server_url.rstrip("/") else None
            service = service or {}
            readiness = service.get("readiness") if isinstance(service.get("readiness"), dict) else {}
            if not service:
                gates.append("检查生产服务配置")
            elif not readiness.get("ready"):
                gates.extend(str(item.get("message") or item.get("code") or "生产服务配置未完成") if isinstance(item, dict) else str(item) for item in (readiness.get("blocking") or ["生产服务配置未完成"]))
            if service and service.get("license_alg") != "EdDSA":
                gates.append("服务端需启用生产许可证")
            relay = service.get("agent_relay") if isinstance(service.get("agent_relay"), dict) else {}
            if service and (relay.get("configured") is not True or relay.get("stage_protocol") != "v1"):
                gates.append("配置可用的托管模型与分阶段接口")
            buyer = service.get("buyer_verification") if isinstance(service.get("buyer_verification"), dict) else {}
            buyer_ready = buyer.get("required") is True and buyer.get("configured") is True and buyer.get("provider") == "afdian"
            if service and not buyer_ready:
                gates.append("配置爱发电买家身份验证")
            catalog = _public_subscription_catalog(service.get("public_catalog"))
            declared_plans = service.get("plans") if isinstance(service.get("plans"), list) else []
            available_plans = [item["id"] for item in catalog if item["purchasable"] and item["id"] in declared_plans]
            if service and not available_plans:
                gates.append("配置服务端价目")
            gates.append("真实登录和订单验收")
            configuration_ready = len(gates) == 1
            payments = service.get("payments") if isinstance(service.get("payments"), dict) else {}
            purchase_open = payments.get("redeem") is True
            if service and not purchase_open:
                gates.append("购买与兑换暂未开放")
            return {"ok": True, "client": "implemented", "server_url": server_url,
                "provider": "afdian", "configuration_ready": configuration_ready,
                "checkout_ready": configuration_ready and bool(available_plans) and purchase_open,
                "available_plans": available_plans, "public_catalog": catalog, "readiness": readiness,
                "production_ready": False, "login_methods": {name: methods.get(name) is True for name in ("email", "google", "github", "web", "wechat")}
                    if isinstance(methods := service.get("login_methods"), dict) else {},
                "payments": payments, "gates": gates,
                "terms": {"version": value} if type(value := service.get("terms", {}).get("version") if isinstance(service.get("terms"), dict) else None) is int and 0 < value <= 1_000_000 else {},
                "manual_payments": _public_manual_payment_contract(service.get("manual_payments")),
                "alipay_payments": _public_alipay_contract(service.get("alipay_payments")),
                "buyer_verification": {"required": True, "configured": buyer_ready, "provider": "afdian"},
                "acceptance": dict(self._subscription_acceptance) if self._subscription_acceptance else None}

    def run_subscription_acceptance(self) -> dict:
        """运行本地闭环验收（仅 127.0.0.1 临时端口，不接触外部网络）。"""
        from engine.subscription_server import run_acceptance

        with self._lock:
            if self._subscription_acceptance is not None and self._subscription_acceptance.get("running"):
                return {"ok": False, "error": "验收正在运行，请稍候"}
            self._subscription_acceptance = {"running": True}
        try:
            evidence = run_acceptance()
            evidence["running"] = False
            evidence["ok"] = evidence.get("overall") == "ok"
            with self._lock:
                self._subscription_acceptance = evidence
            return {"ok": True, "evidence": evidence}
        except Exception as exc:
            failed = {"running": False, "ok": False, "overall": "failed", "error": str(exc)}
            with self._lock:
                self._subscription_acceptance = failed
            return {"ok": False, "error": str(exc), "evidence": failed}

    # ------------------------------------------------------------ 更新
    def check_update(self) -> dict:
        """Public binaries live separately from the private source repository."""
        from engine.product_events import release_url
        try:
            try:
                self._fetch_announcements(self._notice_context()[0])
            except ValueError:
                # The shared service still serves 1.x migration notices whose
                # old repository URLs are correctly rejected by 0.1.x clients.
                log.warning('更新公告不兼容，继续查询当前源码发行渠道')
            updates = self.get_product_notifications()['updates']
            if updates:
                newest = max(updates, key=lambda item: _parse_version(item['version']))
                return {'ok': True, 'current': APP_VERSION, 'latest': newest['version'],
                        'is_latest': _parse_version(APP_VERSION) >= _parse_version(newest['version']), 'url': newest['url']}
            request = urllib.request.Request(
                UPDATE_URL if RELEASE_CHANNEL != 'test' else UPDATE_URL.removesuffix('/latest'),
                headers={"User-Agent": "FoilPage-Desktop", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(request, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8"))
            if RELEASE_CHANNEL == 'test':
                data = max((item for item in data if isinstance(item, dict) and item.get('prerelease') is True),
                           key=lambda item: _parse_version(item.get('tag_name')), default={})
            latest_tag = str(data.get("tag_name") or "").lstrip("v")
            latest_url = str(data.get("html_url") or "")
            if not release_url(latest_url) or not _parse_version(latest_tag):
                raise ValueError('invalid release')
            current = _parse_version(APP_VERSION)
            latest = _parse_version(latest_tag)
            installer_url = ""
            installer_sha256 = ""
            for asset in data.get("assets") or []:
                if not isinstance(asset, dict):
                    continue
                aname = str(asset.get("name") or "")
                aurl = str(asset.get("browser_download_url") or "")
                if aname.lower().startswith("foilpage-setup-") and aname.lower().endswith(".exe"):
                    if aurl.startswith(_TRUSTED_UPDATE_PREFIXES):
                        installer_url = aurl
                        digest = str(asset.get("digest") or "")
                        if digest.startswith("sha256:") and re.fullmatch(r"[a-f0-9]{64}", digest[7:].lower()):
                            installer_sha256 = digest[7:].lower()
                        break
            self._cached_update_installer = (installer_url, installer_sha256) if installer_url else None
            return {
                "ok": True,
                "current": APP_VERSION,
                "latest": latest_tag or "unknown",
                "is_latest": bool(current and latest and current >= latest),
                "url": latest_url,
                "installer_url": installer_url,
                "installer_sha256": installer_sha256,
            }
        except Exception:
            return {"ok": False, "error": "暂时连不上更新服务器，请检查网络或稍后再试", "current": APP_VERSION}

    def download_and_launch_update(self, installer_url: str, expected_sha256: str = "") -> dict:
        """Download a verified official installer into TEMP, verify SHA-256, and launch it."""
        url = str(installer_url or "").strip()
        parsed = urllib.parse.urlsplit(url)
        decoded_path = urllib.parse.unquote(parsed.path)
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or "\\" in url or ".." in decoded_path.split("/")
                or not any(url.startswith(prefix) for prefix in _TRUSTED_UPDATE_PREFIXES)
                or not parsed.path.lower().endswith(".exe")):
            return {"ok": False, "error": "安装包地址不在官方受信任发行范围内"}
        expected = str(expected_sha256 or "").strip().lower()
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            return {"ok": False, "error": "缺少有效的安装包 SHA-256 校验值，已拒绝自动启动；请前往官方发行页核对 SHA256SUMS.txt 后手动安装"}
        cached = getattr(self, "_cached_update_installer", None)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0]:
            cached_url, cached_sha = cached
            if url != cached_url or (cached_sha and expected != cached_sha):
                return {"ok": False, "error": "安装包地址或校验值与最近一次官方更新检查结果不一致，已拒绝自动启动"}
        filename = Path(parsed.path).name
        if not re.fullmatch(r"FoilPage-Setup-[A-Za-z0-9._-]+\.exe", filename):
            return {"ok": False, "error": "安装包文件名无效"}
        target_dir = Path(tempfile.gettempdir()) / "FoilPage-Update"
        if has_link_or_reparse_ancestor(target_dir):
            return {"ok": False, "error": "更新缓存目录异常（符号链接或重解析点），已取消启动"}
        target_dir.mkdir(parents=True, exist_ok=True)
        final_path = target_dir / filename
        if has_link_or_reparse_ancestor(final_path):
            return {"ok": False, "error": "目标安装路径异常（符号链接或重解析点），已取消启动"}
        part_path: Path | None = None
        digest = hashlib.sha256()
        total = 0
        max_bytes = 512 * 1024 * 1024
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "FoilPage-Desktop"})
            if urllib.request.urlopen is _DEFAULT_URLOPEN:
                response_ctx = urllib.request.build_opener(_update_redirect_handler()).open(req, timeout=45)
            else:
                response_ctx = urllib.request.urlopen(req, timeout=45)
            with response_ctx as response, tempfile.NamedTemporaryFile(
                mode="wb", dir=target_dir, prefix=f".{filename}-", suffix=".part", delete=False,
            ) as handle:
                geturl = getattr(response, "geturl", None)
                if callable(geturl):
                    final_url = str(geturl() or "")
                    if final_url and final_url != url and not _allowed_update_redirect_url(final_url, resolve_dns=False):
                        raise ValueError("更新安装包重定向到未授权地址，已拒绝下载")
                part_path = Path(handle.name)
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("安装包体积超出预期上限")
                    digest.update(chunk)
                    handle.write(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            actual = digest.hexdigest()
            if actual != expected:
                return {"ok": False, "error": "安装包完整性校验失败（SHA-256 不匹配），已取消启动，请前往发行页手动下载"}
            if has_link_or_reparse_ancestor(final_path):
                return {"ok": False, "error": "目标安装路径异常（符号链接或重解析点），已取消启动"}
            os.replace(part_path, final_path)
            part_path = None
            if os.name == "nt":
                os.startfile(str(final_path))
            return {"ok": True, "path": str(final_path), "sha256": actual, "verified": True}
        except Exception as exc:
            return {"ok": False, "error": f"安装包下载或启动未完成（{str(exc)[:120]}），可点击发行页链接手动下载"}
        finally:
            if part_path is not None:
                part_path.unlink(missing_ok=True)

    def _get_jobs_by_ids(self, job_ids: list[str]) -> dict[str, dict]:
        ids = [jid for jid in dict.fromkeys(job_ids) if isinstance(jid, str) and jid]
        if not ids:
            return {}
        queue = getattr(self.controller, "queue", None)
        if queue is None:
            return {}
        if _has_real_method(queue, "get_jobs_by_ids"):
            return queue.get_jobs_by_ids(ids)
        conn = getattr(queue, "_conn", None)
        if isinstance(conn, sqlite3.Connection) and hasattr(queue, "_row_to_job"):
            lock = getattr(queue, "_lock", None)
            result: dict[str, dict] = {}
            for start in range(0, len(ids), 500):
                batch = ids[start:start + 500]
                marks = ",".join("?" for _ in batch)
                sql = f"SELECT * FROM jobs WHERE id IN ({marks})"
                if lock is not None:
                    with lock:
                        rows = conn.execute(sql, batch).fetchall()
                else:
                    rows = conn.execute(sql, batch).fetchall()
                for row in rows:
                    job = queue._row_to_job(row)
                    result[job["id"]] = job
            return result
        result = {}
        for jid in ids:
            job = queue.get_job(jid)
            if job is not None:
                result[jid] = job
        return result

    def _validate_export_destination(
        self,
        dest_path: str,
        *,
        required_suffixes: tuple[str, ...] = (),
        append_suffix: str = "",
    ) -> Path:
        raw_dest = str(dest_path or "").strip()
        if not raw_dest or "\x00" in raw_dest or is_unc_or_device_path(raw_dest):
            raise ValueError("请选择有效的导出路径")
        raw_path = Path(raw_dest).expanduser()
        parts = raw_path.parts
        if ".." in parts or any(
            (":" in part and idx > 0) or is_windows_reserved_name(part)
            for idx, part in enumerate(parts)
        ):
            raise ValueError("导出路径包含不安全字符或系统保留名")
        if has_link_or_reparse_ancestor(raw_path):
            raise ValueError("导出路径不支持符号链接或重解析点")
        reserved_paths: set[Path] = set()
        settings_file = getattr(self.settings_store, "path", None)
        if settings_file is not None:
            reserved_paths.add(Path(settings_file).expanduser().resolve())
        db_setting = str((getattr(self.controller, "settings", None) or {}).get("database_path") or "").strip()
        if db_setting:
            db_real = Path(db_setting).expanduser().resolve()
            reserved_paths.update({
                db_real,
                Path(str(db_real) + "-wal"),
                Path(str(db_real) + "-shm"),
            })
        if raw_path.name.lower() in _PROTECTED_EXPORT_NAMES or (
            raw_path.is_absolute() and raw_path.resolve() in reserved_paths
        ):
            raise ValueError("导出路径不能覆盖设置或数据库文件")
        if append_suffix and required_suffixes and raw_path.suffix.lower() not in required_suffixes:
            raw_path = raw_path.with_suffix(append_suffix)
        if has_link_or_reparse_ancestor(raw_path):
            raise ValueError("导出路径不支持符号链接或重解析点")
        try:
            dest = validate_storage_path(raw_path)
        except LibraryLocationError as exc:
            raise ValueError(str(exc)) from exc
        if has_link_or_reparse_ancestor(dest):
            raise ValueError("导出路径不支持符号链接或重解析点")
        if dest.resolve() in reserved_paths or dest.name.lower() in _PROTECTED_EXPORT_NAMES:
            raise ValueError("导出路径不能覆盖设置或数据库文件")
        return dest

    def export_documents_zip(self, task_ids: list[str], dest_path: str, plain_text: bool = False) -> dict:
        """Export completed library documents into a single UTF-8 ZIP archive (.md or stripped .txt)."""
        import zipfile

        try:
            target = self._validate_export_destination(
                dest_path, required_suffixes=(".zip",), append_suffix=".zip",
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        ids = _prefixed_ids(task_ids, "job:") if isinstance(task_ids, list) and task_ids else []
        with self._lock:
            if not ids:
                ids = [str(d["task_id"]).removeprefix("job:") for d in self.get_documents()]
            manifests_map = self._all_manifests_map()
            resolved_manifests: list[tuple[str, dict]] = []
            for bare_id in ids:
                if manifests_map is not None:
                    raw_manifest = manifests_map.get(bare_id)
                    manifest = raw_manifest if isinstance(raw_manifest, dict) else None
                else:
                    manifest = self._get_manifest_safe(bare_id) or None
                if not manifest:
                    continue
                resolved_manifests.append((bare_id, manifest))
            jobs_by_id = self._get_jobs_by_ids([bare_id for bare_id, _ in resolved_manifests]) if resolved_manifests else {}
            output_root = str(self.controller.settings.get("output_dir") or "")
            check_output = _has_real_method(self.controller, "is_available_job_output")
            plan: list[tuple[str, Path]] = []
            used_names: set[str] = set()
            ext = ".txt" if plain_text else ".md"
            for bare_id, manifest in resolved_manifests:
                job = jobs_by_id.get(bare_id) or {"id": bare_id}
                title = str(manifest.get("source_title") or job.get("source_title") or bare_id).strip()
                safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title).strip(" .")[:80].rstrip(" .") or bare_id
                if Path(safe_base).is_reserved() or is_windows_reserved_name(safe_base):
                    safe_base = f"_{safe_base}"
                sources: list[tuple[str, Path]] = []
                primary = manifest.get("final_path") or manifest.get("raw_path") or ""
                if primary:
                    primary_path = Path(primary).expanduser()
                    if (
                        primary_path.suffix.lower() in {".md", ".txt"}
                        and not has_link_or_reparse_ancestor(primary_path)
                        and primary_path.is_file()
                        and (not check_output or self.controller.is_available_job_output(job, primary_path, output_root))
                    ):
                        sources.append(("", primary_path))
                distill_p = manifest.get("distill_path") or ""
                if distill_p:
                    distill_path = Path(distill_p).expanduser()
                    if (
                        distill_path.suffix.lower() in {".md", ".txt"}
                        and not has_link_or_reparse_ancestor(distill_path)
                        and distill_path.is_file()
                        and (not check_output or self.controller.is_available_job_output(job, distill_path, output_root))
                    ):
                        sources.append(("_精简稿", distill_path))
                for suffix, path_obj in sources:
                    candidate = f"{safe_base}{suffix}{ext}"
                    counter = 2
                    while candidate.lower() in used_names:
                        candidate = f"{safe_base}{suffix}_{counter}{ext}"
                        counter += 1
                    used_names.add(candidate.lower())
                    plan.append((candidate, path_obj))
        if not plan:
            return {"ok": False, "error": "没有找到可导出的文稿文件"}
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        written = 0
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=target.parent, prefix=f".{target.stem}-", suffix=".zip.tmp", delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for arcname, path_obj in plan:
                        try:
                            text = path_obj.read_text(encoding="utf-8")
                        except OSError:
                            continue
                        if plain_text:
                            text = _strip_markdown_plain(text)
                        zf.writestr(arcname, text.encode("utf-8"))
                        written += 1
                if written == 0:
                    raise ValueError("empty")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            return {"ok": True, "path": str(target), "count": written}
        except ValueError:
            return {"ok": False, "error": "没有找到可导出的文稿文件"}
        except OSError as exc:
            return {"ok": False, "error": f"无法写入导出压缩包：{exc}"}
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    # ------------------------------------------------------- 数据自检
    def data_reconcile(self) -> dict:
        """数据自检：悬空任务收敛 + 孤儿产物清单。"""
        with self._lock:
            return reconcile(self.controller)

    def cleanup_orphans(self, outputs: list, downloads: list) -> dict:
        """按用户确认清理孤儿产物（路径经 controller 白名单校验）。"""
        removed_outputs: list[str] = []
        removed_downloads: list[str] = []
        with self._lock:
            for value in outputs or []:
                if isinstance(value, str) and self.controller.purge_orphan_output(value):
                    removed_outputs.append(value)
            for value in downloads or []:
                if isinstance(value, str) and self.controller.purge_orphan_download(value):
                    removed_downloads.append(value)
        return {
            "ok": True,
            "removed_outputs": removed_outputs,
            "removed_downloads": removed_downloads,
        }

    # ------------------------------------------------------- 备份与诊断
    def pick_save_file(self, default_name: str = "") -> dict:
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(webview.FileDialog.SAVE, save_filename=default_name or "FoilPage.zip")
        if not result:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": str(result[0])}

    def pick_open_file(self) -> dict:
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(webview.FileDialog.OPEN, file_types=("ZIP 备份 (*.zip)",))
        if not result:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": str(result[0])}

    def _is_worker_running_unlocked(self) -> bool:
        try:
            worker = getattr(self, "worker", None)
            return bool(worker is not None and worker.running)
        except Exception:
            return False

    def export_backup(self, dest_path: str) -> dict:
        worker_running = bool(self._worker_state().get("running"))
        with self._lock:
            if self._translation.get("running"):
                return {"ok": False, "error": "请先等待翻译结束，再导出备份"}
            if self._distill.get("running"):
                return {"ok": False, "error": "请先等待提炼或改写结束，再导出备份"}
            if self._verify.get("running"):
                return {"ok": False, "error": "请先等待转写核验结束，再导出备份"}
            if worker_running or self._is_worker_running_unlocked():
                return {"ok": False, "error": "请先在设置 → 模型停止 Worker，再导出备份"}
            if self._batch_agent.get("running"):
                return {"ok": False, "error": "请先等待批量整理结束，再导出备份"}
            return _export_backup(self.controller, self.settings_store, dest_path)

    def import_backup(self, zip_path: str) -> dict:
        worker_running = bool(self._worker_state().get("running"))
        with self._lock:
            if self._translation.get("running"):
                return {"ok": False, "error": "请先等待翻译结束，再导入备份"}
            if self._distill.get("running"):
                return {"ok": False, "error": "请先等待提炼或改写结束，再导入备份"}
            if self._verify.get("running"):
                return {"ok": False, "error": "请先等待转写核验结束，再导入备份"}
            if worker_running or self._is_worker_running_unlocked():
                return {"ok": False, "error": "请先在设置 → 模型停止 Worker，再导入备份"}
            if self._batch_agent.get("running"):
                return {"ok": False, "error": "请先等待批量整理结束，再导入备份"}
            api = self._local_api()
            was_running = api is not None and api.running
            if was_running:
                api.stop()
            try:
                result = _import_backup(self.controller, self.settings_store, zip_path)
                if result.get("ok"):
                    try:
                        self._postprocess.ensure_schema()
                        self._recover_postprocess()
                    except Exception:
                        self.controller._backup_restore_blocked = True
                        self._postprocess.freeze()
                        for store in (self.controller.media, self.controller.queue, self.controller.downloads):
                            store._conn.execute("PRAGMA query_only=ON")
                        return {"ok": False, "recovery_required": True, "restart_required": True,
                                "error": "备份已导入，后台处理状态尚未载入，请重启 FoilPage 后继续"}
                    self._translation = self._postprocess.latest("translation") or {
                        "running": False, "task_id": "", "status": "", "error": "", "lang": "",
                    }
                    self._distill = self._postprocess.latest("distill") or {
                        "running": False, "task_id": "", "status": "", "error": "", "mode": "", "target_chars": 0,
                    }
                    self._verify = self._postprocess.latest("verify") or {
                        "running": False, "task_id": "", "status": "", "error": "", "verdict": "", "score": 0,
                    }
                    self._batch_agent = self._postprocess.latest("batch") or {
                        "running": False, "done": 0, "skipped": 0, "failed": 0, "errors": [], "message": "",
                    }
                    self._translation_failures.clear()
                    self._distill_failures.clear()
                    self._verify_failures.clear()
                    self._cached_tasks_token = None
                    self._cached_tasks_view = None
                    self._cached_notification_token = None
                    self._cached_notification_rows = None
                    self._cached_all_tasks_token = None
                    self._cached_all_tasks_rows = None
                    self._cached_manifests_token = None
                    self._cached_manifests_map = None
                    self._last_push_digest = None
                    self._last_push_fast_key = None
                    if hasattr(self, "_doc_preview_cache") and isinstance(self._doc_preview_cache, dict):
                        self._doc_preview_cache.clear()
                    doc_index = getattr(self.controller, "__dict__", {}).get("_document_index")
                    if doc_index is not None and callable(getattr(doc_index, "clear", None)):
                        doc_index.clear()
                elif result.get("recovery_required"):
                    self._postprocess.freeze()
                return result
            finally:
                if was_running and self._restore_entry_error() is None:
                    api.start()

    def export_diagnostics(self, dest_path: str) -> dict:
        with self._lock:
            return _export_diagnostics(
                self.controller, self.settings_store, dest_path, app_version=APP_VERSION,
            )

    def get_worker(self) -> dict:
        return self._worker_state()

    # -------------------------------------------------------------- tasks
    def _tasks(self, rows: list[dict] | None = None) -> list[dict]:
        # rows 允许调用方（push_state/get_bootstrap）复用一次 task_rows 查询，
        # 避免 2s 推送里 _tasks + _summary 各查一遍全量任务。
        if rows is None:
            rows = self.controller.task_rows()
        rows_out = []
        for task in rows:
            error = task.get("error")
            retry_stage = ""
            readable_tab = ""
            if not error and task.get("status") == "done":
                for stage in ("body", "title"):
                    if (task.get(f"{stage}_status") in ("skipped", "failed")
                            and (task.get(f"{stage}_error_code") or task.get(f"{stage}_enabled_snapshot"))):
                        retry_stage = stage
                        raw = task.get("raw_path")
                        final = task.get("final_path")
                        if raw and Path(raw).is_file():
                            readable_tab = "raw"
                        elif final and Path(final).is_file():
                            readable_tab = "timeline" if self._subtitle_segments_path(task) else "final"
                        error = {"code": task.get(f"{stage}_error_code") or f"{stage}_incomplete",
                                 "message": task.get(f"{stage}_error") or "AI 整理未完成",
                                 "retryable": True, "diagnostic": {"phase": stage, "transcript_preserved": bool(readable_tab)}}
                        break
            error_details = _safe_task_error_details(error)
            error_message = (
                error_details.get("message", "") if error_details
                else (str(error) if error else "")
            )
            rows_out.append({
                "task_id": (f"job:{task['task_id']}" if task.get("kind") == "transcription" else f"dl:{task['task_id']}"),
                "kind": task.get("kind", "transcription"),
                "status": task.get("status", ""),
                "platform": task.get("platform_hint", ""),
                "display_title": str(task.get("display_title") or "未命名"),
                "source": task.get("source", ""),
                "progress": _safe_progress(task.get("progress")),
                "progress_text": _task_progress_text(task),
                "result_category": task.get("result_category", "未分类"),
                "updated_at": str(task.get("updated_at") or "").replace("T", " "),
                "error": str(error_message or ""),
                "error_details": error_details,
                "retry_stage": retry_stage,
                **{key: task[key] for key in ("body_status", "title_status", "verify_status")
                   if task.get(key) in ("skipped", "failed", "done", "cancelled", "running")},
                "readable_tab": readable_tab,
                "download_saved": task.get("download_saved"),
                "can_keep_download": bool(task.get("can_keep_download")),
                "local_asr_only": bool(task.get("local_asr_only")),
                "final_path": task.get("final_path") or "",
                "raw_path": task.get("raw_path") or "",
                "source_path": task.get("source_path") or "",
                "downloaded_path": task.get("downloaded_path") or "",
                "media_type": task.get("media_type") or "",
                "cover_path": task.get("cover_path") or "",
                "is_gallery": bool((task.get("options") or {}).get("gallery_images")),
                "icon": _task_media_meta(task)[0],
                "meta": _task_media_meta(task)[1],
            })
        return rows_out

    def _summary(self, rows: list[dict] | None = None) -> dict:
        tasks = rows if rows is not None else self.controller.task_rows()
        total = len(tasks)
        active = sum(t["status"] in ACTIVE_STATUSES for t in tasks)
        terminal = sum(t["status"] in TERMINAL_STATUSES for t in tasks)
        completed = sum(t["status"] == "done" for t in tasks)
        # 总体百分比只表示成功完成的任务，避免把“转写中的 46%”
        # 与已完成任务平均后误读成整体已完成度；失败和取消不算完成。
        value = round(completed / total, 4) if total else 0.0
        return {
            "total": total,
            "active": active,
            "terminal": terminal,
            "completed": completed,
            "progress": value,
            "text": f"完成度 {value:.0%}（{completed}/{total} 已完成" + (f"，{active} 进行中" if active else "") + "）",
        }

    def cancel_tasks(self, task_ids: list[str]) -> dict:
        with self._lock:
            trans = _prefixed_ids(task_ids, "job:")
            downs = _prefixed_ids(task_ids, "dl:")
            self.controller.cancel_jobs(trans)
            self.controller.cancel_download_tasks(downs)
            coordinator = getattr(self._local_api(), "coordinator", None) if downs else None
            if callable(getattr(coordinator, "release_cancelled_download", None)):
                for download_id in downs:
                    item = self.controller.downloads.get(download_id)
                    if item and item.get("status") == "cancelled":
                        coordinator.release_cancelled_download(download_id)
            return {"ok": True}

    def resolve_failed_transcription(self, task_id: str, action: str) -> dict:
        """Keep or retry the completed local download, without another transfer."""
        import sqlite3
        from engine.download_store import DownloadStoreError
        from engine.media_store import MediaStoreError
        if (not isinstance(task_id, str) or not task_id.startswith("job:")
                or action not in ("keep", "retry")):
            return {"ok": False, "error": "无效的任务操作"}
        with self._lock:
            if error := self._processing_entry_error():
                return error
            try:
                selected = self.controller.resolve_failed_transcription(task_id[4:], retry=action == "retry")
            except (ValueError, DownloadStoreError, MediaStoreError) as exc:
                return {"ok": False, "error": str(exc)}
            except (OSError, sqlite3.Error):
                return {"ok": False, "error": "无法核对下载记录，请刷新后重试"}
            if action == "retry":
                self._notify_work_enqueued("transcription")
            return {"ok": True, "task_id": selected}

    def requeue_tasks(self, task_ids: list[str]) -> dict:
        with self._lock:
            if error := self._processing_entry_error():
                return error
            jobs = _prefixed_ids(task_ids, "job:")
            requeued = self.controller.requeue_jobs(jobs)
            if requeued:
                self._notify_work_enqueued("transcription")
            return {"ok": True, "requeued": [f"job:{j}" for j in requeued]}

    def retranscribe_tasks(self, task_ids: list[str], mode: str = "default",
                           editing_level: str = "") -> dict:
        """重新转写（TASK-8.24 起可选模式：default=沿用全局 / raw=仅原稿 /
        article=原稿＋AI 整理稿，后两者按单任务覆盖，不受全局开关牵制）。
        editing_level（2026-11-02）：本次整理力度覆盖，空串沿用全局设置。"""
        if mode not in ("default", "raw", "article"):
            return {"ok": False, "error": "未知的重新转写模式"}
        if editing_level and editing_level not in ("auto", "light", "balanced", "structured", "rewrite"):
            return {"ok": False, "error": "整理力度无效"}
        with self._lock:
            if error := self._processing_entry_error():
                return error
            jobs = _prefixed_ids(task_ids, "job:")
            result = self.controller.retranscribe_jobs(jobs, mode=mode, editing_level=editing_level)
            if result.created:
                self._notify_work_enqueued("transcription")
            return {"ok": True, "created": result.created, "skipped": result.skipped}

    def retry_downloads(self, task_ids: list[str]) -> dict:
        """重试选中的下载。抖音视频交给配对扩展重新取址，保留原任务。"""
        from app.download_coordinator import douyin_recovery_video
        from engine.download_store import DownloadNotFoundError, DownloadStateError

        with self._lock:
            if error := self._processing_entry_error():
                return error
            downs = dict.fromkeys(_prefixed_ids(task_ids, "dl:"))
            api = self._local_api()
            retried: list[str] = []
            needs_page: list[dict] = []
            reason = ""
            skipped = 0
            for download_id in downs:
                item = self.controller.downloads.get(download_id)
                if item is None:
                    skipped += 1
                    continue
                if item.get("status") == "done":
                    skipped += 1
                    continue
                if item.get("platform_hint") == "douyin":
                    if item.get("status") == "failed" and douyin_recovery_video(item):
                        if api is None:
                            reason = "请先在设置中启用本地连接服务"
                            skipped += 1
                            continue
                        try:
                            api.request_douyin_recovery(download_id)
                            retried.append(f"dl:{download_id}")
                        except (DownloadStateError, DownloadNotFoundError) as exc:
                            reason = str(exc)
                            skipped += 1
                        continue
                    if item.get("status") not in ("failed", "cancelled"):
                        skipped += 1
                        continue
                    needs_page.append({
                        "task_id": f"dl:{download_id}",
                        "url": item.get("url", ""),
                        "title": item.get("display_title") or item.get("title") or "",
                    })
                    continue
                if self.controller.retry_download_tasks([download_id]):
                    retried.append(f"dl:{download_id}")
                else:
                    skipped += 1
            if retried:
                self._notify_work_enqueued("download")
                coordinator = getattr(api, "coordinator", None)
                if coordinator is not None and callable(getattr(coordinator, "wake", None)):
                    coordinator.wake()
            return {
                "ok": True,
                "retried": retried,
                "needs_page": needs_page,
                "error": reason,
                "skipped": skipped,
            }

    def open_chrome_extensions(self) -> dict:
        """打开浏览器的扩展管理页（chrome://extensions 或 edge://extensions）。

        先找 Chrome（注册表 App Paths），其次 Edge，都没有时退回打开
        本应用的扩展目录（explorer），保证连接向导永远有下一步可走。
        """
        import winreg

        def _app_path(exe: str) -> str:
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(
                        root,
                        r"Software\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe,
                    ) as key:
                        value, _ = winreg.QueryValueEx(key, None)
                        if value and Path(value).is_file():
                            return value
                except OSError:
                    continue
            return ""

        candidates = [
            (_app_path("chrome.exe"), "chrome://extensions/"),
            (_app_path("msedge.exe"), "edge://extensions/"),
        ]
        for exe, url in candidates:
            if exe:
                try:
                    subprocess.Popen([exe, url], close_fds=True)
                    return {"ok": True, "browser": Path(exe).stem}
                except OSError:
                    continue
        try:
            os.startfile(str(_browser_extension_dir()))  # noqa: S606 - explorer fallback
            return {"ok": True, "browser": "explorer"}
        except OSError:
            return {"ok": False, "error": "未找到可用的浏览器"}

    def open_video_page(self, task_id: str) -> dict:
        """验证时使用配对的浏览器，其他任务仍由系统浏览器打开。"""
        if isinstance(task_id, str) and task_id.startswith("job:"):
            from app.local_api import _safe_failure_page_url
            from engine.downloader import is_direct_media_url
            import webbrowser

            # Missing local file: resolve the original page on demand. Do not
            # send a signed URL to the renderer or replay a retired download.
            with self._lock:
                linked = self._downloads_by_job_id(task_id[4:])
            for row in linked:
                try:
                    page = _safe_failure_page_url(row.get("url"))
                except ValueError:
                    continue
                if not is_direct_media_url(page):
                    if webbrowser.open(page):
                        return {"ok": True}
                    return {"ok": False, "error": "无法打开视频页"}
            return {"ok": False, "error": "该任务没有可打开的视频页地址"}
        bare = task_id[3:] if isinstance(task_id, str) and task_id.startswith("dl:") else task_id
        with self._lock:
            item = self.controller.downloads.get(bare) if bare else None
        if (item and item.get("status") == "awaiting_browser"
                and (item.get("error") or {}).get("code") == "douyin_recovery"):
            api = self._local_api()
            if api and api.open_douyin_recovery_page(bare):
                return {"ok": True}
            return {"ok": False, "error": "请先打开已配对的浏览器"}
        url = str((item or {}).get("url") or "")
        try:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return {"ok": False, "error": "该任务没有可打开的视频页地址"}
        except ValueError:
            return {"ok": False, "error": "该任务没有可打开的视频页地址"}
        import webbrowser
        webbrowser.open(url)
        return {"ok": True}









    def delete_tasks(self, task_ids: list[str]) -> dict:
        """彻底删除：记录 + 文本产物 + 视频文件一并移除。"""
        with self._lock:
            trans = _prefixed_ids(task_ids, "job:")
            downs = _prefixed_ids(task_ids, "dl:")
            if trans and (error := self._library_deletion_busy(trans)):
                return error
            removed: list[str] = []
            if trans:
                removed += self.controller.delete_tasks(trans)
            if downs:
                removed += self.controller.delete_download_tasks(downs)
            return self._library_deletion_result(trans + downs, removed)

    def delete_texts(self, task_ids: list[str]) -> dict:
        """只清理文本产物，保留任务、关联登记与视频文件。"""
        with self._lock:
            trans = _prefixed_ids(task_ids, "job:")
            if error := self._library_deletion_busy(trans):
                return error
            removed = self.controller.delete_texts(trans) if trans else []
            return self._library_deletion_result(trans, removed)

    def delete_library_items(self, task_ids: list[str], remove_records: bool) -> dict:
        """清理文本库条目的应用产物和下载，可同时删除任务记录。"""
        if not isinstance(remove_records, bool) or not isinstance(task_ids, list):
            return {"ok": False, "error": "删除范围无效"}
        jobs = list(dict.fromkeys(_prefixed_ids(task_ids, "job:")))
        if not jobs or "" in jobs:
            return {"ok": False, "error": "请选择要删除的文本"}
        with self._lock:
            if error := self._library_deletion_busy(jobs):
                return error
            removed = self.controller.delete_library_items(jobs, remove_records=remove_records)
            return self._library_deletion_result(jobs, removed)


    @staticmethod
    def _library_deletion_result(job_ids: list[str], removed: list[str]) -> dict:
        if set(job_ids) - set(removed):
            return {
                "ok": False, "removed": removed,
                "error": "有文件未能删除。请检查回收站是否可用，关闭占用文件的播放器或编辑器后重试。",
            }
        return {"ok": True, "removed": removed}

    def delete_files(self, task_ids: list[str]) -> dict:
        """仅删除文件：文本产物与视频移除，保留数据库记录。"""
        with self._lock:
            trans = _prefixed_ids(task_ids, "job:")
            downs = _prefixed_ids(task_ids, "dl:")
            if trans and (error := self._library_deletion_busy(trans)):
                return error
            purged = self.controller.delete_files(trans) if trans else []
            purged += self.controller.delete_download_files(downs) if downs else []
            return self._library_deletion_result(trans + downs, purged)

    def delete_task_videos(self, task_ids: list[str]) -> dict:
        """仅删除选中任务对应的托管视频文件，保留任务记录与已生成的文稿。"""
        if not isinstance(task_ids, list) or not task_ids or len(task_ids) > 500:
            return {"ok": False, "error": "请选择要删除视频的任务"}
        with self._lock:
            trans = _prefixed_ids(task_ids, "job:")
            downs = _prefixed_ids(task_ids, "dl:")
            running_deint = getattr(self, "_deinterlace_active", None)
            busy_media = frozenset(running_deint) if isinstance(running_deint, set) else frozenset()
            result = self.controller.delete_task_videos_only(trans, downs, busy_media_ids=busy_media)
            result["tasks"] = self._tasks()
            return result

    def clean_failed_tasks(self, task_ids: list[str] | None = None) -> dict:
        """仅清理失败和已取消的任务记录，保留文件。"""
        with self._lock:
            if task_ids is None:
                result = self.controller.clean_failed_and_cancelled_tasks()
            else:
                scope = {key for key in task_ids if isinstance(key, str)} if isinstance(task_ids, list) else set()
                result = self.controller.clean_failed_and_cancelled_tasks(scope)
            result["tasks"] = self._tasks()
            return result

    def clean_empty_shell_jobs(self) -> dict:
        """清理文稿文件已不存在的已完成空壳任务记录，不触碰视频文件。"""
        with self._lock:
            removed = self.controller.clean_empty_shell_jobs()
            return {"ok": True, "removed": removed, "tasks": self._tasks()}

    def clear_completed(self, task_ids: list[str] | None = None) -> dict:
        """清除完成：将已完成的转写任务从工作台归档，文本库结果保留。"""
        with self._lock:
            if task_ids is None:
                cleared = self.controller.clear_completed()
            else:
                ids = set(_prefixed_ids(task_ids, "job:")) if isinstance(task_ids, list) else set()
                cleared = self.controller.clear_completed(ids)
            return {"ok": True, "removed": cleared}

    def set_category(self, task_ids: list[str], category: str) -> dict:
        with self._lock:
            jobs = _prefixed_ids(task_ids, "job:")
            updated = self.controller.set_result_categories(jobs, category)
            return {"ok": True, "updated": updated}

    def transcribe_download(self, download_id: str) -> dict:
        """Promote a completed download-only task into the ASR queue."""
        with self._lock:
            if error := self._processing_entry_error():
                return error
            # The WebView bridge historically passes ``dl:<12-hex-id>``,
            # while the Agent operation contract accepts the raw query ID.
            # Normalize both at this boundary so the Agent path does not
            # silently filter a valid ID as if it were missing its prefix.
            value = download_id.strip() if isinstance(download_id, str) else ""
            if value.startswith("dl:"):
                raw = [value[3:]]
            elif re.fullmatch(r"[a-f0-9]{12}", value):
                raw = [value]
            else:
                raw = []
            if not raw:
                return {"ok": False, "error": "无效的下载任务"}
            result = self.controller.queue_download_for_transcription(raw[0])
            if result.created:
                self._notify_work_enqueued("transcription")
            # 该按钮只出现在已完成行上，skipped 在此处即「已在转写队列」
            # （先生 2026-10-18：重复点击要有明确反馈，不能落成裸「无法开始转写」）。
            already = not result.created and result.skipped
            return {
                "ok": bool(result.created),
                "created": [f"job:{j}" for j in result.created],
                "skipped": len(result.skipped),
                "already": bool(already),
                **({"error": "该任务已在转写队列中，无需重复提交"} if already else {}),
            }

    # ------------------------------------------------------------- import
    def import_files(self, paths: list[str]) -> dict:
        from engine.media_store import MediaStoreError
        if error := self._processing_entry_error():
            return error
        if not isinstance(paths, list) or not paths or len(paths) > 2000:
            return {"ok": False, "error": "请选择媒体文件，每次最多导入 2000 项"}
        with self._lock:
            imported = 0
            skipped = 0
            errors = []
            enqueued: list[str] = []
            items = []
            queued_items = {}
            seen = set()
            media_ids = set()
            ordered_media_ids: list[str] = []
            imported_video_ids: list[str] = []
            for path in paths:
                item_result = {"name": "", "status": "failed"}
                items.append(item_result)
                if not isinstance(path, str) or not path or "\x00" in path:
                    errors.append("无效文件路径")
                    item_result["reason"] = "invalid"
                    continue
                item_result["name"] = Path(path).name[:255]
                key = os.path.normcase(os.path.abspath(path))
                if key in seen:
                    item_result["status"] = "duplicate"
                    skipped += 1
                    continue
                seen.add(key)
                try:
                    for entry in self.controller.import_files([path]):
                        # AppController returns ImportResult, not a media dictionary.
                        item = entry.item if hasattr(entry, "item") else entry
                        if item["id"] in media_ids:
                            item_result["status"] = "duplicate"
                            skipped += 1
                            continue
                        media_ids.add(item["id"])
                        ordered_media_ids.append(item["id"])
                        queued_items[item["id"]] = item_result
                        if item.get("media_type") == "video":
                            imported_video_ids.append(item["id"])
                        imported += 1
                except (OSError, ValueError, MediaStoreError) as exc:
                    item_result["reason"] = "missing" if isinstance(exc, FileNotFoundError) else "unavailable"
                    errors.append(f"{Path(path).name[:160]}：文件不可用或格式不支持")
            if ordered_media_ids:
                result = self.controller.enqueue_media(ordered_media_ids)
                enqueued.extend(result.created)
                skipped += len(result.skipped)
                existing = set(result.skipped)
                jobs = iter(result.created)
                for media_id, item_result in queued_items.items():
                    if media_id in existing:
                        item_result["status"] = "skipped"
                    else:
                        item_result.update(status="queued", task_id=f"job:{next(jobs)}")
            if enqueued:
                self._notify_work_enqueued("transcription")
            response = {"ok": bool(imported), "imported": imported, "enqueued": enqueued,
                        "items": items,
                        "skipped": skipped, "failed": len(errors), "errors": errors[:20],
                        "error": "未导入媒体，请检查文件或选择支持的视频、音频" if not imported else ""}
        for vid_id in imported_video_ids:
            self.schedule_video_combing_check(vid_id)
        return response

    def _bind_media_drop(self, window: Any) -> None:
        """pywebview's native drop event supplies local paths via WebView2 File objects."""
        from webview.dom import DOMEventHandler
        element = window.dom.body
        element.on("drop", DOMEventHandler(self._on_media_drop, prevent_default=True))
        self._media_drop_element = element

    def _on_media_drop(self, event: dict) -> None:
        window = self._window()
        if window is None:
            return
        try:
            # The frontend owns presentation and a single import transaction per page.
            if window.evaluate_js("window.Tools?.beginNativeDrop() === true") is not True:
                return
            files = event.get("dataTransfer", {}).get("files", [])
            paths = [file["pywebviewFullPath"] for file in files
                     if isinstance(file, dict) and isinstance(file.get("pywebviewFullPath"), str)]
            result = self.import_files(paths) if paths else {
                "ok": False, "error": "未能读取本地文件，请使用「选择文件」重新导入"}
            window.evaluate_js("window.Tools?.finishNativeDrop(" + json.dumps(result, ensure_ascii=True) + ")")
        except Exception:
            self._log.append("拖入媒体未能完成，请使用选择文件重试")
            try:
                window.evaluate_js('window.Tools?.finishNativeDrop({ok:false,error:"导入未完成，请使用选择文件重试"})')
            except Exception:
                pass

    def pick_and_import(self) -> dict:
        if error := self._processing_entry_error():
            return error
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=True,
            file_types=("媒体文件 (*.mp4;*.mkv;*.mov;*.avi;*.wmv;*.flv;*.m4v;*.mpeg;*.mpg;*.ts;*.mts;*.m2ts;*.3gp;*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg;*.opus;*.webm)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        return self.import_files(list(result))

    def pick_folder_and_import(self) -> dict:
        if error := self._processing_entry_error():
            return error
        # 对话框常量在 webview 模块上，Window 实例没有这些属性。
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        from engine.media_store import MEDIA_EXTS
        try:
            paths = [str(path) for path in Path(result[0]).rglob("*")
                     if path.is_file() and path.suffix.lower() in MEDIA_EXTS]
        except OSError:
            return {"ok": False, "error": "无法读取文件夹，请检查访问权限"}
        return self.import_files(paths)

    # ------------------------------------------------------------ library
    @staticmethod
    def _dir_present(path_str: str, dir_cache: dict[str, bool]) -> bool:
        cached = dir_cache.get(path_str)
        if cached is not None:
            return cached
        present = os.path.isdir(path_str)
        dir_cache[path_str] = present
        return present

    @classmethod
    def _stat_regular_file(
        cls,
        path_value: object,
        *,
        dir_cache: dict[str, bool] | None = None,
        check_grandparent: bool = False,
    ) -> tuple[str, os.stat_result] | None:
        if not path_value:
            return None
        raw = str(path_value)
        expanded = os.path.expanduser(raw) if "~" in raw else raw
        if dir_cache is not None:
            parent = os.path.dirname(expanded)
            if check_grandparent and parent:
                grandparent = os.path.dirname(parent)
                if grandparent and grandparent != parent and not cls._dir_present(grandparent, dir_cache):
                    return None
            elif parent and not cls._dir_present(parent, dir_cache):
                return None
        try:
            info = os.stat(expanded)
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        return expanded, info

    def _task_rows_including_archived(self) -> list[dict]:
        token = self._db_change_token()
        if token is not None and token == self._cached_all_tasks_token and self._cached_all_tasks_rows is not None:
            return self._cached_all_tasks_rows
        rows = self.controller.task_rows(include_archived=True)
        if token is not None:
            self._cached_all_tasks_token = token
            self._cached_all_tasks_rows = rows
        return rows

    def _all_manifests_map(self) -> dict[str, dict] | None:
        queue = getattr(self.controller, "queue", None)
        list_manifests = getattr(queue, "list_manifests", None)
        if not callable(list_manifests):
            return None
        token = self._db_change_token()
        if token is not None and token == self._cached_manifests_token and self._cached_manifests_map is not None:
            return self._cached_manifests_map
        manifests = list_manifests()
        if not isinstance(manifests, dict):
            return None
        if token is not None:
            self._cached_manifests_token = token
            self._cached_manifests_map = manifests
        return manifests

    def _invalidate_preview_cache(self, path_value: object = None) -> None:
        if not self._doc_preview_cache:
            return
        if not path_value:
            self._doc_preview_cache.clear()
            return
        raw = str(path_value)
        expanded = os.path.expanduser(raw) if "~" in raw else raw
        norm = os.path.normcase(expanded)
        stale = [key for key in self._doc_preview_cache if os.path.normcase(key[0]) == norm]
        for key in stale:
            self._doc_preview_cache.pop(key, None)

    def list_library_clips(self) -> dict:
        from app.library_clips import list_clips
        return list_clips(self.controller.queue)

    def add_library_clip(self, source: dict) -> dict:
        from app.library_clips import add_clip
        return add_clip(self.controller.queue, source)

    def update_library_clip(self, clip_id: int, revision: int, topic: str, note: str) -> dict:
        from app.library_clips import update_clip
        return update_clip(self.controller.queue, clip_id, revision, topic, note)

    def remove_library_clip(self, clip_id: int, revision: int) -> dict:
        from app.library_clips import remove_clip
        return remove_clip(self.controller.queue, clip_id, revision)

    def search_documents(self, query: str, offset: int = 0, limit: int = 100) -> dict:
        """Return excerpt-only search pages; join to the normal list by job ID."""
        from app.document_search import MAX_QUERY, search_documents

        if (type(query) is not str or len(query) > MAX_QUERY or type(offset) is not int or offset < 0
                or type(limit) is not int or not 1 <= limit <= 200):
            return {"ok": False, "message": "请检查搜索内容和分页参数"}
        try:
            rows = search_documents(self.controller, query, continuation=offset > 0)
        except (OSError, ValueError, RuntimeError):
            return {"ok": False, "message": "暂时无法搜索文本库，请稍后重试"}
        keys = ("task_id", "metadata_match", "matches", "has_more_matches")
        return {"ok": True, "total": len(rows), "offset": offset, "has_more": offset + limit < len(rows),
                "items": [{key: row[key] for key in keys} for row in rows[offset:offset + limit]]}

    @classmethod
    def _count_distill_versions(
        cls,
        manifest: dict,
        *,
        dir_cache: dict[str, bool] | None = None,
    ) -> int:
        from app.distill_service import MAX_DISTILL_VERSIONS

        raw_list = manifest.get("distill_versions")
        seen_runs: set[str] = set()
        if isinstance(raw_list, list):
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                run_id = str(entry.get("run_id") or "").strip()
                path_str = str(entry.get("path") or "").strip()
                if not run_id or not path_str or run_id in seen_runs:
                    continue
                if cls._stat_regular_file(path_str, dir_cache=dir_cache) is None:
                    continue
                seen_runs.add(run_id)
                if len(seen_runs) >= MAX_DISTILL_VERSIONS:
                    break
        if seen_runs:
            return len(seen_runs)
        if manifest.get("distill_status") == "done":
            legacy_path = str(manifest.get("distill_path") or "").strip()
            if legacy_path and cls._stat_regular_file(legacy_path, dir_cache=dir_cache) is not None:
                return 1
        return 0

    def get_documents(self, query: str = "", filter_name: str = "全部") -> list[dict]:
        from app.transcript_replay import timeline_path
        from app.ui.markdown_render import strip_markdown

        q = (query or "").strip().lower()
        hits = None
        if q and isinstance(self.controller, AppController):
            from app.document_search import search_documents
            hits = {item["task_id"]: item for item in search_documents(self.controller, q)}
        with self._lock:
            tasks = [t for t in self._task_rows_including_archived() if t.get("kind") == "transcription"]
            tasks.sort(key=lambda t: (t.get("status") != "done", str(t.get("updated_at") or "")))
            manifests_map = self._all_manifests_map()
            raw_out_dir = str(self.controller.settings.get("output_dir", "") or "")
            out_root = Path(raw_out_dir).expanduser().resolve() if raw_out_dir else Path().resolve()
            out_root_is_dir = out_root.is_dir()
            out_root_str = str(out_root)
            dir_cache: dict[str, bool] = {}
            docs = []
            for task in tasks:
                if hits is not None and "job:" + task["task_id"] not in hits:
                    continue
                final_stat = self._stat_regular_file(
                    task.get("final_path"), dir_cache=dir_cache, check_grandparent=True,
                )
                raw_stat = self._stat_regular_file(
                    task.get("raw_path"), dir_cache=dir_cache, check_grandparent=True,
                )
                has_final = final_stat is not None
                has_raw = raw_stat is not None
                if not (has_final or has_raw):
                    continue
                if filter_name == "已整理" and not has_final:
                    continue
                if filter_name == "仅转写" and has_final:
                    continue
                title = str(task.get("display_title") or "")
                tags = list(task.get("tags") or [])
                if q:
                    preview = self._document_preview(
                        task,
                        out_root=out_root,
                        out_root_is_dir=out_root_is_dir,
                        out_root_str=out_root_str,
                        file_stats={"final_path": final_stat, "raw_path": raw_stat},
                        strip_md=strip_markdown,
                    )
                    if hits is None and q not in (title + preview + " ".join(tags)).lower():
                        continue
                else:
                    preview = self._document_preview(
                        task,
                        out_root=out_root,
                        out_root_is_dir=out_root_is_dir,
                        out_root_str=out_root_str,
                        file_stats={"final_path": final_stat, "raw_path": raw_stat},
                        strip_md=strip_markdown,
                        cache_only=True,
                    )
                task_id = str(task["task_id"])
                if manifests_map is not None:
                    raw_manifest = manifests_map.get(task_id)
                    manifest = raw_manifest if isinstance(raw_manifest, dict) else {}
                else:
                    manifest = self._get_manifest_safe(task_id)
                source_path = task.get("source_path") or ""
                distill_count = self._count_distill_versions(manifest, dir_cache=dir_cache)
                raw_score = manifest.get("verify_score")
                verify_score = raw_score if isinstance(raw_score, int) and not isinstance(raw_score, bool) else 0
                raw_issues = manifest.get("verify_issues")
                verify_issue_count = len(raw_issues) if isinstance(raw_issues, list) else 0
                raw_open_count = manifest.get("open_count")
                open_count = (
                    raw_open_count
                    if isinstance(raw_open_count, int) and not isinstance(raw_open_count, bool) and raw_open_count >= 0
                    else 0
                )
                def _nonneg_int(val: object) -> int:
                    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else 0
                src_expanded = (
                    os.path.expanduser(source_path) if "~" in source_path else source_path
                ) if source_path else ""
                if src_expanded:
                    src_parent = os.path.dirname(src_expanded)
                    source_available = (
                        (not src_parent or self._dir_present(src_parent, dir_cache))
                        and os.path.exists(src_expanded)
                    )
                else:
                    source_available = False
                docs.append({
                    "task_id": f"job:{task_id}",
                    "title": title,
                    "preview": preview[:160],
                    "status": task.get("status", ""),
                    "updated_at": str(task.get("updated_at") or "").replace("T", " "),
                    "has_final": has_final,
                    "has_raw": has_raw,
                    "has_replay_timeline": timeline_path(task, manifest, raw_out_dir) is not None,
                    "has_translation": self._translation_exists(manifest),
                    "translation_lang": str(manifest.get("translation_lang") or ""),
                    "translation_source_tab": str(manifest.get("translation_source_tab") or ""),
                    "has_distill": self._distill_exists(manifest) or distill_count > 0,
                    "distill_mode": str(manifest.get("distill_mode") or ""),
                    "distill_target_chars": str(manifest.get("distill_target_chars") or ""),
                    "distill_profile": str(manifest.get("distill_profile") or ""),
                    "distill_count": distill_count,
                    "verify_status": str(manifest.get("verify_status") or ""),
                    "verify_verdict": str(manifest.get("verify_verdict") or ""),
                    "verify_score": verify_score,
                    "verify_auto_fixed_count": _nonneg_int(manifest.get("verify_auto_fixed_count")),
                    "verify_vision_used": manifest.get("verify_vision_used") is True,
                    "verify_vision_frames": _nonneg_int(manifest.get("verify_vision_frames")),
                    "verify_summary": str(manifest.get("verify_summary") or ""),
                    "verify_issue_count": verify_issue_count,
                    "verify_checked_at": str(manifest.get("verify_checked_at") or ""),
                    "agent_doubts_resolved": _nonneg_int(manifest.get("agent_doubts_resolved")),
                    "agent_vision_notes_count": _nonneg_int(manifest.get("agent_vision_notes_count")),
                    "agent_calibration_used": manifest.get("agent_calibration_used") is True,
                    "agent_fidelity_fallback": manifest.get("agent_fidelity_fallback") is True,
                    "speaker_count": _nonneg_int(manifest.get("speaker_count")),
                    "subtitle_anchor_used": manifest.get("subtitle_anchor_used") is True,
                    "asr_low_confidence": manifest.get("asr_low_confidence") is True,
                    "open_count": open_count,
                    "source_path": source_path,
                    "source_available": source_available,
                    "tags": tags,
                })
            return docs

    def set_job_tags(self, task_id: str, tags: list[str]) -> dict:
        """Set tags for a completed text asset; accepts ``job:`` / ``dl:`` ids."""
        with self._lock:
            if isinstance(task_id, str) and task_id.startswith("job:"):
                bare_id = task_id[4:]
            elif isinstance(task_id, str) and task_id.startswith("dl:"):
                bare_id = task_id[3:]
            else:
                bare_id = task_id
            try:
                normalized = self.controller.set_job_tags(bare_id, tags)
            except Exception as exc:  # noqa: BLE001 - bridge 返回结构化错误
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "tags": normalized}

    def batch_update_tags(
        self,
        task_ids: list[str],
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        replace_tags: list[str] | None = None,
    ) -> dict:
        """Batch add/remove/replace tags across up to 500 completed library documents."""
        if not isinstance(task_ids, list) or not task_ids or len(task_ids) > 500:
            return {"ok": False, "error": "请选择要编辑标签的文稿（单次最多 500 篇）"}
        bare_ids: list[str] = []
        for raw in task_ids:
            if not isinstance(raw, str):
                continue
            cleaned = raw[4:] if raw.startswith("job:") else ("" if raw.startswith("dl:") else raw.strip())
            if cleaned:
                bare_ids.append(cleaned)
        if not bare_ids:
            return {"ok": False, "error": "请选择要编辑标签的文稿"}
        with self._lock:
            try:
                updated_map, skipped = self.controller.batch_update_tags(
                    bare_ids,
                    add_tags=add_tags,
                    remove_tags=remove_tags,
                    replace_tags=replace_tags,
                )
            except Exception as exc:  # noqa: BLE001 - bridge 返回结构化错误
                return {"ok": False, "error": str(exc)}
            return {
                "ok": True,
                "updated": len(updated_map),
                "skipped": len(skipped),
                "tags_by_id": {f"job:{jid}": tags for jid, tags in updated_map.items()},
            }

    def get_tag_index(self) -> list[dict]:
        """Return all distinct tags with occurrence counts for the library filter."""
        with self._lock:
            counts: dict[str, int] = {}
            dir_cache: dict[str, bool] = {}
            for task in self._task_rows_including_archived():
                if task.get("kind") != "transcription":
                    continue
                if (
                    self._stat_regular_file(task.get("final_path"), dir_cache=dir_cache, check_grandparent=True) is None
                    and self._stat_regular_file(task.get("raw_path"), dir_cache=dir_cache, check_grandparent=True) is None
                ):
                    continue
                for tag in task.get("tags") or []:
                    counts[tag] = counts.get(tag, 0) + 1
            return [
                {"tag": tag, "count": count}
                for tag, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            ]

    def _reader_translation(self, task_id: str, task: dict) -> dict:
        """TASK-8.24：译文页——整篇译文与逐段对照数据一次带回。"""
        manifest = self._get_manifest_safe(str(task.get("task_id") or ""))
        if not manifest or manifest.get("translation_status") != "done":
            return {"ok": False, "error": "该文本尚未完成翻译", "task_id": task_id}
        article = Path(str(manifest.get("translation_path") or "")).expanduser()
        segments_file = Path(str(manifest.get("translation_segments_path") or "")).expanduser()
        out_root = Path(self.controller.settings.get("output_dir", "")).expanduser().resolve()

        def is_translation_file(candidate: Path) -> bool:
            in_current_root = out_root.is_dir() and self._path_within(candidate, out_root)
            in_recorded_dir = AppController.is_recorded_job_output(task, candidate)
            return candidate.is_file() and (in_current_root or in_recorded_dir)

        if not is_translation_file(article):
            return {"ok": False, "error": "译文文件不可用", "task_id": task_id}
        try:
            text = article.read_text(encoding="utf-8", errors="replace")
            size = article.stat().st_size
        except OSError:
            return {"ok": False, "error": "译文读取失败", "task_id": task_id}
        segments = []
        if is_translation_file(segments_file):
            try:
                segments = json.loads(segments_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                segments = []
        if not isinstance(segments, list) or not all(isinstance(item, dict) and all(
            isinstance(item.get(key), str) and item[key].strip() for key in ("src", "dst")
        ) for item in segments):
            segments = []
        if segments and "\n\n".join(item["dst"] for item in segments).replace("\r\n", "\n").replace("\r", "\n").strip() != text.strip():
            # A stopped write may leave the article and paragraph pairs out of sync.
            segments = []
        pairs = [{"src": item["src"], "dst": item["dst"]} for item in segments]
        return {
            "ok": True,
            "task_id": task_id,
            "title": str(task.get("display_title") or article.stem),
            "tab": "translation",
            "text": text,
            "segments": pairs,
            "lang": str(manifest.get("translation_lang") or ""),
            "direction": str(manifest.get("translation_direction") or ""),
            "source_tab": str(manifest.get("translation_source_tab") or ""),
            "path": str(article),
            "size": size,
            "truncated": False,
            "revision": None,
        }

    def _get_manifest_safe(self, task_id: str) -> dict:
        queue = getattr(self.controller, "queue", None)
        if queue is None or not hasattr(queue, "get_manifest"):
            return {}
        raw = queue.get_manifest(str(task_id))
        return raw if isinstance(raw, dict) else {}

    def _get_task_row(self, bare_id: object, *, is_download: bool = False) -> dict | None:
        if not isinstance(bare_id, str) or not bare_id:
            return None
        if _has_real_method(self.controller, "get_task_row"):
            row = self.controller.get_task_row(bare_id)
            if row is not None or not is_download:
                return row
        if isinstance(self.controller, AppController):
            if not is_download:
                job = self.controller.queue.get_job(bare_id)
                if job is not None:
                    linked = self._download_by_job_id(bare_id)
                    media_title = ""
                    if not job.get("source_title") and not (linked and linked.get("title")):
                        media = self._find_media_by_source(job["source_path"])
                        if media and media.get("filename"):
                            media_title = Path(media["filename"]).stem
                    row = dict(job)
                    row["display_title"] = (
                        job.get("source_title")
                        or (linked.get("title") if linked else "")
                        or media_title
                        or Path(job["source_path"]).stem
                    )
                    if linked:
                        row["platform_hint"] = linked.get("platform_hint", "")
                        if linked.get("downloaded_path") == job["source_path"]:
                            row["downloaded_path"] = linked["downloaded_path"]
                    row.update({
                        "kind": "transcription",
                        "task_id": job["id"],
                        "source": "本地转写",
                        "progress": float(job.get("progress", 0.0)),
                        "result_category": job.get("result_category", "未分类"),
                        "cover_path": linked.get("cover_path") if linked else None,
                    })
                    return row
            dl = self.controller.downloads.get(bare_id)
            if dl is not None:
                row = dict(dl)
                row.update({
                    "kind": "download",
                    "task_id": dl["id"],
                    "source": "浏览器下载",
                    "display_title": dl.get("title") or dl["url"],
                    "result_category": "浏览器下载",
                    "final_path": None,
                    "raw_path": None,
                })
                return row
            return None
        return next(
            (t for t in self.controller.task_rows(include_archived=True) if t.get("task_id") == bare_id),
            None,
        )

    def get_reader(self, task_id: str, tab: str = "final", full: bool = False, version_id: str = "") -> dict:
        with self._lock, self.controller.media_action_lock:
            is_download = False
            if isinstance(task_id, str) and task_id.startswith("job:"):
                bare_id = task_id[4:]
            elif isinstance(task_id, str) and task_id.startswith("dl:"):
                bare_id = task_id[3:]
                is_download = True
            else:
                bare_id = task_id
            task = self._get_task_row(bare_id, is_download=is_download)
            if task is None:
                return {"ok": False, "error": "任务不存在"}
            if tab == "translation":
                return self._reader_translation(task_id, task)
            manifest = self._get_manifest_safe(str(bare_id))
            if tab == "distill":
                if manifest.get("distill_status") != "done":
                    return {"ok": False, "error": "该文本尚未生成精简稿", "task_id": task_id}
                from app.distill_service import count_effective_chars, normalize_distill_versions
                versions = normalize_distill_versions(manifest)
                selected_entry = None
                if version_id:
                    selected_entry = next((v for v in versions if v.get("run_id") == version_id), None)
                    if selected_entry is None:
                        return {"ok": False, "task_id": task_id, "code": "version_missing",
                                "error": "所选精简稿已不存在，请重新选择版本"}
                if selected_entry is None and versions:
                    selected_entry = versions[0]
                path_value = selected_entry.get("path") if selected_entry else manifest.get("distill_path")
                active_run_id = str((selected_entry or {}).get("run_id") or manifest.get("distill_run_id") or "")
                public_versions = [
                    {
                        "run_id": v["run_id"],
                        "mode": v["mode"],
                        "target_chars": v["target_chars"],
                        "actual_chars": v["actual_chars"],
                        "profile": v["profile"],
                        "instruction": v["instruction"],
                        "source_tab": v["source_tab"],
                        "created_at": v["created_at"],
                        "active": v["run_id"] == active_run_id,
                    }
                    for v in versions
                ]
                raw_target_chars = (selected_entry or {}).get("target_chars") or manifest.get("distill_target_chars") or ""
                try:
                    safe_target_chars = str(max(0, int(raw_target_chars))) if str(raw_target_chars).strip() else ""
                except (TypeError, ValueError):
                    safe_target_chars = ""
                distill_meta = {
                    "distill_mode": str((selected_entry or {}).get("mode") or manifest.get("distill_mode") or ""),
                    "distill_target_chars": safe_target_chars,
                    "distill_actual_chars": int((selected_entry or {}).get("actual_chars") or 0),
                    "distill_profile": str((selected_entry or {}).get("profile") or manifest.get("distill_profile") or ""),
                    "distill_instruction": str((selected_entry or {}).get("instruction") or manifest.get("distill_instruction") or ""),
                    "distill_created_at": str((selected_entry or {}).get("created_at") or manifest.get("distill_created_at") or ""),
                    "distill_run_id": active_run_id,
                    "distill_source_tab": str((selected_entry or {}).get("source_tab") or manifest.get("distill_source_tab") or ""),
                    "distill_versions": public_versions,
                }
            else:
                key = {"final": "final_path", "raw": "raw_path", "source": "source_path"}.get(tab, "final_path")
                path_value = task.get(key)
                distill_meta = {}
            path = Path(path_value).expanduser() if path_value else None
            if path is None or not path.is_file():
                return {"ok": False, "error": "文件不可用", "task_id": task_id}
            # R10：转写产物（final/raw）必须位于 output_dir 内；源媒体是用户自有文件，
            # 可能在任何位置，不在此限制内（source 页只返回路径元数据，不读正文）。
            if tab != "source":
                out_root = Path(self.controller.settings.get("output_dir", "")).expanduser().resolve()
                in_current_root = out_root.is_dir() and self._path_within(path, out_root)
                in_recorded_dir = (path.suffix.lower() in {".md", ".txt"}
                                   and AppController.is_recorded_job_output(task, path))
                if not (in_current_root or in_recorded_dir):
                    return {"ok": False, "error": "文件不可用", "task_id": task_id}
            if tab == "source":
                return {
                    "ok": True,
                    "task_id": task_id,
                    "title": str(task.get("display_title") or path.stem),
                    "text": "",
                    "path": str(path),
                    "size": path.stat().st_size if path.is_file() else 0,
                    "tab": tab,
                }
            max_bytes = 20_000_000 if full else 2_000_000
            try:
                file_size = path.stat().st_size
                with path.open("rb") as handle:
                    raw_chunk = handle.read(max_bytes + 1)
            except OSError:
                return {"ok": False, "error": "读取失败", "task_id": task_id}
            truncated = len(raw_chunk) > max_bytes
            if truncated:
                head = raw_chunk[:max_bytes]
                cut = len(head)
                while cut > 0 and len(head) - cut < 3 and (head[cut - 1] & 0xC0) == 0x80:
                    cut -= 1
                if cut > 0 and head[cut - 1] >= 0xC0:
                    lead = head[cut - 1]
                    expected = (
                        2 if (lead & 0xE0) == 0xC0
                        else 3 if (lead & 0xF0) == 0xE0
                        else 4 if (lead & 0xF8) == 0xF0
                        else 1
                    )
                    if len(head) - (cut - 1) < expected:
                        head = head[:cut - 1]
                visible_text = head.decode("utf-8", errors="replace")
            else:
                visible_text = raw_chunk.decode("utf-8", errors="replace")
            if tab == "distill" and not distill_meta.get("distill_actual_chars"):
                distill_meta["distill_actual_chars"] = count_effective_chars(visible_text)
            editable_limit = (not truncated) and len(raw_chunk) <= 2_000_000
            rev_tab = f"distill:{version_id}" if (tab == "distill" and version_id) else tab
            raw_vscore = manifest.get("verify_score")
            verify_score = raw_vscore if isinstance(raw_vscore, int) and not isinstance(raw_vscore, bool) else 0
            raw_vissues = manifest.get("verify_issues")
            verify_issues = list(raw_vissues) if isinstance(raw_vissues, list) else []
            from engine.agent_client import has_doubt_section as _has_doubt_section
            from app.transcript_replay import replay_info, timeline_path
            timeline = self._subtitle_segments_path(task)
            replay_timeline = timeline_path(task, manifest, self.controller.settings.get("output_dir")) if tab == "raw" else None
            def _nonneg_reader_int(val: object) -> int:
                return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else 0
            return {
                "ok": True,
                "task_id": task_id,
                "title": str(task.get("display_title") or path.stem),
                "text": visible_text,
                "path": str(path),
                "has_subtitle_timeline": timeline is not None,
                "replay": replay_info(task, manifest, visible_text if tab == "raw" and not truncated else None,
                                      replay_timeline) if tab == "raw" or verify_issues else None,
                "has_doubt_section": _has_doubt_section(visible_text) if tab == "final" else False,
                "size": file_size,
                "tab": tab,
                "truncated": truncated,
                "full_loaded": bool(full and not truncated),
                "revision": document_revision(str(bare_id), rev_tab, raw_chunk) if editable_limit else None,
                "verify_status": str(manifest.get("verify_status") or ""),
                "verify_verdict": str(manifest.get("verify_verdict") or ""),
                "verify_score": verify_score,
                "verify_auto_fixed_count": _nonneg_reader_int(manifest.get("verify_auto_fixed_count")),
                "verify_vision_used": manifest.get("verify_vision_used") is True,
                "verify_vision_frames": _nonneg_reader_int(manifest.get("verify_vision_frames")),
                "verify_summary": str(manifest.get("verify_summary") or ""),
                "verify_issues": verify_issues,
                "verify_model": str(manifest.get("verify_model") or ""),
                "verify_checked_at": str(manifest.get("verify_checked_at") or ""),
                "verify_error": str(manifest.get("verify_error") or ""),
                "agent_doubts_resolved": _nonneg_reader_int(manifest.get("agent_doubts_resolved")),
                "agent_vision_notes_count": _nonneg_reader_int(manifest.get("agent_vision_notes_count")),
                "agent_calibration_used": manifest.get("agent_calibration_used") is True,
                "agent_fidelity_fallback": manifest.get("agent_fidelity_fallback") is True,
                "speaker_count": _nonneg_reader_int(manifest.get("speaker_count")),
                "subtitle_anchor_used": manifest.get("subtitle_anchor_used") is True,
                "asr_low_confidence": manifest.get("asr_low_confidence") is True,
                **distill_meta,
            }

    def update_reader_text(
        self, task_id: str, tab: str, text: str, expected_revision: str | None = None, version_id: str = "",
    ) -> dict:
        """Save an edited Markdown asset after resolving the public task id."""
        if not isinstance(expected_revision, str) or not expected_revision.strip():
            msg = "缺少文稿版本号，请重新读取文稿后再保存"
            return {"ok": False, "code": "revision_required", "error": msg, "message": msg}
        with self._lock:
            bare_id = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else task_id
            try:
                result = self.controller.update_document_text(
                    str(bare_id), str(tab), text, expected_revision=expected_revision, version_id=str(version_id or ""),
                )
            except Exception as exc:  # noqa: BLE001 - bridge returns user-safe errors
                if hasattr(exc, "current_revision"):
                    return {"ok": False, "code": "revision_conflict", "error": "文本已被更新，草稿已保留；请重新读取后合并修改"}
                return {"ok": False, "error": str(exc)}
            self._invalidate_preview_cache(result.get("path"))
            return {"ok": True, **result}

    def record_document_open(self, task_id: str) -> dict:
        """Increment and persist the library open count for a completed document."""
        with self._lock:
            if error := self._restore_entry_error():
                return error
            bare_id = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else str(task_id or "").strip()
            if not bare_id:
                return {"ok": False, "error": "任务不存在"}
            count = self.controller.queue.record_document_open(bare_id)
            self._cached_manifests_token = None
            self._cached_manifests_map = None
            return {"ok": True, "task_id": f"job:{bare_id}", "open_count": count}

    @staticmethod
    def _subtitle_segments_path(task: dict) -> Path | None:
        raw_value = task.get("raw_path")
        if not raw_value:
            return None
        raw_path = Path(raw_value).expanduser()
        if not raw_path.name:
            return None
        segments_file = raw_path.with_name(raw_path.stem.removesuffix("_raw") + "_segments.json")
        return segments_file if segments_file.is_file() else None

    def get_transcript_timeline(self, task_id: str) -> dict:
        """Read original ASR cues independently of the editable Markdown output."""
        from app.transcript_replay import frame_revision, load_transcript_timeline, replay_info, timeline_path
        with self._lock, self.controller.media_action_lock:
            blocked = self._restore_entry_error()
            if blocked:
                return blocked
            job = (self.controller.queue.get_job(task_id[4:])
                   if isinstance(task_id, str) and task_id.startswith("job:") else None)
            if not job:
                return {"ok": False, "code": "no_task", "error": "任务不存在"}
            manifest = self._get_manifest_safe(job["id"])
            path = timeline_path(job, manifest, self.controller.settings.get("output_dir") or "")
            info = replay_info(job, manifest, None, None)
            try:
                text, cues = load_transcript_timeline(path, info["duration"])
            except (OSError, ValueError):
                return {"ok": False, "code": "no_timeline", "error": "缺少可用的转写时间轴"}
            if info["code"] == "source_only":
                info.update(code="ready", cues=cues, timeline=True, **frame_revision(job, manifest, text, cues))
            return {"ok": True, "task_id": task_id, "tab": "timeline", "text": text,
                    "title": job.get("source_title") or Path(job["source_path"]).stem,
                    "revision": None, "readonly": True, "replay": info}

    def _find_media_by_source(self, source: str) -> dict | None:
        media_store = self.controller.media
        raw_norm = os.path.normcase(source)
        if _has_real_method(media_store, "get_by_source_path"):
            found = media_store.get_by_source_path(source)
            if found is not None and os.path.normcase(found["source_path"]) == raw_norm:
                return found
        if _has_real_method(media_store, "get_by_canonical_path"):
            found = media_store.get_by_canonical_path(source)
            if found is not None and os.path.normcase(found["source_path"]) == raw_norm:
                return found
        conn = getattr(media_store, "_conn", None)
        if isinstance(conn, sqlite3.Connection) and hasattr(media_store, "_row_to_item"):
            candidates = [raw_norm]
            try:
                resolved_norm = os.path.normcase(str(Path(source).expanduser().resolve()))
                if resolved_norm not in candidates:
                    candidates.append(resolved_norm)
            except OSError:
                pass
            lock = getattr(media_store, "_lock", None)
            for candidate in candidates:
                if lock is not None:
                    with lock:
                        row = conn.execute("SELECT * FROM media WHERE canonical_path=?", (candidate,)).fetchone()
                else:
                    row = conn.execute("SELECT * FROM media WHERE canonical_path=?", (candidate,)).fetchone()
                if row is not None and os.path.normcase(row["source_path"]) == raw_norm:
                    return media_store._row_to_item(row)
        return next(
            (row for row in media_store.list_media(query=source)
             if os.path.normcase(row["source_path"]) == raw_norm),
            None,
        )

    def transcript_excerpt(self, task_id: str, revision: str, indices: list[int], save: bool = False) -> dict:
        """Preview or save selected original cues. No source or output paths come from JS."""
        from app.transcript_excerpts import transcript_excerpt
        return transcript_excerpt(self, task_id, revision, indices, save)

    def get_transcript_clip(self, task_id: str, start: float, end: float) -> dict:
        """Desktop-only clip from a registered source belonging to the given job."""
        import subprocess
        from app.transcript_replay import valid_interval
        from engine.contracts import EngineError
        if not isinstance(task_id, str) or not task_id.startswith("job:") or not valid_interval(start, end):
            return {"ok": False, "code": "invalid_interval"}
        try:
            with self._lock, self.controller.media_action_lock:
                blocked = self._restore_entry_error()
                if blocked:
                    return blocked
                job = self.controller.queue.get_job(task_id[4:])
                source = str((job or {}).get("source_path") or "")
                if not source or not (job.get("raw_path") or job.get("final_path")):
                    return {"ok": False, "code": "missing_source"}
                media = self._find_media_by_source(source)
                manifest = self._get_manifest_safe(task_id[4:])
                if not media and (manifest.get("job_id") != job["id"]
                                  or Path(manifest.get("source_path") or "") != Path(source)):
                    return {"ok": False, "code": "missing_source"}
                preview = self._preview_server()
            # Never hold the main bridge or library lock while decoding.
            return preview.transcript_clip(media["id"] if media else "", manifest.get("source_sha256", ""),
                                           start, end, registered_source=Path(source))
        except FileNotFoundError:
            return {"ok": False, "code": "missing_source"}
        except (OSError, ValueError, EngineError, subprocess.SubprocessError):
            return {"ok": False, "code": "unplayable"}

    def export_subtitles(self, task_id: str, fmt: str, dest_path: str) -> dict:
        """把任务的转写时间轴导出为 SRT/VTT 字幕文件。

        数据源是任务目录里的 ``*_segments.json``（资产化第一刀保留的时间轴）。
        老任务在字幕功能之前转写、没有该文件时返回 ``no_segments``，
        引导用户重新转写后再导出。
        """
        from engine.subtitles import build_subtitles, load_segments_file

        fmt = (fmt or "").lower().lstrip(".")
        if fmt not in ("srt", "vtt"):
            return {"ok": False, "code": "bad_format", "error": "只支持 SRT 或 VTT"}
        try:
            dest = self._validate_export_destination(
                dest_path, required_suffixes=(".srt", ".vtt"), append_suffix="." + fmt,
            )
        except ValueError as exc:
            return {"ok": False, "code": "bad_path", "error": str(exc)}
        with self._lock:
            is_download = False
            if isinstance(task_id, str) and task_id.startswith("job:"):
                bare_id = task_id[4:]
            elif isinstance(task_id, str) and task_id.startswith("dl:"):
                bare_id = task_id[3:]
                is_download = True
            else:
                bare_id = task_id
            task = self._get_task_row(bare_id, is_download=is_download)
            if task is None:
                return {"ok": False, "code": "no_task", "error": "任务不存在"}
            raw_value = task.get("raw_path") or ""
            if not raw_value:
                return {
                    "ok": False,
                    "code": "no_segments",
                    "error": "该任务没有转写文本，无法导出字幕",
                }
            segments_file = self._subtitle_segments_path(task)
            if segments_file is None or has_link_or_reparse_ancestor(segments_file):
                return {
                    "ok": False,
                    "code": "no_segments",
                    "error": "该文本转写于字幕导出功能之前，没有时间轴；请重新转写后再导出",
                }
            if _has_real_method(self.controller, "is_available_job_output"):
                job_ref = {"id": bare_id, **task}
                if not self.controller.is_available_job_output(
                    job_ref, segments_file, self.controller.settings.get("output_dir") or "",
                ):
                    return {
                        "ok": False,
                        "code": "no_segments",
                        "error": "字幕时间轴文件不在当前任务输出目录内",
                    }
            try:
                segments = load_segments_file(segments_file)
                content, ext = build_subtitles(segments, fmt)
                if not content.strip():
                    return {
                        "ok": False,
                        "code": "empty",
                        "error": "没有可导出的字幕内容",
                    }
                if dest.suffix.lower() not in (".srt", ".vtt"):
                    dest = dest.with_suffix("." + ext)
                dest.parent.mkdir(parents=True, exist_ok=True)
                # BOM 提升 Windows 播放器/剪辑软件对中文 SRT 的兼容性；原子落盘防中断损坏。
                tmp_path: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w", encoding="utf-8-sig", dir=dest.parent,
                        prefix=f".{dest.stem}-", suffix=".tmp", delete=False,
                    ) as handle:
                        tmp_path = Path(handle.name)
                        handle.write(content)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(tmp_path, dest)
                    tmp_path = None
                finally:
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                return {
                    "ok": False,
                    "code": "export_failed",
                    "error": f"导出失败：{exc}",
                }
            return {
                "ok": True,
                "path": str(dest),
                "format": fmt,
                "count": len(segments),
            }

    @staticmethod
    def _path_within(path: Path, root: Path) -> bool:
        try:
            path.expanduser().resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False

    def _document_preview(
        self,
        task: dict,
        *,
        out_root: Path | None = None,
        out_root_is_dir: bool | None = None,
        out_root_str: str | None = None,
        file_stats: dict[str, tuple[str, os.stat_result] | None] | None = None,
        strip_md=None,
        cache_only: bool = False,
    ) -> str:
        if out_root is None:
            raw_out = str(self.controller.settings.get("output_dir", "") or "")
            out_root = Path(raw_out).expanduser().resolve() if raw_out else Path().resolve()
        if out_root_is_dir is None:
            out_root_is_dir = out_root.is_dir()
        if out_root_str is None:
            out_root_str = str(out_root)
        job_out_dir = str(task.get("output_dir") or "")
        job_id = str(task.get("id") or task.get("task_id") or "")
        for key in ("final_path", "raw_path"):
            if file_stats is not None and key in file_stats:
                stat_entry = file_stats[key]
            else:
                stat_entry = self._stat_regular_file(task.get(key))
            if stat_entry is None:
                continue
            expanded, info = stat_entry
            cache_key = (expanded, out_root_str, job_out_dir, job_id)
            cached = self._doc_preview_cache.get(cache_key)
            if cached is not None and cached[0] == info.st_size and cached[1] == info.st_mtime_ns:
                if cached[2]:
                    return cached[2]
                continue
            if cache_only:
                continue
            path = Path(expanded)
            try:
                in_current_root = out_root_is_dir and path.resolve().is_relative_to(out_root)
            except (OSError, RuntimeError, ValueError):
                in_current_root = False
            if not in_current_root:
                in_recorded_dir = (
                    path.suffix.lower() in {".md", ".txt"}
                    and AppController.is_recorded_job_output(task, path)
                )
                if not in_recorded_dir:
                    continue
            try:
                with open(expanded, encoding="utf-8", errors="replace") as handle:
                    text = handle.read(1536)
            except OSError:
                continue
            text = text.strip()
            if strip_md is None:
                from app.ui.markdown_render import strip_markdown as strip_md
            preview = strip_md(text)[:160] if text else ""
            if len(self._doc_preview_cache) >= 2048:
                self._doc_preview_cache.pop(next(iter(self._doc_preview_cache)))
            self._doc_preview_cache[cache_key] = (info.st_size, info.st_mtime_ns, preview)
            if preview:
                return preview
        return ""

    # ------------------------------------------------------------ settings
    def _agent_editable_settings(self) -> set[str]:
        return set(_AGENT_EDITABLE_SETTINGS_ALLOWLIST & set(self.settings_store.defaults())) | {"agent_api_key"}

    def _agent_settings_snapshot(self) -> dict:
        settings = self.controller.settings
        allowed = self._agent_editable_settings()
        public = {key: settings.get(key) for key in sorted(allowed - {"agent_api_key"})}
        # An opaque keyed revision detects all concurrent changes, including a
        # key replacement, without exposing a guessable digest of that secret.
        return {"ok": True, "settings": public, "revision": self._settings_revision(),
                "secret_fields": {"agent_api_key": bool(settings.get("agent_api_key"))}}

    def get_agent_settings(self) -> dict:
        with self._lock, self.controller._settings_lock:
            return self._agent_settings_snapshot()

    def get_agent_activity(self) -> dict:
        enabled = bool(self.controller.settings.get("agent_enabled"))
        return {**self.controller.agent_activity.summary(enabled=enabled), 'processing_enabled': enabled, 'control_available': True}

    def preview_media_relink(self, media_id: str, candidate_path: str) -> dict:
        from engine.media_relink import MediaRelinker, MediaRelinkError
        try:
            with self.controller.media_action_lock:
                return MediaRelinker(self.controller.settings['database_path']).preview(media_id, candidate_path)
        except (MediaRelinkError, OSError) as exc:
            return {'ok': False, 'code': getattr(exc, 'code', 'unavailable'), 'error': str(exc)}

    def apply_media_relink(self, media_id: str, candidate_path: str, expected_revision: str) -> dict:
        from engine.media_relink import MediaRelinker, MediaRelinkError
        try:
            with self.controller.media_action_lock:
                return MediaRelinker(self.controller.settings['database_path']).apply(media_id, candidate_path, expected_revision=expected_revision)
        except (MediaRelinkError, OSError) as exc:
            return {'ok': False, 'code': getattr(exc, 'code', 'unavailable'), 'error': str(exc)}

    def save_agent_settings(self, changes: dict, expected_revision: str) -> dict:
        from engine.settings import SettingsError
        if (type(changes) is not dict or not changes or len(changes) > 100 or
                type(expected_revision) is not str or not re.fullmatch(r"[a-f0-9]{64}", expected_revision)):
            return {"ok": False, "code": "invalid_request", "error": "请提供设置变更及当前 revision"}
        # Match AppController.save_settings: pinning an extension origin takes
        # the media lock before the settings lock, without acquiring the bridge.
        with self._lock, self.controller.media_action_lock, self.controller._settings_lock:
            editable = self._agent_editable_settings()
            disallowed = [key for key in changes if type(key) is not str or key not in editable]
            if disallowed:
                # Backward-compatible read-only model readiness precheck when a
                # caller pairs whisper_model with a safe local model_dir; model_dir
                # itself is strictly protected and can never be saved by Agent.
                if (
                    disallowed == ["model_dir"]
                    and "whisper_model" in changes
                    and isinstance(changes.get("model_dir"), str)
                ):
                    raw_mdir = changes["model_dir"].strip()
                    safe_mdir = not raw_mdir
                    if raw_mdir and not is_unc_or_device_path(raw_mdir) and "\x00" not in raw_mdir:
                        mdir_path = Path(raw_mdir).expanduser()
                        try:
                            if not has_link_or_reparse_ancestor(mdir_path):
                                validate_storage_path(mdir_path)
                                safe_mdir = True
                        except (LibraryLocationError, OSError, ValueError):
                            safe_mdir = False
                    if safe_mdir:
                        from engine.model_manager import MODELS

                        model_name = changes["whisper_model"]
                        if isinstance(model_name, str) and model_name in {spec.name for spec in MODELS}:
                            try:
                                manager = self._model_manager({**self.controller.settings, "model_dir": raw_mdir})
                                state = manager.state(model_name)
                                if state.verified is not True:
                                    reason = getattr(state, "verification_error", "") or "模型缓存不完整，请重新下载"
                                    return {"ok": False, "code": "model_not_ready", "error": reason}
                            except Exception:
                                return {"ok": False, "code": "model_not_ready", "error": "无法确认模型状态，请重新检查"}
                return {"ok": False, "code": "protected_setting", "error": "该设置由账户、许可证或连接服务管理"}
            if not hmac.compare_digest(expected_revision, self._agent_settings_snapshot()["revision"]):
                return {"ok": False, "code": "revision_conflict", "error": "设置已修改，请重新读取后保存"}
            changes = dict(changes)
            if "agent_api_key" not in changes and any(key in changes and changes[key] != self.controller.settings.get(key)
                                                      for key in ("agent_provider", "agent_base_url")):
                # Repointing a write-only provider must never forward its old
                # secret to a new endpoint. Explicit replacement stays possible.
                changes["agent_api_key"] = ""
            try:
                result = self._save_settings(changes, source="agent")
            except (SettingsError, TypeError, ValueError):
                return {"ok": False, "code": "invalid_setting", "error": "设置值无效，请按设置文档修改"}
            if result.get("ok") is False:
                return {key: result[key] for key in ("ok", "code", "error") if key in result}
            return self._agent_settings_snapshot()

    def save_settings(self, changes: dict) -> dict:
        return self._save_settings(changes, source="ui")

    def _save_settings(self, changes: dict, *, source: str) -> dict:
        from engine.resource_settings import RESOURCE_FIELDS
        with self._lock:
            if changes and "whisper_model" in changes:
                from engine.model_manager import MODELS
                name = changes["whisper_model"]
                if not isinstance(name, str) or name not in {spec.name for spec in MODELS}:
                    return {"ok": False, "code": "invalid_model", "error": "请选择支持的转写模型"}
                if self._model_download.get("name") == name:
                    return {"ok": False, "code": "model_not_ready", "error": "模型正在下载，完成后再选择"}
                try:
                    # A directory and model supplied together are one atomic
                    # patch; verify in the destination rather than the old root.
                    manager = self._model_manager({**self.controller.settings, **changes})
                    state = manager.state(name)
                except Exception:
                    return {"ok": False, "code": "model_not_ready", "error": "无法确认模型状态，请重新检查"}
                if state.verified is not True:
                    reason = getattr(state, "verification_error", "") or "模型缓存不完整，请重新下载"
                    return {"ok": False, "code": "model_not_ready", "error": reason}
            clear_account = False
            if changes and "subscription_server_url" in changes:
                old_base = str(self.controller.settings.get("subscription_server_url") or "").strip().rstrip("/")
                new_base = str(changes.get("subscription_server_url") or "").strip().rstrip("/")
                clear_account = old_base != new_base
            # 先生 2026-11-16：与服务端 save_agent_settings 同款密钥安全规则
            # ——服务商或接口地址变化而未同时提交新 Key 时清空旧 Key，防止
            # 旧密钥被转发到新端点。预设切换（UI 路径）与 Agent CLI 路径语
            # 义一致；清空时在返回视图里带 agent_key_cleared 提示。
            agent_key_cleared = False
            if changes and ("agent_provider" in changes or "agent_base_url" in changes):
                old_provider = str(self.controller.settings.get("agent_provider") or "")
                old_agent_base = str(self.controller.settings.get("agent_base_url") or "").strip().rstrip("/")
                new_provider = str(changes.get("agent_provider", old_provider) or "")
                new_agent_base = str(changes.get("agent_base_url", old_agent_base) or "").strip().rstrip("/")
                key_supplied = bool(str(changes.get("agent_api_key") or "").strip())
                if key_supplied is False and (
                    old_provider != new_provider or old_agent_base != new_agent_base
                ):
                    changes = {**changes, "agent_api_key": ""}
                    agent_key_cleared = True
            if changes and any(field in changes for field in RESOURCE_FIELDS):
                self.controller.save_settings(changes, source=source)
            else:
                self.controller.save_settings(changes or {})
            if clear_account:
                self._clear_account()
            elif changes and "subscription_license_public_key" in changes:
                self._account_revision += 1
            settings = self.controller.settings
        if changes and "theme" in changes:
            self._sync_native_theme(settings.get("theme", "dark"))
        if changes and ("idle_curb_minutes" in changes or "idle_curb_mode" in changes):
            guard = getattr(self, "_resource_guard", None)
            if guard is not None:
                guard.on_settings_changed()
        with self._lock:
            view = self._frontend_settings_view()
            if agent_key_cleared:
                view["agent_key_cleared"] = True
            activity = getattr(self.controller, 'agent_activity', None)
            if changes and activity:
                try:
                    activity.record('settings.saved', True, 'settings', view['agent_settings_revision'])
                except OSError:
                    pass
            return view

    # ------------------------------------------------------------- 模型
    def _model_manager(self, settings=None):
        from engine.model_manager import ModelManager

        settings = self.controller.settings if settings is None else settings
        return ModelManager(
            settings.get("model_dir", "") or None,
            endpoint=settings.get("hf_endpoint", ""),
        )

    @staticmethod
    def _model_view(state, download: dict) -> dict:
        downloading = download.get("name") == state.spec.name
        ready = state.verified is True and not downloading
        reason = "下载中" if downloading else "" if ready else (
            getattr(state, "verification_error", "") or
            ("缓存不完整，请重新下载" if state.installed else "未下载")
        )
        return {
            "name": state.spec.name, "size_label": state.spec.size_label,
            "description": state.spec.description, "installed": state.installed,
            "verified": state.verified, "ready": ready, "reason": reason,
            "bytes_on_disk": state.bytes_on_disk,
        }

    def get_models(self) -> dict:
        """五档转写模型的本地缓存状态，供设置页展示与手动下载。"""
        manager = self._model_manager()
        try:
            states = manager.list_models()
        except Exception as exc:
            return {"ok": False, "error": f"读取模型状态失败: {exc}"}
        with self._lock:
            download = dict(self._model_download)
        raw_root = getattr(manager, "cache_root", "") or ""
        try:
            cache_root = Path(str(raw_root))
        except TypeError:
            cache_root = Path(".")
        probe = cache_root if cache_root.exists() else Path(cache_root.anchor)
        try:
            free_bytes = shutil.disk_usage(str(probe)).free
        except OSError:
            free_bytes = 0
        return {
            "ok": True,
            "cache_root": str(manager.cache_root),
            "free_bytes": free_bytes,
            "download": download,
            "models": [self._model_view(state, download) for state in states],
        }

    def download_model(self, name: str) -> dict:
        """手动下载模型到 model_dir/HF 缓存；不进安装包，由用户主动选择。"""
        if not isinstance(name, str) or not name.strip():
            return {"ok": False, "error": "模型名称无效"}
        name = name.strip()
        from engine.model_manager import MODELS
        if name not in {spec.name for spec in MODELS}:
            return {"ok": False, "error": "不支持的模型"}
        with self._lock:
            if self._model_download.get("name"):
                return {
                    "ok": False,
                    "error": f"已有模型下载中：{self._model_download['name']}",
                }
            self._model_download = {
                "name": name,
                "message": "准备模型缓存",
                "progress": 0.0,
                "error": "",
            }
        threading.Thread(
            target=self._download_model_worker, args=(name,), daemon=True
        ).start()
        return {"ok": True, "started": True, "name": name}

    def _download_model_worker(self, name: str) -> None:
        manager = self._model_manager()

        def on_progress(message: str, value: float | None) -> None:
            with self._lock:
                self._model_download["message"] = message
                if value is not None:
                    self._model_download["progress"] = value

        try:
            manager.download(name, progress=on_progress)
        except Exception as exc:
            with self._lock:
                self._model_download["error"] = str(exc)
        finally:
            with self._lock:
                # 前端轮询以 name 清空为停止信号，error 必须跨过重置保留下来，
                # 否则失败原因永远观察不到；开始下一次下载时才整体重置。
                error = self._model_download.get("error", "")
                self._model_download = {
                    "name": "",
                    "message": "",
                    "progress": None,
                    "error": error,
                }

    def delete_model(self, name: str) -> dict:
        """删除本地模型缓存（仅限模型缓存根内路径）。"""
        if not isinstance(name, str) or not name.strip():
            return {"ok": False, "error": "模型名称无效"}
        with self._lock:
            if self._model_download.get("name") == name.strip():
                return {"ok": False, "error": "模型正在下载，完成后再删除"}
            manager = self._model_manager()
            try:
                removed = manager.delete(name.strip())
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        result = self.get_models()
        result["removed"] = removed
        return result

    def delete_all_models(self) -> dict:
        """删除全部已安装的模型缓存（含不完整缓存），删除后需重新下载。"""
        with self._lock:
            if self._model_download.get("name"):
                return {"ok": False, "error": "模型正在下载，完成后再删除"}
            manager = self._model_manager()
            try:
                removed = manager.delete_all()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        result = self.get_models()
        result["removed"] = removed
        return result

    # ------------------------------------------------------------- 准备页
    def get_setup_check(self) -> dict:
        """准备页数据源：环境自检行 + 模型档位判定 + 一键配置修复计划。"""
        from engine import setup_check

        settings = self.controller.settings
        try:
            manager = self._model_manager()
            states = manager.list_models()
        except Exception as exc:
            return {"ok": False, "error": f"读取模型状态失败: {exc}"}
        try:
            cuda_probe = self._probe_cuda()
        except Exception as exc:  # 探测失败不挡准备页，按无 CUDA 展示
            cuda_probe = {"available": False, "error": str(exc)}
        with self._lock:
            download = dict(self._model_download)
        installed = {state.spec.name: self._model_view(state, download)["ready"] for state in states}
        try:
            cache_root = Path(str(getattr(manager, "cache_root", "") or "."))
        except TypeError:
            cache_root = Path(".")
        try:
            probe = cache_root if cache_root.exists() else Path(cache_root.anchor)
            free_bytes = shutil.disk_usage(str(probe)).free
        except OSError:
            free_bytes = None
        vram_mb = setup_check.detect_vram_mb()
        verdicts = setup_check.model_verdicts(
            cuda_available=bool(cuda_probe.get("available")),
            vram_mb=vram_mb,
            disk_free_bytes=free_bytes,
            installed=installed,
        )
        gpu_pack = self._gpu_pack_state()
        return {
            "ok": True,
            "cuda": cuda_probe,
            "vram_mb": vram_mb,
            "free_bytes": free_bytes,
            "gpu_pack": gpu_pack,
            "cache_root": str(cache_root),
            "settings": {
                "download_dir": settings.get("download_dir", ""),
                "whisper_model": settings.get("whisper_model", "tiny"),
                "device": settings.get("device", "cuda"),
                "hf_endpoint": settings.get("hf_endpoint", ""),
                "model_dir": settings.get("model_dir", ""),
            },
            "rows": setup_check.check_rows(
                cuda_probe=cuda_probe,
                vram_mb=vram_mb,
                disk_free_bytes=free_bytes,
                cache_root=cache_root,
                settings=settings,
                installed=installed,
            ),
            "models": [self._model_view(state, download) for state in states],
            "tiers": [
                {
                    "name": v.name,
                    "tier": v.tier,
                    "tier_label": v.tier_label,
                    "verdict": v.verdict,
                    "detail": v.detail,
                    "recommended": v.recommended,
                }
                for v in verdicts
            ],
            "fixes": setup_check.plan_fixes(
                cache_root=cache_root, settings=settings,
                states=[state for state in states if state.spec.name != download.get("name")],
            ),
            "download": download,
        }

    def _probe_cuda(self) -> dict:
        # ASR dependencies live in the packaged Worker, not in Desktop.
        # Source runs share the Python runtime and keep the local probe.
        if not getattr(sys, "frozen", False):
            from engine.asr import probe_cuda

            return probe_cuda()
        failure = {"available": False, "device_count": 0, "compute_types": [], "dll_dirs": [], "error": ""}
        try:
            from app.process_manager import worker_command

            command = worker_command(Path(__file__).resolve().parents[1], ":memory:")
            completed = subprocess.run(
                [*command, "--probe-gpu"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=10, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if completed.returncode != 0:
                raise ValueError("Worker GPU 检测未正常完成")
            report = json.loads(completed.stdout)
            if (not isinstance(report, dict) or set(report) != set(failure)
                    or not isinstance(report["available"], bool)
                    or not isinstance(report["device_count"], int) or isinstance(report["device_count"], bool)
                    or report["device_count"] < 0
                    or any(not isinstance(report[key], list) or any(not isinstance(item, str) for item in report[key])
                           for key in ("compute_types", "dll_dirs"))
                    or not isinstance(report["error"], str)
                    or report["available"] and (report["device_count"] == 0 or "float16" not in report["compute_types"])):
                raise ValueError("Worker GPU 检测结果格式无效")
            return report
        except subprocess.TimeoutExpired:
            failure["error"] = "Worker GPU 检测超时，请稍后重试"
        except (OSError, ValueError, TypeError):
            failure["error"] = "无法读取 Worker GPU 检测结果，请检查安装文件后重试"
        return failure

    # ------------------------------------------------- GPU 加速包（A2 拆包）
    def _worker_internal_dir(self) -> Path:
        """worker 的 _internal 目录：安装根/worker/_internal（与 get_ffmpeg
        的既有布局约定一致）；源码/开发布局退回 dist/FoilPage-Worker。"""
        root = Path(sys.executable).resolve().parent
        if root.name.lower() == "worker":
            return root / "_internal"
        for candidate in (root / "worker" / "_internal",
                          root / "FoilPage-Worker" / "_internal",
                          root / "VideoToArticle-Worker" / "_internal"):
            if candidate.is_dir():
                return candidate
        return root / "worker" / "_internal"

    def _gpu_pack_state(self) -> dict:
        """GPU 加速包状态：Worker 必须同时具备三个运行库组件。"""
        try:
            internal = self._worker_internal_dir()
            libs = _gpu_runtime_components(internal / "nvidia")
            return {"installed": set(libs) == set(_GPU_RUNTIME_DLLS), "components": libs, "target": str(internal / "nvidia")}
        except OSError:
            return {"installed": False, "components": [], "target": ""}

    def pick_gpu_pack(self) -> dict:
        """选择 GPU 加速包 zip（与安装器配套发布，先生 2026-10-08 拆包）。"""
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("GPU 加速包 (*.zip)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": str(result[0])}

    def install_gpu_pack(self, zip_path: str) -> dict:
        """把 GPU 加速包解压到 worker _internal/nvidia（engine/dll.py 自动发现）。

        安装器只含核心刚需程序（CPU 可完整转写）；GPU 用户在此自选安装。
        校验三个组件 DLL 与 nvidia 子树，流式受限解压并拒绝炸弹/符号链接/任意可执行文件；
        换包失败恢复旧库，成功保留旧库供回滚。安装后需重启 FoilPage（worker 重新加载 DLL）。
        """
        import tempfile
        import zipfile

        raw_zip = str(zip_path or "").strip()
        if not raw_zip or "\x00" in raw_zip or is_unc_or_device_path(raw_zip):
            return {"ok": False, "error": "请选择 GPU 加速包 zip 文件"}
        source = Path(raw_zip).expanduser()
        if has_link_or_reparse_ancestor(source) or not source.is_file() or source.suffix.lower() != ".zip":
            return {"ok": False, "error": "请选择 GPU 加速包 zip 文件"}
        with self._lock:
            staging = None
            previous = None
            try:
                internal = self._worker_internal_dir()
                if has_link_or_reparse_ancestor(internal):
                    return {"ok": False, "error": "运行库父目录是链接，无法安全替换，请检查实际安装目录"}
                target = internal / "nvidia"
                if has_link_or_reparse_ancestor(target):
                    return {"ok": False, "error": "运行库目录是链接，无法安全替换，请检查实际安装目录"}
                with zipfile.ZipFile(source) as bundle:
                    infos = bundle.infolist()
                    if len(infos) > _MAX_GPU_PACK_MEMBERS:
                        return {"ok": False, "error": f"GPU 加速包文件数量超出上限（>{_MAX_GPU_PACK_MEMBERS}），拒绝安装"}
                    for member in infos:
                        name = member.filename
                        parts = Path(name).parts
                        if (
                            not name
                            or not name.startswith("nvidia/")
                            or ".." in parts
                            or "\\" in name
                            or Path(name).is_absolute()
                        ):
                            return {"ok": False, "error": "包内路径不合法，拒绝安装"}
                        if any(
                            ":" in part or Path(part).is_reserved() or is_windows_reserved_name(part)
                            for part in parts
                        ):
                            return {"ok": False, "error": "包内路径包含不安全字符或系统保留名，拒绝安装"}
                        if stat.S_ISLNK((member.external_attr >> 16) & 0o170000):
                            return {"ok": False, "error": "GPU 加速包禁止包含符号链接条目，拒绝安装"}
                        if not member.is_dir():
                            ext = Path(name).suffix.lower()
                            if ext not in _GPU_PACK_ALLOWED_EXTS:
                                return {
                                    "ok": False,
                                    "error": f"GPU 加速包包含不允许的文件类型（{ext or '无后缀'}），拒绝安装",
                                }
                            declared_size = int(member.file_size or 0)
                            compress_size = max(int(member.compress_size or 0), 1)
                            if (
                                declared_size > _GPU_PACK_RATIO_CHECK_MIN_BYTES
                                and declared_size > compress_size * _MAX_GPU_PACK_COMPRESSION_RATIO
                            ):
                                return {"ok": False, "error": "GPU 加速包单文件压缩比超出安全上限（疑似压缩炸弹），拒绝安装"}
                    internal.mkdir(parents=True, exist_ok=True)
                    staging = Path(tempfile.mkdtemp(prefix=".gpu-pack-staging-", dir=internal))
                    staging_resolved = staging.resolve()
                    total_written = 0
                    for member in infos:
                        dest = (staging_resolved / member.filename).resolve()
                        if not dest.is_relative_to(staging_resolved):
                            return {"ok": False, "error": "包内路径越界，拒绝安装"}
                        if member.is_dir():
                            dest.mkdir(parents=True, exist_ok=True)
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        file_written = 0
                        compress_size = max(int(member.compress_size or 0), 1)
                        with bundle.open(member, "r") as src_stream, dest.open("wb") as dst_stream:
                            while True:
                                chunk = src_stream.read(256 * 1024)
                                if not chunk:
                                    break
                                file_written += len(chunk)
                                total_written += len(chunk)
                                if file_written > _MAX_GPU_PACK_FILE_BYTES:
                                    return {"ok": False, "error": "GPU 加速包单文件体积超出 2 GiB 安全上限，拒绝安装"}
                                if total_written > _MAX_GPU_PACK_TOTAL_BYTES:
                                    return {"ok": False, "error": "GPU 加速包解压总体积超出 4 GiB 安全上限，拒绝安装"}
                                if (
                                    file_written > _GPU_PACK_RATIO_CHECK_MIN_BYTES
                                    and file_written > compress_size * _MAX_GPU_PACK_COMPRESSION_RATIO
                                ):
                                    return {"ok": False, "error": "GPU 加速包单文件压缩比超出安全上限（疑似压缩炸弹），拒绝安装"}
                                dst_stream.write(chunk)
                staged_runtime = staging / "nvidia"
                if set(_gpu_runtime_components(staged_runtime)) != set(_GPU_RUNTIME_DLLS):
                    return {"ok": False, "error": "GPU 加速包缺少完整的 cuBLAS、cuDNN 或 NVRTC 运行库，请使用与安装器配套的包"}
                if has_link_or_reparse_ancestor(target):
                    return {"ok": False, "error": "运行库目录是链接，无法安全替换，请检查实际安装目录"}
                if target.exists():
                    previous = internal / (".gpu-pack-previous-" + secrets.token_hex(8))
                    target.rename(previous)
                try:
                    staged_runtime.rename(target)
                except OSError:
                    if previous is not None:
                        try:
                            previous.rename(target)
                        except OSError:
                            return {"ok": False, "error": "安装失败，旧运行库已保留，请恢复旧目录后重试",
                                    "previous_runtime": str(previous)}
                    raise
                state = self._gpu_pack_state()
                return {
                    "ok": True,
                    "installed": state["installed"],
                    "components": state["components"],
                    "needs_restart": True,
                    "previous_runtime": str(previous) if previous is not None else "",
                    "message": "GPU 加速库已安装，重启 FoilPage 后生效",
                }
            except (OSError, zipfile.BadZipFile) as exc:
                return {"ok": False, "error": f"安装失败：{exc}"}
            finally:
                if staging is not None:
                    shutil.rmtree(staging, ignore_errors=True)

    def apply_setup_fixes(self) -> dict:
        """一键配置环境：创建缓存目录、补默认镜像、默认模型切到已安装档位。

        与 plan_fixes 一一对应、幂等；绝不自动下载模型（下载始终由用户点击）。
        """
        from engine import setup_check

        settings = self.controller.settings
        try:
            manager = self._model_manager()
            states = manager.list_models()
        except Exception as exc:
            return {"ok": False, "error": f"读取模型状态失败: {exc}"}
        cache_root = Path(str(getattr(manager, "cache_root", "") or "."))
        applied: list[str] = []
        for fix in setup_check.plan_fixes(
            cache_root=cache_root, settings=settings, states=states
        ):
            action = fix.get("action")
            if action == "mkdir":
                try:
                    cache_root.mkdir(parents=True, exist_ok=True)
                    applied.append(fix["label"])
                except OSError:
                    continue
            elif action == "set_endpoint":
                with self._lock:
                    self.controller.save_settings(
                        {"hf_endpoint": setup_check.DEFAULT_HF_ENDPOINT}
                    )
                applied.append(fix["label"])
            elif action == "switch_default":
                result = self.save_settings({"whisper_model": str(fix.get("value") or "small")})
                if result.get("ok") is not False:
                    applied.append(fix["label"])
        result = self.get_setup_check()
        result["applied"] = applied
        return result

    def cache_status(self) -> dict:
        """缓存占用统计：可清理临时/日志大小与模型缓存大小。"""
        with self._lock:
            return self.controller.cache_status()

    def cleanup_cache(self) -> dict:
        """一键清理可再生的临时缓存与日志备份；不触碰用户数据。"""
        with self._lock:
            return self.controller.cleanup_cache()

    def get_storage_overview(self) -> dict:
        """存储盘点与软件瘦身总览（只读）。"""
        from engine.storage_slimmer import storage_overview

        with self._lock:
            return storage_overview(self.controller)

    def list_cleanup_candidates(
        self,
        kind: str = "videos",
        filter_mode: str = "all",
        sort_by: str = "size_desc",
        tag_filter: str = "",
    ) -> dict:
        """列出空间清理候选清单（托管下载视频或文稿）。"""
        from engine.storage_slimmer import list_cleanup_candidates

        with self._lock:
            running_deint = getattr(self, "_deinterlace_active", None)
            busy_media = frozenset(running_deint) if isinstance(running_deint, set) else frozenset()
            return list_cleanup_candidates(
                self.controller,
                kind=str(kind or "videos"),
                filter_mode=str(filter_mode or "all"),
                sort_by=str(sort_by or "size_desc"),
                tag_filter=str(tag_filter or ""),
                busy_media_ids=busy_media,
            )

    def slim_storage(self, options: dict | None = None) -> dict:
        """执行软件瘦身：清理选中的可再生缓存、压缩数据库或移除失效索引。"""
        from engine.storage_slimmer import slim_storage

        if options is not None and not isinstance(options, dict):
            return {"ok": False, "error": "瘦身参数无效"}
        with self._lock:
            result = slim_storage(
                self.controller,
                options,
                preview_server=self._media_preview,
            )
            self._cached_tasks_token = None
            self._cached_tasks_view = None
            self._cached_notification_token = None
            self._cached_notification_rows = None
            self._cached_all_tasks_token = None
            self._cached_all_tasks_rows = None
            self._cached_manifests_token = None
            self._cached_manifests_map = None
            self._last_push_fast_key = None
            self._last_push_digest = None
            self._invalidate_preview_cache()
            return result

    def get_auto_cleanup_preview(self) -> dict:
        """预览当前定时清理规则将会处理的旧文件与释放空间（只读）。"""
        with self._lock:
            return self.controller.storage_retention.preview(
                self.controller, self.controller.settings,
            )

    def run_auto_cleanup_now(self) -> dict:
        """立即执行一次当前配置的定时清理规则。"""
        with self._lock:
            settings_snapshot = dict(self.controller.settings)
            preview_server = self._media_preview
            running_deint = getattr(self, "_deinterlace_active", None)
            busy_media = frozenset(running_deint) if isinstance(running_deint, set) else frozenset()
        result = self.controller.storage_retention.run_if_due(
            self.controller,
            settings_snapshot,
            force=True,
            preview_server=preview_server,
            busy_document_check=self.is_document_busy_for_deletion,
            busy_media_ids=busy_media,
        )
        with self._lock:
            self._cached_tasks_token = None
            self._cached_tasks_view = None
            self._cached_notification_token = None
            self._cached_notification_rows = None
            self._cached_all_tasks_token = None
            self._cached_all_tasks_rows = None
            self._cached_manifests_token = None
            self._cached_manifests_map = None
            self._last_push_fast_key = None
            self._last_push_digest = None
            self._invalidate_preview_cache()
        return result

    def set_native_theme(self, theme: str) -> dict:
        """前端主题切换后通知原生标题栏随主题变色。"""
        self._sync_native_theme(theme)
        return {"ok": True}

    def _sync_native_theme(self, theme: str) -> None:
        applier = self._native_theme_applier
        if not applier:
            return
        try:
            applier(theme)
        except Exception:
            pass

    # -------------------------------------------------------------- worker
    def _worker_state(self) -> dict:
        try:
            running = bool(self.worker.running)
        except Exception:
            running = False
        pid = None
        if running:
            try:
                pid = self.worker.pid
            except Exception:
                pid = None
        guard = getattr(self, "_resource_guard", None)
        idle_suspended = bool(guard is not None and getattr(guard, "worker_idle_suspended", False) and not running)
        entry_error = self._processing_entry_error() if running else None
        waiting = entry_error is not None
        return {
            "running": running,
            "pid": pid,
            "idle_suspended": idle_suspended,
            "account_waiting": waiting,
            "label": (
                "等待登录" if waiting
                else "Worker 运行中" if running
                else "Worker 已休眠" if idle_suspended
                else "Worker 已停止"
            ),
            "meta": (
                "任务已保留，登录后继续" if waiting
                else "已释放内存/显存，有新转写自动唤醒" if idle_suspended
                else str(self.controller.settings.get("whisper_model") or "small") + "（" + ("GPU" if self.controller.settings.get("device", "cuda") != "cpu" else "CPU") + "）"
            ),
        }

    def worker_toggle(self) -> dict:
        if self.worker.running:
            self.worker.stop()
        else:
            if error := self._processing_entry_error():
                return error
            self.worker.start()
        state = self._worker_state()
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            guard.on_user_worker_toggle(bool(state.get("running")))
            state = self._worker_state()
        return state

    # ------------------------------------------------------- resource curb
    def _service_resource_status(self) -> dict:
        guard = getattr(self, "_resource_guard", None)
        guard_status = guard.status() if guard is not None else None
        with self._lock:
            status = guard_status if guard_status is not None else self._fallback_resource_status()
            api = self._local_api()
            if not self.controller.settings.get("local_api_enabled", True):
                # A saved switch does not close an existing listener.
                running = getattr(api, "running", status.get("local_api_running", False))
                state = "pending_disable" if running and not status.get("local_api_idle_suspended") else "disabled"
            elif status.get("local_api_idle_suspended"):
                state = "suspended"
            elif api is None and not getattr(self, "_api_enabled_at_start", True):
                # A live desktop guard starts the server on its next tick.
                state = "starting" if guard is not None else "pending_enable"
            else:
                fallback = "online" if status.get("local_api_running") else "stopped"
                state = getattr(api, "watchdog_status", fallback)
            result = {"ok": True, **status, "local_api_status": state}
            if sys.platform == "win32" and getattr(sys, "frozen", False):
                from app.startup import startup_enabled

                try:
                    result["startup_registered"] = startup_enabled()
                except OSError:
                    # A registry access error is not evidence of a missing entry.
                    result["startup_registered"] = None
            return result

    def get_resource_status(self, include_history: bool = True) -> dict:
        """Return the local service status and desktop-only setting history."""
        status = self._service_resource_status()
        if not include_history:
            return status
        history = getattr(self.settings_store, "resource_history", None)
        return {**status, "settings_history": history.entries() if history is not None else []}

    def curb_resources_now(self, mode: str = "") -> dict:
        """Immediately curb local services & memory, or defer until active work finishes."""
        chosen = str(mode or "").strip().lower()
        if chosen and chosen not in ("standard", "deep"):
            return {"ok": False, "code": "invalid_request", "error": "收束模式必须是 standard 或 deep"}
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            return guard.curb_now(mode=chosen)
        # Standalone Bridge fallback (no desktop guard wired).
        with self._lock:
            actions: list[str] = []
            if getattr(self.worker, "running", False):
                self.worker.stop()
                actions.append("worker_stopped")
            self.close_media_preview()
            if hasattr(self.controller, "reclaim_memory"):
                self.controller.reclaim_memory()
                actions.append("db_memory_reclaimed")
            self.reclaim_postprocess_memory()
            return {
                "ok": True,
                **self._fallback_resource_status(),
                "curbed": True,
                "deferred": False,
                "actions": actions,
                "message": "已收束本地占用",
            }

    def wake_local_services(self) -> dict:
        """Resume suspended local services and cancel any active curb countdown."""
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            return guard.wake(start_worker=True, reason="manual")
        with self._lock:
            if not getattr(self.worker, "running", False) and self._processing_entry_error() is None:
                self.worker.start()
            return {
                "ok": True,
                **self._fallback_resource_status(),
                "message": "本地服务已恢复正常待命",
            }

    def arm_service_window(self, minutes: int, mode: str = "") -> dict:
        """Keep local services active for ``minutes`` (0 to cancel), then auto-curb."""
        chosen = str(mode or "").strip().lower()
        if chosen and chosen not in ("standard", "deep"):
            return {"ok": False, "code": "invalid_request", "error": "收束模式必须是 standard 或 deep"}
        guard = getattr(self, "_resource_guard", None)
        if guard is not None:
            return guard.arm_service_window(minutes, mode=chosen)
        if isinstance(minutes, bool) or not isinstance(minutes, int) or (minutes != 0 and not 5 <= minutes <= 480):
            return {"ok": False, "code": "invalid_request", "error": "限时时长需为 0 或 5–480 分钟"}
        return {
            "ok": True,
            **self._fallback_resource_status(),
            "window_minutes": minutes,
            "message": "已取消限时收束" if minutes == 0 else f"已开启限时运行（{minutes} 分钟）",
        }

    # ---------------------------------------------------------- browser
    def _local_api(self):
        provider = getattr(self, "_local_api_provider", None)
        api = provider() if callable(provider) else None
        return api if api is not None else None

    def download_from_url(self, url: str, title: str = "", transcribe: bool = True, quality: str = "") -> dict:
        """Persist one desktop request before attempting a network handoff."""
        if error := self._processing_entry_error():
            return error
        api = self._local_api()
        if not self.controller.settings.get("local_api_enabled", True):
            return {"ok": False, "code": "service_disabled", "error": "请先在设置中启用本地连接服务"}
        if api is None:
            return {"ok": False, "error": "本地下载服务尚未启动，请到「设置 → Agent 控制」开启本地服务，或重启 FoilPage 后重试"}
        from engine.downloader import DownloadAdapterError, detect_platform, is_direct_media_url, validate_supported_url
        from app.local_api import _safe_failure_page_url
        try:
            source_url = _extract_pasted_url(url)
            selected_quality = str(quality or "").strip()
            platform = detect_platform(source_url)
            direct = is_direct_media_url(source_url)
            parsed = urllib.parse.urlsplit(source_url)
            if direct and (parsed.query or parsed.fragment):
                raise DownloadAdapterError("temporary_media_url", "请粘贴视频页链接，临时媒体地址不能保存")
            if not direct and platform != "unknown":
                normalized = validate_supported_url(source_url)
                source_url = _safe_failure_page_url(urllib.parse.urlsplit(normalized)._replace(scheme="https").geturl())
                if platform == "douyin" and not re.search(r"/(?:video|note)/\d+", parsed.path):
                    modal_id = urllib.parse.parse_qs(parsed.query).get("modal_id", [""])[0]
                    if re.fullmatch(r"[0-9]{10,24}", modal_id):
                        source_url = f"https://www.douyin.com/video/{modal_id}"
            elif platform == "unknown" and (parsed.query or parsed.fragment):
                raise DownloadAdapterError("temporary_media_url", "请粘贴视频页链接，临时媒体地址不能保存")
            if platform == "douyin" and not direct:
                # The desktop WebView cannot read browser cookies. Ask the
                # paired extension over its authenticated local socket so it
                # reads a Douyin-only cookie set only for this click.
                douyin_kwargs: dict = {
                    "title": str(title or "").strip()[:240],
                    "transcribe": bool(transcribe),
                }
                if selected_quality:
                    douyin_kwargs["quality"] = selected_quality
                submit = getattr(api, "queue_douyin_link_from_desktop", None) or api.submit_douyin_link_from_desktop
                item = submit(source_url, **douyin_kwargs)
            else:
                dl_options: dict = {"transcribe_after_download": bool(transcribe)}
                if not api.running:
                    dl_options["client_request_id"] = secrets.token_hex(16)
                if selected_quality:
                    dl_options["quality"] = selected_quality
                item = api.coordinator.submit(
                    source_url,
                    title=str(title or "").strip()[:240],
                    options=dl_options,
                    mode="local",
                )
            # Import will enqueue ASR when the media is actually available.
            self._notify_work_enqueued("download")
            waiting = (item.get("error") or {}).get("code") == "desktop_pending"
            if waiting or (not api.running and item.get("status") == "received"):
                return {"ok": True, "job": item, "task_id": f"dl:{item['id']}",
                        "queued_for": "extension" if api.running else "service"}
            return {"ok": True, "job": item}
        except (DownloadAdapterError, ValueError) as exc:
            result = {
                "ok": False,
                "code": getattr(exc, "code", "invalid_request"),
                "error": str(exc),
            }
            download_id = str(getattr(exc, "download_id", "") or "")
            if re.fullmatch(r"[a-f0-9]{12}", download_id):
                result["task_id"] = f"dl:{download_id}"
            return result

    def browser_status(self) -> dict:
        """Browser extension pairing status (local API running / extension pinned)."""
        api = self._local_api()
        running = bool(api is not None and api.running)
        pairing_active = bool(running and getattr(api, "pairing_active", False))
        pairing_remaining = int(getattr(api, "pairing_remaining_seconds", 0) or 0) if pairing_active else 0
        pairing_version = int(getattr(api, "pairing_version", 0) or 0) if api is not None else 0
        connected_clients = int(getattr(api, "connected_extension_count", 0) or 0) if running else 0
        return {
            "ok": True,
            "running": running,
            "configured": bool(api is not None and getattr(getattr(api, "origin_policy", None), "origin", "")),
            "origin": (getattr(getattr(api, "origin_policy", None), "origin", "") if api is not None else "") or "",
            "port": (api.port if api is not None else self.controller.settings.get("local_api_port", 18765)),
            "extension_dir": str(_browser_extension_dir()),
            "pairing_active": pairing_active,
            "pairing_remaining_seconds": pairing_remaining,
            "pairing_version": pairing_version,
            "connected_clients": connected_clients,
        }

    def begin_browser_pairing(self) -> dict:
        """Open a pairing window for the browser extension and return guidance."""
        guard = getattr(self, "_resource_guard", None)
        if guard is not None and getattr(guard, "local_api_idle_suspended", False):
            guard.on_work_enqueued(kind="download")
        api = self._local_api()
        if api is None:
            return {"ok": False, "error": "本地 API 未启用，请在设置中开启"}
        seconds = api.begin_pairing() if api.running else 0
        if not seconds:
            return {"ok": False, "error": "本地 API 未运行，请在「设置 → Agent 控制」中启用本地 API"}
        return {
            "ok": True,
            "seconds": seconds,
            "port": api.port,
            "extension_dir": str(_browser_extension_dir()),
            "pairing_version": int(getattr(api, "pairing_version", 0) or 0),
        }

    # --------------------------------------------------------------- files
    def open_path(self, path_value: str) -> dict:
        raw = str(path_value or "").strip()
        if not raw or "\x00" in raw or is_unc_or_device_path(raw):
            return {"ok": False, "error": "不支持打开网络共享或非法路径"}
        path = Path(raw).expanduser()
        if has_link_or_reparse_ancestor(path) or not path.is_file():
            return {"ok": False, "error": "文件不存在"}
        try:
            if os.name == "nt":
                subprocess.Popen([_EXPLORER_EXE, "/select,", str(path)])
            else:
                os.startfile(path.parent)
            return {"ok": True}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def show_in_folder(self, path_value: str) -> dict:
        return self.open_path(path_value)

    def play_media(self, task: dict) -> dict:
        from engine.media_store import MEDIA_EXTS

        path_value = task.get("downloaded_path") if task.get("kind") == "download" else task.get("source_path")
        raw = str(path_value or "").strip()
        if not raw or "\x00" in raw or is_unc_or_device_path(raw):
            return {"ok": False, "error": "媒体文件尚未生成或已移除"}
        path = Path(raw).expanduser()
        if has_link_or_reparse_ancestor(path) or not path.is_file():
            return {"ok": False, "error": "媒体文件尚未生成或已移除"}
        if path.suffix.lower() not in MEDIA_EXTS:
            return {"ok": False, "error": "仅支持播放受支持的音视频媒体文件"}
        try:
            codecs = probe_video_codecs(str(path))
            if "hevc" in codecs:
                player = find_external_media_player()
                if not player:
                    return {"ok": False, "error": "视频为 HEVC 编码，请安装 PotPlayer/VLC 后重试"}
                subprocess.Popen([player, str(path)])
                return {"ok": True, "player": "external"}
            os.startfile(path)
            return {"ok": True}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"视频无法打开：{exc}"}

    def open_directory(self, path_value: str) -> dict:
        raw = str(path_value or "").strip()
        if not raw or "\x00" in raw or is_unc_or_device_path(raw):
            return {"ok": False, "error": "不支持打开网络共享或非法路径"}
        path = Path(raw).expanduser()
        if has_link_or_reparse_ancestor(path) or not path.is_dir():
            return {"ok": False, "error": "目录不存在"}
        try:
            os.startfile(str(path))
            return {"ok": True}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def open_output_dir(self) -> dict:
        raw = str(self.controller.settings.get("output_dir") or "").strip()
        if not raw or "\x00" in raw or is_unc_or_device_path(raw):
            return {"ok": False, "error": "输出目录不存在"}
        path = Path(raw).expanduser()
        if not has_link_or_reparse_ancestor(path) and path.is_dir():
            os.startfile(str(path))
            return {"ok": True}
        return {"ok": False, "error": "输出目录不存在"}

    # ------------------------------------------------------- launch/app
    def set_launch_at_startup(self, enabled: bool) -> dict:
        """Toggle the Windows Run-key registration and persist the setting."""
        from app.startup import disable_startup, enable_startup

        if enabled:
            enable_startup()
        else:
            disable_startup()
        with self._lock:
            self.controller.save_settings({"launch_at_startup": bool(enabled)})
            return self.controller.settings

    _PICKABLE_DIR_KEYS = frozenset({
        "output_dir", "download_dir", "browser_download_dir", "model_dir",
        "knowledge_archive_dir", "auto_watch_dir",
    })

    def get_glossary(self) -> dict:
        """Return the personal ASR/Agent correction glossary from local settings."""
        from engine.glossary import normalize_glossary
        with self._lock:
            settings = self.controller.settings
            return {
                "ok": True,
                "enabled": bool(settings.get("asr_glossary_enabled", True)),
                "entries": normalize_glossary(settings.get("asr_glossary")),
            }

    def save_glossary_entry(self, wrong: str, right: str) -> dict:
        """Add or update a single manual correction pair in the personal glossary."""
        from engine.glossary import record_glossary_corrections
        w = " ".join(str(wrong or "").split()).strip()
        r = " ".join(str(right or "").split()).strip()
        if not (2 <= len(w) <= 24) or not (2 <= len(r) <= 24):
            return {"ok": False, "error": "原词与正确词须为 2–24 个字符"}
        if w.casefold() == r.casefold():
            return {"ok": False, "error": "原词与正确词不能相同"}
        with self._lock:
            current = self.controller.settings.get("asr_glossary")
            merged, changed = record_glossary_corrections(current, [(w, r)], source="manual")
            if not changed:
                return {"ok": False, "error": "词条格式不符合要求（不能为纯数字）"}
            self.controller.save_settings({"asr_glossary": merged})
            return {"ok": True, "entries": merged, "changed": changed}

    def delete_glossary_entry(self, wrong: str) -> dict:
        """Delete one entry from the personal glossary by its wrong term."""
        from engine.glossary import delete_glossary_entry as _remove_entry
        with self._lock:
            current = self.controller.settings.get("asr_glossary")
            kept, removed = _remove_entry(current, str(wrong or ""))
            if removed:
                self.controller.save_settings({"asr_glossary": kept})
            return {"ok": True, "entries": kept, "removed": removed}

    def _archive_one_document(self, bare: str, archive_dir: str, *, dl_url_map: dict[str, str] | None = None) -> tuple[Path, str]:
        """Export one bare job_id into ``archive_dir``; caller holds ``self._lock``."""
        from app.corpus_export import export_document_to_corpus
        job = self.controller.queue.get_job(bare)
        manifest = self.controller.queue.get_manifest(bare) or {}
        if not job:
            raise ValueError("文稿不存在")
        doc_text = ""
        for tab in ("final", "raw"):
            try:
                read_res = self.controller.read_document_text(bare, tab)
                doc_text = str(read_res.get("text") or "")
                if doc_text.strip():
                    break
            except Exception:
                continue
        if not doc_text.strip():
            raise ValueError("当前文稿内容为空，无法归档")
        title = str(
            job.get("source_title")
            or manifest.get("source_title")
            or manifest.get("original_source_title")
            or Path(str(job.get("source_path") or bare)).stem
        ).strip()
        source_url = ""
        if dl_url_map is not None:
            source_url = dl_url_map.get(bare, "")
        else:
            try:
                dl_store = getattr(self.controller, "downloads", None)
                if dl_store is not None and hasattr(dl_store, "list"):
                    for row in dl_store.list(limit=500):
                        if row.get("job_id") == bare and row.get("url"):
                            source_url = str(row["url"])
                            break
            except Exception:
                source_url = ""
        metadata = {
            "job_id": bare,
            "created_at": str(manifest.get("created_at") or job.get("created_at") or ""),
            "source_title": str(manifest.get("source_title") or job.get("source_title") or ""),
            "original_source_title": str(manifest.get("original_source_title") or ""),
            "source_url": source_url,
            "duration_sec": manifest.get("duration_sec"),
            "tags": list(job.get("tags") or manifest.get("agent_tags") or []),
            "verify_verdict": str(manifest.get("verify_verdict") or ""),
            "verify_score": manifest.get("verify_score"),
            "speaker_count": manifest.get("speaker_count"),
        }
        dest = export_document_to_corpus(
            archive_dir, title=title, markdown=doc_text, metadata=metadata,
        )
        return dest, dest.name

    def archive_document_to_corpus(self, task_id: str) -> dict:
        """Export one completed Markdown document with YAML frontmatter into knowledge_archive_dir."""
        bare = task_id[4:] if isinstance(task_id, str) and task_id.startswith("job:") else str(task_id or "").strip()
        if not bare:
            return {"ok": False, "error": "任务不存在"}
        with self._lock:
            archive_dir = str(self.controller.settings.get("knowledge_archive_dir") or "").strip()
            if not archive_dir:
                return {
                    "ok": False,
                    "code": "archive_dir_unconfigured",
                    "error": "请先在「设置 → 数据」配置语料归档目录",
                }
            try:
                dest, filename = self._archive_one_document(bare, archive_dir)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "path": str(dest), "filename": filename}

    def batch_archive_to_corpus(self, task_ids: list[str]) -> dict:
        """Export up to 500 completed Markdown documents into knowledge_archive_dir."""
        if not isinstance(task_ids, list) or not task_ids or len(task_ids) > 500:
            return {"ok": False, "error": "请选择要归档的文稿（单次最多 500 篇）"}
        bare_ids: list[str] = []
        seen: set[str] = set()
        for raw in task_ids:
            if not isinstance(raw, str):
                continue
            cleaned = raw[4:] if raw.startswith("job:") else ("" if raw.startswith("dl:") else raw.strip())
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                bare_ids.append(cleaned)
        if not bare_ids:
            return {"ok": False, "error": "请选择要归档的文稿"}
        with self._lock:
            archive_dir = str(self.controller.settings.get("knowledge_archive_dir") or "").strip()
            if not archive_dir:
                return {
                    "ok": False,
                    "code": "archive_dir_unconfigured",
                    "error": "请先在「设置 → 数据」配置语料归档目录",
                }
            dl_url_map: dict[str, str] = {}
            try:
                dl_store = getattr(self.controller, "downloads", None)
                if dl_store is not None and hasattr(dl_store, "list"):
                    for row in dl_store.list(limit=2000):
                        jid = row.get("job_id")
                        if jid and row.get("url") and jid not in dl_url_map:
                            dl_url_map[str(jid)] = str(row["url"])
            except Exception:
                dl_url_map = {}
            archived = skipped = failed = 0
            errors: list[str] = []
            for bare in bare_ids:
                job = self.controller.queue.get_job(bare)
                if not job or job.get("status") != "done":
                    skipped += 1
                    continue
                try:
                    self._archive_one_document(bare, archive_dir, dl_url_map=dl_url_map)
                    archived += 1
                except Exception as exc:
                    failed += 1
                    if len(errors) < 10:
                        errors.append(f"{bare}: {exc}")
            return {
                "ok": True,
                "archived": archived,
                "skipped": skipped,
                "failed": failed,
                "errors": errors,
                "target_dir": archive_dir,
            }

    def archive_synthesis_to_corpus(
        self,
        title: str,
        markdown: str,
        source_titles: list[str] | None = None,
    ) -> dict:
        """Archive a cross-document synthesis Markdown report into knowledge_archive_dir."""
        from app.corpus_export import export_document_to_corpus
        clean_md = str(markdown or "").strip()
        if not clean_md:
            return {"ok": False, "error": "联合提炼内容为空，无法归档"}
        clean_title = " ".join(str(title or "跨篇联合提炼").split()).strip()[:120] or "跨篇联合提炼"
        sources = [
            " ".join(str(s).split()).strip()[:80]
            for s in (source_titles or [])
            if isinstance(s, str) and str(s).strip()
        ][:10]
        with self._lock:
            archive_dir = str(self.controller.settings.get("knowledge_archive_dir") or "").strip()
            if not archive_dir:
                return {
                    "ok": False,
                    "code": "archive_dir_unconfigured",
                    "error": "请先在「设置 → 数据」配置语料归档目录",
                }
            meta = {
                "job_id": "synth-" + hashlib.sha256((clean_title + "\n" + clean_md[:500]).encode("utf-8")).hexdigest()[:10],
                "source_title": " / ".join(sources[:5]) if sources else clean_title,
                "tags": ["联合提炼"],
            }
            try:
                dest = export_document_to_corpus(
                    archive_dir, title=clean_title, markdown=clean_md, metadata=meta,
                )
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "path": str(dest), "filename": dest.name}

    def pick_video_scan_directory(self) -> dict:
        import webview

        window = self._window()
        if window is None:
            return {'ok': False, 'error': '窗口不可用'}
        result = window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return {'ok': False, 'cancelled': True}
        value = str(result[0])
        if not Path(value).is_absolute() or value.startswith(('\\\\', '//')):
            return {'ok': False, 'error': '请选择本地文件夹'}
        return {'ok': True, 'path': value}

    def open_author_website(self) -> dict:
        """Open the fixed author URL without expanding the release URL allowlist."""
        import webbrowser
        return {'ok': bool(webbrowser.open('https://keeppoiesis.com/'))}

    def open_url(self, url: str) -> dict:
        from engine.product_events import release_url
        if not release_url(url):
            return {'ok': False, 'error': '更新链接无效'}
        import webbrowser
        return {'ok': bool(webbrowser.open(url))}

    def pick_setting_dir(self, key: str) -> dict:
        """Open a folder picker and store the result under a whitelisted key."""
        if key not in self._PICKABLE_DIR_KEYS:
            return {"ok": False, "error": "不支持的设置项"}
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return {"ok": False, "cancelled": True}
        with self._lock:
            # The native picker may stay open while another operation starts.
            # Check again at the save boundary, including archived active jobs.
            if key == "model_dir":
                busy_error = "模型正在使用或下载，请完成后再更改缓存目录"
                if self._model_download.get("name"):
                    return {"ok": False, "error": busy_error}
                try:
                    tasks = self.controller.task_rows(include_archived=True)
                    in_use = any(
                        task.get("status") in {"transcribing", "processing"}
                        or (task.get("kind") == "transcription" and task.get("status") == "running")
                        for task in tasks
                    )
                except Exception:
                    return {"ok": False, "error": "无法确认模型使用状态，请稍后重试"}
                if in_use:
                    return {"ok": False, "error": busy_error}
            self.controller.save_settings({key: str(result[0])})
            return {"ok": True, "settings": self.controller.settings}

    # --------------------------------------------------------------- misc
    def system_notify(self, title: str, message: str) -> dict:
        """Show a notification-area bubble for a completed/failed task."""
        if self._notifier is None:
            return {"ok": False, "error": "通知不可用"}
        shown = self._notifier(str(title or ""), str(message or ""))
        return {"ok": bool(shown)}

    def pick_notification_sound(self, kind: str) -> dict:
        """选择自定义提示音 WAV（success/error），选择后立即保存。"""
        if kind not in ("success", "error"):
            return {"ok": False, "error": "kind 无效"}
        import webview

        window = self._window()
        if window is None:
            return {"ok": False, "error": "窗口不可用"}
        result = window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("WAVE 音频 (*.wav)",)
        )
        if not result:
            return {"ok": False, "cancelled": True}
        with self._lock:
            self.controller.save_settings(
                {f"notification_sound_{kind}_path": str(result[0])}
            )
            return {"ok": True, "settings": self.controller.settings}

    def preview_notification_sound(
        self, kind: str, pack: str = "", custom_path: str = ""
    ) -> dict:
        """试听提示音（不落盘）：按当前设置叠加显式 pack/自定义路径。"""
        if kind not in ("success", "error"):
            return {"ok": False, "error": "kind 无效"}
        from app.notification_sounds import play_notification_sound

        with self._lock:
            settings = dict(self.controller.settings)
        if pack:
            settings["notification_sound_pack"] = pack
        if custom_path:
            settings[f"notification_sound_{kind}_path"] = custom_path
        play_notification_sound(kind, settings)
        return {"ok": True}

    def _emit_notification(
        self,
        title: str,
        message: str,
        *,
        kind: str = "postprocess",
        task_id: str = "",
        failed: bool = False,
        target_view: str = "library",
        target_tab: str = "",
        system_category: str = "postprocess",
    ) -> dict:
        """Queue an actionable in-app notification and dispatch desktop alert if enabled."""
        with self._lock:
            settings = dict(self.controller.settings)
        master_on = settings.get("task_notifications", True) is not False
        cat_key = {
            "download": "notify_on_download_complete",
            "transcription": "notify_on_transcribe_complete",
            "postprocess": "notify_on_postprocess_complete",
        }.get(system_category, "notify_on_postprocess_complete")
        category_on = settings.get(cat_key, True) is not False
        delivered = False
        if master_on and category_on:
            if self._notifier is not None:
                try:
                    delivered = bool(self._notifier(str(title or ""), str(message or "")))
                except Exception:
                    delivered = False
            if self._beeper is not None:
                try:
                    self._beeper("error" if failed else "success")
                except Exception:
                    pass
        event = {
            "title": str(title or "")[:80],
            "message": str(message or "")[:200],
            "delivered": delivered,
            "external_muted": not (master_on and category_on),
            "kind": kind,
            "task_id": str(task_id or ""),
            "task_kind": system_category,
            "failed": bool(failed),
            "target_view": str(target_view or ""),
            "target_tab": str(target_tab or ""),
        }
        with self._lock:
            self._pending_notifications.append(event)
            self._pending_notifications[:] = self._pending_notifications[-24:]
        window = self._window()
        if window is not None:
            threading.Thread(target=self.push_state, name="foilpage-notify-push", daemon=True).start()
        return event

    def quit_app(self) -> None:
        self._on_quit()

    def push_state(self, notifications: list[dict] | None = None) -> None:
        """Serialize timer and window-show pushes without blocking bridge callbacks."""
        with self._push_lock:
            self._push_state(notifications)

    @staticmethod
    def _hashable_value(value: object) -> object:
        if isinstance(value, (str, int, float, bool, type(None))):
            return value
        if isinstance(value, (list, tuple)):
            return tuple(Bridge._hashable_value(item) for item in value)
        if isinstance(value, dict):
            return tuple(sorted((str(k), Bridge._hashable_value(v)) for k, v in value.items()))
        return repr(value)

    def _product_notifications_stamp(self) -> tuple[bool, object]:
        """Return (cacheable, cheap_stamp) for product notifications without JSON parsing."""
        if "get_product_notifications" in self.__dict__:
            return False, None
        inbox = getattr(self.controller, "product_events", None)
        if inbox is None:
            return True, None
        path_val = getattr(inbox, "path", None)
        if not isinstance(path_val, (str, Path)):
            return False, None
        try:
            st = Path(path_val).stat()
            return True, (st.st_size, st.st_mtime_ns, st.st_ino, int(time.monotonic() // 60))
        except OSError:
            return True, None

    def _push_fast_key(
        self,
        token: tuple[int, int, int] | None,
        worker_state: dict,
        resources_state: dict,
        chrome_state: dict,
        launch_state: dict,
    ) -> tuple | None:
        if token is None or "_frontend_settings_view" in self.__dict__:
            return None
        notice_ok, notice_stamp = self._product_notifications_stamp()
        if not notice_ok:
            return None
        settings = self.controller.settings
        has_account = bool(settings.get("account_login_token"))
        return (
            token,
            self._hashable_value(worker_state),
            self._hashable_value(resources_state),
            self._hashable_value(chrome_state),
            self._hashable_value(launch_state),
            self._hashable_value(settings),
            getattr(self, "_account_revision", 0),
            int(getattr(self, "_video_catalog_revision", 0)),
            int(time.time() // 60) if has_account else 0,
            notice_stamp,
            bool(getattr(self.controller, "_backup_restore_blocked", False)),
            str(getattr(self.settings_store, "base_dir", "")),
        )

    def _push_state(self, notifications: list[dict] | None) -> None:
        # Keep undelivered events until WebView has accepted a push, including
        # events posted while the window is still starting.
        with self._lock:
            if notifications:
                self._pending_notifications = [*getattr(self, "_pending_notifications", []), *notifications][-24:]
        window = self._window()
        if window is None:
            return
        try:
            # Read resource_guard snapshots BEFORE acquiring self._lock so
            # Bridge._lock never nests ResourceGuard._lock.
            worker_state = self._worker_state()
            resources_state = self._resource_push_snapshot()
            with self._lock:
                pending_notifications = list(getattr(self, "_pending_notifications", ()))
                token = self._db_change_token()
                chrome_state = self.get_window_chrome()
                launch_state = dict(self._launch_context())
                fast_key = self._push_fast_key(
                    token, worker_state, resources_state, chrome_state, launch_state,
                )
                if (
                    not pending_notifications
                    and fast_key is not None
                    and fast_key == getattr(self, "_last_push_fast_key", None)
                ):
                    return
                if (
                    token is not None
                    and token == self._cached_tasks_token
                    and self._cached_tasks_view is not None
                ):
                    tasks_out, summary_out = self._cached_tasks_view
                else:
                    rows = self.controller.task_rows()
                    tasks_out = self._tasks(rows)
                    summary_out = self._summary(rows)
                    if token is not None:
                        self._cached_tasks_token = token
                        self._cached_tasks_view = (tasks_out, summary_out)
                settings_view = self._frontend_settings_view()
                state_payload = {
                    "tasks": tasks_out,
                    "summary": summary_out,
                    "worker": worker_state,
                    "resources": resources_state,
                    "product_notifications": self.get_product_notifications(),
                    "window_chrome": chrome_state,
                    "launch_context": launch_state,
                    "account_access": settings_view["account_access"],
                    "agent_settings_revision": settings_view["agent_settings_revision"],
                    "video_revision": int(getattr(self, "_video_catalog_revision", 0)),
                }
                digest = hashlib.sha256(
                    json.dumps(state_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
                if not pending_notifications and digest == getattr(self, "_last_push_digest", None):
                    self._last_push_fast_key = fast_key
                    return
                payload = {
                    **state_payload,
                    "notifications": pending_notifications,
                    "ts": int(time.time() * 1000),
                }
                js = "window.__onState(" + json.dumps(payload, ensure_ascii=False) + ");"
                # Bootstrap may invalidate the digest while WebView delivers this push.
                self._last_push_digest = digest
                self._last_push_fast_key = fast_key
            window.evaluate_js(js)
            if pending_notifications:
                delivered = {id(event) for event in pending_notifications}
                with self._lock:
                    self._pending_notifications = [
                        event for event in self._pending_notifications if id(event) not in delivered
                    ]
        except Exception:
            # Window may be tearing down; ignore transient pushes and force fresh push next time.
            with self._lock:
                self._last_push_digest = None
                self._last_push_fast_key = None
