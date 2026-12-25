"""The way out to other companies' sites (app/net.py): domestic sources go by Hong Kong first, foreign sites go straight
from Singapore (with Hong Kong as a fallback for an unlisted HTTPS site that can't be reached from Singapore)."""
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


def test_a_domestic_host_goes_by_hong_kong_first_and_falls_back_to_direct_on_error():
    calls = []
    http = client(answers, answers, calls)
    assert http.get("https://jobs.bytedance.com/list").status_code == 200
    assert http.get("https://app.mokahr.com/apply/foo").status_code == 200
    assert http.get("https://foo.jobs.feishu.cn/api").status_code == 200
    assert calls == [("relay", "jobs.bytedance.com", 30), ("relay", "app.mokahr.com", 30),
                     ("relay", "foo.jobs.feishu.cn", 30)]

    fallback_calls = []
    fallback_http = client(answers, fails(httpx.ProxyError), fallback_calls)
    assert fallback_http.get("https://talent.alibaba.com/").status_code == 200
    assert [way for way, *_ in fallback_calls] == ["relay", "direct"]

    both_fail = []
    with pytest.raises(httpx.ProxyError, match="500 Unable to connect"):
        client(fails(httpx.ConnectTimeout), fails(httpx.ProxyError), both_fail).get("https://careers.tencent.com/")
    assert [way for way, *_ in both_fail] == ["relay", "direct"]


@pytest.mark.parametrize("host,expected", [
    ("maimai.cn", True),
    ("WWW.ZHIPIN.COM.", True),
    ("foo.jobs.feishu.cn", True),
    ("iqiyi.zhiye.com", True),
    ("app.mokahr.com", True),
    ("www.xiaohongshu.com", True),
    ("careers.tencent.com", True),
    ("talent.alibaba.com", True),
    ("jobs.bytedance.com", True),
    ("hr-jobs.sensetime.com", True),
    ("jobs.kunlun.com", True),
    ("www.linkedin.com", False),
    ("www.1point3acres.com", False),
    ("api.ashbyhq.com", False),
    ("api.x.com", False),
    ("notcn.example.com", False),
    ("fakezhipin.com", False),
])
def test_domestic_host_classification(host, expected):
    assert net.is_domestic_host(host) is expected


def test_a_site_out_of_reach_is_read_by_hong_kong_and_goes_that_way_first_from_then_on():
    calls = []
    def only_abroad(request):
        return fails(httpx.ConnectTimeout)(request) if request.url.host == "jobs.unlisted.example" else answers(request)
    http = client(only_abroad, answers, calls)
    assert http.get("https://jobs.unlisted.example/list").text == "GET /list"
    assert http.post("https://jobs.unlisted.example/search", json={"page": 1}).text == 'POST /search {"page":1}'
    assert http.get("https://jobs.example.com/").status_code == 200
    soon = net.CONNECT_SECONDS
    assert calls == [("direct", "jobs.unlisted.example", soon), ("relay", "jobs.unlisted.example", 30),
                     ("relay", "jobs.unlisted.example", 30), ("direct", "jobs.example.com", soon)]


def test_when_neither_way_works_it_is_the_first_error_that_counts():
    calls = []
    http = client(fails(httpx.ConnectTimeout), fails(httpx.ProxyError), calls)
    for _ in range(2):  # and Hong Kong isn't taken for the better way
        with pytest.raises(httpx.ConnectTimeout, match="timed out"):
            http.get("https://jobs.unlisted.example/list")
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
    net._by_hong_kong.add("jobs.unlisted.example")
    http = client(answers, fails(httpx.ReadTimeout), calls)
    assert http.get("https://jobs.unlisted.example/list").status_code == 200
    assert http.get("https://jobs.unlisted.example/list").status_code == 200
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
