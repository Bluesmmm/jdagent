"""Personal details out of what people upload, before it is kept or handed to the assistant.

Rules find what has a shape (phone numbers, emails, ID numbers, links to personal profiles) and what has a label
(姓名：…, 住址：…, 出生日期：…, 微信：…). The name is also taken from the top of a resume, and then masked
everywhere it appears, in Chinese and in pinyin, so a publication list doesn't give it away. What the rules miss, a
model pass looks for afterwards, on text that is already masked (see reader.py).

Masks are typed placeholders such as 【电话】, so whoever reads the text still knows what was there.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

KINDS = ["姓名", "电话", "邮箱", "证件号", "住址", "出生日期", "年龄", "社交账号", "个人主页", "个人情况", "照片"]


def placeholder(kind: str) -> str:
    return "【已隐去】" if kind == "个人情况" else f"【{kind}】"


PLACEHOLDER_RE = re.compile(r"【(?:%s|已隐去)】" % "|".join(KINDS))


@dataclass(frozen=True)
class Found:
    kind: str
    start: int
    end: int


# ---------- shapes ----------
EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
CN_MOBILE = re.compile(r"(?<![\d+])(?:(?:\+|00)?86[\s-]?)?1[3-9]\d(?:[\s-]?\d{4}){2}(?!\d)")
INTL_PHONE = re.compile(r"(?<![\w+])(?:\+|00)[1-9]\d{0,2}[\s.-]?(?:\(\d{1,4}\)[\s.-]?)?\d{1,5}(?:[\s.-]?\d{2,5}){1,4}(?!\d)")
CN_LANDLINE = re.compile(r"(?<![\d-])0\d{2,3}[\s-]\d{7,8}(?![\d-])")
CN_ID = re.compile(r"(?<![\dA-Za-z])[1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])")
SG_NRIC = re.compile(r"(?<![A-Za-z0-9])[STFGM]\d{7}[A-Z](?![A-Za-z0-9])")
HKID = re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,2}\d{6}\s?[(（][0-9A][)）]")
PROFILE_URL = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:[\w-]+\.)?(?:linkedin\.(?:com|cn)/in|github\.com|gitee\.com|gitlab\.com|zhihu\.com/people"
    r"|weibo\.com|x\.com|twitter\.com|instagram\.com|facebook\.com|xiaohongshu\.com/user/profile|douyin\.com/user"
    r"|space\.bilibili\.com|t\.me|medium\.com)/[^\s)\]】>，,；;。]+", re.I)
GITHUB_IO = re.compile(r"(?<![\w.-])(?:https?://)?[\w-]+\.github\.io(?:/[^\s)\]】>，,；;。]*)?", re.I)

# ---------- labels ----------
_BEFORE = r"(?:^|(?<=[\s|｜•·,，;；/(（\[【:：]))"
PHONE_LABEL = (r"(?:手机号码|手机号|手机|电话号码|联系电话|电话|移动电话|联系方式|Mobile(?:\s*Phone)?|Cell(?:\s*Phone)?|Phone"
               r"|Tel(?:ephone)?|H/?P|Contact(?:\s*No\.?)?|WhatsApp)")
LABELED_PHONE = re.compile(_BEFORE + PHONE_LABEL + r"\s*(?:[:：]\s*|\s+)(?P<v>\+?[\d(][\d\s().-]{6,}\d)", re.I | re.M)
LABELED_ID = re.compile(
    _BEFORE + r"(?:身份证(?:号码|号)?|证件号(?:码)?|护照(?:号码|号)?|Passport(?:\s*(?:No\.?|Number))?|NRIC|FIN|IC\s*No\.?"
    r"|ID\s*(?:No\.?|Number))\s*(?:[:：]\s*|\s+)(?P<v>[A-Za-z0-9][A-Za-z0-9()（）-]{5,19})", re.I | re.M)

FIELDS = {  # kind -> (Chinese labels, English labels)
    "姓名": ("姓\\s*名|名字", "Full\\s*Name|Name"),
    "住址": ("家庭住址|现住址|现居住地|居住地址|居住地|通讯地址|联系地址|住址|地址", "Home\\s*Address|Address"),
    "出生日期": ("出生日期|出生年月日|出生年月|生日", "Date\\s*of\\s*Birth|Birth\\s*Date|DOB|Birthday"),
    "年龄": ("年龄", "Age"),
    "社交账号": ("微信号|微信|QQ号|QQ|钉钉|飞书", "WeChat(?:\\s*ID)?|WhatsApp|Telegram|Line\\s*ID|Skype"),
    "个人主页": ("个人主页|个人网站|主页|博客|作品集", "Homepage|Home\\s*Page|Website|Blog|Portfolio"),
    "个人情况": ("性别|民族|政治面貌|婚姻状况|婚育状况|婚育|婚姻|婚否|籍贯|户籍|户口所在地|户口|健康状况|身体状况|宗教信仰|宗教|身高|体重",
             "Gender|Sex|Ethnicity|Marital\\s*Status|Religion|Health|Height|Weight"),
}
_ALL_LABELS = "|".join(f"{zh}|{en}" for zh, en in FIELDS.values()) + "|" + PHONE_LABEL + "|邮箱|Email|E-mail"
# A value ends at the end of its cell, or where the next label starts, known or not ("…1994 Nationality: Indian").
_NEXT_LABEL = r"[ \t　]+(?:[A-Z][A-Za-z]+(?:[ \t][A-Za-z]+){0,2}|[一-鿿]{2,6})\s*[:：]"
_VALUE = (r"(?P<v>[^\n|｜\t;；]+?)(?=[ \t　]*$|\s{2,}|[|｜\t;；]|[,，、]\s*(?:%s)\s*[:：]|\s+(?:%s)\s*[:：]|%s)"
          % (_ALL_LABELS, _ALL_LABELS, _NEXT_LABEL))
FIELD_RES = []
for _kind, (_zh, _en) in FIELDS.items():
    FIELD_RES.append((_kind, re.compile(_BEFORE + rf"(?:{_zh})(?:\s*[:：]\s*|[ \t　]+)" + _VALUE, re.M)))
    # "Company Name:", "Project Name:" are not the person's name; other labels may follow anything ("…priyaraman Address:").
    _not_after_word = r"(?<![A-Za-z][ \t])" if _kind == "姓名" else ""
    FIELD_RES.append((_kind, re.compile(_BEFORE + _not_after_word + rf"(?:{_en})\s*[:：]\s*" + _VALUE, re.M | re.I)))

ADDRESS_MARKS = re.compile(r"\d|路|街|道|巷|弄|号|室|栋|幢|楼|单元|小区|村|苑|园|大厦|公寓|Road|Rd\b|Street|St\b|Ave|Avenue|Blk|Block|Lane|#", re.I)

# ---------- the name ----------
SURNAMES = set(
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范"
    "金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤常温康施文牛樊葛邢安齐易乔伍庞颜倪"
    "庄聂章鲁岳翟殷詹申欧耿关兰焦俞左柳甘祝包宁尚符舒阮柯纪梅童凌毕单季裴霍涂成苗谷盛曲翁冉骆蓝路游辛靳管柴蒙鲍华喻祁蒲房"
    "滕屈饶解牟艾尤阳时穆农司卓古吉缪简车项连芦麦褚娄窦戚岑景党宫费卜冷晏席卫米柏宗瞿桂全佟应臧闵苟邬边卞姬师和仇栾隋商刁"
    "沙荣巫寇桑郎甄丛仲虞敖巩明佘池查麻苑迟邝官封谈匡鞠惠荆乐冀郁胥南班储原栗燕楚鄢劳谌奚皮粟冼蔺楼盘满闻位厉伊仝区郜海阚"
    "花权强帅屠豆朴盖练廉禹井祖漆巴丰支卿国狄平计索宣晋相初门云容敬来扈晁芮都普阙浦戈伏鹿薄邸雍辜羊阿乌母裘亓修邰赫杭况那"
    "宿鲜印逯隆茹诸战慕危玉银亢嵇公哈湛宾戎勾茅利於呼居揭干但尉冶斯元束檀衣信展阴昝智幸奉植衡富尧闭由岑")
COMPOUND_SURNAMES = ["欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙", "宇文", "司徒", "夏侯",
                     "轩辕", "令狐", "钟离", "闾丘", "端木", "西门", "南宫", "独孤", "百里", "呼延", "万俟", "澹台", "公冶",
                     "太史", "申屠", "濮阳", "东郭", "赫连"]
SURNAME_PINYIN = {"单": ["shan"], "解": ["xie"], "曾": ["zeng"], "区": ["ou"], "仇": ["qiu"], "查": ["zha"], "盖": ["ge"],
                  "乐": ["yue", "le"], "朴": ["piao", "park"], "尉": ["yu", "wei"], "缪": ["miao"], "覃": ["qin"], "翟": ["zhai"],
                  "沈": ["shen"], "宿": ["su"], "华": ["hua"], "任": ["ren"], "纪": ["ji"], "那": ["na"], "牟": ["mou"],
                  "柏": ["bai"], "薄": ["bo"], "卜": ["bu"], "吕": ["lv", "lu", "lyu", "lue"], "万俟": ["moqi"], "长孙": ["zhangsun"],
                  "尉迟": ["yuchi"], "曲": ["qu"], "员": ["yun"], "繁": ["po"], "种": ["chong"], "郇": ["huan"], "冼": ["xian"]}
NOT_NAMES = set("简历 个人简历 求职简历 个人履历 履历 简历表 个人资料 个人信息 基本信息 联系方式 求职意向 教育背景 教育经历 工作经历 "
                "工作经验 实习经历 项目经历 项目经验 专业技能 技能 技能特长 自我评价 个人评价 荣誉奖项 获奖情况 论文 发表论文 科研经历 "
                "个人总结 证书 语言能力 兴趣爱好".split())
NOT_NAME_ENDINGS = ("经历", "技能", "简历", "意向", "信息", "评价", "背景", "总结", "大学", "学院", "公司", "集团", "科技", "研究院",
                    "工程师", "设计师", "分析师", "架构师", "程序员", "经理", "总监", "主管", "专员", "助理", "顾问", "实习生", "研究员",
                    "博士", "硕士", "本科", "学士", "教授", "讲师", "老师", "教师", "律师", "医生", "护士", "会计", "方向", "岗位")
EN_NOT_NAME_WORDS = set("""resume curriculum vitae cv profile summary education experience work skills projects publications contact
    objective about me personal information details engineer developer scientist researcher manager designer analyst intern
    student senior junior lead staff principal software data machine learning research product director consultant
    teacher doctor nurse lawyer accountant professional technical page career history references languages awards
    certifications interests honors""".split())
CJK_NAME = re.compile(r"^[一-鿿]{2,4}$|^[一-鿿]{1,6}[·•][一-鿿]{1,8}$")
LATIN_NAME = re.compile(r"^(?:[A-Z][a-z'’-]+|[A-Z]{2,})(?:\s+(?:[A-Z][a-z'’-]+|[A-Z]{2,}|[A-Z]\.)){1,3}$")


def _is_cjk_name(s: str) -> bool:
    if not CJK_NAME.match(s) or s in NOT_NAMES or s.endswith(NOT_NAME_ENDINGS):
        return False
    return s[0] in SURNAMES or s[:2] in COMPOUND_SURNAMES or "·" in s or "•" in s


def _is_latin_name(s: str) -> bool:
    if not LATIN_NAME.match(s):
        return False
    words = [w.strip(".").lower() for w in s.split()]
    return not any(w in EN_NOT_NAME_WORDS for w in words)


def _clean_line(line: str) -> str:
    line = re.sub(r"^\s*(?:#{1,6}\s*|[*_>\-•·]+\s*)", "", line)
    return re.sub(r"[*_`]+", "", line).strip()


def _name_parts(segment: str) -> list[str]:
    """The name or names in one piece of a line: 张三, Zhang San, 张三 Zhang San, 张三（Zhang San）."""
    segment = segment.strip(" \t　:：")
    if _is_cjk_name(segment) or _is_latin_name(segment):
        return [segment]
    m = re.match(r"^([一-鿿·•]{2,9})\s*[(（]?\s*([A-Za-z][A-Za-z .'’-]{2,40}?)\s*[)）]?$", segment)
    if m and _is_cjk_name(m.group(1)) and _is_latin_name(m.group(2).strip()):
        return [m.group(1), m.group(2).strip()]
    m = re.match(r"^([A-Za-z][A-Za-z .'’-]{2,40}?)\s*[(（]?\s*([一-鿿·•]{2,9})\s*[)）]?$", segment)
    if m and _is_latin_name(m.group(1).strip()) and _is_cjk_name(m.group(2)):
        return [m.group(2), m.group(1).strip()]
    return []


def detect_names(text: str) -> list[str]:
    """The person's name, from 姓名：… labels or from the first lines of a resume."""
    names: list[str] = []
    for kind, rx in FIELD_RES:
        if kind != "姓名":
            continue
        for m in rx.finditer(text[:4000]):
            for part in _name_parts(re.split(r"[,，、/]", m.group("v"))[0]):
                if part not in names:
                    names.append(part)
    seen = 0
    for raw in text.splitlines():
        line = _clean_line(raw)
        if not line:
            continue
        seen += 1
        if seen > 6:
            break
        first = re.split(r"\s*[|｜/]\s*|\s+[•·]\s+|\s{2,}|\t", line)[0]
        parts = _name_parts(first) or _name_parts(line)
        if parts:
            for part in parts:
                if part not in names:
                    names.append(part)
            break
    return names[:4]


def _split_surname(name: str) -> tuple[str, str]:
    if name[:2] in COMPOUND_SURNAMES:
        return name[:2], name[2:]
    return name[0], name[1:]


def _readings(hanzi: str, limit: int = 2) -> list[str]:
    try:
        from pypinyin import Style, pinyin
    except ImportError:  # the masking still works on the Chinese name itself
        return []
    out: list[str] = []
    for reading in pinyin(hanzi, style=Style.NORMAL, heteronym=True)[0][:limit]:
        if reading.isascii() and reading.isalpha() and reading not in out:
            out.append(reading)
    return out


def _latin_forms(first: str, last: str) -> set[str]:
    f, l = first.capitalize(), last.capitalize()
    forms = {f"{f} {l}", f"{l} {f}", f"{l}, {f}", f"{f}{l}", f"{l}{f}"}
    if len(first) > 1:
        forms |= {f"{f[0]}. {l}", f"{l}, {f[0]}.", f"{l} {f[0]}."}
    return forms


def name_variants(name: str) -> list[str]:
    """Spellings of a name to mask: the name itself, and for a Chinese name its pinyin forms."""
    name = name.strip()
    out = {name}
    if re.fullmatch(r"[一-鿿]{2,4}", name):
        surname, given = _split_surname(name)
        last_options = SURNAME_PINYIN.get(surname) or ["".join(_readings(c, 1)[:1] or [""]) for c in surname]
        last_options = [x for x in ({"".join(last_options)} if len(surname) > 1 and surname not in SURNAME_PINYIN else set(last_options)) if x]
        syllables = [_readings(c) for c in given]
        if all(syllables):
            combos = [[]]
            for options in syllables:
                combos = [c + [o] for c in combos for o in options][:8]
            for last in last_options:
                for combo in combos:
                    joined = "".join(combo)
                    out |= _latin_forms(joined, last)
                    if len(combo) > 1:
                        out |= {f"{'-'.join(s.capitalize() for s in combo)} {last.capitalize()}",
                                f"{last.capitalize()} {'-'.join(s.capitalize() for s in combo)}",
                                f"{' '.join(s.capitalize() for s in combo)} {last.capitalize()}",
                                f"{last.capitalize()} {' '.join(s.capitalize() for s in combo)}",
                                f"{''.join(s[0].upper() for s in combo)} {last.capitalize()}",
                                f"{'.'.join(s[0].upper() for s in combo)}. {last.capitalize()}"}
    elif re.fullmatch(r"[A-Za-z][A-Za-z .'’-]+", name):
        words = name.split()
        if len(words) >= 2:
            out |= _latin_forms(words[0], words[-1])
    return sorted((v for v in out if len(v.replace(" ", "")) >= 2), key=len, reverse=True)


def _value_regex(value: str) -> re.Pattern:
    """Find a known value again, whatever spaces or case a reader put in it."""
    parts = [re.escape(ch) for ch in value if not ch.isspace()]
    body = r"\s*".join(parts)
    if value[:1].isascii() and value[:1].isalnum():
        body = r"(?<![A-Za-z0-9])" + body
    if value[-1:].isascii() and value[-1:].isalnum():
        body += r"(?![A-Za-z0-9])"
    return re.compile(body, re.I)


# ---------- finding and masking ----------
def _digits(s: str) -> int:
    return sum(ch.isdigit() for ch in s)


def find(text: str, names: list[str] | None = None, known: list[tuple[str, str]] | None = None) -> list[Found]:
    """Everything to mask in `text`. `names` are masked in all their spellings; `known` are (kind, value) pairs found
    earlier (in a PDF's own text, say) that must not come back through a reader."""
    found: list[Found] = []

    def add(kind: str, start: int, end: int) -> None:
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if end > start and not PLACEHOLDER_RE.fullmatch(text[start:end]):
            found.append(Found(kind, start, end))

    for m in EMAIL.finditer(text):
        add("邮箱", m.start(), m.end())
    for rx in (CN_MOBILE, CN_LANDLINE):
        for m in rx.finditer(text):
            add("电话", m.start(), m.end())
    for m in INTL_PHONE.finditer(text):
        if _digits(m.group()) >= 9:
            add("电话", m.start(), m.end())
    for m in LABELED_PHONE.finditer(text):
        if 7 <= _digits(m.group("v")) <= 15:
            add("电话", m.start("v"), m.end("v"))
    for rx in (CN_ID, SG_NRIC, HKID):
        for m in rx.finditer(text):
            add("证件号", m.start(), m.end())
    for m in LABELED_ID.finditer(text):
        if _digits(m.group("v")) >= 4:
            add("证件号", m.start("v"), m.end("v"))
    for rx in (PROFILE_URL, GITHUB_IO):
        for m in rx.finditer(text):
            add("个人主页", m.start(), m.end())

    for kind, rx in FIELD_RES:
        for m in rx.finditer(text):
            value, start = m.group("v"), m.start("v")
            if PLACEHOLDER_RE.fullmatch(value.strip()):
                continue
            if kind == "姓名":
                continue  # masked below in all its spellings
            if kind in ("出生日期", "年龄"):
                cut = re.split(r"[,，；;]", value)[0]
                if _digits(cut):
                    add(kind, start, start + len(cut))
            elif kind == "社交账号":
                tok = re.match(r"\s*([A-Za-z0-9_.@+-]{3,40})", value)
                if tok:
                    add(kind, start + tok.start(1), start + tok.end(1))
            elif kind == "个人主页":
                tok = re.match(r"\s*(\S+\.\S+)", value)
                if tok:
                    add(kind, start + tok.start(1), start + tok.end(1))
            elif kind == "个人情况":
                cut = re.split(r"[,，；;]", value)[0]
                if len(cut.strip()) <= 20:
                    add(kind, start, start + len(cut))
            elif kind == "住址":
                if len(value) <= 120 and (len(value.strip()) > 8 or ADDRESS_MARKS.search(value)):
                    add(kind, start, start + len(value))

    for name in names or []:
        for variant in name_variants(name):
            for m in _value_regex(variant).finditer(text):
                add("姓名", m.start(), m.end())
    for kind, value in known or []:
        if len(value.strip()) >= 2:
            for m in _value_regex(value).finditer(text):
                add(kind, m.start(), m.end())
    return _merge(found)


def _merge(found: list[Found]) -> list[Found]:
    """Overlapping finds become one; the longer (or first-found) one names the kind."""
    out: list[Found] = []
    for f in sorted(found, key=lambda f: (f.start, -(f.end - f.start))):
        if out and f.start < out[-1].end:
            last = out[-1]
            if f.end > last.end:
                out[-1] = Found(last.kind, last.start, f.end)
            continue
        out.append(f)
    return out


def apply(text: str, found: list[Found]) -> str:
    parts, pos = [], 0
    for f in sorted(found, key=lambda f: f.start):
        parts.append(text[pos:f.start])
        parts.append(placeholder(f.kind))
        pos = f.end
    parts.append(text[pos:])
    return "".join(parts)


def mask(text: str, names: list[str] | None = None, known: list[tuple[str, str]] | None = None
         ) -> tuple[str, dict[str, int], list[tuple[str, str]]]:
    """(masked text, how many of each kind, the (kind, value) pairs that were masked)."""
    names = list(dict.fromkeys([*(names or []), *detect_names(text)]))
    found = find(text, names=names, known=known)
    counts: dict[str, int] = {}
    for f in found:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    values = list(dict.fromkeys((f.kind, text[f.start:f.end]) for f in found))
    values += [("姓名", n) for n in names if ("姓名", n) not in values]
    return apply(text, found), counts, values


def merge_counts(*counts: dict[str, int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in counts:
        for k, v in c.items():
            out[k] = out.get(k, 0) + v
    return {k: out[k] for k in KINDS if out.get(k)}
