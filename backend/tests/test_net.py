"""The way out to other companies' sites (app/net.py): straight from the server, and by Hong Kong for a site that can't
be reached from there (腾讯's careers site only stands in mainland China)."""
import httpx
import pytest

from app import net
from app.config import load_settings

PROXY = "http://192.0.2.7:8888"


@pytest.fixture(autouse=True)
def nothing_known():
    net._by_hong_kong.clear()
    yield
    net._by_hong_kong.clear()


def client(direct, relay, calls):
    """The board's client with stand-ins for the two ways out; `calls` gets (way, host, seconds to connect)."""
    def way(name, handler):
        def handle(request):
            calls.append((name, request.url.host, request.extensions["timeout"]["connect"]))
            return handler(request)
        return httpx.MockTransport(handle)

    transport = net.ByHongKong(PROXY)
    transport.direct, transport.relay = way("direct", direct), way("relay", relay)
    return httpx.Client(transport=transport, timeout=30)


def answers(request):
    return httpx.Response(200, text=f"{request.method} {request.url.path} {request.content.decode()}".strip())


def fails(error):
    def handle(request):
        raise error("timed out" if error is not httpx.ProxyError else "500 Unable to connect", request=request)
    return handle


def test_a_site_out_of_reach_is_read_by_hong_kong_and_goes_that_way_first_from_then_on():
    calls = []
    def only_abroad(request):
        return fails(httpx.ConnectTimeout)(request) if request.url.host.endswith(".cn") else answers(request)
    http = client(only_abroad, answers, calls)
    assert http.get("https://jobs.example.cn/list").text == "GET /list"
    assert http.post("https://jobs.example.cn/search", json={"page": 1}).text == 'POST /search {"page":1}'
    assert http.get("https://jobs.example.com/").status_code == 200
    soon = net.CONNECT_SECONDS
    assert calls == [("direct", "jobs.example.cn", soon), ("relay", "jobs.example.cn", 30),  # it isn't waited for long
                     ("relay", "jobs.example.cn", 30), ("direct", "jobs.example.com", soon)]


def test_when_neither_way_works_it_is_the_first_error_that_counts():
    calls = []
    http = client(fails(httpx.ConnectTimeout), fails(httpx.ProxyError), calls)
    for _ in range(2):  # and Hong Kong isn't taken for the better way
        with pytest.raises(httpx.ConnectTimeout, match="timed out"):
            http.get("https://jobs.example.cn/list")
    assert [way for way, *_ in calls] == ["direct", "relay"] * 2


def test_a_site_that_was_reached_takes_no_detour():
    calls = []
    refused = client(lambda request: httpx.Response(403), answers, calls)
    assert refused.get("https://jobs.example.com/").status_code == 403  # its answer, not a broken line
    slow = client(fails(httpx.ReadTimeout), answers, calls)
    with pytest.raises(httpx.ReadTimeout):
        slow.get("https://jobs.example.com/")
    assert [way for way, *_ in calls] == ["direct", "direct"]


def test_the_direct_way_is_tried_again_when_hong_kong_stops_working():
    calls = []
    net._by_hong_kong.add("jobs.example.cn")
    http = client(answers, fails(httpx.ReadTimeout), calls)
    assert http.get("https://jobs.example.cn/list").status_code == 200
    assert http.get("https://jobs.example.cn/list").status_code == 200
    assert [way for way, *_ in calls] == ["relay", "direct", "direct"]


@pytest.mark.parametrize("url", ["http://jobs.example.cn/", "https://jobs.example.cn:8443/", "https://10.0.0.8/",
                                 "https://[::1]/", "https://localhost/"])
def test_only_https_sites_with_a_public_name_go_by_hong_kong(url):
    calls = []
    with pytest.raises(httpx.ConnectTimeout):
        client(fails(httpx.ConnectTimeout), answers, calls).get(url)
    assert [way for way, *_ in calls] == ["direct"]


def test_the_proxy_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("HK_PROXY", raising=False)
    with net.web_client(load_settings()) as http:
        assert isinstance(http._transport, httpx.HTTPTransport)  # none set: straight out, as before
    for odd in ("192.0.2.7:8888", "http://user:secret@192.0.2.7:8888", "socks5://192.0.2.7:1080"):
        monkeypatch.setenv("HK_PROXY", odd)
        assert load_settings().hk_proxy is None
    monkeypatch.setenv("HK_PROXY", f" {PROXY} ")
    assert load_settings().hk_proxy == PROXY
    with net.web_client(load_settings()) as http:
        assert isinstance(http._transport, net.ByHongKong) and http.follow_redirects
