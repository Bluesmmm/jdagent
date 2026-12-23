import base64

import pytest

TEST_COOKIE_KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def no_server_browser(monkeypatch):
    """Tests never reach a real browser: point at a closed local port so every check fails at once. Saved logins are
    sealed with a test key."""
    monkeypatch.setenv("BROWSER_CDP", "127.0.0.1:9")
    monkeypatch.setenv("COOKIE_KEY", TEST_COOKIE_KEY)


@pytest.fixture(autouse=True)
def no_name_lookups(monkeypatch):
    """Tests ask no name server whether a made-up address leads into the server's own network."""
    monkeypatch.setattr("app.company_site._inside", lambda host: "." not in host)


@pytest.fixture(autouse=True)
def no_claude_code(monkeypatch):
    """Tests ask no Claude Code to search the web: unless a test answers for it, it isn't there."""
    def away(prompt):
        raise FileNotFoundError
    monkeypatch.setattr("app.websearch._bridge", away)
    monkeypatch.setattr("app.websearch._away_until", 0.0)


# The places the recorded collector fixtures were made for (the first account's regions). Production code sets the
# wanted places itself (a collection: everyone's regions; a discovery check: one account's).
TEST_REGIONS = ["北京", "香港", "新加坡", "日本", "韩国", "马来西亚", "澳大利亚", "新西兰"]


@pytest.fixture(autouse=True)
def wanted_places_for_fixtures():
    from app.normalize import regions_wanted

    with regions_wanted(TEST_REGIONS):
        yield
