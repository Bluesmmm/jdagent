"""What research.py asks. REVIEWS and JOB are asked in two ways: of the server's Claude Code, which searches the web
itself and names pages by their address (SEARCHES), or of GLM's model, given numbered pages a paid search brought
(GIVEN)."""

SITE = """下面是一家雇主在求职平台上的名称与已知信息。请写出它的官方网址与常用名称，系统核对后将从中读取图标与新闻。官网指介绍公司自身的网站，优先于它的产品、商城或招聘网站。{how}
名称：{name}
{known}
要求：只写您确定属于这家雇主的，不确定的填空字符串，不要编造。有多家同名公司时，以已知的岗位与地点为准。
只输出 JSON：{{"site": "官网首页的完整网址", "news": "官网新闻或博客栏目的完整网址", "names": ["其他常用名称，中文名与英文名都写，最多 4 个"], "linkedin": "领英公司页 linkedin.com/company/ 之后的部分", "github": "GitHub 组织名", "blind": "Blind 公司页 teamblind.com/company/ 之后的部分"}}"""
SITE_SEARCHES = "请用 WebSearch 搜索 1–3 次来确认。"

THEIRS = """求职平台上有一家雇主「{name}」{known}。下面是一个网站的首页，请判断它是不是这家雇主自己的官方网站（母公司或所属集团的官网也算；同名的其他公司、媒体、招聘平台不算）。
网址：{url}
首页自称：{title}
首页文字：{text}
只输出 JSON：{{"theirs": true 或 false}}"""

_WHICH_NEWS = "最能反映其近期动向的内容，最多 4 条：产品或技术发布、研究成果、融资与业绩、业务扩张或收缩、组织与人事调整、重要合作"
_NEWS_RULES = """- 越近的越好；同一件事只选一条。客户案例、使用教程、节日活动、公益捐赠与招聘宣传不选。没有合适的就返回空列表。
- text 用一句正式的中文书面语概括，50 字以内。只依据{given}，不补充其中没有的信息；产品名等专有名词保留原文。"""

MOVES = f"""下面是「{{name}}」在官方网站或领英主页上发布的内容，每条有编号、日期与标题。请为正在考虑加入这家公司的求职者挑出{_WHICH_NEWS}。
要求：
{_NEWS_RULES.format(given="给出的标题与摘要")}
只输出 JSON：{{{{"moves": [{{{{"n": 编号, "text": "……"}}}}]}}}}

{{items}}"""

MOVES_SEARCHES = f"""请用 WebSearch 搜索 1–3 次「{{name}}」近半年在官方网站（{{domain}} 及其子域名）或领英主页上发布的新闻，为正在考虑加入这家公司的求职者挑出{_WHICH_NEWS}。
要求：
- 只采用网址属于 {{domain}} 或 linkedin.com 上该公司主页的搜索结果；使用说明、技术文档与商城页面不是新闻。
- date 是文章发布的日期，须能从搜索结果中看出；看不出的不选。今天是 {{today}}。
{_NEWS_RULES.format(given="搜索结果")}
只输出 JSON：{{{{"moves": [{{{{"date": "2026-01-31", "text": "……", "url": "搜索结果中的网址"}}}}]}}}}"""

REVIEWS = """您是资深的职业顾问，正在为求职者了解「{name}」这家公司{known}。{how}
请整理两个方面：
- reputation 公司风评：员工对管理、团队氛围、成长空间、薪酬兑现与稳定性（裁员、组织调整）的评价。
- freedom 自由度：工作强度与加班、作息与考勤、弹性与远程办公、休假。
要求：
- 只使用{given}中的信息，不使用您自己的了解，也不推测。同名的其他公司、招聘广告、公司自己的宣传、内容农场拼凑的文章不作依据。
- 只写与该方面直接有关的内容；融资、产品、人事任命等新闻不属于评价。某一方面没有员工评价或可靠报道时，score 填 null，summary 填空字符串，points 返回空列表。
- 正反两面都写。不同地区或部门的情况不同时如实写明。今天是 {today}，三年以前的情况不采用。
- 每个要点 45 字以内；from 写明依据，填{cite}。最多 {points} 个，最有价值的在前。summary 用一两句话概括，60 字以内。
- score 是 0–100 的整数：90 以上非常好，75–89 良好，60–74 中等，60 以下偏低。材料不足以判断时填 null，不要给出中间分。
- 有员工社区的评分时，以它折算成百分制的分数为起点（4.1/5 记 82），公司风评看总体、文化与管理，自由度看工作与生活平衡；其他来源可上下调整，不超过 10 分。同一社区的近期评价已计入它的评分，不再重复加减。
- 用正式、客观的书面语：不用「卷」「躺平」等口语，不引用辱骂性的原话，不出现个人姓名。
只输出 JSON：{{"reputation": {{"score": 分数或 null, "summary": "……", "points": [{{"text": "……", "from": [{example}]}}]}}, "freedom": {{"score": 分数或 null, "summary": "……", "points": [{{"text": "……", "from": [{example}]}}]}}}}

{materials}"""
REVIEWS_SEARCHES = ("请用 WebSearch 搜索 2–4 次，关键词各不相同，例如：员工评价与工作氛围、加班与作息、裁员与组织调整{teams}。{language}"
                    "优先采用员工本人的评价（知乎、脉脉、牛客、看准、小红书、一亩三分地、Glassdoor、Blind、Reddit 等）和正规媒体的报道。")

WORDS = """求职平台上有下面这个岗位。请给出在招聘网站上搜索同类岗位时使用的词组，越能体现工作内容越好。
岗位：{title}
职位描述：{jd}
只输出 JSON：{{"zh": ["中文词组 2–4 个，每个 2–8 个字，如「大模型后训练」"], "en": ["英文词组 2–4 个，每个 1–3 个单词，如 machine learning"]}}"""

JOB = """您是熟悉薪酬与招聘的职业顾问。求职者正在查看下面的岗位，请完成{tasks}。

## 岗位
{title}
公司：{company}
地点：{city}
职位描述：
{jd}

{pay}{interview}只输出 JSON：{schema}"""

PAY = """## 可比岗位的薪资
该岗位没有公开薪资。下面是同一地区写明薪资的其他岗位。请挑出客观条件都相近、薪资可供参考的，最多 {n} 个，最可比的在前：工作内容高度相似，公司规模与性质相近，职级、经验与学历要求相当。同一家公司的同一岗位最有参考价值。
宁缺毋滥：内容不同的岗位不选；公司未注明的岗位无从比较公司规模，只有写明公司的可比岗位不足 3 个时才用来补足；没有真正可比的就返回空列表。
why 说明可比之处与差别（工作内容、公司规模、职级或经验），正式的书面语，40 字以内。
{rows}

"""
PAY_SEARCHES = """上面可比的岗位不足 3 个时，可再用 WebSearch 搜索 1–2 次写明薪资的同类岗位（同一地区，具体岗位的招聘页最好）。引用时填写 url（与搜索结果完全一致），并从搜索结果抄写 company、title、city 与 pay，不要改动数字。

"""
PAY_GIVEN = """下面的网页也可能写有同类岗位的薪资。引用时填写 page（网页编号），并从原文抄写 company、title、city 与 pay，不要改动数字；网页说的不是具体岗位或公司的薪资时不要引用。
{rows}

"""

_INTERVIEW = """请整理这家公司（优先同类岗位）的面试流程与考察重点：轮次与形式、常见问题方向、周期。只使用其中的信息；说的是其他公司，或没有可靠信息时，points 返回空列表。summary 用一句话概括，50 字以内；要点最多 {points} 个，每个 45 字以内，from 写明依据，填{cite}。用正式的书面语。
"""
INTERVIEW_SEARCHES = "## 面试\n请用 WebSearch 搜索 1–3 次「{name}」同类岗位的面经与面试流程。" + _INTERVIEW + "\n"
INTERVIEW_GIVEN = "## 面试\n下面是网页搜索的结果。" + _INTERVIEW + "{rows}\n\n"

ADDRESS = "搜索结果中的网址，须完全一致"
NUMBER = "材料的编号"
