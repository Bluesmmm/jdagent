"""Reading a company's own site: which date goes with which article, and an icon fit to show."""
import io
from datetime import date

import httpx
import pytest
from PIL import Image

from app import company_site as cs

TODAY = date(2026, 12, 23)
INSIDE = cs._inside  # the tests' stand-in (conftest.py) asks nobody
BASE = "https://acme.example"


def page(html, url=f"{BASE}/news"):
    return cs.Page(html, url)


def told(html, **k):
    return [(a["date"], a["title"]) for a in cs.articles(page(html), TODAY, **k)]


def web(pages):
    """A site: {path or address: (content, type)}; anything else is 404."""
    def answer(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        found = pages.get(url) or pages.get(url.replace(BASE, ""))
        return httpx.Response(200, content=found[0], headers={"content-type": found[1]}) if found else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(answer))


def picture(size, color=(200, 60, 40, 255), kind="PNG", **k):
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    im.paste(color, (size // 4, size // 4, size * 3 // 4, size * 3 // 4))
    out = io.BytesIO()
    im.save(out, kind, **k)
    return out.getvalue()


@pytest.mark.parametrize("html", [
    # the date in the link, before it in the same item, and after it
    '<ul><li><a href="/a"><time datetime="2026-12-18T02:52:16Z">last week</time> We opened an office in Tokyo</a></li>'
    '<li><a href="/b"><span>Dec 1, 2026</span><h3>Our new model is out today</h3></a></li></ul>',
    '<ul><li><span>18 Dec 2026</span><a href="/a">We opened an office in Tokyo</a></li>'
    '<li><span>1 December 2026</span><a href="/b">Our new model is out today</a></li></ul>',
    '<div class="c"><a href="/a"><h3>We opened an office in Tokyo</h3></a><p>2026.12.18</p></div>'
    '<div class="c"><a href="/b"><h3>Our new model is out today</h3></a><p>2026/12/1</p></div>',
    # with a picture, a category and the author linked beside it
    '<div class="c"><a href="/a"><img alt=""></a><a href="/news/company">Company</a><a href="/a">We opened an office in Tokyo</a>'
    '<a href="/author/jo-doe">Jo Doe - President of Everything</a><span>December 18, 2026</span></div>'
    '<div class="c"><a href="/b"><img alt=""></a><a href="/news/company">Company</a><a href="/b">Our new model is out today</a>'
    '<a href="/author/jo-doe">Jo Doe - President of Everything</a><span>December 1, 2026</span></div>',
    # a list of dates and titles, side by side
    '<dl><dt>2026年12月18日<dd><a href="/a">We opened an office in Tokyo</a><dt>2026年12月1日<dd><a href="/b">Our new model is out today</a></dl>',
])
def test_each_article_gets_its_own_date(html):
    assert told(html) == [("2026-12-18", "We opened an office in Tokyo"), ("2026-12-01", "Our new model is out today")]


def test_a_date_in_the_sentence_is_not_when_it_was_published():
    assert told('<div><a href="/q">Results for the quarter ended September 30, 2026 announced</a><span>Nov 19, 2026</span></div>') == \
        [("2026-11-19", "Results for the quarter ended September 30, 2026 announced")]


def test_what_is_no_news_is_left_out():
    html = ("<div><a href='https://x.com/acme/status/1'>We said this on X just now</a><span>Dec 20, 2026</span></div>"
            "<div><a href='/privacy-policy'>Privacy policy of this website</a><span>Dec 20, 2026</span></div>"
            "<div><a href='/old'>A story from three years ago</a><span>Dec 20, 2023</span></div>"
            "<div><a href='/soon'>An event that is still to come</a><span>Mar 1, 2027</span></div>"
            "<div><a href='/undated'>A page that doesn't say when</a></div>")
    assert told(html) == []
    labelled = "".join(f"<li><a href='/n{i}'><span>2026-12-1{i}</span><span>プレスリリース</span><span>Acme がモデル {i} を公開しました</span></a></li>" for i in range(4))
    assert told(f"<ul>{labelled}</ul>")[0] == ("2026-12-13", "Acme がモデル 3 を公開しました")  # the label on every one says nothing


def test_news_is_read_from_a_feed_or_the_page_that_dates_most_of_it():
    rss = ("<rss><channel><item><title><![CDATA[Acme raises a round]]></title><link>https://acme.example/r</link>"
           "<pubDate>Thu, 17 Dec 2026 09:00:00 GMT</pubDate><description>&lt;p&gt;Money for research&lt;/p&gt;</description></item></channel></rss>")
    home = ('<title>Acme</title><link rel="alternate" type="application/rss+xml" href="/feed.xml"><a href="/news">News</a>')
    listed = "".join(f"<li><span>2026-12-{d}</span><a href='/n{d}'>Acme did thing number {d}</a></li>" for d in (10, 11, 12))
    http = web({"/": (home, "text/html"), "/feed.xml": (rss, "text/xml"), "/news": (f"<ul>{listed}</ul>", "text/html")})
    found = cs.updates(http, cs.home(http, BASE + "/"), today=TODAY)
    assert [f["title"] for f in found] == ["Acme did thing number 12", "Acme did thing number 11", "Acme did thing number 10"]
    only_feed = web({"/": (home, "text/html"), "/feed.xml": (rss, "text/xml")})
    assert cs.updates(only_feed, cs.home(only_feed, BASE + "/"), today=TODAY) == [
        {"title": "Acme raises a round", "url": "https://acme.example/r", "date": "2026-12-17", "about": "Money for research"}]
    # what an article is about comes from its own page, where the list doesn't say
    said = web({"/n1": ('<meta property="og:description" content="Acme opened its   Tokyo office with ten people.">', "text/html")})
    items = [{"title": "Hello Tokyo", "url": BASE + "/n1", "date": "2026-12-01", "about": ""}, {"title": "x", "url": BASE + "/n2", "date": "2026-11-01", "about": "known"}]
    assert [i["about"] for i in cs.describe(said, items)] == ["Acme opened its Tokyo office with ten people.", "known"]


def test_the_largest_icon_wins_and_becomes_a_png():
    html = ('<link rel="icon" href="/small.png" sizes="32x32"><link rel="apple-touch-icon" href="/touch.png">'
            '<link rel="manifest" href="/app.webmanifest">')
    http = web({"/": (html, "text/html"), "/small.png": (picture(32), "image/png"), "/touch.png": (picture(180), "image/png")})
    got = cs.icon(http, cs.home(http, BASE + "/"))
    assert got.size == 180 and got.kind == "image/png" and Image.open(io.BytesIO(got.data)).size == (128, 128)
    # nothing declared: the usual addresses; an .ico holds several sizes
    ico = web({"/": ("<title>Acme</title>", "text/html"), "/favicon.ico": (picture(64, kind="ICO", sizes=[(16, 16), (64, 64)]), "image/x-icon")})
    assert cs.icon(ico, cs.home(ico, BASE + "/")).size == 64


def test_a_picture_that_shows_nothing_or_does_more_than_draw_is_refused():
    empty, plain = io.BytesIO(), io.BytesIO()
    Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(empty, "PNG")
    Image.new("RGB", (64, 64), "white").save(plain, "PNG")
    assert cs.as_png(empty.getvalue()) is None and cs.as_png(plain.getvalue()) is None and cs.as_png(b"<html>not found</html>" * 9) is None
    good = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><path fill="#d97757" d="M0 0h9v9z"/></svg>'
    assert cs.safe_svg(good) == good
    for bad in (b'<svg><script>alert(1)</script></svg>', b'<svg onload="x()"></svg>', b'<svg><image href="https://evil.example/x.png"/></svg>',
                b'<svg><a href="javascript:x()"></a></svg>', b'<svg><foreignObject></foreignObject></svg>'):
        assert cs.safe_svg(bad) is None
    http = web({"/": ('<link rel="icon" type="image/svg+xml" href="/i.svg">', "text/html"), "/i.svg": (good, "image/svg+xml")})
    assert cs.icon(http, cs.home(http, BASE + "/")).kind == "image/svg+xml"


def test_a_github_avatar_must_be_the_companys_and_a_real_picture():
    def github(title, site, avatar):
        return web({"https://github.com/acme": (f'<title>{title} · GitHub</title><a itemprop="url" href="{site}">site</a>', "text/html"),
                    "https://github.com/acme.png?size=200": (avatar, "image/png")})
    its = lambda title, link: title == "Acme" or link == "https://acme.example"  # noqa: E731
    assert cs.github_icon(github("Acme", "", picture(200)), "acme", its).size == 200
    assert cs.github_icon(github("Someone else", "https://acme.example", picture(200)), "acme", its).size == 200
    assert cs.github_icon(github("Someone else", "https://else.example", picture(200)), "acme", its) is None
    drawn = Image.new("RGB", (420, 420), "#f0f0f0")  # GitHub's pattern for those without a picture
    drawn.paste("#8866cc", (70, 70, 210, 210))
    out = io.BytesIO()
    drawn.save(out, "PNG")
    assert cs.github_icon(github("Acme", "", out.getvalue()), "acme", its) is None
    assert cs.github_icon(web({}), "../etc", its) is None


def test_addresses():
    assert [cs.domain_of(u) for u in ("https://blog.example.co.jp/x", "https://www.a-star.edu.sg", "https://hud.ai", "https://a.b.example.com")] == \
        ["example.co.jp", "a-star.edu.sg", "hud.ai", "example.com"]
    home = cs.Page('<a href="/about">About</a><a href="/newsroom">Newsroom</a><a href="/newsroom/2026/a-long-story-about-it">Our long story about it all</a>'
                   '<a href="https://blog.acme.example/">Blog</a><a href="/careers/news">Careers news</a>', BASE + "/")
    assert set(cs.news_links(home)) == {"https://acme.example/newsroom", "https://blog.acme.example/"}


def test_nothing_is_read_from_the_servers_own_network(monkeypatch):
    where = {"intranet.example": "10.0.0.5", "meta.example": "100.100.100.200", "acme.example": "93.184.216.34", "loop.example": "127.0.0.1"}
    monkeypatch.setattr(cs.socket, "getaddrinfo", lambda host, port: [(None, None, None, "", (where.get(host, host), 0))])
    monkeypatch.setattr(cs, "_inside", INSIDE)
    INSIDE.cache_clear()
    assert [cs.readable(u) for u in ("https://acme.example/", "https://intranet.example/", "http://meta.example/", "http://loop.example:8080/",
                                     "http://127.0.0.1/", "http://web:8080/", "file:///etc/passwd", "", None)] == [True] + [False] * 8

    def sends_inside(request):
        assert request.url.host == "acme.example"  # never asked for the rest
        return httpx.Response(302, headers={"location": "http://intranet.example/secret"})

    assert cs.fetch(httpx.Client(transport=httpx.MockTransport(sends_inside)), "https://acme.example/") is None
    INSIDE.cache_clear()
