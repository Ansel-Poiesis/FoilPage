# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""URL validation and yt-dlp adapter for browser-submitted media."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Callable, Iterable, Protocol
from urllib.parse import parse_qs, urlparse

from .dns_fallback import install_dns_fallback
from .library_location import is_windows_reserved_name


SUPPORTED_HOSTS = (
  "bilibili.com", "b23.tv", "douyin.com", "youtube.com", "youtu.be",
  "x.com", "twitter.com", "xiaoyuzhoufm.com",
  "douyinvod.com", "douyinpic.com", "byteimg.com", "bytecdn.cn",
  "ibytedtos.com", "pstatp.com", "snssdk.com", "amemv.com",
)
MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus",
})
_HEIGHT_CAPS = {"1080p": 1080, "720p": 720, "480p": 480}
_COOKIE_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
MAX_BROWSER_SESSION_COOKIES = 64
MAX_BROWSER_COOKIE_VALUE_LENGTH = 4096


class DownloadAdapterError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)


class DownloadCancelled(DownloadAdapterError):
    def __init__(self) -> None:
        super().__init__("cancelled", "下载已取消")


class HlsRedirectError(DownloadAdapterError):
    """签名播放地址 302 到了 HLS 主清单（抖音 play_addr 近期形态）。

    携带最终 URL 交协调器转投 yt-dlp 分片下载；不可作为单文件直下继续。
    """

    def __init__(self, final_url: str) -> None:
        super().__init__("hls_redirect", "媒体地址重定向到 HLS 主清单", retryable=True)
        self.final_url = final_url


class _EphemeralCookieStream(io.StringIO):
    """In-memory yt-dlp cookie source that is wiped when the task completes."""
    def truncate(self, size: int | None = None) -> int:
        # yt-dlp rewrites cookiefile streams on close. Match file truncation
        # semantics while keeping the write at offset zero after an earlier read.
        if size == 0:
            self.seek(0)
        return super().truncate(size)

    def erase(self) -> None:
        if self.closed:
            return
        length = len(self.getvalue())
        self.seek(0)
        self.write("\0" * length)
        self.seek(0)
        self.truncate(0)
        self.close()


DIRECT_MEDIA_HOSTS = frozenset({
  "douyinvod.com", "douyinpic.com", "byteimg.com", "bytecdn.cn",
  "ibytedtos.com", "pstatp.com", "snssdk.com", "amemv.com",
})


def is_direct_media_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            return False
        if any(parsed.path.lower().endswith(ext) for ext in (
            ".jpg", ".jpeg", ".png", ".gif", ".webp", ".json", ".js", ".css",
            ".m3u8", ".mpd", ".ts", ".m4s",
        )):
            return False
        if any(host == suffix or host.endswith("." + suffix) for suffix in ("snssdk.com", "amemv.com")) \
                and not re.search(r"/(?:aweme/v1/play|video/play|video/download|play/?)(?:[/?]|$)",
                                  f"{parsed.path}{parsed.query}", re.I):
            return False
        if any(host == suffix or host.endswith("." + suffix) for suffix in DIRECT_MEDIA_HOSTS):
            return True
        return (host == "douyin.com" or host.endswith(".douyin.com")) and bool(re.search(
            r"/(?:aweme/v1/play|video/play|video/download|play/?)(?:[/?]|$)",
            f"{parsed.path}{parsed.query}", re.I,
        ))
    except ValueError:
        return False


def is_hls_media_url(value: str) -> bool:
    """抖音 play_addr 近期形态：HLS 主清单而非渐进 MP4。

    主清单不可单文件直下（那只会存下播放列表文本），必须交 yt-dlp 分片
    下载并按需 ffmpeg 合流；签名直链仍是 Referer 守护、无需 Cookie。
    """
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            return False
        if not parsed.path.lower().endswith(".m3u8"):
            return False
        if any(host == suffix or host.endswith("." + suffix) for suffix in DIRECT_MEDIA_HOSTS):
            return True
        return host == "douyin.com" or host.endswith(".douyin.com")
    except ValueError:
        return False


def is_play_endpoint_url(value: str) -> bool:
    """抖音 /aweme/v1/play/ 等播放端点：Cookie 门禁，裸 GET 必 403。

    这类地址不是 CDN 签名直链，必须带上浏览器登录态才能取流。无会话时
    应立刻失败并交扩展 chrome.downloads 通道（浏览器网络栈自带 Cookie），
    而不是在本地用同一 URL 反复撞 403。
    """
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            return False
        if not (
            host == "douyin.com" or host.endswith(".douyin.com")
            or any(host == suffix or host.endswith("." + suffix) for suffix in ("snssdk.com", "amemv.com"))
        ):
            return False
        return bool(re.search(
            r"/(?:aweme/v1/play|video/play|video/download|play/?)(?:[/?]|$)",
            f"{parsed.path}{parsed.query}",
            re.I,
        ))
    except ValueError:
        return False


def is_browser_download_url(value: str) -> bool:
    """Return true only for a safe URL Chrome may download directly.

    Douyin player URLs are accepted in addition to media CDN hosts. The
    browser may attach its own Douyin cookies to those requests; FoilPage
    never passes cookies to the downloads API.
    """
    if is_direct_media_url(value):
        return True
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host:
            return False
        if host != "douyin.com" and not host.endswith(".douyin.com"):
            return False
        return bool(re.search(
            r"/(?:aweme/v1/play|video/play|video/download|play/?)(?:[/?]|$)",
            f"{parsed.path}{parsed.query}",
            re.I,
        ))
    except ValueError:
        return False


def sanitize_download_filename(value: str, fallback: str = "douyin-video") -> str:
    """Return a Windows-safe filename without the extension."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).rstrip(" .")
    cleaned = cleaned[:120].strip(" .") or fallback
    if is_windows_reserved_name(cleaned):
        cleaned = f"_{cleaned}"
    return cleaned


# TASK-8.17 封面：抖音封面由扩展从 aweme 提取（图片 CDN 域收紧），yt-dlp
# 轨道的缩略图来自 extractor info。两套白名单都比媒体直链更窄——封面只是
# 增强项，宁可少取不可放大可请求面。
COVER_IMAGE_HOST_SUFFIXES = ("douyinpic.com", "byteimg.com", "pstatp.com")
EXTRACTOR_THUMBNAIL_HOST_SUFFIXES = (
    "douyinpic.com", "byteimg.com", "pstatp.com", "hdslb.com", "ytimg.com",
    "twimg.com",
)
MAX_COVER_BYTES = 8 * 1024 * 1024


def _host_matches(value: str, suffixes: tuple[str, ...]) -> bool:
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        return parsed.scheme == "https" and bool(host) and any(
            host == suffix or host.endswith("." + suffix) for suffix in suffixes
        )
    except ValueError:
        return False


def is_douyin_cover_url(value: str) -> bool:
    """扩展上送的抖音封面地址：https 且落在图片 CDN 域内。"""
    return len(value) <= 4096 and _host_matches(value, COVER_IMAGE_HOST_SUFFIXES)


def is_extractor_thumbnail_url(value: str) -> bool:
    """yt-dlp info 里的缩略图地址（B 站/YouTube/抖音图片 CDN）。"""
    return len(value) <= 4096 and _host_matches(value, EXTRACTOR_THUMBNAIL_HOST_SUFFIXES)


def download_cover_image(
    url: str,
    destination: Path,
    *,
    referer: str = "",
    user_agent: str = "",
    proxy_route: str | None = None,
    proxy_policy: str = "auto",
) -> Path:
    """Fetch one platform cover image to ``destination`` (a *.jpg file path).

    封面是增强项：调用方（下载协调器/适配器）捕获这里的失败并降级为
    「无封面」，绝不影响主任务。Referer 只对抖音详情页放行，与媒体直下
    同策略。
    """
    if not is_douyin_cover_url(url) and not is_extractor_thumbnail_url(url):
        raise DownloadAdapterError("invalid_cover_url", "封面地址不受支持", retryable=False)
    destination = destination.resolve()
    headers = {
        "User-Agent": user_agent.strip()[:512]
        or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Accept": "image/*,*/*;q=0.8",
    }
    if referer.startswith("https://www.douyin.com/") or referer.startswith("https://douyin.com/"):
        headers["Referer"] = referer[:2048]
    install_dns_fallback()
    with _open_media(
        url,
        headers,
        proxy_route=proxy_route,
        proxy_policy=proxy_policy,
        redirect_validator=lambda target: is_douyin_cover_url(target) or is_extractor_thumbnail_url(target),
    ) as response:
        data = response.read(MAX_COVER_BYTES + 1)
    if not data or len(data) > MAX_COVER_BYTES:
        raise DownloadAdapterError("cover_download_failed", "封面内容为空或超出大小限制")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".cover-", suffix=".tmp", dir=destination.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except OSError as exc:
        raise DownloadAdapterError("cover_download_failed", "无法保存封面图片") from exc
    return destination


def is_douyin_detail_url(value: str) -> bool:
    """Return true only for a stable Douyin video detail page URL."""
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not (host == "douyin.com" or host.endswith(".douyin.com")):
            return False
        return bool(re.fullmatch(r"/(?:video|share/video)/\d{10,24}/?", parsed.path))
    except ValueError:
        return False


def sanitize_douyin_session_cookies(value: object) -> tuple[dict[str, object], ...]:
    """Validate an extension-supplied, one-use Douyin cookie set.

    The result is deliberately caller-owned transient data. It must never be
    included in a DownloadJob or written to the download database.
    """
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_BROWSER_SESSION_COOKIES:
        raise DownloadAdapterError(
            "invalid_browser_session", "浏览器登录信息无效，请回到当前视频重新提交",
        )
    cleaned: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息格式无效")
        name = item.get("name")
        cookie_value = item.get("value")
        domain = item.get("domain")
        path = item.get("path", "/")
        if (
            not isinstance(name, str) or not _COOKIE_NAME.fullmatch(name)
            or not isinstance(cookie_value, str) or not cookie_value
            or len(cookie_value) > MAX_BROWSER_COOKIE_VALUE_LENGTH
            or _CONTROL_CHARACTERS.search(cookie_value)
            or not isinstance(domain, str)
        ):
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息格式无效")
        normalized_domain = domain.strip().lower()
        domain_without_dot = normalized_domain.lstrip(".")
        if not (domain_without_dot == "douyin.com" or domain_without_dot.endswith(".douyin.com")):
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息不属于抖音")
        if (
            not isinstance(path, str) or not path.startswith("/")
            or len(path) > 1024 or _CONTROL_CHARACTERS.search(path)
        ):
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息格式无效")
        expires = item.get("expirationDate")
        if expires is not None and (
            not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires < 0
        ):
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息格式无效")
        cleaned.append({
            "name": name,
            "value": cookie_value,
            "domain": normalized_domain,
            "path": path,
            "secure": bool(item.get("secure", False)),
            "expirationDate": int(expires) if expires is not None else None,
        })
    return tuple(cleaned)


_NO_PROXY_OPENER: urllib.request.OpenerDirector | None = None
_DEFAULT_URLOPEN = urllib.request.urlopen


def _origin_key(url: str) -> tuple[str, str, int]:
    parsed = urlparse(str(url or ""))
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


def _strip_sensitive_redirect_headers(req: urllib.request.Request) -> None:
    for header_map in (req.headers, req.unredirected_hdrs):
        for key in list(header_map):
            if key.lower() in ("cookie", "authorization"):
                header_map.pop(key, None)


def _validated_redirect_handler(validator: Callable[[str], bool] | None):
    class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = str(newurl)
            if validator is not None and not validator(target):
                raise DownloadAdapterError(
                    "media_redirect_denied", "媒体地址重定向到未授权域名", retryable=False,
                )
            redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
            if redirected is not None and _origin_key(req.full_url) != _origin_key(target):
                _strip_sensitive_redirect_headers(redirected)
            return redirected

    return _GuardedRedirect()


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    global _NO_PROXY_OPENER
    if _NO_PROXY_OPENER is None:
        _NO_PROXY_OPENER = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _validated_redirect_handler(None),
        )
    return _NO_PROXY_OPENER


def _open_media(
    url: str,
    headers: dict[str, str],
    *,
    proxy_route: str | None = None,
    proxy_policy: str = "auto",
    redirect_validator: Callable[[str], bool] | None = None,
):
    """Open a player-CDN request under the configured proxy route.

    Direct fallback rescue is permitted ONLY under ``proxy_policy == "auto"``;
    explicit ``custom`` or ``system`` proxy policies never bypass the proxy.
    Cross-origin redirects always strip Cookie and Authorization headers.
    """
    if proxy_route and not proxy_route.startswith(("http://", "https://")):
        if proxy_policy == "custom":
            raise DownloadAdapterError(
                "proxy_unsupported",
                "当前媒体下载通道不支持该自定义代理类型（仅支持 http:// 或 https://）",
                retryable=False,
            )
        proxy_route = None
    guard = _validated_redirect_handler(redirect_validator)
    allow_direct_rescue = proxy_policy == "auto"

    def _make_no_proxy():
        if redirect_validator is not None:
            return urllib.request.build_opener(urllib.request.ProxyHandler({}), guard)
        return _no_proxy_opener()

    if proxy_route == "":
        request = urllib.request.Request(url, headers=headers, method="GET")
        return _make_no_proxy().open(request, timeout=30)
    if proxy_route:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_route, "https": proxy_route}),
            guard,
        )
        request = urllib.request.Request(url, headers=headers, method="GET")
        return opener.open(request, timeout=30)
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        if urllib.request.urlopen is _DEFAULT_URLOPEN:
            return urllib.request.build_opener(guard).open(request, timeout=30)
        return urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError:
        # The server answered (through whatever proxy was configured); a
        # proxy-less retry would only hit the same origin policy.
        raise
    except Exception as exc:
        if not allow_direct_rescue or not _is_network_like_error(exc, str(exc).casefold()):
            raise
        retry = urllib.request.Request(url, headers=headers, method="GET")
        return _make_no_proxy().open(retry, timeout=30)


def prepare_download_output(
    source: Path, staging: Path, quality: str, cancel_check: Callable[[], bool],
    *, ffmpeg_path: str = "", allow_single_stream_fallback: bool = False,
) -> Path:
    """Handle combined streams in private staging, never modify the input."""
    from .audio import FFMPEG_EXTRACT_TIMEOUT_SEC, FFMPEG_PROBE_TIMEOUT_SEC, get_ffmpeg
    from .contracts import EngineError

    cap = _HEIGHT_CAPS.get(quality)
    if not cap and quality != "audio-only":
        return source
    if cap and allow_single_stream_fallback:
        return source
    try:
        if cancel_check():
            raise DownloadCancelled()
        exe = get_ffmpeg(ffmpeg_path)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        args = [exe, "-nostdin", "-hide_banner", "-i", str(source)]
        if cap:
            # Signed single-file URLs have no format list. Check the short edge so
            # portrait videos (e.g. 1080x1920, 720x1280) match their nominal tier,
            # and anchor after a comma so hex codec tags like 0x0020 never match.
            probe = subprocess.run(
                [*args, "-map", "0:v:0", "-t", "0", "-c", "copy", "-f", "null", "-"],
                capture_output=True, timeout=FFMPEG_PROBE_TIMEOUT_SEC, creationflags=flags,
            )
            size = re.search(rb"Video:[^\r\n]*?,\s*(\d{2,5})x(\d{2,5})\b", probe.stderr)
            if probe.returncode or not size or min(int(size[1]), int(size[2])) > cap:
                raise DownloadAdapterError(
                    "quality_unavailable", f"当前视频没有可用的 {quality} 或更低画质，请改选其他档位。",
                )
            return source
        target = staging / "audio-only.m4a"
        # Prefer lossless remux. Convert codecs that MP4 cannot contain to AAC.
        for codec in (["-c:a", "copy"], ["-c:a", "aac", "-b:a", "192k"]):
            with subprocess.Popen(
                [*args, "-v", "error", "-map", "0:a:0", "-vn", *codec, "-y", str(target)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags,
            ) as process:
                deadline = time.monotonic() + FFMPEG_EXTRACT_TIMEOUT_SEC
                try:
                    while process.poll() is None:
                        if cancel_check():
                            raise DownloadCancelled()
                        if time.monotonic() >= deadline:
                            raise DownloadAdapterError("audio_extract_failed", "提取音轨超时，请稍后重试。")
                        time.sleep(0.1)
                finally:
                    if process.poll() is None:
                        process.kill()
                if process.returncode == 0 and target.is_file() and target.stat().st_size:
                    return target
        raise DownloadAdapterError("audio_extract_failed", "无法提取音频，请确认视频包含可用音轨。")
    except (OSError, EngineError, subprocess.TimeoutExpired) as exc:
        raise DownloadAdapterError("media_processing_failed", "处理下载文件失败，请检查 FFmpeg 与可用磁盘空间。") from exc


def download_direct_media(
    url: str,
    destination: Path,
    *,
    referer: str = "",
    user_agent: str = "",
    session_cookies: Iterable[Mapping[str, object]] | None = None,
    rate_limit_bps: int | None,
    progress: Callable[[int, int | None], None],
    cancel_check: Callable[[], bool],
    attempts: int = 3,
    proxy_route: str | None = None,
    proxy_policy: str = "auto",
    quality: str = "best-available",
    ffmpeg_path: str = "",
    allow_single_stream_fallback: bool = False,
) -> Path:
    """Download one signed player URL with browser-like headers and retries."""
    if not is_direct_media_url(url):
        raise DownloadAdapterError("invalid_url", "不是受支持的播放器媒体地址")
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix not in MEDIA_EXTENSIONS or suffix in {".m3u8", ".mpd"}:
        suffix = ".mp4"
    staging = Path(tempfile.mkdtemp(prefix=".direct-media-", dir=destination))
    target = destination / f"browser-media-{int(time.time() * 1000)}{suffix}"
    headers = {
        "User-Agent": user_agent.strip()[:512] or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Accept": "video/*,audio/*,application/octet-stream;q=0.9,*/*;q=0.8",
    }
    if referer.startswith("https://www.douyin.com/") or referer.startswith("https://douyin.com/"):
        headers["Referer"] = referer[:2048]
    parsed_url = urlparse(url)
    request_host = (parsed_url.hostname or "").lower().rstrip(".")
    request_path = parsed_url.path or "/"
    cookie_items = []
    for item in tuple(session_cookies or ()):
        raw_domain = str(item.get("domain") or "").strip().lower()
        domain_cookie = raw_domain.startswith(".")
        cookie_domain = raw_domain.lstrip(".").rstrip(".")
        domain_matches = bool(cookie_domain) and (
            request_host == cookie_domain
            or (domain_cookie and request_host.endswith(f".{cookie_domain}"))
        )
        cookie_path = str(item.get("path") or "/")
        path_matches = request_path == cookie_path or (
            request_path.startswith(cookie_path.rstrip("/") + "/")
            if cookie_path != "/" else True
        )
        if domain_matches and path_matches and (not item.get("secure") or parsed_url.scheme == "https"):
            cookie_items.append(item)
    if cookie_items:
        headers["Cookie"] = "; ".join(
            f"{item['name']}={item['value']}" for item in cookie_items
            if item.get("name") and item.get("value")
        )[:12000]
    try:
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            if cancel_check():
                raise DownloadCancelled()
            try:
                with _open_media(
                    url,
                    headers,
                    proxy_route=proxy_route,
                    proxy_policy=proxy_policy,
                    redirect_validator=lambda target: is_direct_media_url(target) or is_hls_media_url(target),
                ) as response:
                    final_url = response.geturl()
                    if is_hls_media_url(final_url):
                        raise HlsRedirectError(final_url)
                    if not is_direct_media_url(final_url):
                        raise DownloadAdapterError("media_redirect_denied", "媒体地址重定向到未授权域名")
                    status = int(getattr(response, "status", 200) or 200)
                    if status not in (200, 206):
                        raise DownloadAdapterError("media_http_error", f"媒体服务器返回 HTTP {status}", retryable=True)
                    content_type = (response.headers.get("Content-Type") or "").lower()
                    # 无后缀的带签 HLS 地址靠 Content-Type 识别（mpegurl）。
                    if "mpegurl" in content_type:
                        raise HlsRedirectError(response.geturl())
                    if (
                        content_type.startswith("text/")
                        or "json" in content_type
                        or "html" in content_type
                        or "dash+xml" in content_type
                    ):
                        raise DownloadAdapterError("media_not_video", "媒体服务器返回的不是视频文件", retryable=True)
                    total_header = response.headers.get("Content-Length")
                    total = int(total_header) if total_header and total_header.isdigit() else None
                    part = staging / "media.part"
                    done = 0
                    with part.open("wb") as stream:
                        while True:
                            if cancel_check():
                                raise DownloadCancelled()
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            stream.write(chunk)
                            done += len(chunk)
                            progress(done, total)
                            if rate_limit_bps:
                                time.sleep(len(chunk) / rate_limit_bps)
                    if done <= 0:
                        raise DownloadAdapterError("media_empty", "媒体服务器返回空文件", retryable=True)
                    output = prepare_download_output(
                        part, staging, quality, cancel_check,
                        ffmpeg_path=ffmpeg_path,
                        allow_single_stream_fallback=allow_single_stream_fallback,
                    )
                    if output != part:
                        target = target.with_suffix(output.suffix)
                    output.replace(target)
                    progress(done, done if total is None else max(done, total))
                    return target
            except DownloadCancelled:
                raise
            except DownloadAdapterError as exc:
                # HLS 重定向、403/401 等已有明确下游路径的结局不能拿同一
                # URL 再撞一遍；由协调器 / 扩展浏览器回退决定下一步。
                if exc.code in ("hls_redirect", "media_forbidden") or not exc.retryable:
                    raise
                last_error = exc
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 410):
                    # 过期签名、IP 绑定或 Cookie 门禁：同 URL 重试必败。
                    # 快速失败（retryable=False）才能让扩展立刻改走
                    # chrome.downloads（带真实登录态 / 重新取直链）。
                    raise DownloadAdapterError(
                        "media_forbidden",
                        f"媒体服务器拒绝了该播放地址（HTTP {exc.code}）；可能是签名过期或请求来源校验，不能据此判断账号登录状态",
                        retryable=False,
                    ) from exc
                last_error = exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
            if attempt + 1 < max(1, attempts):
                time.sleep(0.35 * (2 ** attempt))
        if isinstance(last_error, DownloadAdapterError):
            raise last_error
        raise DownloadAdapterError(
            "media_download_failed",
            f"播放器媒体下载失败: {last_error}",
            retryable=True,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _is_network_like_error(exc: Exception, lowered_message: str) -> bool:
    """True when an exception is a transient network/upstream failure rather
    than an authorization or content problem.

    yt-dlp surfaces network trouble as URLError/TimeoutError subclasses or as
    message text such as "timed out" / "Connection reset" / "HTTP Error 5xx".
    Treating these as authorization failures produced the misleading
    "当前 Chrome 的抖音登录态未被平台接受" message on flaky networks.

    403/412 are NOT treated as network errors: 403 usually means the platform
    is blocking this request shape (anti-bot), and 412 has its own rate-limit
    branch below. File-system OSErrors (small errno, e.g. 2/13/22) are not
    network failures either.
    """
    import urllib.error as _urllib_error

    if isinstance(exc, (_urllib_error.URLError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, OSError):
        errno = getattr(exc, "errno", None)
        # Windows WSA errors (100xx) and POSIX socket errno (104/110/111/113)
        # are network trouble; small errno values are filesystem errors.
        if isinstance(errno, int):
            return errno >= 100
        return False
    markers = (
        "timed out", "timeout", "connection reset", "connection refused",
        "connection aborted", "failed to establish a new connection",
        "name or service not known",
        "temporary failure in name resolution", "network is unreachable",
        "no route to host", "server disconnected", "remote end closed",
        "remote host closed", "connection closed unexpectedly",
        "http error 5", "http error 429",
        "too many requests", "temporarily unavailable", "service unavailable",
        "errno 110", "errno 1006", "errno 10054", "winerror 100",
        "积极拒绝", "强迫关闭", "没有正确答复", "mcdn.bilivideo", "szbdyd.com",
    )
    return any(marker in lowered_message for marker in markers)


def normalized_download_error(
    exc: Exception, *, browser_session_supplied: bool = False, platform: str = "",
) -> DownloadAdapterError:
    message = str(exc)
    lowered = message.casefold()
    # X (Twitter) 专用错误必须在通用网络 429 与通用登录匹配之前优先拦截，
    # 避免 429 误判为可清空代理直连的网络错误，或登录受限帖误导走免 Cookie 扩展。
    if platform == "x":
        if any(marker in lowered for marker in (
            "no video could be found in this tweet", "no video could be found",
        )):
            return DownloadAdapterError(
                "source_unavailable", "这条 X 推文不包含可下载的视频", retryable=False,
            )
        if any(marker in lowered for marker in (
            "guest token", "rate limit", "too many requests", "http error 429", "429",
        )):
            return DownloadAdapterError(
                "source_rate_limited",
                "X 暂时限流或访客令牌获取失败，请检查代理节点后稍后重试",
                retryable=True,
            )
        if any(marker in lowered for marker in (
            "nsfw", "age-restricted", "protected", "not authorized",
            "login required", "log in to access", "sensitive content", "censored",
        )):
            return DownloadAdapterError(
                "authorization_required",
                "该 X 推文受登录、年龄或私密保护限制，暂无法免登录下载",
                retryable=False,
            )
    # 网络层/瞬时错误必须与授权类错误分开归类：网络抖动、超时、DNS、
    # 平台 5xx/429 都只是「暂时不可用」，重试可能成功；把它们归为
    # authorization_required 会误导用户去刷新登录，且 retryable=False
    # 让任务无法自动重试。
    if _is_network_like_error(exc, lowered):
        return DownloadAdapterError(
            "network_error",
            "网络连接不稳定或平台暂时无响应，请稍后重试；使用 VPN/代理时"
            "国内平台（抖音/B 站）可能拒绝境外出口",
            retryable=True,
        )
    if "fresh cookies" in lowered:
        if platform == "douyin":
            return DownloadAdapterError(
                "douyin_verification_required",
                "抖音触发了网页安全校验（平台要求 Fresh cookies，这不代表账号一定已退出）。"
                "请按 F5 刷新视频页、让画面正常播放 2 秒后再点下载；若弹出滑块请先完成验证。",
                retryable=False,
            )
        return DownloadAdapterError(
            "authorization_required",
            (
                "抖音解析失败（可能是网络波动或页面登录态过期）；请回到视频页"
                "让画面播放 2 秒后重下，仍失败请按 F5 刷新页面后再试"
                if browser_session_supplied else
                "该视频需要登录平台后才能获取，建议在已登录的浏览器中通过 FoilPage 扩展直接提交下载（可在设置 - 浏览器完成配对）"
            ),
            retryable=False,
        )
    if any(marker in lowered for marker in (
        "login required", "log in to access", "only available for registered users",
        "会员", "大会员", "需要登录", "登录后观看",
    )):
        return DownloadAdapterError(
            "authorization_required",
            "该视频需要登录或会员权限；请先在浏览器确认账号可正常播放，再通过浏览器扩展提交下载",
            retryable=False,
        )
    if "412" in lowered or "precondition failed" in lowered:
        return DownloadAdapterError(
            "source_rate_limited",
            "B 站暂时拒绝了下载请求（HTTP 412）。若正在使用 VPN/代理，请先关闭或放行国内域名直连"
            "（关闭后被拦截的任务会自动重试）；无代理时可稍候片刻或先在浏览器登录 B 站后再试",
            retryable=True,
        )
    if any(marker in lowered for marker in (
        "sign in to confirm", "confirm you're not a bot", "确认您不是机器人",
    )):
        return DownloadAdapterError(
            "authorization_required",
            "平台触发了人机验证：请先在浏览器登录该平台并刷新视频页后再试；YouTube 用户若持续遇到，请安装 Deno 并在「设置 → 数据」配置路径",
            retryable=False,
        )
    if any(marker in lowered for marker in (
        "javascript runtime", "challenge solver", "signature solving failed",
    )):
        return DownloadAdapterError(
            "js_runtime_missing",
            "平台升级了播放校验，需要 JavaScript 运行时（推荐 Deno）。"
            "请安装 Deno（https://docs.deno.com）或在「设置 → 数据」指定其路径后重试",
            retryable=True,
        )
    if platform == "youtube" and ("http error 403" in lowered or "forbidden" in lowered):
        # YouTube throttled/403 on an unsolved challenge URL is the typical
        # symptom of a missing JS runtime, not a transient network fault.
        return DownloadAdapterError(
            "js_runtime_missing",
            "YouTube 拒绝了下载请求（HTTP 403），常见原因是缺少 JavaScript 运行时。"
            "请安装 Deno（https://docs.deno.com）或在「设置 → 数据」指定其路径后重试",
            retryable=True,
        )
    if any(marker in lowered for marker in (
        "no video could be found in this tweet", "no video could be found",
    )):
        return DownloadAdapterError(
            "source_unavailable", "这条 X 推文不包含可下载的视频", retryable=False,
        )
    if platform == "x" and any(marker in lowered for marker in (
        "guest token", "rate limit", "too many requests", "429",
    )):
        return DownloadAdapterError(
            "source_rate_limited",
            "X 暂时限流或访客令牌获取失败，请检查代理节点后稍后重试",
            retryable=True,
        )
    if platform == "x" and any(marker in lowered for marker in (
        "nsfw", "age-restricted", "protected", "not authorized",
        "login required", "sensitive content", "censored",
    )):
        return DownloadAdapterError(
            "authorization_required",
            "该 X 推文受登录、年龄或私密保护限制，暂无法免登录下载",
            retryable=False,
        )
    if any(marker in lowered for marker in (
        "private video", "video is unavailable", "稿件不存在", "视频不存在",
        "该视频已失效", "视频已被删除", "this tweet is unavailable",
    )):
        return DownloadAdapterError(
            "source_unavailable", "该视频不存在、已被删除或设为私密，暂时无法下载", retryable=False,
        )
    if "unsupported url" in lowered:
        return DownloadAdapterError(
            "unsupported_source",
            "未识别到可下载的视频详情链接，请打开具体视频播放页后重新复制链接",
            retryable=False,
        )
    if getattr(exc, "errno", None) == 22 or "invalid argument" in lowered:
        return DownloadAdapterError(
            "invalid_filename",
            "视频标题包含 Windows 不支持的文件名字符，系统已自动清理，请重试任务",
            retryable=True,
        )
    clean_msg = re.sub(r"^\s*ERROR:\s*(?:\[[^\]]+\]\s*)?", "", message).strip()
    if clean_msg and not any("\u4e00" <= ch <= "\u9fff" for ch in clean_msg):
        clean_msg = f"下载解析失败，请刷新视频页或检查网络/代理后重试（{clean_msg[:180]}）"
    return DownloadAdapterError("download_failed", clean_msg or "下载未完成，请检查网络或刷新视频页后重试", retryable=True)


class DownloadAdapter(Protocol):
    def resolve(
        self,
        url: str,
        *,
        referer: str = "",
        user_agent: str = "",
        session_cookies: Iterable[Mapping[str, object]] | None = None,
        js_runtime_path: str = "",
        proxy_policy: str = "auto",
        proxy_url: str = "",
        quality: str = "best-available",
    ) -> dict[str, str]: ...

    def download(
        self,
        url: str,
        destination: Path,
        *,
        audio_only: bool,
        rate_limit_bps: int | None,
        referer: str = "",
        user_agent: str = "",
        session_cookies: Iterable[Mapping[str, object]] | None = None,
        progress: Callable[[int, int | None], None],
        cancel_check: Callable[[], bool],
        js_runtime_path: str = "",
        proxy_policy: str = "auto",
        proxy_url: str = "",
        with_cover: bool = False,
        with_subtitles: bool = False,
        quality: str = "best-available",
        ffmpeg_path: str = "",
    ) -> Path: ...


def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host == "b23.tv" or host.endswith(".bilibili.com") or host == "bilibili.com":
        return "bilibili"
    if (
        host == "douyin.com" or host.endswith(".douyin.com")
        or any(host == suffix or host.endswith("." + suffix) for suffix in (
            "douyinvod.com", "douyinpic.com", "byteimg.com", "bytecdn.cn",
            "ibytedtos.com", "pstatp.com",
        ))
    ):
        return "douyin"
    if host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"):
        return "youtube"
    if host == "x.com" or host.endswith(".x.com") or host == "twitter.com" or host.endswith(".twitter.com"):
        return "x"
    if host == "xiaoyuzhoufm.com" or host.endswith(".xiaoyuzhoufm.com"):
        return "xiaoyuzhou"
    return "unknown"


# 国内平台的媒体/解析端点本土直连即可达；经系统代理（尤其 VPN 境外出口）
# 反而是故障面——B 站会以 412 风控拒绝境外出口，VPN 的 DNS 黑洞另由
# dns_fallback 兜底。境外平台（YouTube）默认尊重系统代理。
DOMESTIC_PLATFORMS = frozenset({"bilibili", "douyin", "xiaoyuzhou"})

_PROXY_URL_RE = re.compile(
    r"^(?:http|https|socks4|socks5|socks5h)://[A-Za-z0-9._~!$&*()\',;=:@%-]+(?::\d{1,5})?(?:/[!-~]*)?$"
)


def proxy_route_for_platform(
    platform: str, *, policy: str = "auto", custom_url: str = "",
) -> str | None:
    """按平台与设置策略返回 yt-dlp ``proxy`` 选项值。

    语义（对齐 yt-dlp YoutubeDL.proxies 的三态）：
    - ``None``：不设该选项，走系统/环境代理；
    - ``""``：强制直连（yt-dlp 内部映射为 ``__noproxy__``）；
    - 代理 URL：强制经该代理。

    策略：auto=国内平台直连、境外平台走系统代理（默认）；direct=全部
    直连；system=全部走系统代理；custom=全部走自定义代理（地址为空或
    形态非法时退回系统代理，与设置层的宽松保存一致）。
    """
    if policy == "direct":
        return ""
    if policy == "custom":
        url = str(custom_url or "").strip()
        return url if _PROXY_URL_RE.match(url) else None
    if policy == "system":
        return None
    # auto（含未知策略值）：国内直连，境外尊重系统代理。
    return "" if platform in DOMESTIC_PLATFORMS else None


_BILI_LIST_PATH_RE = re.compile(r"^/(?:list|medialist/play)/", re.I)
_BILI_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
_X_STATUS_PATH_RE = re.compile(
    r"^/(?:i/web|i|[A-Za-z0-9_]{1,32})/status(?:es)?/(\d{5,24})(?:/video/(\d{1,2}))?/?$",
    re.I,
)
_BILI_CDN_LOCK = threading.Lock()
_BILI_CDN_INSTALLED = False


def normalize_platform_url(url: str) -> str:
    """Normalize Bilibili playlist URLs and X/Twitter status URLs to canonical
    single-video URLs without tracking query parameters."""
    raw = str(url or "").strip()
    if not raw:
        return raw
    platform = detect_platform(raw)
    if platform == "x":
        try:
            parsed = urlparse(raw)
        except ValueError:
            return raw
        match = _X_STATUS_PATH_RE.match(parsed.path or "")
        if not match:
            return raw
        parts = [seg for seg in (parsed.path or "").split("/") if seg]
        if len(parts) >= 4 and parts[0].lower() == "i" and parts[1].lower() == "web":
            prefix = "i/web"
        elif parts and parts[0].lower() == "i":
            prefix = "i"
        elif parts:
            prefix = parts[0]
        else:
            prefix = "i"
        tweet_id = match.group(1)
        video_index = match.group(2)
        suffix = f"/video/{video_index}" if video_index else ""
        return f"https://x.com/{prefix}/status/{tweet_id}{suffix}"
    if platform != "bilibili":
        return raw
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw
    if not _BILI_LIST_PATH_RE.match(parsed.path or ""):
        return raw
    params = parse_qs(parsed.query)
    video_id = next(
        (val.strip() for val in params.get("bvid", ()) if _BILI_BVID_RE.match(val.strip())),
        "",
    )
    if not video_id:
        for key in ("aid", "oid"):
            aid = next(
                (val.strip() for val in params.get(key, ()) if re.fullmatch(r"\d{4,}", val.strip())),
                "",
            )
            if aid:
                video_id = f"av{aid}"
                break
    if not video_id:
        return raw
    part = next(
        (val.strip() for val in params.get("p", ()) if val.strip().isdigit() and int(val.strip()) > 1),
        "",
    )
    canonical = f"https://www.bilibili.com/video/{video_id}"
    return f"{canonical}?p={part}" if part else canonical


def _is_bilibili_pcdn_url(url: str) -> bool:
    """True for Bilibili PCDN hosts (e.g. *.mcdn.bilivideo.cn:8082 / szbdyd.com)
    that frequently refuse TCP connections ([WinError 10061]) on consumer ISPs."""
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if (
        host == "mcdn.bilivideo.cn"
        or host.endswith(".mcdn.bilivideo.cn")
        or host == "mcdn.bilivideo.com"
        or host.endswith(".mcdn.bilivideo.com")
        or host == "szbdyd.com"
        or host.endswith(".szbdyd.com")
    ):
        return True
    if (host == "bilivideo.cn" or host.endswith(".bilivideo.cn")) and parsed.port not in (None, 80, 443):
        return True
    return False


def _pick_official_bilibili_backup(item: Mapping[str, object]) -> str:
    raw = item.get("backupUrl")
    if not isinstance(raw, list) or not raw:
        raw = item.get("backup_url")
    if not isinstance(raw, list) or not raw:
        return ""
    candidates = [
        str(entry).strip()
        for entry in raw
        if isinstance(entry, str)
        and entry.strip().startswith("https://")
        and not _is_bilibili_pcdn_url(entry)
    ]
    if not candidates:
        return ""
    for candidate in candidates:
        host = (urlparse(candidate).hostname or "").lower()
        if host.startswith("upos-"):
            return candidate
    return candidates[0]


def _rewrite_bilibili_stream_item(item: object, *, url_keys: tuple[str, ...]) -> object:
    if not isinstance(item, dict):
        return item
    primary = ""
    for key in url_keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            primary = value.strip()
            break
    if not _is_bilibili_pcdn_url(primary):
        return item
    replacement = _pick_official_bilibili_backup(item)
    if not replacement:
        return item
    updated = dict(item)
    for key in url_keys:
        if key in updated and isinstance(updated[key], str):
            updated[key] = replacement
    return updated


def _prefer_official_bilibili_cdn(play_info: object) -> object:
    """Promote signed official mirror backupUrls over fragile PCDN baseUrls
    without mutating the caller's original play_info dict."""
    if not isinstance(play_info, dict):
        return play_info
    changed = False
    result = dict(play_info)
    dash = play_info.get("dash")
    if isinstance(dash, dict):
        dash_copy = dict(dash)
        dash_changed = False
        for stream_key in ("video", "audio"):
            streams = dash.get(stream_key)
            if isinstance(streams, list):
                new_streams = [
                    _rewrite_bilibili_stream_item(entry, url_keys=("baseUrl", "base_url", "url"))
                    for entry in streams
                ]
                if any(new is not old for new, old in zip(new_streams, streams)):
                    dash_copy[stream_key] = new_streams
                    dash_changed = True
        dolby = dash.get("dolby")
        if isinstance(dolby, dict) and isinstance(dolby.get("audio"), list):
            dolby_streams = dolby["audio"]
            new_dolby = [
                _rewrite_bilibili_stream_item(entry, url_keys=("baseUrl", "base_url", "url"))
                for entry in dolby_streams
            ]
            if any(new is not old for new, old in zip(new_dolby, dolby_streams)):
                dash_copy["dolby"] = {**dolby, "audio": new_dolby}
                dash_changed = True
        flac = dash.get("flac")
        if isinstance(flac, dict) and isinstance(flac.get("audio"), dict):
            new_flac = _rewrite_bilibili_stream_item(
                flac["audio"], url_keys=("baseUrl", "base_url", "url"),
            )
            if new_flac is not flac["audio"]:
                dash_copy["flac"] = {**flac, "audio": new_flac}
                dash_changed = True
        if dash_changed:
            result["dash"] = dash_copy
            changed = True
    durl = play_info.get("durl")
    if isinstance(durl, list):
        new_durl = [
            _rewrite_bilibili_stream_item(entry, url_keys=("url",))
            for entry in durl
        ]
        if any(new is not old for new, old in zip(new_durl, durl)):
            result["durl"] = new_durl
            changed = True
    return result if changed else play_info


def install_bilibili_cdn_fallback() -> bool:
    """Wrap yt-dlp's BilibiliBaseIE.extract_formats once so signed official
    mirror backupUrls are preferred over fragile PCDN baseUrls."""
    global _BILI_CDN_INSTALLED
    if _BILI_CDN_INSTALLED:
        return True
    with _BILI_CDN_LOCK:
        if _BILI_CDN_INSTALLED:
            return True
        try:
            from yt_dlp.extractor.bilibili import BilibiliBaseIE
        except Exception:
            return False
        original = getattr(BilibiliBaseIE, "extract_formats", None)
        if not callable(original):
            return False
        if getattr(original, "_foilpage_cdn_wrapped", False):
            _BILI_CDN_INSTALLED = True
            return True

        def _wrapped_extract_formats(self, play_info):
            return original(self, _prefer_official_bilibili_cdn(play_info))

        _wrapped_extract_formats._foilpage_cdn_wrapped = True  # type: ignore[attr-defined]
        BilibiliBaseIE.extract_formats = _wrapped_extract_formats  # type: ignore[method-assign]
        _BILI_CDN_INSTALLED = True
        return True


def validate_supported_url(value: str, *, allow_any_url: bool = False) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        raise DownloadAdapterError("invalid_url", "链接格式无效")
    cleaned = value.strip()
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise DownloadAdapterError("invalid_url", "链接格式无效") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise DownloadAdapterError("invalid_url", "只接受 http/https 视频链接")
    if parsed.username or parsed.password:
        raise DownloadAdapterError("invalid_url", "链接不能包含账号信息")
    host = parsed.hostname.lower().rstrip(".")
    if not allow_any_url:
        allowed = any(host == domain or host.endswith("." + domain) for domain in SUPPORTED_HOSTS)
        if not allowed:
            raise DownloadAdapterError("unsupported_source", "当前链接来源尚未启用")
        if port not in (None, 80, 443):
            raise DownloadAdapterError("invalid_url", "链接端口不受支持")
    else:
        from .service_http import validate_public_http_url

        try:
            validate_public_http_url(cleaned, allow_http=True, resolve_dns=False)
        except ValueError as exc:
            raise DownloadAdapterError("invalid_url", f"链接地址不安全：{exc}") from exc
    return normalize_platform_url(parsed.geturl())


# yt-dlp supports external JavaScript runtimes for anti-bot challenges
# (YouTube PoToken/nsig). Runtime type is derived from the executable name;
# anything unrecognized falls back to deno, the upstream default.
_KNOWN_JS_RUNTIMES = ("deno", "node", "bun", "quickjs")


def js_runtime_options(js_runtime_path: str) -> dict:
    """Map a configured runtime executable to yt-dlp's ``js_runtimes`` option."""
    path = str(js_runtime_path or "").strip()
    if not path:
        return {}
    name = Path(path).stem.lower()
    if name not in _KNOWN_JS_RUNTIMES:
        name = "deno"
    return {"js_runtimes": {name: {"path": path}}}


class WarningCollector:
    """Minimal yt-dlp logger that keeps warnings for post-flight inspection.

    ``quiet``/``no_warnings`` suppress console output; supplying this logger
    lets the adapter still notice degradations such as a missing JavaScript
    runtime and surface them in the application log.
    """

    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        text = str(msg)
        self.messages.append(text)
        print(f"[yt-dlp] 警告: {text}", flush=True)

    def error(self, msg: str) -> None:
        print(f"[yt-dlp] 错误: {msg}", flush=True)


class YtDlpAdapter:
    @staticmethod
    def _format_selector(url: str, *, audio_only: bool, quality: str = "best-available") -> str:
        """Return a platform-aware yt-dlp format selector honoring quality ceilings."""
        if audio_only or quality == "audio-only":
            return "bestaudio/best"
        platform = detect_platform(url)
        cap = _HEIGHT_CAPS.get(quality)
        if cap and platform in {"youtube", "bilibili"}:
            return (
                f"bv*[height<={cap}][ext=mp4]+ba[ext=m4a]"
                f"/bv*[width<={cap}][ext=mp4]+ba[ext=m4a]"
                f"/b[height<={cap}][ext=mp4]"
                f"/b[width<={cap}][ext=mp4]"
                f"/bv*[height<={cap}]+ba"
                f"/bv*[width<={cap}]+ba"
                f"/b[height<={cap}]"
                f"/b[width<={cap}]"
            )
        if platform == "youtube":
            # 原画最高档放开 2K/4K（允许 VP9/AV1 轨），优先配 M4A 音轨再合流为 MP4。
            return "bv*+ba[ext=m4a]/bv*+ba/b[ext=mp4]/b"
        if platform == "bilibili":
            # B 站以 DASH（音轨分离）为主：优先兼容的 MP4+M4A 组合，退到渐进式 MP4。
            return "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
        if platform == "x":
            if cap is not None:
                return (
                    f"b[height<={cap}][ext=mp4]"
                    f"/b[width<={cap}][ext=mp4]"
                    f"/bv*[height<={cap}][ext=mp4]+ba[ext=mp4]"
                    f"/bv*[width<={cap}][ext=mp4]+ba[ext=mp4]"
                    f"/bv*[height<={cap}]+ba"
                    f"/bv*[width<={cap}]+ba"
                    f"/b[height<={cap}]"
                    f"/b[width<={cap}]"
                )
            # X 优先单轨渐进式 HTTPS MP4（实机码率高于 HLS 分片且免合并）；
            # 若推文仅提供音视频分离的 HLS 流，再回退 ffmpeg 合并轨。
            return "b[ext=mp4]/bv*[ext=mp4]+ba[ext=mp4]/bv*+ba/b"
        if cap is not None:
            return f"best[height<={cap}][ext=mp4]/best[width<={cap}][ext=mp4]/best[height<={cap}]/best[width<={cap}]"
        return "best[ext=mp4]/best"

    def resolve(
        self,
        url: str,
        *,
        referer: str = "",
        user_agent: str = "",
        session_cookies: Iterable[Mapping[str, object]] | None = None,
        js_runtime_path: str = "",
        proxy_policy: str = "auto",
        proxy_url: str = "",
        quality: str = "best-available",
    ) -> dict[str, str]:
        """Extract one direct player URL without downloading media."""
        try:
            import yt_dlp
        except ImportError as exc:
            raise DownloadAdapterError("downloader_missing", "yt-dlp 未安装") from exc
        # VPN/过滤工具可能把平台域名在系统 DNS 层黑洞（2026-10-19 实机 bilibili）；
        # 正常环境透传零影响，被劫持时经 DoH 补出真实地址。
        install_dns_fallback()

        url = normalize_platform_url(url)
        platform = detect_platform(url)
        from .podcast import is_podcast_rss_url, resolve_rss_latest_episode, resolve_xiaoyuzhou_episode
        if platform == "xiaoyuzhou" or (platform == "unknown" and is_podcast_rss_url(url)):
            proxy_route = proxy_route_for_platform(platform, policy=proxy_policy, custom_url=proxy_url)
            try:
                ep = (
                    resolve_xiaoyuzhou_episode(url, proxy_route=proxy_route)
                    if platform == "xiaoyuzhou"
                    else resolve_rss_latest_episode(url, proxy_route=proxy_route)
                )
            except Exception as exc:
                raise DownloadAdapterError(
                    "source_unavailable",
                    f"播客解析失败：{exc}",
                    retryable=False,
                ) from exc
            return {
                "media_url": ep["audio_url"],
                "title": ep.get("title") or "",
                "filename": sanitize_download_filename(ep.get("title") or "podcast", ".m4a"),
            }
        if platform == "bilibili":
            install_bilibili_cdn_fallback()
        staging = Path(tempfile.mkdtemp(prefix=".resolve-"))
        options = {
            "format": self._format_selector(url, audio_only=False, quality=quality),
            "skip_download": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 20,
            "retries": 4,
            "extractor_retries": 3,
            "fragment_retries": 4,
            "file_access_retries": 3,
            "windowsfilenames": True,
        }
        options.update(js_runtime_options(js_runtime_path))
        # 分域路由：国内站强制直连（VPN/系统代理是 B 站 412 与 DNS 黑洞的
        # 主要故障面），境外站默认尊重系统代理；详见 proxy_route_for_platform。
        proxy_route = proxy_route_for_platform(platform, policy=proxy_policy, custom_url=proxy_url)
        if proxy_route is not None:
            options["proxy"] = proxy_route
        session_cookie_items = tuple(session_cookies or ())
        cookie_stream: _EphemeralCookieStream | None = None
        headers: dict[str, str] = {}
        if user_agent.strip():
            headers["User-Agent"] = user_agent.strip()[:512]
        if referer.startswith("https://"):
            headers["Referer"] = referer[:2048]
        if detect_platform(url) == "bilibili":
            headers.setdefault(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "Chrome/131.0.0.0 Safari/537.36",
            )
            headers.setdefault("Referer", "https://www.bilibili.com/")
        if headers:
            options["http_headers"] = headers
        try:
            if session_cookie_items:
                cookie_stream = self._write_cookie_stream(session_cookie_items)
                options["cookiefile"] = cookie_stream
            try:
                warnings = WarningCollector()
                options["logger"] = warnings
                with yt_dlp.YoutubeDL(options) as client:
                    info = client.extract_info(url, download=False)
                if platform == "youtube":
                    self._report_js_runtime_warnings(warnings)
            except Exception as exc:
                raise normalized_download_error(
                    exc, browser_session_supplied=bool(session_cookie_items),
                    platform=platform,
                ) from exc
        finally:
            if cookie_stream:
                cookie_stream.erase()
            session_cookie_items = ()
            shutil.rmtree(staging, ignore_errors=True)

        if not isinstance(info, dict):
            raise DownloadAdapterError(
                "resolve_failed", "平台返回的解析结果无效", retryable=True,
            )
        download_url = self._selected_media_url(info)
        if not download_url or not is_browser_download_url(download_url):
            raise DownloadAdapterError(
                "resolve_failed",
                "未能解析到可直接下载的视频文件；请回到视频页面重新提交",
                retryable=True,
            )
        stem = sanitize_download_filename(str(info.get("title") or ""))
        suffix = Path(urlparse(download_url).path).suffix.lower()
        if suffix not in MEDIA_EXTENSIONS:
            suffix = ".mp4"
        # The Chrome downloads API only accepts XHR-safe headers, so the
        # browser-handoff contract must not advertise Referer/User-Agent.
        resolved_headers = {
            "Accept": "video/*,audio/*,application/octet-stream;q=0.9,*/*;q=0.8",
        }
        return {
            "download_url": download_url,
            "filename": f"{stem}{suffix}",
            "headers": resolved_headers,
        }

    @staticmethod
    def _selected_media_url(info: dict) -> str:
        direct = str(info.get("url") or "").strip()
        if direct and is_browser_download_url(direct):
            return direct
        formats = info.get("formats")
        if not isinstance(formats, list):
            return ""
        candidates = [item for item in formats if isinstance(item, dict) and item.get("url")]
        for field, wanted in (("ext", "mp4"), ("vcodec", "h264")):
            for item in candidates:
                url = str(item.get("url") or "")
                if item.get(field) == wanted and is_browser_download_url(url):
                    return url
        for item in sorted(
            candidates,
            key=lambda entry: float(entry.get("tbr") or 0),
            reverse=True,
        ):
            url = str(item.get("url") or "")
            if is_browser_download_url(url):
                return url
        return ""

    def download(
        self,
        url: str,
        destination: Path,
        *,
        audio_only: bool,
        rate_limit_bps: int | None,
        referer: str = "",
        user_agent: str = "",
        session_cookies: Iterable[Mapping[str, object]] | None = None,
        progress: Callable[[int, int | None], None],
        cancel_check: Callable[[], bool],
        js_runtime_path: str = "",
        proxy_policy: str = "auto",
        proxy_url: str = "",
        with_cover: bool = False,
        with_subtitles: bool = False,
        quality: str = "best-available",
        ffmpeg_path: str = "",
    ) -> Path:
        try:
            import yt_dlp
        except ImportError as exc:
            raise DownloadAdapterError("downloader_missing", "yt-dlp 未安装") from exc
        install_dns_fallback()

        url = normalize_platform_url(url)
        platform = detect_platform(url)
        from .podcast import download_podcast_audio, is_podcast_rss_url, resolve_rss_latest_episode, resolve_xiaoyuzhou_episode
        if platform == "xiaoyuzhou" or (platform == "unknown" and is_podcast_rss_url(url)):
            proxy_route = proxy_route_for_platform(platform, policy=proxy_policy, custom_url=proxy_url)
            try:
                ep = (
                    resolve_xiaoyuzhou_episode(url, proxy_route=proxy_route)
                    if platform == "xiaoyuzhou"
                    else resolve_rss_latest_episode(url, proxy_route=proxy_route)
                )
                target = download_podcast_audio(
                    ep["audio_url"],
                    destination,
                    title=ep.get("title") or "",
                    referer=referer or url,
                    user_agent=user_agent,
                    rate_limit_bps=rate_limit_bps,
                    progress=progress,
                    cancel_check=cancel_check,
                    proxy_route=proxy_route,
                )
            except DownloadCancelled:
                raise
            except RuntimeError as exc:
                if str(exc) == "cancelled":
                    raise DownloadCancelled() from None
                raise DownloadAdapterError("download_failed", f"播客下载失败：{exc}", retryable=True) from exc
            except Exception as exc:
                raise DownloadAdapterError("source_unavailable", f"播客下载失败：{exc}", retryable=False) from exc
            if with_cover and ep.get("cover_url"):
                try:
                    download_cover_image(
                        ep["cover_url"],
                        destination / f"{target.stem}.jpg",
                        referer=referer or url,
                        user_agent=user_agent,
                        proxy_route=proxy_route,
                    )
                except Exception:
                    pass
            return target
        if platform == "bilibili":
            install_bilibili_cdn_fallback()
        destination = destination.resolve()
        destination.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".download-", dir=destination))

        def hook(data: dict) -> None:
            if cancel_check():
                raise DownloadCancelled()
            if data.get("status") == "downloading":
                done = int(data.get("downloaded_bytes") or 0)
                total = data.get("total_bytes") or data.get("total_bytes_estimate")
                progress(done, int(total) if total else None)

        options = {
            # Prefer a single progressive MP4. Douyin commonly offers one;
            # selecting separate tracks adds a second transfer and FFmpeg merge
            # before the user can see the downloaded file.
            "format": self._format_selector(url, audio_only=audio_only, quality=quality),
            "outtmpl": str(staging / "%(title).80s-%(id)s.%(ext)s"),
            "windowsfilenames": True,
            "noplaylist": True,
            "progress_hooks": [hook],
            "quiet": True,
            "no_warnings": True,
            "overwrites": False,
            "continuedl": True,
            "retries": 4,
            "extractor_retries": 3,
            "fragment_retries": 8,
            "file_access_retries": 3,
            "merge_output_format": "mp4",
            "concurrent_fragment_downloads": 4,
        }
        wants_subs = bool(with_subtitles and platform in {"youtube", "bilibili"})
        if wants_subs:
            options["writesubtitles"] = True
            if platform == "youtube":
                options["writeautomaticsub"] = True
            options["subtitleslangs"] = ["zh-Hans", "zh-CN", "zh-Hant", "zh", "en", "en-orig"]
            options["subtitlesformat"] = "srt/vtt/best"
        options.update(js_runtime_options(js_runtime_path))
        # 分域路由（同 resolve）：国内站直连优先，境外站尊重系统代理/自定义。
        proxy_route = proxy_route_for_platform(platform, policy=proxy_policy, custom_url=proxy_url)
        if proxy_route is not None:
            options["proxy"] = proxy_route
        session_cookie_items = tuple(session_cookies or ())
        cookie_stream: _EphemeralCookieStream | None = None
        headers: dict[str, str] = {}
        if user_agent.strip():
            headers["User-Agent"] = user_agent.strip()[:512]
        if referer.startswith("https://"):
            headers["Referer"] = referer[:2048]
        if detect_platform(url) == "bilibili":
            headers.setdefault(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "Chrome/131.0.0.0 Safari/537.36",
            )
            headers.setdefault("Referer", "https://www.bilibili.com/")
        if headers:
            options["http_headers"] = headers
        if rate_limit_bps:
            options["ratelimit"] = int(rate_limit_bps)
        # DASH/HLS 音视频分离轨需要 ffmpeg 合并。始终尊重用户配置的 ffmpeg_path，
        # 并且对所有启用站（含 allow_any_url）一视同仁。
        try:
            from . import audio as audio_engine

            options["ffmpeg_location"] = audio_engine.get_ffmpeg(ffmpeg_path)
        except Exception:
            pass
        last_warnings: WarningCollector | None = None
        def extract(outtmpl: str) -> object:
            nonlocal last_warnings
            last_warnings = WarningCollector()
            options["outtmpl"] = outtmpl
            options["logger"] = last_warnings
            with yt_dlp.YoutubeDL(options) as client:
                return client.extract_info(url, download=True)

        try:
            if session_cookie_items:
                cookie_stream = self._write_cookie_stream(session_cookie_items)
                options["cookiefile"] = cookie_stream
            # 策略已强制直连时，直连重试分支自然跳过（重复设置无意义）。
            used_direct = proxy_route == ""
            used_combined = False
            used_safe_filename = False
            used_no_subtitles = not wants_subs
            template = str(staging / "%(title).80s-%(id)s.%(ext)s")
            while True:
                if cancel_check():
                    raise DownloadCancelled()
                try:
                    info = extract(template)
                    if platform == "youtube":
                        self._report_js_runtime_warnings(last_warnings)
                    break
                except DownloadCancelled:
                    raise
                except Exception as exc:
                    classified = normalized_download_error(exc, browser_session_supplied=bool(session_cookie_items), platform=platform)
                    format_failure = any(value in str(exc).lower() for value in ("requested format is not available", "ffmpeg is not installed", "ffmpeg not found", "unable to merge"))
                    subtitle_failure = (
                        not used_no_subtitles
                        and any(tok in str(exc).lower() for tok in ("subtitle", "subtitles", "did not get any data blocks", "429"))
                    )
                    # X requires the user's proxy; stripping it on X triggers direct hangs or
                    # blocks. Explicit custom proxy must never silently fall back to direct.
                    # Under auto, non-X network errors may rescue once via direct; Bilibili 412
                    # also retains the one-shot direct rescue under auto/system (not custom).
                    direct_route_failure = (
                        platform != "x"
                        and (
                            (proxy_policy == "auto" and classified.code == "network_error")
                            or (
                                proxy_policy != "custom"
                                and platform == "bilibili"
                                and classified.code == "source_rate_limited"
                            )
                        )
                    )
                    if subtitle_failure:
                        for sub_key in ("writesubtitles", "writeautomaticsub", "subtitleslangs", "subtitlesformat"):
                            options.pop(sub_key, None)
                        used_no_subtitles = True
                    elif (
                        direct_route_failure
                        and not used_direct
                        and urllib.request.getproxies()
                    ):
                        options["proxy"] = ""
                        used_direct = True
                    elif (
                        (format_failure or (platform == "bilibili" and classified.code == "network_error"))
                        and not used_combined
                        and platform in {"bilibili", "youtube", "x"}
                    ):
                        options["format"] = self._format_selector("", audio_only=audio_only, quality=quality)
                        used_combined = True
                    elif (not audio_only and quality in _HEIGHT_CAPS
                          and "requested format is not available" in str(exc).lower()):
                        raise DownloadAdapterError(
                            "quality_unavailable", f"当前视频没有可用的 {quality} 或更低画质，请改选其他档位。",
                        ) from exc
                    elif self._is_invalid_filename_error(exc) and not used_safe_filename:
                        used_safe_filename = True
                        shutil.rmtree(staging, ignore_errors=True)
                        staging.mkdir(parents=True, exist_ok=True)
                    else:
                        raise
                    template = str(staging / "%(id)s.%(ext)s")

            if cancel_check():
                raise DownloadCancelled()
            candidates = self._media_candidates(staging, info)
            if not candidates:
                raise DownloadAdapterError("download_failed", "下载完成但未找到媒体文件", retryable=True)
            source = candidates[0]
            target = destination / source.name
            if (audio_only or quality == "audio-only") and source.suffix.lower() not in {
                ".m4a", ".aac", ".mp3", ".opus", ".wav", ".flac", ".ogg",
            }:
                source = prepare_download_output(
                    source, staging, "audio-only", cancel_check, ffmpeg_path=ffmpeg_path,
                )
                target = target.with_suffix(source.suffix)
            if target.exists():
                target = destination / f"{target.stem}-{staging.name[-8:]}{target.suffix}"
            source.replace(target)
            if wants_subs and not used_no_subtitles:
                # 软字幕侧车（可选增强）：按语言优先级把最佳字幕移到最终媒体文件同目录。
                try:
                    from .subtitles import find_sidecar_subtitle
                    sidecar = find_sidecar_subtitle(staging / source.name)
                    if sidecar is not None and sidecar.is_file():
                        sub_tail = sidecar.name[len(source.stem):]
                        if not sub_tail.startswith("."):
                            sub_tail = sidecar.suffix
                        sidecar.replace(destination / f"{target.stem}{sub_tail}")
                except Exception:
                    pass
            if with_cover:
                # TASK-8.17：缩略图与媒体同名落位（<stem>.jpg）。任何失败都
                # 只降级为无封面，绝不让增强项拖垮主下载。
                thumbnail = str((info or {}).get("thumbnail") or "")
                try:
                    if is_extractor_thumbnail_url(thumbnail):
                        download_cover_image(
                            thumbnail, destination / f"{target.stem}.jpg",
                            referer=referer, user_agent=user_agent,
                            proxy_route=proxy_route_for_platform(
                                platform, policy=proxy_policy, custom_url=proxy_url,
                            ),
                            proxy_policy=proxy_policy,
                        )
                except Exception:
                    pass
            progress(target.stat().st_size, target.stat().st_size)
            return target
        except DownloadAdapterError:
            raise
        except Exception as exc:
            raise normalized_download_error(
                exc, browser_session_supplied=bool(session_cookie_items),
                platform=platform,
            ) from exc
        finally:
            if cookie_stream:
                cookie_stream.erase()
            session_cookie_items = ()
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _report_js_runtime_warnings(warnings: "WarningCollector | None") -> None:
        """Make YouTube JS-runtime degradation visible in the app log.

        yt-dlp reports a missing runtime as a warning and continues with
        fewer formats; without this the task can look 'successful' while
        the user gets a throttled or silent-audio result.
        """
        if not warnings:
            return
        for message in warnings.messages:
            if "javascript runtime" in message.casefold() or "signature solving" in message.casefold():
                print(
                    "[下载] YouTube 反爬验证未完全通过：未检测到可用的 "
                    "JavaScript 运行时。建议安装 Deno（https://docs.deno.com）"
                    "并在 设置 → 下载 中指定路径",
                    flush=True,
                )
                return

    @staticmethod
    def _is_invalid_filename_error(exc: Exception) -> bool:
        return getattr(exc, "errno", None) == 22 or "invalid argument" in str(exc).casefold()

    @staticmethod
    def _write_cookie_stream(
        session_cookies: Iterable[Mapping[str, object]],
    ) -> _EphemeralCookieStream:
        stream = _EphemeralCookieStream()
        try:
            stream.write("# Netscape HTTP Cookie File\n# This file is generated by yt-dlp.  Do not edit.\n\n")
            for item in session_cookies:
                domain = str(item["domain"])
                expires = item.get("expirationDate")
                fields = (
                    domain,
                    "TRUE" if domain.startswith(".") else "FALSE",
                    str(item["path"]),
                    "TRUE" if bool(item.get("secure", False)) else "FALSE",
                    str(int(expires)) if isinstance(expires, (int, float)) else "",
                    str(item["name"]),
                    str(item["value"]),
                )
                stream.write("\t".join(fields) + "\n")
            stream.seek(0)
        except Exception:
            stream.erase()
            raise DownloadAdapterError("invalid_browser_session", "浏览器登录信息格式无效") from None
        return stream

    @staticmethod
    def _media_candidates(staging: Path, info: object) -> list[Path]:
        # Both sides of containment must use the same canonical path namespace,
        # including Windows 8.3 names; resolved links outside staging stay denied.
        staging = staging.resolve()
        hinted: list[Path] = []
        if isinstance(info, dict):
            for field in ("filepath", "_filename"):
                value = info.get(field)
                if isinstance(value, str):
                    hinted.append(Path(value))
            downloads = info.get("requested_downloads")
            if isinstance(downloads, list):
                for download in downloads:
                    if not isinstance(download, dict):
                        continue
                    for field in ("filepath", "filename"):
                        value = download.get(field)
                        if isinstance(value, str):
                            hinted.append(Path(value))

        discovered = [path for path in staging.iterdir() if path.is_file()]
        unique: dict[Path, Path] = {}
        for path in (*hinted, *discovered):
            try:
                resolved = path.resolve()
                resolved.relative_to(staging)
            except (OSError, ValueError):
                continue
            if resolved.is_file() and resolved.suffix.lower() in MEDIA_EXTENSIONS:
                unique[resolved] = resolved
        return sorted(unique.values(), key=lambda path: path.stat().st_size, reverse=True)
