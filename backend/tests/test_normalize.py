from app.normalize import content_hash, dedupe_key, html_to_text, normalize_city


def test_html_to_text_handles_escaped_greenhouse_content():
    escaped = "&lt;p&gt;About the role&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Train models&lt;/li&gt;&lt;li&gt;Run evals&lt;/li&gt;&lt;/ul&gt;"
    assert html_to_text(escaped) == "About the role\n\n- Train models\n\n- Run evals"


def test_html_to_text_empty():
    assert html_to_text(None) == ""
    assert html_to_text("") == ""


def test_normalize_city_matches_target_cities():
    assert normalize_city("Singapore") == "新加坡"
    assert normalize_city("Hong Kong SAR") == "香港"
    assert normalize_city("Beijing, China") == "北京"
    assert normalize_city("北京市海淀区") == "北京"
    assert normalize_city("HK / Remote") == "香港"


def test_normalize_city_ignores_other_places_and_lookalikes():
    assert normalize_city("San Francisco, CA") is None
    assert normalize_city("HKUST collaboration, Shenzhen") is None
    assert normalize_city("Perth, Scotland") is None
    assert normalize_city("Wellington, Florida") is None
    assert normalize_city(None) is None


def test_normalize_city_covers_the_other_regions():
    assert normalize_city("Tokyo, Japan") == "日本"
    assert normalize_city("Minato-ku, 東京都") == "日本"
    assert normalize_city("Seoul, South Korea") == "韩国"
    assert normalize_city("판교, 서울") == "韩国"
    assert normalize_city("Kuala Lumpur") == "马来西亚"
    assert normalize_city("Sydney NSW, Australia") == "澳大利亚"
    assert normalize_city("Perth, WA") == "澳大利亚"
    assert normalize_city("Auckland") == "新西兰"
    assert normalize_city("Wellington, New Zealand") == "新西兰"


def test_normalize_city_picks_first_mentioned():
    assert normalize_city("San Francisco; Singapore; Hong Kong") == "新加坡"
    assert normalize_city("Tokyo; Singapore") == "日本"


def test_dedupe_key_ignores_case_and_punctuation():
    a = dedupe_key("Sea AI Lab", "Post-Training & RL Engineer (Reasoning)", "新加坡", "Singapore")
    b = dedupe_key("sea ai lab", "Post Training & RL Engineer Reasoning", "新加坡", "SG")
    assert a == b


def test_content_hash_changes_with_content():
    assert content_hash("a", "b") != content_hash("a", "c")
    assert content_hash("a", None) == content_hash("a", "")
