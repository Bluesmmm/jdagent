"""Reading other companies' sites: their careers pages, and the pages that lead to them.

The server stands in Singapore, and its address can't reach mainland China, where some employers keep their careers
site (腾讯). A site that can't be reached from here is read through the forward proxy in Hong Kong instead (HK_PROXY;
deploy/hk-relay/setup-proxy.sh), and goes that way first from then on, while this process runs. Only a connection that
can't be made takes the detour: a site that answers, even to refuse, was reached.
"""
from __future__ import annotations

import ipaddress

import httpx

from .config import Settings

CONNECT_SECONDS = 5  # for a site to pick up from here, before Hong Kong is tried; the ones in reach take well under one
_by_hong_kong: set[str] = set()  # the sites only Hong Kong reached


class ByHongKong(httpx.BaseTransport):
    def __init__(self, proxy: str):
        self.direct: httpx.BaseTransport = httpx.HTTPTransport()
        self.relay: httpx.BaseTransport = httpx.HTTPTransport(proxy=proxy)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if not _may_detour(request.url):
            return self._straight(request)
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
