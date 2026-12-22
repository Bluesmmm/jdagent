"""Masking personal details in uploaded resumes: what goes, and what has to stay for the resume to be useful."""
from app import redact

CN = """# 张晓明
手机：138 1234 5678 | 邮箱：xiaoming.zhang@example.com | 微信：zxm_2024
现居住地：北京市海淀区中关村大街 27 号 1102 室
出生年月：1995.06  性别：男  民族：汉  政治面貌：中共党员
身份证号：110105199506151234

教育经历
2014.09-2018.06 清华大学 计算机科学 本科
工作经历
2018.07-至今 字节跳动 算法工程师，年薪 60-80 万，带 5 人小组
论文
Xiaoming Zhang, Wei Li. Scaling RLHF. NeurIPS 2023.
X. Zhang, et al. Reward models. ICML 2024.
GitHub: https://github.com/zxm-rl  个人主页：zxm.github.io
"""

EN = """John A. Smith
+65 9123 4567 · john.smith@gmail.com · linkedin.com/in/johnsmith · Singapore
Address: Blk 123 Ang Mo Kio Ave 3, #05-67, Singapore 560123
NRIC: S1234567D   Date of Birth: 12 March 1990
EXPERIENCE
Senior Software Engineer, Grab (2019–2024): built pricing systems; Company Name: Grab Holdings
Project Name: Surge pricing v2. Salary expectation: S$12k/month. Phone interviews welcome.
"""


def test_a_chinese_resume_keeps_its_experience_and_loses_the_person():
    masked, counts, values = redact.mask(CN)
    for gone in ("张晓明", "138 1234 5678", "xiaoming.zhang@example.com", "zxm_2024", "中关村大街", "1995.06",
                 "中共党员", "110105199506151234", "Xiaoming Zhang", "X. Zhang", "github.com/zxm-rl", "zxm.github.io"):
        assert gone not in masked, gone
    for kept in ("清华大学 计算机科学 本科", "字节跳动 算法工程师，年薪 60-80 万，带 5 人小组", "Wei Li. Scaling RLHF",
                 "教育经历", "论文"):
        assert kept in masked, kept
    assert masked.startswith("# 【姓名】\n手机：【电话】 | 邮箱：【邮箱】 | 微信：【社交账号】")
    assert "性别：【已隐去】" in masked and "身份证号：【证件号】" in masked
    assert counts == {"姓名": 3, "电话": 1, "邮箱": 1, "社交账号": 1, "住址": 1, "出生日期": 1, "个人情况": 3,
                      "证件号": 1, "个人主页": 2}
    assert ("姓名", "张晓明") in values and ("电话", "138 1234 5678") in values


def test_an_english_resume_keeps_company_and_project_names():
    masked, counts, _ = redact.mask(EN)
    for gone in ("John A. Smith", "9123 4567", "john.smith@gmail.com", "linkedin.com/in/johnsmith", "Ang Mo Kio",
                 "S1234567D", "12 March 1990"):
        assert gone not in masked, gone
    for kept in ("Senior Software Engineer, Grab (2019–2024)", "Company Name: Grab Holdings", "Project Name: Surge pricing v2",
                 "S$12k/month", "Phone interviews welcome.", "Singapore"):
        assert kept in masked, kept
    assert counts["证件号"] == 1 and counts["住址"] == 1 and counts["电话"] == 1


def test_names_with_a_middle_dot_and_headings_that_look_like_names():
    masked, counts, _ = redact.mask("阿依古丽·买买提 | 13900001111\n现居住地：上海\n求职意向：产品经理\n")
    assert masked.startswith("【姓名】 | 【电话】") and "买买提" not in masked
    assert "现居住地：上海" in masked  # a city alone is not an address
    plain = "个人简历\n求职意向：数据分析师\n教育背景：复旦大学 2016-2020\n技能：SQL Python Tableau\n"
    assert redact.mask(plain) == (plain, {}, [])


def test_a_name_is_found_in_its_pinyin_spellings():
    forms = redact.name_variants("张晓明")
    for form in ("Xiaoming Zhang", "Zhang Xiaoming", "Zhang, Xiaoming", "Xiao-Ming Zhang", "X. Zhang"):
        assert form in forms, form
    assert "Xiaofan Zeng" in redact.name_variants("曾小凡")  # 曾 as a surname is zeng, not ceng
    assert redact.detect_names("单田芳\n电话 13800000000") == ["单田芳"]


def test_masking_twice_changes_nothing_and_known_values_are_found_again():
    once, _, values = redact.mask(CN)
    assert redact.mask(once)[0] == once
    # A reader may space a number differently; a value found before still matches.
    again, counts, _ = redact.mask("Call 138-1234-5678 or 13812345678", known=[("电话", "138 1234 5678")])
    assert "1234" not in again and counts == {"电话": 2}
    assert redact.merge_counts({"电话": 1}, {"电话": 2, "照片": 1}) == {"电话": 3, "照片": 1}
