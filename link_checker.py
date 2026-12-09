"""Safe, bounded health checks for Telegram directory links.

Only Telegram public-link hosts are contacted. Redirects and non-public hosts are
not followed. A failed check is a signal for admin review, never an instruction
to remove or disable a resource.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlsplit

ALLOWED_HOSTS = {"t.me", "telegram.me", "www.telegram.me"}
TIMEOUT_SECONDS = 6


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_public_telegram_url(url: str) -> tuple[bool, str]:
    try:
        parsed = urlsplit(str(url).strip())
        if parsed.scheme not in {"https", "http"}:
            return False, "仅支持 http/https 链接"
        if parsed.username or parsed.password:
            return False, "不接受包含用户名或密码的链接"
        host = (parsed.hostname or "").lower().rstrip(".")
        if host not in ALLOWED_HOSTS:
            return False, "为避免访问非公开地址，目前只检查 Telegram 公共链接域名"
        if not parsed.path or parsed.path == "/":
            return False, "链接缺少 Telegram 群组或频道路径"
        try:
            addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                           type=socket.SOCK_STREAM)
        except OSError:
            return True, "DNS 暂时无法解析"
        for item in addresses:
            address = ipaddress.ip_address(item[4][0])
            if not address.is_global:
                return False, "目标地址不是公网地址，已阻止检查"
        return True, ""
    except Exception:
        return False, "链接格式无效"


def check_telegram_link(url: str) -> dict:
    valid, reason = validate_public_telegram_url(url)
    if not valid:
        return {"result": "blocked", "http_status": None, "error_summary": reason}
    parsed = urlsplit(str(url).strip())
    if reason:
        return {"result": "error", "http_status": None, "error_summary": reason}
    opener = build_opener(_NoRedirect())
    headers = {"User-Agent": "tg-index-bot-link-check/1.0", "Accept": "text/html,*/*"}
    for method in ("HEAD", "GET"):
        request = Request(str(url).strip(), headers=headers, method=method)
        if method == "GET":
            request.add_header("Range", "bytes=0-0")
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                status = int(response.status)
                return {
                    "result": "reachable" if 200 <= status < 400 else "unreachable",
                    "http_status": status,
                    "error_summary": "",
                }
        except HTTPError as exc:
            status = int(exc.code)
            if method == "HEAD" and status in {405, 501}:
                continue
            if 300 <= status < 400:
                return {"result": "blocked", "http_status": status,
                        "error_summary": "目标返回重定向；为安全起见未跟随"}
            return {"result": "unreachable", "http_status": status,
                    "error_summary": "HTTP 请求未成功"}
        except (URLError, TimeoutError, OSError) as exc:
            return {"result": "error", "http_status": None,
                    "error_summary": type(exc).__name__}
    return {"result": "unknown", "http_status": None,
            "error_summary": "目标不支持 HEAD 请求"}
