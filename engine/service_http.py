# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Shared outbound HTTP policy for model, account and service requests."""
from __future__ import annotations

import errno
import http.client
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
import json
import math
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping
import urllib.request as _urllib_request
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import (
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
    getproxies,
    proxy_bypass,
    proxy_bypass_environment,
    urlopen,
)

_DEFAULT_GETPROXIES = getproxies
_DEFAULT_PROXY_BYPASS = proxy_bypass

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_ERROR_BODY_BYTES = 65536
DiagnosticSink = Callable[[dict[str, Any]], None]
WORKER_NETWORK_POLICY_ENV = "FOILPAGE_WORKER_NETWORK_POLICY"
_NETWORK_POLICIES = frozenset({"auto", "direct", "system", "custom"})
_PROXY_ENV_KEYS = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})
_NON_PUBLIC_V4_NETWORKS = (
    ip_network("0.0.0.0/8"),
    ip_network("10.0.0.0/8"),
    ip_network("100.64.0.0/10"),   # CGNAT (incl. 100.100.100.200 cloud metadata)
    ip_network("127.0.0.0/8"),
    ip_network("169.254.0.0/16"),  # Link-local / cloud metadata 169.254.169.254
    ip_network("172.16.0.0/12"),
    ip_network("192.0.0.0/24"),
    ip_network("192.0.2.0/24"),
    ip_network("192.168.0.0/16"),
    ip_network("198.18.0.0/15"),   # Benchmark / Clash Fake-IP / TUN
    ip_network("198.51.100.0/24"),
    ip_network("203.0.113.0/24"),
    ip_network("224.0.0.0/4"),
    ip_network("240.0.0.0/4"),
)
_NON_PUBLIC_V6_NETWORKS = (
    ip_network("::/96"),           # Unspecified, loopback ::1, deprecated IPv4-compatible (RFC 4291)
    ip_network("::ffff:0:0:0/96"),  # IPv4-translated addresses (RFC 2765)
    ip_network("64:ff9b:1::/48"),  # Local-use NAT64 (RFC 8215)
    ip_network("100::/64"),        # Discard-Only prefix (RFC 6666)
    ip_network("fc00::/7"),
    ip_network("fe80::/10"),
    ip_network("ff00::/8"),
    ip_network("2001:db8::/32"),
)
_NAT64_WELL_KNOWN = ip_network("64:ff9b::/96")
_INT_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BLOCKED_HOSTS = frozenset({"localhost", "ip6-localhost", "metadata.google.internal"})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def is_public_ip(value: str | IPv4Address | IPv6Address) -> bool:
    """Return True only for globally routable unicast IPs (excluding CGNAT/Clash/metadata/mapped)."""
    try:
        ip = ip_address(value.split("%", 1)[0]) if isinstance(value, str) else value
    except ValueError:
        return False
    if isinstance(ip, IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_public_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None and not is_public_ip(ip.sixtofour):
            return False
        if ip.teredo is not None and (
            not is_public_ip(ip.teredo[0]) or not is_public_ip(ip.teredo[1])
        ):
            return False
        if ip in _NAT64_WELL_KNOWN:
            embedded = IPv4Address(int(ip) & 0xFFFFFFFF)
            if not is_public_ip(embedded):
                return False
        return bool(ip.is_global and not any(ip in net for net in _NON_PUBLIC_V6_NETWORKS))
    return bool(ip.is_global and not any(ip in net for net in _NON_PUBLIC_V4_NETWORKS))


def _is_nonstandard_ipv4_literal(host: str) -> bool:
    parts = host.split(".")
    if 1 <= len(parts) <= 4 and all(_INT_LABEL_RE.fullmatch(part) for part in parts):
        return True
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def validate_public_http_url(
    url: str,
    *,
    allow_http: bool = False,
    resolve_dns: bool = True,
    allowed_ports: tuple[int, ...] = (80, 443),
) -> tuple[str, tuple[str, ...]]:
    """Validate an outbound HTTP(S) URL against SSRF, non-standard IPv4, and private DNS."""
    if not isinstance(url, str):
        raise ValueError("链接必须是字符串")
    raw = url.strip()
    if (
        not raw
        or len(raw) > 4096
        or "\\" in raw
        or any(ord(ch) <= 32 or ord(ch) == 127 for ch in raw)
    ):
        raise ValueError("链接格式无效")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("链接格式无效") from exc
    scheme = parsed.scheme.lower()
    allowed_schemes = ("http", "https") if allow_http else ("https",)
    if scheme not in allowed_schemes:
        raise ValueError("不支持该链接协议")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("链接不能包含账号凭据")
    valid_ports = set(allowed_ports) if allow_http else (set(allowed_ports) & {443})
    if port is not None and port not in valid_ports:
        raise ValueError("链接端口不在允许范围内")
    raw_host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        not raw_host
        or raw_host in _BLOCKED_HOSTS
        or any(raw_host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES)
    ):
        raise ValueError("不允许访问本地或内网地址")
    try:
        ip = ip_address(raw_host)
    except ValueError:
        ip = None
    if ip is not None:
        if not is_public_ip(ip):
            raise ValueError("目标 IP 非公网地址")
        return raw, (str(ip),)
    try:
        ascii_host = raw_host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("主机名编码无效") from exc
    if _is_nonstandard_ipv4_literal(ascii_host):
        raise ValueError("不支持非标准 IPv4 地址格式")
    labels = ascii_host.split(".")
    if (
        len(ascii_host) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or any(not _DNS_LABEL_RE.fullmatch(label) for label in labels)
    ):
        raise ValueError("主机名格式无效")
    if not resolve_dns:
        return raw, ()
    effective_port = port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(ascii_host, effective_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("目标域名无法解析") from exc
    resolved_ips: list[str] = []
    for _family, _socktype, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0]).split("%", 1)[0]
        if not is_public_ip(addr):
            raise ValueError("目标域名解析到非公网地址")
        if addr not in resolved_ips:
            resolved_ips.append(addr)
    if not resolved_ips:
        raise ValueError("目标域名未返回可用公网地址")
    return raw, tuple(resolved_ips)


def _url_origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(str(url or ""))
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host,
        port=None,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None,
        *,
        pinned_ip: str = "",
    ):
        super().__init__(host, port=port, timeout=timeout, source_address=source_address)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = self._create_connection(
            (self._pinned_ip or self.host, self.port), self.timeout, self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host,
        port=None,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None,
        *,
        context=None,
        pinned_ip: str = "",
    ):
        super().__init__(host, port=port, timeout=timeout, source_address=source_address, context=context)
        self._pinned_ip = pinned_ip

    def connect(self):
        sock = self._create_connection(
            (self._pinned_ip or self.host, self.port), self.timeout, self.source_address,
        )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _PinnedHTTPHandler(HTTPHandler):
    def __init__(self, pinned_ip: str) -> None:
        super().__init__()
        self._pinned_ip = pinned_ip

    def http_open(self, req):
        ip = self._pinned_ip
        return self.do_open(lambda host, **kw: _PinnedHTTPConnection(host, pinned_ip=ip, **kw), req)


class _PinnedHTTPSHandler(HTTPSHandler):
    def __init__(self, pinned_ip: str) -> None:
        super().__init__(context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        ip = self._pinned_ip
        return self.do_open(
            lambda host, **kw: _PinnedHTTPSConnection(host, pinned_ip=ip, **kw),
            req,
            context=self._context,
        )


@dataclass(frozen=True)
class NetworkPolicy:
    mode: str
    proxy_route: str | None = field(default=None, repr=False)


def network_policy_for(mode: str | None, custom_url: str | None) -> NetworkPolicy:
    selected = str(mode or "auto").strip().lower()
    if selected not in _NETWORK_POLICIES:
        selected = "auto"
    if selected == "direct":
        return NetworkPolicy(selected, "")
    if selected == "custom":
        route = str(custom_url or "").strip()
        parsed = urlsplit(route)
        if route and parsed.scheme.lower() in ("http", "https", "socks4", "socks5", "socks5h") and parsed.hostname:
            return NetworkPolicy(selected, route)
    return NetworkPolicy(selected, None)


def worker_environment(environment: Mapping[str, str], policy: NetworkPolicy) -> dict[str, str]:
    result = dict(environment)
    for key in list(result):
        if key.upper() in _PROXY_ENV_KEYS:
            del result[key]
    if policy.proxy_route == "":
        result["NO_PROXY"] = "*"
    elif policy.proxy_route is not None:
        scheme = urlsplit(policy.proxy_route).scheme.lower()
        if scheme in ("http", "https"):
            result["HTTP_PROXY"] = policy.proxy_route
            result["HTTPS_PROXY"] = policy.proxy_route
        result["ALL_PROXY"] = policy.proxy_route
        result["NO_PROXY"] = "localhost,127.0.0.1,::1"
    else:
        for canonical in _PROXY_ENV_KEYS:
            for key, value in environment.items():
                if key.upper() == canonical:
                    result[canonical] = value
                    break
    if policy.proxy_route is None:
        effective_mode = "system"
    elif policy.proxy_route == "":
        effective_mode = "direct"
    else:
        effective_mode = "custom"
    result[WORKER_NETWORK_POLICY_ENV] = effective_mode
    return result


def worker_network_policy(environment: Mapping[str, str]) -> NetworkPolicy | None:
    mode = environment.get(WORKER_NETWORK_POLICY_ENV)
    if mode is None:
        return None
    if mode not in ("direct", "system", "custom"):
        raise ValueError("网络策略快照无效")
    if mode == "custom":
        route = environment.get("ALL_PROXY")
        policy = network_policy_for("custom", route)
        if policy.proxy_route is None:
            raise ValueError("网络策略快照无效")
        return policy
    return network_policy_for(mode, None)


class ServiceHttpError(RuntimeError):
    """A bounded failure classification that never contains credentials or URLs."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        diagnostic: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.diagnostic = diagnostic or {}
        self.payload = payload


def payment_service_headers() -> dict[str, str]:
    # A stable product name avoids generic Python clients being rejected by
    # API gateways. Do not include device IDs, account data or credentials.
    return {
        "User-Agent": "ShengJianDesktop",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise ServiceHttpError("cancelled", "请求已取消")


def _timeout(value: float) -> float:
    if isinstance(value, bool):
        raise ServiceHttpError("invalid_timeout", "请求超时配置无效")
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        raise ServiceHttpError("invalid_timeout", "请求超时配置无效") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ServiceHttpError("invalid_timeout", "请求超时配置无效")
    return timeout


def _route_name(proxy_route: str | None) -> str:
    if proxy_route is None:
        return "system"
    return "direct" if proxy_route == "" else "custom"


def _request_route(request: Request, proxy_route: str | None) -> str | None:
    hostname = urlsplit(request.full_url).hostname or ""
    try:
        if ip_address(hostname).is_loopback:
            return ""
    except ValueError:
        if hostname.casefold() == "localhost":
            return ""
    return proxy_route


def _open(request: Request, *, timeout: float, proxy_route: str | None):
    if proxy_route is None:
        return urlopen(request, timeout=timeout)
    if proxy_route == "":
        return build_opener(ProxyHandler({})).open(request, timeout=timeout)
    if proxy_route.startswith(("http://", "https://")):
        opener = build_opener(ProxyHandler({"http": proxy_route, "https": proxy_route}))
        return opener.open(request, timeout=timeout)
    raise ServiceHttpError("proxy_unsupported", "当前出站通道不支持该代理类型")


def _effective_system_proxy(url: str) -> str:
    """Return the active system proxy URL for ``url``, or ``""`` when direct.

    Ignores the ``"no"`` pseudo-entry in ``getproxies()`` and honors both
    returned ``no`` rules and OS/environment ``proxy_bypass`` so direct hops
    never silently lose DNS pinning.
    """
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not scheme or not host:
        return ""
    getter = getproxies if getproxies is not _DEFAULT_GETPROXIES else _urllib_request.getproxies
    raw_proxies = getter() or {}
    if not isinstance(raw_proxies, Mapping):
        return ""
    lowered = {
        str(k).strip().lower(): str(v).strip()
        for k, v in raw_proxies.items()
        if isinstance(k, str) and isinstance(v, str) and str(v).strip()
    }
    candidate = lowered.get(scheme) or lowered.get("all") or ""
    if not candidate:
        return ""
    bracketed_host = f"[{host}]" if ":" in host else host
    host_port = f"{bracketed_host}:{parsed.port}" if parsed.port else bracketed_host
    if lowered.get("no") and proxy_bypass_environment(host_port, {"no": lowered["no"]}):
        return ""
    bypass_fn = proxy_bypass if proxy_bypass is not _DEFAULT_PROXY_BYPASS else _urllib_request.proxy_bypass
    try:
        if bypass_fn(host_port):
            return ""
    except OSError:
        pass
    return candidate


def _open_public(
    request: Request,
    *,
    timeout: float,
    proxy_route: str | None,
    allow_http: bool,
    max_redirects: int,
    redirect_validator: Callable[[str], bool] | None,
):
    current_url = request.full_url
    hop_method = request.get_method()
    hop_data = request.data
    hop_headers = dict(request.header_items())
    for hop in range(max(0, int(max_redirects)) + 1):
        _, resolved_ips = validate_public_http_url(
            current_url, allow_http=allow_http, resolve_dns=True,
        )
        if redirect_validator is not None and not redirect_validator(current_url):
            raise ValueError("重定向目标不在允许范围内")
        if proxy_route and proxy_route.startswith(("http://", "https://")):
            handlers: list[Any] = [
                ProxyHandler({"http": proxy_route, "https": proxy_route}),
                _NoRedirectHandler(),
            ]
        elif proxy_route == "":
            pinned_ip = resolved_ips[0]
            handlers = [
                ProxyHandler({}),
                _PinnedHTTPHandler(pinned_ip),
                _PinnedHTTPSHandler(pinned_ip),
                _NoRedirectHandler(),
            ]
        elif proxy_route is None:
            system_proxy = _effective_system_proxy(current_url)
            if not system_proxy:
                pinned_ip = resolved_ips[0]
                handlers = [
                    ProxyHandler({}),
                    _PinnedHTTPHandler(pinned_ip),
                    _PinnedHTTPSHandler(pinned_ip),
                    _NoRedirectHandler(),
                ]
            elif system_proxy.startswith(("http://", "https://")):
                scheme = urlsplit(current_url).scheme.lower()
                handlers = [
                    ProxyHandler({scheme: system_proxy}),
                    _NoRedirectHandler(),
                ]
            else:
                raise ServiceHttpError("proxy_unsupported", "当前出站通道不支持该代理类型")
        else:
            raise ServiceHttpError("proxy_unsupported", "当前出站通道不支持该代理类型")
        hop_request = Request(current_url, data=hop_data, headers=dict(hop_headers), method=hop_method)
        try:
            return build_opener(*handlers).open(hop_request, timeout=timeout)
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location") if exc.headers else ""
                exc.close()
                if not location:
                    raise ValueError("重定向缺少目标地址") from None
                if hop >= max_redirects:
                    raise ValueError("重定向次数超过上限") from None
                next_url = urljoin(current_url, location)
                if _url_origin(current_url) != _url_origin(next_url):
                    for key in list(hop_headers):
                        if key.lower() in ("cookie", "authorization"):
                            hop_headers.pop(key, None)
                if exc.code == 303 or (exc.code in (301, 302) and hop_method == "POST"):
                    hop_method = "GET"
                    hop_data = None
                current_url = next_url
                continue
            raise
    raise ValueError("重定向次数超过上限")


def open_response(
    request: Request,
    *,
    timeout: float,
    proxy_route: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    require_public_url: bool = False,
    allow_http: bool = True,
    max_redirects: int = 5,
    redirect_validator: Callable[[str], bool] | None = None,
):
    """Open a response under one explicit route; local loopback callers stay direct."""
    _check_cancel(cancel_check)
    validated_timeout = _timeout(timeout)
    if require_public_url:
        return _open_public(
            request,
            timeout=validated_timeout,
            proxy_route=proxy_route,
            allow_http=allow_http,
            max_redirects=max_redirects,
            redirect_validator=redirect_validator,
        )
    return _open(request, timeout=validated_timeout, proxy_route=_request_route(request, proxy_route))


def _read_limited(stream: Any, limit: int) -> bytes:
    try:
        raw = stream.read(limit + 1)
    except TypeError:
        raw = stream.read()
    return raw if isinstance(raw, bytes) else bytes(raw or b"")


def _payload(raw: bytes) -> dict[str, Any] | None:
    if len(raw) > _ERROR_BODY_BYTES:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _retry_after(headers: Any) -> float | None:
    value = str(headers.get("Retry-After") if headers is not None else "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _http_error(exc: HTTPError) -> ServiceHttpError:
    try:
        raw = _read_limited(exc, _ERROR_BODY_BYTES)
    except (AttributeError, OSError):
        raw = b""
    payload = _payload(raw)
    status = int(exc.code)
    if status == 401:
        code, retryable = "unauthorized", False
    elif status == 403:
        code, retryable = "forbidden", False
    elif status == 404:
        code, retryable = "not_found", False
    elif status == 408:
        code, retryable = "request_timeout", True
    elif status == 409:
        code, retryable = "conflict", False
    elif status == 422:
        code, retryable = "validation_failed", False
    elif status == 429:
        code, retryable = "rate_limited", True
    elif status >= 500:
        code, retryable = "service_unavailable", True
    else:
        code, retryable = "http_error", False
    return ServiceHttpError(
        code,
        "服务拒绝请求" if status < 500 else "服务暂不可用",
        status=status,
        retryable=retryable,
        retry_after=_retry_after(exc.headers),
        payload=payload,
    )


def request_json(
    request: Request,
    *,
    timeout: float,
    service: str,
    operation: str,
    proxy_route: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    diagnostic: DiagnosticSink | None = None,
    opener: Callable[..., Any] | None = None,
    max_response_bytes: int = _MAX_RESPONSE_BYTES,
) -> Any:
    """Read one JSON response without implicit retries or secret-bearing diagnostics."""
    proxy_route = _request_route(request, proxy_route)
    started = time.monotonic()
    stage = "connect"
    status: int | None = None

    def emit(code: str = "", *, retryable: bool = False, complete: bool = False) -> None:
        if diagnostic is None:
            return
        diagnostic({
            "service": service,
            "operation": operation,
            "route": _route_name(proxy_route),
            "stage": "complete" if complete else stage,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "status": status,
            "error_code": code,
            "retryable": retryable,
        })

    try:
        _check_cancel(cancel_check)
        timeout = _timeout(timeout)
        if opener is None:
            response = open_response(
                request,
                timeout=timeout,
                proxy_route=proxy_route,
                cancel_check=cancel_check,
            )
        else:
            response = opener(request, timeout=timeout)
        stage = "read"
        with response:
            status = getattr(response, "status", None) or getattr(response, "code", None)
            raw = _read_limited(response, max_response_bytes)
        if len(raw) > max_response_bytes:
            raise ServiceHttpError("response_too_large", "服务响应超过大小限制")
        _check_cancel(cancel_check)
        stage = "decode"
        value = json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        failure = _http_error(exc)
        status = failure.status
        failure.diagnostic = {
            "service": service,
            "operation": operation,
            "route": _route_name(proxy_route),
            "stage": stage,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "status": status,
            "error_code": failure.code,
            "retryable": failure.retryable,
        }
        emit(failure.code, retryable=failure.retryable)
        raise failure from None
    except ServiceHttpError as exc:
        status = exc.status
        exc.diagnostic = {
            "service": service,
            "operation": operation,
            "route": _route_name(proxy_route),
            "stage": stage,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "status": status,
            "error_code": exc.code,
            "retryable": exc.retryable,
        }
        emit(exc.code, retryable=exc.retryable)
        raise
    except (URLError, TimeoutError, OSError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        code = "network_timeout" if (
            isinstance(reason, TimeoutError)
            or getattr(reason, "errno", None) == errno.ETIMEDOUT
            or "timed out" in str(reason).lower()
        ) else "network_error"
        failure = ServiceHttpError(code, "网络连接失败", retryable=True)
        failure.diagnostic = {
            "service": service,
            "operation": operation,
            "route": _route_name(proxy_route),
            "stage": stage,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "status": status,
            "error_code": code,
            "retryable": True,
        }
        emit(code, retryable=True)
        raise failure from None
    except (UnicodeError, json.JSONDecodeError):
        failure = ServiceHttpError("invalid_response", "服务返回的 JSON 无效")
        failure.diagnostic = {
            "service": service,
            "operation": operation,
            "route": _route_name(proxy_route),
            "stage": stage,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "status": status,
            "error_code": failure.code,
            "retryable": False,
        }
        emit(failure.code)
        raise failure from None
    emit(complete=True)
    return value
