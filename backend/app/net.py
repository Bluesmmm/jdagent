"""Reading other companies' sites: their careers pages, and the pages that lead to them.

The server stands in Singapore. Domestic data sources (*.cn and known mainland China job/ATS domains) go through the
forward proxy in Hong Kong first (HK_PROXY; deploy/hk-relay/setup-proxy.sh), falling back to Singapore direct if the
relay fails. Foreign sites go straight out from Singapore; if an unlisted HTTPS site can't be connected to from here
at all (ConnectError / ConnectTimeout), Hong Kong is tried once and remembered for this process. A site that answers,
even to refuse, was reached and stays on its route.
"""
from __future__ import annotations

import ipaddress

import httpx

from .config import Settings

CONNECT_SECONDS = 5  # for a site to pick up from here, before Hong Kong is tried; the ones in reach take well under one
# Mainland China job/ATS domains outside *.cn (which is matched directly). Suffix-matched as exact host or subdomain.
DOMESTIC_DOMAINS = (
    "zhipin.com",
    "xiaohongshu.com",
    "mokahr.com",
    "zhiye.com",
    "careers.tencent.com",
    "talent.alibaba.com",
    "jobs.bytedance.com",
    "hr-jobs.sensetime.com",
    "jobs.kunlun.com",
    "lagou.com",
    "liepin.com",
    "51job.com",
    "zhaopin.com",
    "nowcoder.com",
)
_by_hong_kong: set[str] = set()  # unlisted sites that only Hong Kong reached


def is_domestic_host(host: str) -> bool:
    """True for mainland China data sources routed through the Hong Kong relay first."""
    name = host.lower().rstrip(".")
    if not name:
        return False
    if name.endswith(".cn"):
        return True
    return any(name == domain or name.endswith("." + domain) for domain in DOMESTIC_DOMAINS)


class ByHongKong(httpx.BaseTransport):
    def __init__(self, proxy: str):
        self.direct: httpx.BaseTransport = httpx.HTTPTransport()
        self.relay: httpx.BaseTransport = httpx.HTTPTransport(proxy=proxy)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host.lower().rstrip(".")
        if not _may_detour(request.url):
            return self._straight(request)
        if is_domestic_host(host):
            try:
                return self.relay.handle_request(request)
            except httpx.TransportError as exc:  # relay down or unreachable: fall back to Singapore direct once
                error = exc
            try:
                return self._straight(request)
            except httpx.TransportError:
                raise error from None
        if host in _by_hong_kong:
            try:
                return self.relay.handle_request(request)
            except httpx.TransportError as exc:  # the proxy is away, or the site is: from here once more
                error = exc
            _by_hong_kong.discard(host)
            try:
                return self._straight(request)
            except httpx.TransportError:
                raise error from None
        try:
            return self._straight(request)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            error = exc
        try:
            response = self.relay.handle_request(request)
        except httpx.TransportError:
            raise error from None
        _by_hong_kong.add(host)
        return response

    def _straight(self, request: httpx.Request) -> httpx.Response:
        given = request.extensions.get("timeout") or {}
        request.extensions["timeout"] = {**given, "connect": min(given.get("connect") or CONNECT_SECONDS, CONNECT_SECONDS)}
        try:
            return self.direct.handle_request(request)
        finally:
            request.extensions["timeout"] = given

    def close(self) -> None:
        self.direct.close()
        self.relay.close()


def _may_detour(url: httpx.URL) -> bool:
    """The proxy only opens connections to port 443, and only sites with a public name are its business."""
    if url.scheme != "https" or url.port not in (None, 443) or "." not in url.host:
        return False
    try:
        ipaddress.ip_address(url.host)
        return False
    except ValueError:
        return True


def web_client(settings: Settings) -> httpx.Client:
    return httpx.Client(timeout=settings.http_timeout, follow_redirects=True,
                        headers={"User-Agent": "job-board-collector/0.1"},
                        transport=ByHongKong(settings.hk_proxy) if settings.hk_proxy else None)
