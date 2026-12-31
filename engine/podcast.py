# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Public podcast episode & RSS audio resolvers (Xiaoyuzhou & standard RSS).

Pure standard library with strict public-URL / SSRF checks and bounded HTTP
reads so podcast episodes can enter the normal FoilPage download + ASR +
offline speaker diarization pipeline cleanly.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from . import service_http
from .library_location import (
    has_link_or_reparse_ancestor,
    is_link_or_reparse,
    is_unc_or_device_path,
    is_windows_reserved_name,
)
from .service_http import validate_public_http_url

_XIAOYUZHOU_EPISODE_RE = re.compile(
    r"^https?://(?:www\.|m\.)?xiaoyuzhoufm\.com/episode/([A-Za-z0-9_-]{8,64})/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_ATTR_RE = re.compile(
    r'([A-Za-z_:][A-Za-z0-9_.:-]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')',
    re.IGNORECASE,
)
_LD_JSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_NEXT_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_AUDIO_EXTS = (".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wav", ".flac")
_MAX_HTML_BYTES = 2_000_000
_MAX_AUDIO_BYTES = 512 * 1024 * 1024
_XML_DANGEROUS_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def is_xiaoyuzhou_url(url: str) -> bool:
    """Return True for a canonical Xiaoyuzhou single-episode URL."""
    return bool(_XIAOYUZHOU_EPISODE_RE.match(str(url or "").strip()))


def is_podcast_rss_url(url: str) -> bool:
    """Return True for a public HTTPS podcast RSS/XML feed URL."""
    if not _is_safe_public_url(url):
        return False
    parsed = urlparse(str(url or "").strip())
    path_low = (parsed.path or "").lower()
    return (
        path_low.endswith((".rss", ".xml"))
        or "/feed" in path_low
        or "/rss" in path_low
    )


def resolve_rss_latest_episode(
    url: str,
    *,
    timeout: float = 20.0,
    proxy_route: str | None = None,
) -> dict[str, str]:
    """Fetch a public podcast RSS feed and resolve its newest audio episode."""
    clean = str(url or "").strip()
    if not is_podcast_rss_url(clean):
        raise ValueError("不是有效的公开播客 RSS 订阅地址")
    request = urllib.request.Request(
        clean,
        headers={
            "User-Agent": _BROWSER_UA,
            "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        },
        method="GET",
    )
    with service_http.open_response(
        request,
        timeout=float(timeout),
        proxy_route=proxy_route,
        require_public_url=True,
        allow_http=False,
        max_redirects=5,
    ) as resp:
        raw = resp.read(_MAX_HTML_BYTES + 1)
    if len(raw) > _MAX_HTML_BYTES:
        raw = raw[:_MAX_HTML_BYTES]
    ep = parse_rss_latest_episode(raw.decode("utf-8", errors="replace"))
    if ep is None:
        raise ValueError("RSS 订阅中未找到可下载的公开音频单集")
    return ep


def _is_safe_public_url(
    url: str,
    *,
    require_audio: bool = False,
    resolve_dns: bool = False,
) -> bool:
    try:
        clean, _ = validate_public_http_url(url, allow_http=False, resolve_dns=resolve_dns)
    except ValueError:
        return False
    if require_audio:
        parsed = urlparse(clean)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        path_low = (parsed.path or "").lower()
        if any(path_low.endswith(bad) for bad in (".html", ".htm", ".js", ".css", ".png", ".jpg", ".jpeg", ".webp")):
            return False
        if not (any(path_low.endswith(ext) for ext in _AUDIO_EXTS) or "xyzcdn.net" in host or "audio" in path_low):
            return False
    return True


def _extract_meta_tags(page_html: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for match in _META_TAG_RE.finditer(page_html):
        tag = match.group(0)
        attrs: dict[str, str] = {}
        for am in _META_ATTR_RE.finditer(tag):
            key = am.group(1).lower()
            val = am.group(2) if am.group(2) is not None else (am.group(3) or "")
            attrs[key] = html.unescape(val).strip()
        prop = (attrs.get("property") or attrs.get("name") or "").lower()
        content = attrs.get("content") or ""
        if prop and content and prop not in values:
            values[prop] = content
    return values


def _extract_embedded_json_audio(page_html: str) -> tuple[str, str, str]:
    """Fallback parser for __NEXT_DATA__ or JSON-LD payloads on episode pages."""
    audio_url = title = cover_url = ""
    for pattern in (_NEXT_DATA_RE, _LD_JSON_RE):
        for m in pattern.finditer(page_html):
            blob = m.group(1).strip()
            if not blob or len(blob) > _MAX_HTML_BYTES:
                continue
            try:
                data = json.loads(blob)
            except (json.JSONDecodeError, ValueError):
                continue
            stack = [data]
            visited = 0
            while stack and visited < 600:
                visited += 1
                node = stack.pop()
                if isinstance(node, dict):
                    if not audio_url:
                        enclosure = node.get("enclosure")
                        if isinstance(enclosure, dict) and isinstance(enclosure.get("url"), str):
                            cand = enclosure["url"].strip()
                            if _is_safe_public_url(cand, require_audio=True):
                                audio_url = cand
                        for key in ("mediaUrl", "audioUrl", "contentUrl"):
                            cand = node.get(key)
                            if isinstance(cand, str) and _is_safe_public_url(cand.strip(), require_audio=True):
                                audio_url = cand.strip()
                                break
                    if not title and isinstance(node.get("title"), str) and node["title"].strip():
                        if "enclosure" in node or "eid" in node or "mediaUrl" in node:
                            title = node["title"].strip()
                    if not cover_url:
                        img = node.get("image")
                        if isinstance(img, dict) and isinstance(img.get("picUrl"), str):
                            cand_img = img["picUrl"].strip()
                            if _is_safe_public_url(cand_img):
                                cover_url = cand_img
                    for val in node.values():
                        if isinstance(val, (dict, list)):
                            stack.append(val)
                elif isinstance(node, list):
                    stack.extend(node[:60])
            if audio_url:
                return audio_url, title, cover_url
    return audio_url, title, cover_url


def parse_xiaoyuzhou_html(page_html: str) -> dict[str, str]:
    """Extract safe public audio_url, title, and optional cover_url from episode HTML."""
    text = str(page_html or "")
    meta = _extract_meta_tags(text)
    audio_url = meta.get("og:audio") or meta.get("og:audio:secure_url") or ""
    if audio_url and not _is_safe_public_url(audio_url, require_audio=True):
        audio_url = ""
    title = meta.get("og:title") or ""
    cover_url = meta.get("og:image") or ""
    if cover_url and not _is_safe_public_url(cover_url):
        cover_url = ""
    if not audio_url:
        fb_audio, fb_title, fb_cover = _extract_embedded_json_audio(text)
        audio_url = audio_url or fb_audio
        title = title or fb_title
        cover_url = cover_url or fb_cover
    if not audio_url:
        raise ValueError("未在播客页面找到可下载的公开音频地址")
    clean_title = " ".join(title.split()).strip()[:200]
    return {
        "audio_url": audio_url,
        "title": clean_title,
        "cover_url": cover_url,
    }


def resolve_xiaoyuzhou_episode(
    url: str,
    *,
    timeout: float = 20.0,
    proxy_route: str | None = "",
) -> dict[str, str]:
    """Fetch a public Xiaoyuzhou episode page and resolve its direct audio URL."""
    clean = str(url or "").strip()
    if not is_xiaoyuzhou_url(clean) or not _is_safe_public_url(clean):
        raise ValueError("不是有效的小宇宙单集链接")
    request = urllib.request.Request(
        clean,
        headers={
            "User-Agent": _BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
        method="GET",
    )
    with service_http.open_response(
        request,
        timeout=float(timeout),
        proxy_route=proxy_route,
        require_public_url=True,
        allow_http=False,
        max_redirects=5,
    ) as resp:
        raw = resp.read(_MAX_HTML_BYTES + 1)
    if len(raw) > _MAX_HTML_BYTES:
        raw = raw[:_MAX_HTML_BYTES]
    page_html = raw.decode("utf-8", errors="replace")
    return parse_xiaoyuzhou_html(page_html)


def parse_rss_latest_episode(xml_text: str) -> dict[str, str] | None:
    """Parse the newest audio enclosure from a standard podcast RSS feed."""
    raw = str(xml_text or "").strip()
    if not raw:
        return None
    if _XML_DANGEROUS_DECL_RE.search(raw):
        raise ValueError("RSS 订阅包含不安全的 XML 实体声明")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    channel = root.find("channel") if root.tag.lower().endswith("rss") else root
    if channel is None:
        return None
    for item in channel.findall("item"):
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        enc_url = str(enclosure.attrib.get("url") or "").strip()
        enc_type = str(enclosure.attrib.get("type") or "").strip().lower()
        if not enc_url:
            continue
        if enc_type and not enc_type.startswith("audio/") and not any(enc_url.lower().split("?", 1)[0].endswith(ext) for ext in _AUDIO_EXTS):
            continue
        if not _is_safe_public_url(enc_url, require_audio=True):
            continue
        title_el = item.find("title")
        title = " ".join((title_el.text or "").split()).strip()[:200] if title_el is not None else ""
        cover_url = ""
        for child in item:
            if child.tag.lower().endswith("image"):
                href = str(child.attrib.get("href") or "").strip()
                if href and _is_safe_public_url(href):
                    cover_url = href
                    break
        return {"audio_url": enc_url, "title": title, "cover_url": cover_url}
    return None


def _safe_podcast_stem(title: str, fallback: str = "podcast-episode") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(title or "")).strip(" .")
    cleaned = " ".join(cleaned.split())[:80].strip(" .")
    if cleaned and is_windows_reserved_name(cleaned):
        cleaned = f"_{cleaned}"
    return cleaned or fallback


def download_podcast_audio(
    audio_url: str,
    destination: Path,
    *,
    title: str = "",
    referer: str = "",
    user_agent: str = "",
    rate_limit_bps: int | None = None,
    progress: Callable[[int, int | None], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    proxy_route: str | None = "",
    timeout: float = 30.0,
) -> Path:
    """Stream one public podcast audio file safely to ``destination``."""
    if not _is_safe_public_url(audio_url, require_audio=True):
        raise ValueError("不是受支持的公开播客音频地址")
    raw_dest_text = os.fspath(destination) if isinstance(destination, os.PathLike) else str(destination or "")
    if not raw_dest_text.strip() or "\x00" in raw_dest_text or is_unc_or_device_path(raw_dest_text):
        raise ValueError("播客下载目录路径无效")
    raw_destination = Path(raw_dest_text).expanduser()
    if has_link_or_reparse_ancestor(raw_destination):
        raise ValueError("播客下载目录不支持符号链接或重解析点")
    destination = raw_destination.resolve()
    if has_link_or_reparse_ancestor(destination):
        raise ValueError("播客下载目录不支持符号链接或重解析点")
    destination.mkdir(parents=True, exist_ok=True)
    suffix = Path(urlparse(audio_url).path).suffix.lower()
    if suffix not in _AUDIO_EXTS:
        suffix = ".m4a"
    stem = _safe_podcast_stem(title)
    staging = Path(tempfile.mkdtemp(prefix=".podcast-", dir=destination))
    temp_file = staging / f"{stem}{suffix}"
    headers = {"User-Agent": (user_agent.strip()[:512] if user_agent.strip() else _BROWSER_UA)}
    if referer.startswith("https://"):
        headers["Referer"] = referer[:2048]
    request = urllib.request.Request(audio_url, headers=headers, method="GET")
    try:
        done = 0
        started = time.monotonic()
        with service_http.open_response(
            request,
            timeout=float(timeout),
            proxy_route=proxy_route,
            require_public_url=True,
            allow_http=False,
            max_redirects=5,
        ) as resp:
            raw_len = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
            total = int(raw_len) if raw_len and str(raw_len).isdigit() else None
            if total is not None and total > _MAX_AUDIO_BYTES:
                raise ValueError("播客音频体积超出 512 MiB 安全上限")
            with temp_file.open("wb") as out:
                while True:
                    if cancel_check and cancel_check():
                        raise RuntimeError("cancelled")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > _MAX_AUDIO_BYTES:
                        raise ValueError("播客音频体积超出 512 MiB 安全上限")
                    out.write(chunk)
                    if progress:
                        progress(done, total)
                    if rate_limit_bps and rate_limit_bps > 0:
                        expected_elapsed = done / float(rate_limit_bps)
                        actual_elapsed = time.monotonic() - started
                        if expected_elapsed > actual_elapsed:
                            time.sleep(min(0.5, expected_elapsed - actual_elapsed))
                out.flush()
                try:
                    os.fsync(out.fileno())
                except OSError:
                    pass
        if done <= 0:
            raise ValueError("播客音频响应为空")
        target = destination / f"{stem}{suffix}"
        if target.exists() or is_link_or_reparse(target):
            target = destination / f"{stem}-{staging.name[-8:]}{suffix}"
        temp_file.replace(target)
        if progress:
            progress(done, done)
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)
