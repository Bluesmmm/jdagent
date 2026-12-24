"""Places: where a job is, and where people want to work.

Every place has a Chinese label (what the board shows and what people pick), the country or region it belongs to, an
English name (for LinkedIn and web searches), and the ways it is written in job locations. A job is placed at the most
specific label its location names: the city when one is recognised, else the country. Someone who wants a country gets
every city in it; someone who wants a city gets only that city.

香港、澳门、台湾 are their own regions rather than part of 中国: visas and job markets differ.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    label: str
    country: str
    en: str
    patterns: tuple[str, ...]
    boss: str | None = None  # BOSS直聘 city code (mainland China)
    linkedin: str | None = None  # LinkedIn's location text, when "City, Country" isn't it
    iso2: str | None = None  # countries: ISO 3166 codes, for job sites that filter by country
    iso3: str | None = None

    @property
    def is_country(self) -> bool:
        return self.label == self.country


# (label, English, patterns, BOSS直聘 code)
_COUNTRIES = [
    ("中国", "China", [r"\bchina\b", r"\bprc\b", r"\bmainland\b", "中国", "中國", "国内", "大陆", "内地"], "100010000"),
    ("香港", "Hong Kong SAR", [r"\bhong\s*kong\b", r"\bhksar\b", r"\bhk\b", r"\bkowloon\b", "香港", "九龙", "九龍"], None),
    ("澳门", "Macau", [r"\bmaca[uo]\b", "澳门", "澳門"], None),
    ("台湾", "Taiwan", [r"\btaiwan\b", "台湾", "台灣", "臺灣"], None),
    ("新加坡", "Singapore", [r"\bsingapore\b", "新加坡", "星加坡"], None),
    ("日本", "Japan", [r"\bjapan\b", "日本"], None),
    ("韩国", "South Korea", [r"\bkorea\b", "韩国", "韓國", "한국", "대한민국"], None),
    ("马来西亚", "Malaysia", [r"\bmalaysia\b", "马来西亚", "馬來西亞", "大马"], None),
    ("泰国", "Thailand", [r"\bthailand\b", "泰国", "泰國"], None),
    ("越南", "Vietnam", [r"\bviet\s*nam\b", "越南"], None),
    ("印度尼西亚", "Indonesia", [r"\bindonesia\b", "印度尼西亚", "印尼"], None),
    ("菲律宾", "Philippines", [r"\bphilippines\b", "菲律宾", "菲律賓"], None),
    ("印度", "India", [r"\bindia\b", "印度"], None),
    ("阿联酋", "United Arab Emirates", [r"\buae\b", r"\bunited\s*arab\s*emirates\b", "阿联酋", "阿聯酋"], None),
    ("沙特阿拉伯", "Saudi Arabia", [r"\bsaudi\b", r"\bksa\b", "沙特"], None),
    ("卡塔尔", "Qatar", [r"\bqatar\b", "卡塔尔"], None),
    ("以色列", "Israel", [r"\bisrael\b", "以色列"], None),
    ("澳大利亚", "Australia", [r"\baustralia\b", "澳大利亚", "澳洲", "澳大利亞"], None),
    ("新西兰", "New Zealand", [r"\bnew\s*zealand\b", "新西兰", "紐西蘭", "新西蘭"], None),
    ("美国", "United States", [r"\bunited\s*states\b", r"\busa\b", r"(?<![a-z])u\.s\.(?:a\.)?", "美国", "美國",
                               r"\b(?:california|texas|florida|illinois|massachusetts|pennsylvania|arizona|colorado|"
                               r"oregon|ohio|michigan|minnesota|tennessee|nevada|utah|hawaii|new\s+jersey|"
                               r"north\s+carolina|connecticut|maryland)\b(?!\s+(?:ave|avenue|st|street|rd|road|blvd|drive|dr)\b)",
                               r",\s*(?:ca|ny|wa|tx|ma|il|nj|co|ga|nc|va|pa|or|az|mn|mi|fl|oh|ut|md|dc)\s*(?:,|$|\d)"], None),
    ("加拿大", "Canada", [r"\bcanada\b", "加拿大"], None),
    ("英国", "United Kingdom", [r"\bunited\s*kingdom\b", r"\buk\b", r"\bengland\b", r"\bscotland\b", "英国", "英國"], None),
    ("爱尔兰", "Ireland", [r"\bireland\b", "爱尔兰", "愛爾蘭"], None),
    ("法国", "France", [r"\bfrance\b", "法国", "法國"], None),
    ("德国", "Germany", [r"\bgermany\b", r"\bdeutschland\b", "德国", "德國"], None),
    ("荷兰", "Netherlands", [r"\bnetherlands\b", r"\bholland\b", "荷兰", "荷蘭"], None),
    ("瑞士", "Switzerland", [r"\bswitzerland\b", "瑞士"], None),
    ("瑞典", "Sweden", [r"\bsweden\b", "瑞典"], None),
    ("丹麦", "Denmark", [r"\bdenmark\b", "丹麦"], None),
    ("挪威", "Norway", [r"\bnorway\b", "挪威"], None),
    ("芬兰", "Finland", [r"\bfinland\b", "芬兰"], None),
    ("西班牙", "Spain", [r"\bspain\b", "西班牙"], None),
    ("意大利", "Italy", [r"\bitaly\b", "意大利"], None),
    ("波兰", "Poland", [r"\bpoland\b", "波兰"], None),
    ("比利时", "Belgium", [r"\bbelgium\b", "比利时"], None),
    ("奥地利", "Austria", [r"\baustria\b", "奥地利"], None),
    ("葡萄牙", "Portugal", [r"\bportugal\b", "葡萄牙"], None),
    ("卢森堡", "Luxembourg", [r"\bluxembourg\b", "卢森堡"], None),
    ("墨西哥", "Mexico", [r"\bmexico\b", "墨西哥"], None),
    ("巴西", "Brazil", [r"\bbrazil\b", r"\bbrasil\b", "巴西"], None),
]

# (label, country, English, patterns, BOSS直聘 code, LinkedIn text)
_CITIES = [
    # 中国
    ("北京", "中国", "Beijing", [r"\bbeijing\b", "北京"], "101010100", None),
    ("上海", "中国", "Shanghai", [r"\bshanghai\b", "上海"], "101020100", None),
    ("天津", "中国", "Tianjin", [r"\btianjin\b", "天津"], "101030100", None),
    ("重庆", "中国", "Chongqing", [r"\bchongqing\b", "重庆", "重慶"], "101040100", None),
    ("广州", "中国", "Guangzhou", [r"\bguangzhou\b", "广州", "廣州"], "101280100", None),
    ("深圳", "中国", "Shenzhen", [r"\bshenzhen\b", "深圳"], "101280600", None),
    ("杭州", "中国", "Hangzhou", [r"\bhangzhou\b", "杭州"], "101210100", None),
    ("南京", "中国", "Nanjing", [r"\bnanjing\b", "南京"], "101190100", None),
    ("苏州", "中国", "Suzhou", [r"\bsuzhou\b", "苏州", "蘇州"], "101190400", None),
    ("成都", "中国", "Chengdu", [r"\bchengdu\b", "成都"], "101270100", None),
    ("武汉", "中国", "Wuhan", [r"\bwuhan\b", "武汉", "武漢"], "101200100", None),
    ("西安", "中国", "Xi'an", [r"\bxi'?an\b", "西安"], "101110100", None),
    ("长沙", "中国", "Changsha", [r"\bchangsha\b", "长沙", "長沙"], "101250100", None),
    ("郑州", "中国", "Zhengzhou", [r"\bzhengzhou\b", "郑州", "鄭州"], "101180100", None),
    ("合肥", "中国", "Hefei", [r"\bhefei\b", "合肥"], "101220100", None),
    ("厦门", "中国", "Xiamen", [r"\bxiamen\b", "厦门", "廈門"], "101230200", None),
    ("福州", "中国", "Fuzhou", [r"\bfuzhou\b", "福州"], "101230100", None),
    ("青岛", "中国", "Qingdao", [r"\bqingdao\b", "青岛", "青島"], "101120200", None),
    ("济南", "中国", "Jinan", [r"\bjinan\b", "济南", "濟南"], "101120100", None),
    ("大连", "中国", "Dalian", [r"\bdalian\b", "大连", "大連"], "101070200", None),
    ("沈阳", "中国", "Shenyang", [r"\bshenyang\b", "沈阳", "瀋陽"], "101070100", None),
    ("宁波", "中国", "Ningbo", [r"\bningbo\b", "宁波", "寧波"], "101210400", None),
    ("无锡", "中国", "Wuxi", [r"\bwuxi\b", "无锡", "無錫"], "101190200", None),
    ("东莞", "中国", "Dongguan", [r"\bdongguan\b", "东莞", "東莞"], "101281600", None),
    ("佛山", "中国", "Foshan", [r"\bfoshan\b", "佛山"], "101280800", None),
    ("珠海", "中国", "Zhuhai", [r"\bzhuhai\b", "珠海"], "101280700", None),
    ("昆明", "中国", "Kunming", [r"\bkunming\b", "昆明"], "101290100", None),
    ("三亚", "中国", "Sanya", [r"\bsanya\b", "三亚", "三亞"], None, None),
    # 台湾
    ("台北", "台湾", "Taipei", [r"\btaipei\b", "台北", "臺北"], None, None),
    ("新竹", "台湾", "Hsinchu", [r"\bhsinchu\b", "新竹"], None, None),
    # 日本
    ("东京", "日本", "Tokyo", [r"\btokyo\b", "东京", "東京"], None, None),
    ("大阪", "日本", "Osaka", [r"\bosaka\b", "大阪"], None, None),
    ("京都", "日本", "Kyoto", [r"\bkyoto\b", "京都"], None, None),
    ("横滨", "日本", "Yokohama", [r"\byokohama\b", "横滨", "横浜", "橫濱"], None, None),
    ("名古屋", "日本", "Nagoya", [r"\bnagoya\b", "名古屋"], None, None),
    ("福冈", "日本", "Fukuoka", [r"\bfukuoka\b", "福冈", "福岡"], None, None),
    ("札幌", "日本", "Sapporo", [r"\bsapporo\b", "札幌"], None, None),
    # 韩国
    ("首尔", "韩国", "Seoul", [r"\bseoul\b", r"\bpangyo\b", r"\bseongnam\b", r"\bbundang\b", "首尔", "首爾", "서울", "판교"], None, None),
    ("釜山", "韩国", "Busan", [r"\bbusan\b", "釜山", "부산"], None, None),
    # 东南亚
    ("吉隆坡", "马来西亚", "Kuala Lumpur", [r"\bkuala\s*lumpur\b", r"\bpetaling\s*jaya\b", r"\bcyberjaya\b", r"\bselangor\b",
                                       "吉隆坡"], None, None),
    ("槟城", "马来西亚", "Penang", [r"\bpenang\b", "槟城", "檳城"], None, None),
    ("新山", "马来西亚", "Johor Bahru", [r"\bjohor\b", "新山"], None, None),
    ("曼谷", "泰国", "Bangkok", [r"\bbangkok\b", "曼谷"], None, None),
    ("胡志明市", "越南", "Ho Chi Minh City", [r"\bho\s*chi\s*minh\b", r"\bsaigon\b", r"\bhcmc\b", "胡志明"], None, None),
    ("河内", "越南", "Hanoi", [r"\bha\s*noi\b", "河内", "河內"], None, None),
    ("雅加达", "印度尼西亚", "Jakarta", [r"\bjakarta\b", "雅加达", "雅加達"], None, None),
    ("马尼拉", "菲律宾", "Manila", [r"\bmanila\b", r"\bmakati\b", r"\btaguig\b", "马尼拉"], None, None),
    # 南亚、中东
    ("班加罗尔", "印度", "Bengaluru", [r"\bbangalore\b", r"\bbengaluru\b", "班加罗尔"], None, None),
    ("海得拉巴", "印度", "Hyderabad", [r"\bhyderabad\b", "海得拉巴"], None, None),
    ("孟买", "印度", "Mumbai", [r"\bmumbai\b", "孟买"], None, None),
    ("新德里", "印度", "New Delhi", [r"\bdelhi\b", r"\bgurgaon\b", r"\bgurugram\b", r"\bnoida\b", "新德里"], None, None),
    ("浦那", "印度", "Pune", [r"\bpune\b", "浦那"], None, None),
    ("迪拜", "阿联酋", "Dubai", [r"\bdubai\b", "迪拜"], None, None),
    ("阿布扎比", "阿联酋", "Abu Dhabi", [r"\babu\s*dhabi\b", "阿布扎比"], None, None),
    ("利雅得", "沙特阿拉伯", "Riyadh", [r"\briyadh\b", "利雅得"], None, None),
    ("多哈", "卡塔尔", "Doha", [r"\bdoha\b", "多哈"], None, None),
    ("特拉维夫", "以色列", "Tel Aviv", [r"\btel\s*aviv\b", "特拉维夫"], None, None),
    # 澳洲、新西兰
    ("悉尼", "澳大利亚", "Sydney", [r"\bsydney\b", "悉尼"], None, None),
    ("墨尔本", "澳大利亚", "Melbourne", [r"\bmelbourne\b", "墨尔本", "墨爾本"], None, None),
    ("布里斯班", "澳大利亚", "Brisbane", [r"\bbrisbane\b", "布里斯班"], None, None),
    ("珀斯", "澳大利亚", "Perth", [r"\bperth,?\s*(?:wa|western\s*australia|australia)\b", "珀斯"], None, None),
    ("堪培拉", "澳大利亚", "Canberra", [r"\bcanberra\b", "堪培拉"], None, None),
    ("阿德莱德", "澳大利亚", "Adelaide", [r"\badelaide\b", "阿德莱德"], None, None),
    ("奥克兰", "新西兰", "Auckland", [r"\bauckland\b", "奥克兰"], None, None),
    ("惠灵顿", "新西兰", "Wellington", [r"\bwellington,?\s*(?:nz|new\s*zealand)\b", "惠灵顿"], None, None),
    ("基督城", "新西兰", "Christchurch", [r"\bchristchurch\b", "基督城"], None, None),
    # 北美
    ("旧金山湾区", "美国", "San Francisco Bay Area",
     [r"\bsan\s*francisco\b", r"\bbay\s*area\b", r"\bsilicon\s*valley\b", r"\bpalo\s*alto\b", r"\bmountain\s*view\b",
      r"\bsunnyvale\b", r"\bmenlo\s*park\b", r"\bsan\s*jose\b", r"\bsanta\s*clara\b", r"\bcupertino\b", r"\bredwood\s*city\b",
      r"\bsan\s*mateo\b", r"\bfoster\s*city\b", r"\boakland\b", r"\bberkeley\b", r"\bburlingame\b", r"\bemeryville\b",
      "旧金山", "舊金山", "湾区", "灣區", "硅谷", "矽谷"], None, "San Francisco Bay Area"),
    ("西雅图", "美国", "Seattle", [r"\bseattle\b", r"\bbellevue\b", r"\bredmond\b", r"\bkirkland\b", "西雅图", "西雅圖"], None, None),
    ("纽约", "美国", "New York", [r"\bnew\s*york\b", r"\bnyc\b", r"\bbrooklyn\b", r"\bmanhattan\b", "纽约", "紐約"], None,
     "New York City Metropolitan Area"),
    ("洛杉矶", "美国", "Los Angeles", [r"\blos\s*angeles\b", r"\bsanta\s*monica\b", r"\birvine\b", r"\bpasadena\b", "洛杉矶", "洛杉磯"],
     None, None),
    ("圣地亚哥", "美国", "San Diego", [r"\bsan\s*diego\b", "圣地亚哥"], None, None),
    ("波士顿", "美国", "Boston", [r"\bboston\b", r"\bcambridge,?\s*(?:ma|massachusetts)\b", "波士顿", "波士頓"], None, None),
    ("奥斯汀", "美国", "Austin", [r"\baustin\b", "奥斯汀"], None, None),
    ("芝加哥", "美国", "Chicago", [r"\bchicago\b", "芝加哥"], None, None),
    ("华盛顿", "美国", "Washington, D.C.", [r"\bwashington,?\s*d\.?\s*c\b", "华盛顿", "華盛頓"], None, None),
    ("多伦多", "加拿大", "Toronto", [r"\btoronto\b", "多伦多", "多倫多"], None, None),
    ("温哥华", "加拿大", "Vancouver", [r"\bvancouver\b", "温哥华", "溫哥華"], None, None),
    ("蒙特利尔", "加拿大", "Montreal", [r"\bmontr[eé]al\b", "蒙特利尔"], None, None),
    # 欧洲
    ("伦敦", "英国", "London", [r"\blondon\b", "伦敦", "倫敦"], None, None),
    ("剑桥", "英国", "Cambridge", [r"\bcambridge,?\s*(?:uk|england|united\s*kingdom)\b", "剑桥", "劍橋"], None, None),
    ("牛津", "英国", "Oxford", [r"\boxford,?\s*(?:uk|england|united\s*kingdom)\b", "牛津"], None, None),
    ("爱丁堡", "英国", "Edinburgh", [r"\bedinburgh\b", "爱丁堡"], None, None),
    ("曼彻斯特", "英国", "Manchester", [r"\bmanchester\b", "曼彻斯特"], None, None),
    ("都柏林", "爱尔兰", "Dublin", [r"\bdublin\b", "都柏林"], None, None),
    ("巴黎", "法国", "Paris", [r"\bparis\b", "巴黎"], None, None),
    ("柏林", "德国", "Berlin", [r"\bberlin\b", "柏林"], None, None),
    ("慕尼黑", "德国", "Munich", [r"\bmunich\b", r"\bm[uü]nchen\b", "慕尼黑"], None, None),
    ("法兰克福", "德国", "Frankfurt", [r"\bfrankfurt\b", "法兰克福"], None, None),
    ("汉堡", "德国", "Hamburg", [r"\bhamburg\b"], None, None),
    ("阿姆斯特丹", "荷兰", "Amsterdam", [r"\bamsterdam\b", "阿姆斯特丹"], None, None),
    ("苏黎世", "瑞士", "Zurich", [r"\bz[uü]rich\b", "苏黎世", "蘇黎世"], None, None),
    ("日内瓦", "瑞士", "Geneva", [r"\bgeneva\b", r"\bgen[eè]ve\b", "日内瓦"], None, None),
    ("斯德哥尔摩", "瑞典", "Stockholm", [r"\bstockholm\b", "斯德哥尔摩"], None, None),
    ("哥本哈根", "丹麦", "Copenhagen", [r"\bcopenhagen\b", "哥本哈根"], None, None),
    ("奥斯陆", "挪威", "Oslo", [r"\boslo\b", "奥斯陆"], None, None),
    ("赫尔辛基", "芬兰", "Helsinki", [r"\bhelsinki\b", "赫尔辛基"], None, None),
    ("巴塞罗那", "西班牙", "Barcelona", [r"\bbarcelona\b", "巴塞罗那"], None, None),
    ("马德里", "西班牙", "Madrid", [r"\bmadrid\b", "马德里"], None, None),
    ("米兰", "意大利", "Milan", [r"\bmilan\b", r"\bmilano\b", "米兰"], None, None),
    ("华沙", "波兰", "Warsaw", [r"\bwarsaw\b", r"\bwarszawa\b", "华沙"], None, None),
    ("布鲁塞尔", "比利时", "Brussels", [r"\bbrussels\b", r"\bbruxelles\b", "布鲁塞尔"], None, None),
    ("维也纳", "奥地利", "Vienna", [r"\bvienna\b", r"\bwien\b", "维也纳"], None, None),
    ("里斯本", "葡萄牙", "Lisbon", [r"\blisbon\b", r"\blisboa\b", "里斯本"], None, None),
    ("圣保罗", "巴西", "São Paulo", [r"\bs[aã]o\s*paulo\b", "圣保罗"], None, None),
]

_ISO = {"中国": "CN CHN", "香港": "HK HKG", "澳门": "MO MAC", "台湾": "TW TWN", "新加坡": "SG SGP", "日本": "JP JPN",
        "韩国": "KR KOR", "马来西亚": "MY MYS", "泰国": "TH THA", "越南": "VN VNM", "印度尼西亚": "ID IDN", "菲律宾": "PH PHL",
        "印度": "IN IND", "阿联酋": "AE ARE", "沙特阿拉伯": "SA SAU", "卡塔尔": "QA QAT", "以色列": "IL ISR", "澳大利亚": "AU AUS",
        "新西兰": "NZ NZL", "美国": "US USA", "加拿大": "CA CAN", "英国": "GB GBR", "爱尔兰": "IE IRL", "法国": "FR FRA",
        "德国": "DE DEU", "荷兰": "NL NLD", "瑞士": "CH CHE", "瑞典": "SE SWE", "丹麦": "DK DNK", "挪威": "NO NOR",
        "芬兰": "FI FIN", "西班牙": "ES ESP", "意大利": "IT ITA", "波兰": "PL POL", "比利时": "BE BEL", "奥地利": "AT AUT",
        "葡萄牙": "PT PRT", "卢森堡": "LU LUX", "墨西哥": "MX MEX", "巴西": "BR BRA"}
COUNTRIES: dict[str, Place] = {
    label: Place(label, label, en, tuple(patterns), boss, en, *_ISO[label].split()) for label, en, patterns, boss in _COUNTRIES
}
CITIES: dict[str, Place] = {}
for _label, _country, _en, _patterns, _boss, _linkedin in _CITIES:
    CITIES[_label] = Place(_label, _country, _en, tuple(_patterns), _boss,
                           _linkedin or f"{_en}, {COUNTRIES[_country].en.replace(' SAR', '')}")
PLACES: dict[str, Place] = {**COUNTRIES, **CITIES}

_CITY_RX = [(p, re.compile("|".join(p.patterns))) for p in CITIES.values()]
_COUNTRY_RX = [(p, re.compile("|".join(p.patterns))) for p in COUNTRIES.values()]
# Country codes count only in capitals ("Remote, US", "Saitama, JPN"): in lower case "us" and "can" are just words.
_CODES = {"US": "美国", "SGP": "新加坡", "JPN": "日本", "KOR": "韩国", "CHN": "中国", "HKG": "香港", "TWN": "台湾",
          "MYS": "马来西亚", "AUS": "澳大利亚", "NZL": "新西兰", "GBR": "英国", "DEU": "德国", "FRA": "法国", "IND": "印度",
          "IDN": "印度尼西亚", "THA": "泰国", "VNM": "越南", "PHL": "菲律宾", "ARE": "阿联酋", "CAN": "加拿大"}
_CODE_RX = re.compile(r"\b(" + "|".join(_CODES) + r")\b")


def _clean(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def mentions(text: str | None) -> list[Place]:
    """Every place a location names, in the order it names them: "Tokyo, Japan; Singapore" → 东京, 日本, 新加坡.
    At the same position the longer name wins (印度尼西亚, not 印度)."""
    if not text:
        return []
    low = _clean(text)
    found: list[tuple[int, int, Place]] = []
    for place, rx in (*_CITY_RX, *_COUNTRY_RX):
        for m in rx.finditer(low):
            found.append((m.start(), -(m.end() - m.start()), place))
    named = {p.country for _, _, p in found}
    for m in _CODE_RX.finditer(unicodedata.normalize("NFKC", text)):
        country = COUNTRIES[_CODES[m.group(1)]]
        if country.label not in named:
            found.append((m.start(), -len(m.group(1)), country))
            named.add(country.label)
    found.sort(key=lambda t: (t[0], t[1]))
    out: list[Place] = []
    taken_until = -1
    for start, neg_len, place in found:
        if start < taken_until:  # inside a longer name already counted
            continue
        taken_until = start - neg_len
        if place not in out:
            out.append(place)
    return out


def locate(text: str | None, wanted: set[str] | None = None) -> tuple[str | None, str | None]:
    """(the most specific place a location names, its country): ("东京", "日本") for "Tokyo, Japan", ("日本", "日本")
    for "Japan", (None, None) when nothing is recognised. A city wins over a country. With `wanted` (labels someone
    asked for), a location naming several places is placed at the first one that is wanted, as a city or by country."""
    found = mentions(text)
    if wanted:
        for p in found:
            if p.label in wanted or p.country in wanted:
                if p.is_country:  # a country named on its own: its first named city, if any, is more precise
                    city = next((c for c in found if not c.is_country and c.country == p.label), None)
                    return (city.label, city.country) if city else (p.label, p.country)
                return p.label, p.country
    city = next((p for p in found if not p.is_country), None)
    if city:
        return city.label, city.country
    return (found[0].label, found[0].country) if found else (None, None)


_ANYWHERE = re.compile(r"^\W*(?:(?:fully|100%)\s+)?(?:remote|anywhere|worldwide|global(?:ly)?|远程|全球|不限)"
                       r"(?:[\s/,&-]*(?:remote|worldwide|anywhere|global|friendly|eligible|first|ok|only|work|role|position|办公|工作|可))*\W*$", re.I)


def says_where(location: str | None) -> bool:
    """Whether a location names a place at all; not when nothing is written, or only that the job is remote."""
    text = (location or "").strip()
    return bool(text) and not _ANYWHERE.match(text)


def country_by_code(code: str | None) -> Place | None:
    """A country by its ISO code, two or three letters (SG, SGP); None for codes the board doesn't know."""
    code = (code or "").strip().upper()
    return next((c for c in COUNTRIES.values() if code and code in (c.iso2, c.iso3)), None)


def place_label(name: str | None) -> str | None:
    """The board's label for a place someone named: 东京 / Tokyo / 東京都 → 东京; Japan → 日本; 湾区 → 旧金山湾区."""
    name = (name or "").strip()
    if not name:
        return None
    if name in PLACES:
        return name
    for suffix in ("市", "都", "省", "特别行政区", "特別行政區"):
        if name.endswith(suffix) and name[: -len(suffix)] in PLACES:
            return name[: -len(suffix)]
    found = mentions(name)
    return found[0].label if found else None


def place(label: str | None) -> Place | None:
    return PLACES.get(label or "")


def country_of(label: str | None) -> str | None:
    p = place(label)
    return p.country if p else None


def all_labels() -> list[dict]:
    """Every place, countries first and each country's cities after it, for the board's region picker."""
    out = []
    for country in COUNTRIES.values():
        out.append({"label": country.label, "country": country.label, "en": country.en, "isCountry": True})
        out += [{"label": c.label, "country": c.country, "en": c.en, "isCountry": False}
                for c in CITIES.values() if c.country == country.label]
    return out


def region_match(regions: dict, city: str | None, country: str | None) -> bool | None:
    """How a job placed at (city, country) stands with someone's regions {label: wanted}: True when its city, or else
    its country, is wanted; False when it is turned off; None when neither is among them."""
    if city and city in regions:
        return bool(regions[city])
    if country and country in regions:
        return bool(regions[country])
    return None
