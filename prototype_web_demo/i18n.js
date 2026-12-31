/* Client-side bilingual (zh-CN / en) layer.
 * Translates UI chrome, status labels, dynamic templates, and API error details
 * without mutating backend enum keys, user input, resumes, JDs, or model prose.
 */
(() => {
  const STORE_KEY = "jdagent-lang";
  const ATTRS = ["placeholder", "title", "aria-label", "alt", "data-tip", "data-label"];
  const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "TEXTAREA", "PRE", "CODE"]);
  const CJK_RE = /[\u4e00-\u9fff]/;
  const NEEDS_TR_RE = /[\u4e00-\u9fff]|^\s*：/;

  const MONTHS_EN = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
  ];

  // Exact UI string dictionary (zh-CN -> English).
  const EXACT = {
    // Brand & navigation
    "您的专属求职助手": "Your Job Search Assistant",
    "登录 · 您的专属求职助手": "Sign In · Your Job Search Assistant",
    "欢迎使用您的专属求职助手": "Welcome to your job search assistant",
    "岗位": "Jobs",
    "数据源": "Sources",
    "设置": "Settings",
    "平台": "Platform",
    "页面": "Pages",
    "日报": "Digest",
    "求职日报": "Daily Digest",
    "查看求职日报": "View daily digest",
    "添加": "Add",
    "添加岗位": "Add job",
    "当前时间": "Current time",
    "切换到浅色": "Switch to light mode",
    "切换到深色": "Switch to dark mode",
    "概览": "Overview",
    "看板": "Board",
    "看板与今日推荐": "Board & Today's Picks",
    "看板岗位": "Board jobs",
    "管理": "Manage",

    // Common actions
    "保存": "Save",
    "保存中…": "Saving…",
    "保存修改": "Save changes",
    "保存并进入": "Save & enter",
    "保存配置": "Save settings",
    "保存平台配置": "Save platform settings",
    "确认": "Confirm",
    "确认修改": "Apply changes",
    "确认开启": "Enable",
    "确认关闭": "Disable",
    "确认清空": "Clear all",
    "确认并上传": "Confirm & upload",
    "确认并选择文件": "Confirm & choose file",
    "确认并开始匹配": "Confirm & start matching",
    "更新设置": "Update settings",
    "处理中…": "Processing…",
    "取消": "Cancel",
    "关闭": "Close",
    "关闭（Esc）": "Close (Esc)",
    "收起": "Collapse",
    "收起（Esc）": "Collapse (Esc)",
    "删除": "Delete",
    "确定删除": "Confirm delete",
    "移除": "Remove",
    "确定移除": "Confirm removal",
    "编辑": "Edit",
    "修改": "Edit",
    "调整": "Adjust",
    "重试": "Retry",
    "撤销": "Undo",
    "跳过": "Skip",
    "完成": "Done",
    "开始": "Start",
    "开始使用": "Get started",
    "上一步": "Back",
    "下一步": "Next",
    "上一条": "Previous",
    "下一条": "Next",
    "发送": "Send",
    "回复": "Reply",
    "复制": "Copy",
    "已复制邮件": "Email copied",
    "忽略": "Dismiss",
    "采纳": "Accept",
    "纳入": "Include",
    "排除": "Exclude",
    "恢复": "Restore",
    "启用": "Enable",
    "停用": "Disable",
    "停止": "Stop",
    "通过": "Approve",
    "绑定": "Link",
    "更换": "Change",
    "解绑": "Unlink",
    "确定解绑": "Confirm unlink",
    "立即抓取": "Fetch now",
    "立即检索": "Search now",
    "立即折叠": "Collapse now",
    "立即登录": "Sign in",
    "前往登录": "Go to sign in",
    "前往处理": "Review",
    "稍后处理": "Later",
    "暂不修改": "Keep for now",
    "暂不登录": "Not now",
    "重新打开": "Reopen",
    "重新查看": "Replay tour",
    "重新定制": "Customize again",
    "重新发送": "Resend",
    "重新获取": "Try again",
    "获取推荐": "Get picks",
    "换一批": "Next batch",
    "清除筛选": "Clear filters",
    "查看全文": "Read full",
    "查看完整分析": "View full analysis",
    "查看记录": "View history",
    "查看该岗位": "View job",
    "查看示例": "Example",
    "查看": "View",
    "关注": "Follow",
    "已关注": "Following",
    "翻译": "Translate",
    "显示原文": "Show original",
    "显示译文": "Show translation",
    "重算总分": "Recalculate",
    "触发重新打分": "Re-score jobs",
    "标记为已处理": "Mark resolved",
    "配置": "Configure",
    "新增数据源": "New source",
    "添加数据源": "Add source",
    "添加公司": "Add company",
    "添加方向": "Add direction",
    "添加类型": "Add type",
    "添加城市或国家": "Add city / country",
    "添加关键词或公司": "Add keyword or company",
    "展开城市和国家列表": "Show cities and countries",
    "选择文件": "Choose file",
    "上传文件": "Upload file",
    "上传简历": "Upload resume",
    "上传文件（PDF、Word、图片）": "Upload file (PDF, Word, image)",
    "搜索": "Search",
    "搜索岗位": "Search jobs",
    "筛选": "Filters",
    "排序": "Sort",
    "刷新": "Refresh",
    "退出登录": "Sign out",
    "保留原设置": "Keep current",
    "设为不限": "Set to any",
    "清除当前薪资": "Clear current salary",
    "X 原帖": "X post",
    "招聘页面": "Careers page",

    // Segmented controls, filters, verdicts, weights
    "全部": "All",
    "全部地区": "All locations",
    "全部来源": "All sources",
    "精选": "Featured",
    "已收藏": "Saved",
    "已隐藏": "Hidden",
    "已收录": "Tracked",
    "新发现": "Discovered",
    "新发现公司": "New companies",
    "仅显示新发现公司": "Discovered only",
    "新岗位": "New",
    "条件": "Fit",
    "地区": "Location",
    "来源": "Source",
    "岗位来源": "Source",
    "类型": "Type",
    "规模": "Size",
    "方向": "Track",
    "职级": "Level",
    "城市": "City",
    "国家/地区": "Country / region",
    "省": "Province",
    "市": "City",
    "地": "Area",
    "按匹配度": "Best match",
    "按时间": "Newest",
    "最匹配": "Best match",
    "主投": "Priority",
    "可试": "Worth Trying",
    "不考虑": "Pass",
    "优先": "Prefer",
    "可接受": "Acceptable",
    "次要": "Low",
    "正常": "Normal",
    "偏低": "Low",
    "良好": "Good",
    "中等": "Moderate",
    "中等及以上": "Moderate+",
    "仅限良好": "Good only",
    "工作强度较大": "High intensity",
    "自由": "WLB",
    "自由度": "WLB",
    "自由度 待核实": "WLB TBD",
    "自由度不低于 60 分": "WLB ≥ 60",
    "自由度不低于 75 分": "WLB ≥ 75",
    "自由度最低分（0–100）": "Minimum WLB score (0–100)",
    "不限": "Any",
    "不限工签": "Any visa",
    "支持": "Yes",
    "支持工签": "Sponsors visa",
    "需要": "Required",
    "不需要": "Not required",
    "需提供工签": "Visa required",
    "需要提供工签": "Visa required",
    "是否提供工签": "Visa sponsorship",
    "工签": "Visa",
    "学历": "Degree",
    "技能": "Skill",
    "语言": "Language",
    "中文": "Chinese",
    "英文": "English",
    "外文": "Foreign language",
    "中文原文": "Original Chinese",
    "中文简历": "Chinese resume",
    "英文简历": "English resume",
    "高度匹配": "Strong Match",
    "过滤猎头": "Filter agencies",
    "不过滤猎头": "Include agencies",
    "过滤第三方猎头与中介": "Filter third-party recruiters & agencies",
    "猎头": "Recruiter",
    "中介": "Agency",
    "外包": "Outsourcing",
    "薪资": "Salary",
    "薪资不限": "Any salary",
    "最低薪资不限": "No minimum salary",
    "薪资未公开": "Salary undisclosed",
    "薪资单位": "Salary unit",
    "万": "10k",
    "万人民币": "10k CNY",
    "万元/年": "10k CNY/yr",
    "约": "Est.",
    "约合人民币": "Est. CNY",
    "/年": "/yr",
    "条": "items",
    "人": "users",
    "自动": "Auto",
    "自动识别": "Auto-detect",
    "待核实": "TBD",
    "规模待核实": "Size TBD",
    "时间未知": "Date unknown",
    "未知公司": "Unknown company",
    "公司未注明": "Company not listed",
    "未注明": "Not listed",
    "未填写": "Not set",
    "未设置": "Not set",
    "未修改": "Unchanged",
    "未连接": "Disconnected",
    "已连接": "Connected",
    "未配置": "Not configured",
    "已配置": "Configured",
    "未配置完整": "Incomplete",
    "未配置链接": "No URL configured",
    "待处理": "Pending",
    "待审核": "Pending review",
    "待您处理": "Action needed",
    "待确认": "To confirm",
    "待确认建议": "Pending suggestions",
    "待验证": "Verification required",
    "需完成安全验证": "Verification required",
    "需登录": "Sign-in required",
    "需重新登录": "Re-auth required",
    "已处理": "Resolved",
    "异常": "Error",
    "检索异常": "Search error",
    "检索中": "Searching",
    "检索失败": "Search failed",
    "抓取失败": "Fetch failed",
    "准备中": "Preparing",
    "正在准备": "Preparing",
    "正在加载": "Loading",
    "正在加载…": "Loading…",
    "正在回答": "Responding",
    "正在查阅": "Researching",
    "正在归纳原因": "Summarizing reasons",
    "正在翻译为中文": "Translating to Chinese",
    "正在读取职位描述": "Loading job description",
    "正在检索 X 帖子": "Searching X posts",
    "正在分析公司名单": "Analyzing company list",
    "正在解析您的简历": "Parsing your resume",
    "正在评分，约需 10 秒…": "Scoring (~10s)…",
    "正在识别并评分，约需 20 秒…": "Extracting & scoring (~20s)…",
    "已中止": "Stopped",
    "已译为中文": "Translated to Chinese",
    "已完成处理": "Done",
    "已启用来源": "Sources enabled",
    "各来源运行正常": "All sources healthy",
    "全部更新成功": "All updated",
    "部分更新失败": "Some updates failed",
    "尚未抓取": "Not fetched yet",
    "尚未更新": "Not updated yet",
    "尚未检索": "Not searched yet",
    "尚未登录": "Not signed in",
    "已登录": "Signed in",
    "登录待确认": "Sign-in pending",
    "最近检索": "Last checked",
    "最近登录": "Last sign-in",
    "近 7 天新增": "New (7d)",
    "近 14 天": "Last 14 days",
    "近 14 天暂无费用": "No usage cost in the last 14 days",
    "今日": "Today",
    "今日新增": "New today",
    "今日活跃": "Active today",
    "今日费用": "Cost today",
    "今日推荐": "Today's Picks",
    "今日首选": "Top Pick Today",
    "今日概况": "Today's Summary",
    "今日收到的消息": "Messages today",
    "刚刚": "Just now",
    "2 小时前": "2 hours ago",
    "每 3 小时": "Every 3 hours",
    "每日 9:30、15:30": "Daily at 09:30, 15:30",
    "每日自动": "Daily auto",
    "均已收录": "All tracked",
    "解析完成": "Parsed",
    "暂无": "None",
    "暂无数据": "No data",
    "暂无全文": "No full text",
    "暂无记录": "No records",
    "暂无采集记录": "No fetch history",
    "暂无岗位": "No jobs",
    "暂无匹配岗位": "No matching jobs",
    "暂无收藏岗位": "No saved jobs yet",
    "暂无隐藏岗位": "No hidden jobs",
    "暂无新增": "Nothing new",
    "暂无新岗位": "No new jobs",
    "暂无检索内容": "No search items",
    "暂无图标": "No icon",
    "暂无用户反馈": "No user feedback yet",
    "暂无符合条件的岗位": "No jobs match these filters",
    "暂无公司官网记录": "No company careers pages yet",
    "暂无公开薪资数据": "No public salary data",
    "暂无原始职位描述。": "No original job description available.",
    "暂无可靠的公开面试信息。": "No reliable public interview info available.",
    "暂无职位解读。": "No role summary available yet.",
    "公司官网与领英近期暂无可供参考的动态。": "No recent public updates from the company site or LinkedIn.",
    "公开评价较少": "Limited reviews",
    "公开评价较少，暂不足以判断。": "Limited public reviews — not enough to evaluate yet.",
    "近期暂无动态": "No recent updates",
    "暂未查阅该公司的公开评价。": "Public reviews have not been checked yet.",
    "暂未查阅该公司的近期动态。": "Recent company news has not been checked yet.",
    "暂未查阅该公司的面试信息。": "Interview info has not been checked yet.",
    "暂未设置检索关键词": "No search keywords configured",
    "正在加载公司列表…": "Loading companies…",
    "正在加载平台数据…": "Loading platform data…",
    "正在加载平台配置…": "Loading platform settings…",
    "正在加载配置…": "Loading settings…",
    "加载超时，暂未获取到推荐结果，请稍后重试": "Request timed out while loading recommendations. Please retry.",
    "网络异常，暂无法获取推荐状态，请稍后重试": "Network error while checking recommendation status. Please retry.",
    "网络连接失败，请稍后重试": "Network connection failed. Please retry.",
    "系统繁忙，请稍后重试": "Server busy. Please try again later.",
    "查询失败，请稍后重试": "Lookup failed. Please try again later.",
    "获取失败，请稍后重试": "Failed to load. Please try again later.",
    "提交失败，请稍后重试": "Submission failed. Please try again later.",
    "发送失败，请稍后重试": "Failed to send. Please try again later.",
    "保存失败": "Save failed",
    "保存失败，请稍后重试": "Save failed. Please try again later.",
    "保存公司失败": "Failed to save company",
    "保存平台配置失败": "Failed to save platform settings",
    "设置保存失败，请稍后重试": "Failed to save settings. Please try again later.",
    "加载公司列表失败": "Failed to load companies",
    "加载平台配置失败": "Failed to load platform settings",
    "加载配置失败": "Failed to load settings",
    "加载职位描述失败，请重试": "Failed to load job description. Please retry.",
    "删除失败": "Delete failed",
    "启用失败，请稍后重试": "Failed to enable. Please try again later.",
    "导入失败，请稍后重试": "Import failed. Please try again later.",
    "添加失败，请稍后重试": "Failed to add. Please try again later.",
    "操作失败": "Action failed",
    "清空失败": "Failed to clear",
    "处理冲突失败": "Failed to resolve conflict",
    "更新记忆设置失败": "Failed to update memory setting",
    "翻译失败": "Translation failed",
    "翻译超时，请点击重试": "Translation timed out. Click Retry.",
    "写入飞书失败，请稍后重试": "Failed to write to Feishu. Please try again later.",
    "加载更早记录失败": "Failed to load earlier records",
    "已显示全部记录": "All entries loaded",
    "平台数据加载失败": "Failed to load platform data",
    "浏览器不支持自动复制，请手动复制": "Clipboard unavailable. Please copy manually.",

    // Months & weekdays
    "一月": "Jan", "二月": "Feb", "三月": "Mar", "四月": "Apr",
    "五月": "May", "六月": "Jun", "七月": "Jul", "八月": "Aug",
    "九月": "Sep", "十月": "Oct", "十一月": "Nov", "十二月": "Dec",
    "周一": "Mon", "周二": "Tue", "周三": "Wed", "周四": "Thu",
    "周五": "Fri", "周六": "Sat", "周日": "Sun",

    // Locations (countries/cities in enums & dropdowns)
    "北京": "Beijing",
    "上海": "Shanghai",
    "深圳": "Shenzhen",
    "杭州": "Hangzhou",
    "广州": "Guangzhou",
    "中国": "China",
    "香港": "Hong Kong",
    "新加坡": "Singapore",
    "日本": "Japan",
    "韩国": "South Korea",
    "马来西亚": "Malaysia",
    "澳大利亚": "Australia",
    "新西兰": "New Zealand",
    "美国": "United States",
    "英国": "United Kingdom",
    "欧洲": "Europe",
    "远程": "Remote",

    // Sources & company types & directions
    "官网": "Careers",
    "公司官网": "Company Careers",
    "官网直采": "Careers Direct",
    "BOSS 直聘": "BOSS Zhipin",
    "BOSS直聘": "BOSS Zhipin",
    "脉脉": "Maimai",
    "脉": "Mai",
    "红": "XHS",
    "小红书": "Xiaohongshu",
    "一亩三分地": "1point3acres",
    "领英": "LinkedIn",
    "X 直招": "X Direct",
    "X 团队直招": "X Team Direct",
    "团队直招": "Team Direct",
    "团队/HR直招": "Team / HR",
    "行业汇总": "Industry",
    "行业汇总博主": "Industry Curators",
    "活跃招聘的团队负责人 / Staff": "Hiring Leads / Staff",
    "招聘专员": "Recruiter",
    "X 招聘专员": "X Recruiters",
    "手动添加": "Manual",
    "招聘站": "Job boards",
    "地区招聘站": "Regional boards",
    "网页抓取": "Web scrape",
    "网页抓取（HTML / JSON-LD）": "Web scrape (HTML / JSON-LD)",
    "RSS / Atom 订阅": "RSS / Atom feed",
    "JSON 接口": "JSON API",
    "模型公司": "AI lab",
    "大厂研究院": "Tech Research Labs",
    "AI 应用": "AI Applications",
    "研究机构": "Research Institutes",
    "芯片硬件": "Chips & Hardware",
    "金融量化": "Finance & Quant",
    "传统企业": "Traditional Enterprise",
    "外包派遣": "Outsourcing",
    "第三方猎头": "3rd-party recruiters",
    "模型评测": "Model eval",
    "大模型算法": "LLM algorithms",
    "后训练": "Post-training",
    "自进化 Harness": "Self-evolving Harness",
    "强化学习": "RL",
    "安全与对齐": "Safety & alignment",
    "推理与平台": "Inference & infra",
    "建议使用英文简历": "English resume recommended",
    "建议使用中文简历": "Chinese resume recommended",
    "本周": "This week",
    "上周": "Last week",
    "0-20人": "0–20",
    "0–20 人团队": "0–20 person teams",

    // Login page & Auth
    "登录": "Sign In",
    "登录方式": "Sign-in methods",
    "邮箱": "Email",
    "验证码": "Code",
    "6 位数字": "6-digit code",
    "6 位验证码": "6-digit code",
    "获取验证码": "Send code",
    "账号密码": "Password",
    "账号": "Account",
    "密码": "Password",
    "确认密码": "Confirm password",
    "原密码": "Current password",
    "新密码（不少于 8 位）": "New password (min 8 chars)",
    "昵称": "Nickname",
    "创建账号": "Create account",
    "尚无账号？": "Don't have an account?",
    "已有账号？": "Already have an account?",
    "设置昵称": "Set nickname",
    "账号创建成功": "Account created",
    "创建后需经管理员审核方可登录": "Pending admin approval before you can sign in.",
    "首次使用的邮箱将自动创建账号，经管理员审核后即可使用。": "First-time emails create an account automatically and require admin approval.",
    "邮箱登录即将开放。": "Email sign-in is coming soon.",
    "GitHub 登录即将开放。": "GitHub sign-in is coming soon.",
    "使用账号密码登录": "Sign in with password",
    "用 GitHub 登录": "Continue with GitHub",
    "您将跳转至 GitHub 完成身份验证（已开启两步验证的账号需输入验证码）。首次登录将自动创建账号，经管理员审核后即可使用。": "You will be redirected to GitHub to authenticate (2FA codes apply if enabled). First-time sign-ins create an account requiring admin approval.",
    "用于助手与管理员对您的称呼": "How the assistant and admins address you",
    "用于助手与管理员对您的称呼，可随时在设置中修改": "Shown to the assistant and admins; editable anytime in Settings.",
    "请输入邮箱": "Please enter your email",
    "请输入邮箱验证码": "Please enter the verification code",
    "请输入昵称": "Please enter a nickname",
    "请输入账号和密码": "Please enter username and password",
    "请输入原密码": "Please enter your current password",
    "密码不得少于 8 位": "Password must be at least 8 characters",
    "新密码不得少于 8 位": "New password must be at least 8 characters",
    "两次输入的密码不一致": "Passwords do not match",
    "验证码已发送至您的邮箱，10 分钟内有效": "Code sent to your email. Valid for 10 minutes.",
    "验证码已发送至您的邮箱，10 分钟内有效。如未收到，请检查垃圾邮件。": "Code sent to your email (valid for 10 minutes). Check spam if you don't see it.",
    "输入格式有误": "Invalid input format",
    "GitHub 登录尚未开放，请使用其他方式登录": "GitHub sign-in is not enabled yet. Please use another method.",
    "邮箱登录尚未开放": "Email sign-in is not enabled yet",
    "账号正在等待管理员审核": "Your account is awaiting admin approval",
    "登录已过期，请重新操作": "Sign-in expired. Please try again.",
    "无法连接 GitHub，请稍后重试": "Could not reach GitHub. Please try again.",
    "请先登录，再于设置中绑定 GitHub": "Sign in first, then link GitHub in Settings.",
    "登录失败，请重试": "Sign-in failed. Please try again.",
    "GitHub 绑定成功，可用于登录": "GitHub linked. You can now sign in with it.",
    "该 GitHub 账号已绑定其他账号": "That GitHub account is already linked to another user.",
    "该邮箱已绑定其他账号": "That email is already linked to another user.",
    "邮箱绑定成功，可用于登录": "Email linked. You can now sign in with it.",
    "尚未绑定，绑定后可使用 GitHub 登录": "Not linked. Link to sign in with GitHub.",
    "尚未绑定，绑定后可使用邮箱验证码登录": "Not linked. Link to sign in with email code.",
    "尚未设置密码，设置后可使用账号密码登录": "No password set. Set one to sign in with username & password.",
    "密码已更新，其他设备已退出登录": "Password updated. Other devices have been signed out.",
    "昵称已更新": "Nickname updated",
    "设置密码": "Set password",
    "修改密码": "Change password",
    "修改昵称": "Edit nickname",

    // Job board, drawer, analysis & digest
    "推荐岗位": "Recommended Jobs",
    "今日暂无强烈建议投递的岗位": "No high-priority picks right now",
    "今日暂无推荐岗位，新岗位将于下次更新后呈现": "No picks today — new jobs will appear after the next sync.",
    "今日暂无符合您偏好的岗位。您可以在设置中放宽条件，或告知希望增加的信息来源。": "No jobs match your preferences today. You can relax filters in Settings or request new sources.",
    "当前在招且符合您的偏好": "Open roles matching your preferences",
    "匹配度": "Match",
    "匹配度分析": "Match Breakdown",
    "了解评分依据与准备建议": "See scoring rationale and prep tips",
    "职位描述": "Job Description",
    "职位解读": "Role Summary",
    "完整分析": "Full Analysis",
    "深度分析": "Deep Analysis",
    "简历优化": "Resume Tailoring",
    "逐项优化 · 仅基于简历中的真实经历": "Targeted edits · Grounded strictly in your resume",
    "优化策略": "Strategy",
    "原文": "Original",
    "优化后": "Revised",
    "官网投递": "Apply on site",
    "今日有": "Today:",
    "个强烈建议投递的岗位": "top roles to apply to",
    "今日为您精选": "Curated today:",
    "个高匹配岗位": "high-match roles",
    "今天共有": "Today:",
    "个岗位值得优先关注": "roles to prioritize",
    "为您锁定": "Found",
    "个契合度较高的机会": "strong matches for you",
    "今日重点推荐": "Top picks:",
    "个岗位，不妨先看看": "roles to start with",
    "综合评估后，有": "Overall,",
    "个岗位值得优先投递": "roles stand out today",
    "今天筛选出": "Selected",
    "个最贴合您背景的机会": "roles fitting your background",
    "眼下有": "Right now:",
    "个岗位与您的目标最为接近": "roles closest to your goals",
    "该简历无需针对此岗位大幅调整，或建议改用另一份简历投递。": "This resume needs minimal changes for this role, or consider using your other resume.",
    "不提供": "Not available",
    "不存在": "Not found",
    "其他推荐": "Other picks",
    "再次回复": "Reply again",
    "已完成登录": "Done signing in",
    "推测": "Estimated",
    "补充说明": "Additional notes",
    "补充说明（选填）": "Additional notes (optional)",
    "设置分类": "Settings sections",
    "正在查阅公开资料，约需两至三分钟": "Researching public sources, about 2–3 minutes",
    "点击可取消不感兴趣的公司，其余公司将一并关注": "Click to deselect companies you are not interested in; the rest will be followed together",
    "公开评价较少，暂不评分。": "Limited public reviews — not scored yet. ",
    "内容整理自公开网页与员工社区，仅供参考": "Compiled from public web sources and employee communities for reference only",
    "已与您的简历完成初步对照。补充完整职位描述后，将生成逐项优化建议。": "Initial comparison done. Add the full JD to generate line-by-line suggestions.",
    "补充完整职位描述后，将生成逐项优化建议。": "Add the full JD to generate line-by-line suggestions.",
    "补充职位描述后，将提取核心考察要点。": "Add the JD to extract key interview topics.",
    "面试": "Interview",
    "面试准备": "Interview Prep",
    "薪资与面试": "Salary & Interview",
    "公司风评": "Reputation",
    "风评": "Rep",
    "公司动态": "Company News",
    "公司类型": "Company type",
    "公司名称": "Company name",
    "岗位链接": "Job URL",
    "岗位内容": "Job content",
    "岗位详情": "Job Details",
    "岗位详情与操作": "Job details & actions",
    "岗位范围": "Scope",
    "公司实力、管理与团队氛围的公开评价": "Public views on strength, management, and culture",
    "工作强度、作息弹性与远程办公的公开评价": "Public views on hours, flexibility, and remote work",
    "岗位方向与您的目标方向的一致程度": "Alignment with your target tracks",
    "地区、工签、语言等硬性要求的满足情况": "Fit with location, visa, and language requirements",
    "您的资历与该职级的匹配程度": "Alignment of your seniority with the level",
    "职位要求与您简历内容的契合程度": "Fit between requirements and your resume",
    "工作经历": "Experience",
    "基本要求": "Requirements",
    "综合评价": "Overall",
    "关注重点": "Highlights",
    "推荐依据": "Why recommended",
    "该岗位未公开薪资。": "Salary is not disclosed for this role.",
    "该岗位未公开薪资，暂未找到工作内容、公司规模与职级均相近且写明薪资的岗位。": "Salary is undisclosed, and no comparable disclosed roles were found yet.",
    "该岗位": "This role",
    "不感兴趣": "Not interested",
    "已投递或已了解": "Applied or familiar",
    "已了解，无需推荐": "Already aware",
    "不再显示该公司": "Hide company",
    "不考虑该公司": "Pass on company",
    "不再推荐：": "Stop recommending:",
    "已不再推荐该公司": "Company excluded from picks",
    "已不再推荐该博主": "Account excluded from picks",
    "您已多次隐藏该公司，其岗位将不再显示。": "You hid this company multiple times; its roles are now hidden.",
    "隐藏原因：": "Hide reason:",
    "尚未说明原因": "No reason provided",
    "说明原因": "Add reason",
    "岗位方向不符": "Role mismatch",
    "业务方向不符": "Business track mismatch",
    "工作地点不合适": "Location mismatch",
    "薪资不符合预期": "Salary below expectations",
    "级别或要求不符": "Level or requirements mismatch",
    "公司口碑或稳定性": "Reputation or stability concern",
    "公司类型或规模不合适": "Company type or size mismatch",
    "公司信息不明": "Unclear company info",
    "已恢复显示": "Restored to board",
    "已隐藏：": "Hidden:",
    "已取消收藏": "Removed from saved",
    "已标记为高度匹配，将用于优化推荐": "Marked as strong match to refine future picks",
    "已取消「高度匹配」标记": "Removed strong match mark",
    "已记录，后续推荐将予以参考": "Noted — future picks will take this into account",
    "已移除，后续不再据此判断": "Removed — no longer used for scoring",
    "推送至飞书": "Push to Feishu",
    "推送飞书": "Push to Feishu",
    "写入您的求职多维表格": "Write to your Feishu Base tracker",
    "多维表格「求职投递进度」": "Feishu Base tracker",
    "仅新增尚未收录的岗位，不影响您手动维护的「当前状态」列": "Adds only new roles without touching your manual Status column",
    "已推送": "Pushed",
    "已写入飞书": "Synced to Feishu",
    "即将支持": "Coming soon",
    "请至少收藏 1 个岗位": "Please save at least 1 job first",
    "您手动添加的岗位，已完成初步评估。": "Manually added job — initial evaluation complete.",
    "粘贴岗位页面内容，系统将自动识别公司、岗位与城市": "Paste the job page text to auto-extract company, role, and city",
    "请在岗位页面全选并复制内容，粘贴至此处": "Select all & copy the job page text, then paste it here",
    "请粘贴岗位链接": "Please paste the job URL",
    "请填写公司与岗位": "Please enter company and job title",
    "请填写公司与岗位，或粘贴岗位页面内容": "Enter company & title, or paste the job page text",
    "评分并加入看板": "Score & add to board",
    "将于下次更新后评分": "Will be scored on next sync",
    "岗位已保存，评分暂未完成，系统将在下次更新时自动重试": "Job saved. Scoring didn't finish and will retry automatically.",
    "已保存，正在进行匹配评分": "Saved — scoring in progress",
    "已保存，看板已同步更新": "Saved — board updated",
    "已保存至求职偏好": "Saved to preferences",
    "已保存": "Saved",
    "已提交": "Submitted",

    // Sources, companies, X bloggers, custom sources
    "数据源与推荐": "Sources & Picks",
    "管理招聘站点、关注公司与 X 博主，并浏览系统为您推荐的新公司和直招博主，随时纳入或排除。": "Manage job boards, followed companies, and X accounts. Discover and curate recommended companies and hiring accounts.",
    "公司官网与 X 直招由管理员统一管理，相关岗位已同步至您的看板。": "Company careers and X Direct are managed by admins; roles sync straight to your board.",
    "公司官网由管理员统一管理，相关岗位已同步至您的看板。": "Company careers are managed by admins; roles sync straight to your board.",
    "平台共享配置，仅管理员可修改": "Shared platform setting (admin only)",
    "推荐公司": "Recommended Companies",
    "推荐的公司": "Recommended Companies",
    "跟踪公司": "Followed Companies",
    "跟踪招聘页面": "Track careers page",
    "共同特征": "Common traits",
    "避开特征": "Avoid traits",
    "关注 3 家及以上公司后，系统将根据其共同特征为您推荐": "Follow 3+ companies to unlock trait-based recommendations",
    "系统将根据您名单中的公司，推荐同类型的优质企业": "Recommends similar high-signal companies based on your list",
    "在招岗位请前往官网查看": "Visit the careers page for open roles",
    "公司": "Company",
    "简称（选填）": "Short name (optional)",
    "类型（选填）": "Type (optional)",
    "规模（选填）": "Size (optional)",
    "招聘页链接（https://...）": "Careers URL (https://...)",
    "保存后将检索其招聘页面": "Will scan the careers page after saving",
    "已添加公司官网": "Company careers page added",
    "已更新公司信息": "Company updated",
    "已删除公司官网": "Company careers page deleted",
    "已加入跟踪，将于下次同步时更新": "Added to tracking — updates on next sync",
    "公司名称须为 2–60 个字符": "Company name must be 2–60 characters",
    "请输入公司名称": "Please enter a company name",
    "请输入招聘页地址": "Please enter the careers page URL",
    "博主推荐": "Account Picks",
    "博主类别": "Account type",
    "X 博主推荐": "X Account Picks",
    "X 博主账号": "X Handle",
    "输入 @账号 或 X 主页链接，例如 @ai_jobs": "Enter @handle or X profile URL, e.g. @ai_jobs",
    "X 账号仅可包含字母、数字和下划线，例如 @ai_jobs": "X handles may only contain letters, digits, and underscores (e.g. @ai_jobs)",
    "请输入 X 账号或主页链接": "Please enter an X handle or profile URL",
    "暂未关注 X 博主。添加后，系统将定期读取其最新内容并同步相关招聘信息。": "No X accounts followed yet. Add accounts to sync hiring posts periodically.",
    "含团队负责人、核心成员及公司 HR / 招聘专员": "Team leads, staff engineers, and company HR / recruiters",
    "持续整理并转发多公司岗位机会": "Regularly curates roles across multiple companies",
    "团队成员与招聘专员发布的招聘信息": "Hiring posts from team members and recruiters",
    "按「行业汇总博主」与「活跃招聘的团队负责人 / Staff」两类推荐": "Split into Industry Curators and Hiring Leads / Staff",
    "系统将根据您的求职方向与画像，拆分为「行业汇总博主」与「活跃招聘的团队负责人 / Staff」（含公司 HR）两类进行推荐": "Recommends X accounts tailored to your profile across Industry Curators and Hiring Leads / Staff (incl. HR)",
    "正在从 X 检索行业汇总博主与活跃招聘的团队负责人、Staff 及公司 HR，预计需要一分钟": "Searching X for Industry Curators and Hiring Leads / Staff / HR (~1 min)…",
    "本批暂未筛出活跃招聘的团队负责人、Staff 或公司 HR": "No active Hiring Leads, Staff, or HR accounts found in this batch",
    "本批暂未筛出符合条件的行业汇总博主": "No matching Industry Curators found in this batch",
    "本批方向": "Batch focus",
    "已开始检索 X，预计需要两至三分钟": "X search started (~2–3 min)",
    "已开始检索，完成后将自动刷新": "Search started — will refresh when done",
    "已恢复自动检索": "Auto-search resumed",
    "停用检索": "Pause search",
    "当前步骤完成后将停止检索 X": "Will stop X search after the current step",
    "当前页面浏览完成后将停止": "Will stop after finishing the current page",
    "已停用 X 直招：停止检索，相关岗位不再显示": "X Direct disabled: search paused and roles hidden",
    "已记录。X 直招将仅采纳团队成员及公司招聘专员发布的信息。": "Noted. X Direct will keep only team member and recruiter posts.",
    "采集记录": "Fetch history",
    "来源设置": "Source settings",
    "检索规则": "Search rules",
    "检索规则已更新，将于下次同步时生效": "Search rules updated for next sync",
    "X 检索": "X Search",
    "X 检索关键词": "X search keywords",
    "X 检索间隔（小时）": "X search interval (hrs)",
    "X 每次查询条数": "X results per query",
    "包含中文招聘查询": "Include Chinese hiring queries",
    "包含英文招聘查询": "Include English hiring queries",
    "附加查询语句（每行一条，选填）": "Extra queries (one per line, optional)",
    "例如: \"LLM engineer\" hiring -is:retweet": "e.g. \"LLM engineer\" hiring -is:retweet",
    "检索间隔（小时）": "Check interval (hrs)",
    "检索间隔（小时，1–72）": "Check interval (hrs, 1–72)",
    "刷新间隔（小时）": "Refresh interval (hrs)",
    "官网检索间隔（小时）": "Careers interval (hrs)",
    "招聘站每天更新时刻": "Job boards daily sync time",
    "招聘站默认每次浏览数": "Default job views per board run",
    "每个关键词翻页数（1–20）": "Pages per keyword (1–20)",
    "每个地区浏览岗位数（1–10）": "Jobs per region (1–10)",
    "每次最多浏览岗位数（1–30）": "Max jobs per run (1–30)",
    "每次查询条数（10–100）": "Results per query (10–100)",
    "每页停留时间（秒，10–180）": "Delay per page (sec, 10–180)",
    "按计划自动检索": "Scheduled auto-search",
    "使用您的个人账号检索": "Searches using your personal account",
    "仅对您个人的检索任务生效": "Applies only to your personal search runs",
    "当前岗位不受影响，将于下次同步时生效": "Current jobs are unaffected; applies on next sync",
    "修改后于下次自动更新生效": "Applies on the next scheduled sync",
    "修改后将按各自刷新间隔自动抓取，也可点击「立即抓取」马上更新": "Runs automatically at each interval; click Fetch now to refresh immediately",
    "您的目标地区不含中国大陆以外的地区，暂无检索内容": "No target regions outside Mainland China — nothing to search",
    "您的目标地区不含中国大陆，暂无检索内容": "Mainland China is not in your target regions — nothing to search",
    "请在上方页面完成安全验证，然后点击「已完成处理」。": "Complete the security check above, then click Done.",
    "请按常规方式登录：可使用手机 App 扫码，或点击输入框输入。登录成功后窗口将自动关闭。": "Sign in normally via QR code or credentials. This window closes automatically once signed in.",
    "与服务器的连接已中断，请关闭窗口后重新打开": "Connection lost. Please close this window and reopen it.",
    "检索正在进行，请稍候": "Search already in progress. Please wait.",
    "搜索关键词（每行或逗号分隔，留空按画像自动生成）": "Keywords (one per line or comma-separated; blank uses your profile)",
    "目标城市（逗号分隔，留空按求职偏好自动生成）": "Target cities (comma-separated; blank uses your preferences)",
    "目标链接（仅允许公开 HTTPS/HTTP 地址）": "Target URL (public HTTPS/HTTP only)",
    "例如：大模型算法、AI Agent、后训练": "e.g. LLM, AI Agent, Post-training",
    "例如：北京, 上海, 新加坡": "e.g. Beijing, Shanghai, Singapore",
    "例如：上海 / Remote": "e.g. Shanghai / Remote",
    "例如：某实验室招聘订阅": "e.g. Lab hiring RSS",
    "暂未添加自定义数据源。支持接入公开招聘网页（HTML / JSON-LD）、RSS / Atom 订阅或 JSON 接口，系统将定期抓取并归入您的看板。": "No custom sources yet. Add public careers pages (HTML / JSON-LD), RSS / Atom feeds, or JSON APIs to sync automatically.",
    "支持公开网页（HTML / JSON-LD）、RSS / Atom 订阅或 JSON 接口": "Supports public web pages (HTML / JSON-LD), RSS / Atom feeds, or JSON APIs",
    "已添加自定义数据源": "Custom source added",
    "已更新自定义数据源": "Custom source updated",
    "已删除自定义数据源": "Custom source deleted",
    "请输入数据源名称": "Please enter a source name",
    "请输入数据源链接": "Please enter a source URL",
    "名称": "Name",
    "备注": "Note",
    "列表路径": "List path",
    "ID 字段": "ID field",
    "公司字段": "Company field",
    "职位字段": "Title field",
    "城市字段": "City field",
    "链接字段": "URL field",
    "描述字段": "Description field",
    "时间字段": "Date field",
    "薪资字段": "Salary field",
    "默认公司名（选填）": "Default company (optional)",
    "默认城市（选填）": "Default city (optional)",
    "留空则自动识别": "Auto-detect if blank",
    "留空则从内容中提取": "Extract from content if blank",
    "留空则使用环境变量": "Use env var if blank",
    "请求超时（秒）": "Request timeout (sec)",
    "JSON 字段映射（点路径，均选填，留空时按常见字段名自动识别）": "JSON field mapping (optional dot paths; auto-detected if blank)",
    "例如 data.jobs": "e.g. data.jobs",
    "例如 company.name": "e.g. company.name",
    "例如 id": "e.g. id",
    "例如 title": "e.g. title",
    "例如 location": "e.g. location",
    "例如 url": "e.g. url",
    "例如 description": "e.g. description",
    "例如 published_at": "e.g. published_at",
    "例如 salary": "e.g. salary",
    "高级": "Advanced",
    "高级连接设置": "Advanced connection settings",
    "自定义数据源": "Custom Sources",
    "识别到的来源": "Detected source",
    "用户期望接入的招聘网站": "Requested job board",

    // Ask Me, interview, onboarding, tour
    "Ask Me 助手": "Ask Me Assistant",
    "Ask Me 对话": "Ask Me Chat",
    "Ask Me（可拖动至屏幕两侧）": "Ask Me (drag to either side)",
    "点击开始对话，按住可拖动": "Click to chat, drag to reposition",
    "给 Ask Me 发消息": "Message Ask Me",
    "历史对话": "History",
    "历史对话将显示在此处": "Past conversations appear here",
    "新对话": "New chat",
    "agent 正在输入": "Assistant is typing",
    "您好。您可以咨询岗位、调整求职偏好，或增加信息来源。": "Hi! Ask about any job, adjust your preferences, or add new sources.",
    "您可以咨询岗位与简历相关问题，或提出看板调整需求。所有修改均需经您确认后方可生效。": "Ask about jobs or your resume, or request board updates. Changes apply only after you confirm.",
    "演示版本支持：说明评分依据、撰写联系邮件、调整求职偏好与信息来源。": "Demo supports: explaining scores, drafting outreach emails, and adjusting preferences or sources.",
    "上传简历并回答 6 个问题，约需三分钟。": "Upload your resume and answer 6 questions (~3 min).",
    "没有准备简历？": "No resume handy?",
    "您也可以通过文字介绍工作经历": "You can also describe your background in text",
    "支持 PDF、Word 及图片格式": "Supports PDF, Word, and images",
    "仅支持 PDF、Word、Markdown、TXT 及图片格式": "Only PDF, Word, Markdown, TXT, and images are supported",
    "文件大小不能超过 10 MB": "File size cannot exceed 10 MB",
    "单次最多上传 3 个文件": "Up to 3 files at a time",
    "文件正在解析，请稍候": "Parsing file, please wait",
    "无法解析该文件": "Could not parse this file",
    "上传前请隐去个人信息": "Remove personal info before uploading",
    "建议您先行删除姓名、电话、邮箱、住址及证件号码": "Consider removing your name, phone, email, address, and ID numbers first",
    "遗漏的信息将自动脱敏后再解析，照片将被移除，原文件不予保存": "Remaining PII is masked before parsing, photos are stripped, and original files aren't stored",
    "仍会保留的内容": "What is kept",
    "姓名": "Name",
    "电话": "Phone",
    "住址": "Address",
    "地址": "Address",
    "请介绍您的工作经历，或上传简历": "Please describe your experience or upload a resume",
    "请选择上方选项，或直接输入": "Select an option above or type your answer",
    "请输入您的回答": "Please enter your answer",
    "请输入您的问题或需求": "Please enter your question or request",
    "请输入内容或上传文件": "Please enter a message or upload a file",
    "请确认您的求职偏好": "Please confirm your preferences",
    "请确认以下修改：": "Please confirm these changes:",
    "与当前设置一致": "Matches current settings",
    "如需调整，请直接告知": "Let me know if you'd like any changes",
    "如需调整，请在此说明": "Describe any changes here",
    "已根据您的意见更新，请查看最新版本": "Updated based on your feedback",
    "支持多选，也可自行补充": "Multi-select supported, or type your own",
    "您期望从事": "You're targeting",
    "您的求职偏好": "Your Preferences",
    "定制求职偏好": "Customize Preferences",
    "您目前所在的国家或地区": "Your current country or region",
    "怎样的工作？": "What kind of work?",
    "请控制在 20 个字以内": "Keep under 20 characters",
    "设置完成，正在为您匹配岗位": "Setup complete — matching jobs now",
    "请不再推荐 0–20 人规模的团队": "Stop recommending 0–20 person teams",
    "请不再推荐第三方猎头在 X 上发布的招聘信息": "Stop showing third-party recruiter posts on X",
    "请在 X 上增加检索 RLVR": "Add RLVR to X search keywords",
    "请提供简历优化建议": "Suggest resume improvements",
    "请评估我的求职偏好是否需要调整": "Check if my preferences need tuning",
    "· 来自 Ask Me": "· From Ask Me",
    "来自 Ask Me": "From Ask Me",
    "来自 Ask Me 对话，尚未接入": "From Ask Me chat (not yet integrated)",
    "· 新发现公司": "· Discovered company",
    "已忽略该建议": "Suggestion dismissed",
    "已采纳，设置已更新": "Accepted — settings updated",
    "已更新设置": "Settings updated",
    "已更新设置，正在对岗位重新评分": "Settings updated — re-scoring jobs",
    "简历已更新，正在重新评分": "Resume updated — re-scoring jobs",
    "功能教程": "Guided Tour",
    "筛选、搜索与排序": "Filter, Search & Sort",
    "设置与重新查看": "Settings & Replay",
    "按「全部 / 精选 / 已收藏」切换范围，输入关键词搜索，或打开「筛选」按地区、来源、条件和排序方式收窄结果。": "Switch between All / Top Picks / Saved, search by keyword, or open Filters to narrow by location, source, status, and sort order.",
    "这里汇总今日首选岗位与匹配概况。点击「今日推荐」或顶栏「日报」，即可查阅求职日报。": "See today's top pick and match overview. Click Today's Picks or Digest in the top bar for your daily brief.",
    "点击任意岗位卡片可查看评分拆解、简历匹配分析及非中文职位描述中文翻译；右侧按钮可快速收藏、标记匹配或隐藏。": "Click any job card for score breakdown, resume fit, and JD translation. Use the side buttons to save, mark strong match, or hide.",
    "随时提问、分析岗位匹配度、调整偏好或提交反馈。拖动气泡即可贴靠屏幕左右两侧。": "Ask questions, analyze job fit, update preferences, or send feedback anytime. Drag the bubble to snap left or right.",
    "调整评分权重、求职意向和账号信息。今后如需重温本教程，可随时在「设置 → 账号 → 功能教程」点击「重新查看」。": "Adjust scoring weights, targets, and account info. Replay this tour anytime under Settings → Account → Guided Tour.",

    // Settings, preferences, salary, memory & conflict dialogs
    "求职偏好": "Preferences",
    "求职意向": "Career Goals",
    "硬性条件": "Hard Requirements",
    "关键词": "Keywords",
    "关键词屏蔽": "Blocked Keywords",
    "默认权重": "Default Weights",
    "提高权重": "Increase weight",
    "降低权重": "Decrease weight",
    "当前设置": "Current",
    "建议改为": "Suggested",
    "当前薪资": "Current salary",
    "0 不限": "0 = Any",
    "填写当前薪资后可拖动滑块（涨幅 -50% 至 +100%）": "Enter current salary to use the slider (-50% to +100%)",
    "最低接受薪资（相对当前薪资涨幅 -50% 至 +100%，中点为当前薪资）": "Minimum acceptable salary (-50% to +100% vs. current)",
    "最低接受：不限（未公开薪资予以保留）": "Minimum: Any (undisclosed roles kept)",
    "暂无数据的岗位将予以保留": "Roles without data are kept",
    "不再推荐 0–20 人规模的团队": "Exclude 0–20 person teams",
    "降低 0–20 人规模团队的优先级": "Downrank 0–20 person teams",
    "正常推荐 0–20 人规模的团队": "Keep 0–20 person teams normally",
    "未找到匹配的城市或国家": "No matching city or country",
    "保存后立即生效，下次自动更新将按新设置执行。": "Takes effect immediately and applies to the next auto sync.",
    "设置中有未保存的修改，返回设置页面可继续编辑": "You have unsaved changes in Settings. Return there to keep editing.",
    "隐藏记录": "Hidden History",
    "通过数分钟的问答，重新设定求职偏好": "Redo your preferences with a short Q&A",
    "偏好记忆": "Preference Memory",
    "开启记忆": "Turn on memory",
    "关闭记忆": "Turn off memory",
    "已开启记忆": "Memory enabled",
    "已关闭记忆": "Memory disabled",
    "清空记忆": "Clear memory",
    "清空全部偏好记忆？": "Clear all preference memory?",
    "已清空全部偏好记忆": "All preference memory cleared",
    "开启「开启记忆」？": "Enable Preference Memory?",
    "关闭「开启记忆」？": "Turn off Preference Memory?",
    "全站启用偏好记忆": "Enable memory site-wide",
    "开启全站偏好记忆？": "Enable memory site-wide?",
    "关闭全站偏好记忆？": "Disable memory site-wide?",
    "管理员已关闭": "Disabled by admin",
    "用户端记忆开关将置灰不可修改。": "User memory toggles will be locked and disabled.",
    "受影响的功能": "Affected features",
    "费用影响": "Cost impact",
    "不会增加额外费用。": "No additional cost.",
    "将恢复相应轻量模型调用费用。": "Resumes lightweight model usage cost.",
    "后台将不再产生相应的记忆提炼与归纳模型费用。": "Stops background extraction and summarization costs.",
    "全站停止产生后台记忆提炼与归纳模型费用。": "Stops all background memory extraction costs site-wide.",
    "将使用轻量模型处理未完成对话，并在相关请求中增加少量输入 token。": "Uses a lightweight model to distill idle chats and adds modest prompt tokens.",
    "不会自动改写您的硬性求职设置，遇到冲突会弹窗请您确认，也不会触发历史岗位全量重评。": "Never overwrites your hard settings automatically (conflicts prompt for approval) or triggers full re-scoring.",
    "Ask Me、岗位打分和推荐新公司将参考对话偏好以及隐藏/关注归纳。": "Ask Me, scoring, and company picks will incorporate chat preferences and hide/follow summaries.",
    "Ask Me、岗位打分和推荐新公司将停止参考对话偏好与隐藏/关注归纳。": "Ask Me, scoring, and company picks will stop using chat preferences and hide/follow summaries.",
    "后续 Ask Me、岗位打分和推荐新公司将不再带有当前提炼出的偏好。": "Future Ask Me replies, scores, and company picks will stop reflecting distilled preferences.",
    "停止在对话静默 5 分钟后或每日补漏时提炼新偏好、更新隐藏归纳与关注公司共同点，并暂停检测设置冲突。": "Stops distilling preferences, updating hide/follow summaries, and detecting setting conflicts.",
    "对话静默 5 分钟后及每日补漏时，将自动提取偏好并检测与硬设置或权重的冲突。": "Distills preferences 5 min after chat idle and daily, checking conflicts with hard settings or weights.",
    "已有偏好记录不会被删除；求职设置、简历、关注公司和整家屏蔽继续生效。": "Existing memory is kept; your settings, resume, follows, and hidden companies remain active.",
    "各账号已有偏好记录与硬性求职设置均会保留。": "Existing per-account memory and hard settings remain intact.",
    "硬性求职设置、简历、关注公司和整家屏蔽均不受影响。": "Your hard settings, resume, follows, and hidden companies are unaffected.",
    "此前关闭期间未处理的对话可在下一次定时补漏时逐步处理。": "Chats missed while paused will be processed gradually during daily catch-up.",
    "恢复所有账号按各自开关使用和提炼偏好记忆（含隐藏归纳与公司共同点）。": "Restores per-account memory usage and extraction (incl. hide/follow summaries).",
    "所有账号的偏好记忆读取、后台提炼、隐藏归纳与关注公司共同点注入将同时停止。": "Stops memory reading, extraction, and hide/follow summaries across all accounts.",
    "将永久删除您的对话偏好记录、对话摘要、待处理冲突和已拒绝项记录。": "Permanently deletes your distilled preferences, chat summaries, pending conflicts, and dismissed items.",
    "请确认以下影响后再继续操作": "Please review the impact before continuing",
    "检测到偏好与当前设置冲突": "Preference conflict detected",
    "处理冲突": "Resolve conflict",
    "系统不会自动改写您的设置，请决定是否更新": "Your settings are never overwritten automatically — choose whether to update.",
    "已保留原设置，后续不再重复提醒该冲突": "Kept current setting; won't prompt again for this conflict.",
    "我们留意到您近期的操作与当前偏好设置略有不同，是否查看调整建议？": "We noticed your recent activity differs slightly from your current preferences. Would you like to review a suggestion?",
    "暂不调整": "Not now",
    "查看建议": "Review",
    "偏好调整建议": "Preference suggestion",
    "系统不会自动改写您的设置，您可以决定是否采纳": "Your settings are never overwritten automatically — choose whether to apply this suggestion.",
    "代表记录：": "Examples: ",
    "保持原设置，不再提醒此类": "Keep current and mute similar",
    "暂不调整（30 天）": "Snooze (30 days)",
    "已暂缓该建议，30 天内不再提醒": "Snoozed for 30 days.",
    "已保持原设置，90 天内不再提醒此类": "Kept current setting; similar suggestions muted for 90 days.",

    // Account, feedback & Platform admin console
    "当前账号": "Current account",
    "管理员": "Admin",
    "成员": "Member",
    "已设为管理员": "Promoted to Admin",
    "已设为成员": "Changed to Member",
    "已审核通过，该账号可以登录": "Account approved and enabled",
    "已移除该账号及其全部数据": "Account and all its data removed",
    "意见与建议": "Feedback",
    "管理员已回复": "Admin replied",
    "管理员已回复您的意见": "Admin replied to your feedback",
    "管理员已阅": "Seen by admin",
    "来自设置页面": "From Settings",
    "来自设置页面与 Ask Me 的用户反馈": "User feedback from Settings and Ask Me",
    "已提交至管理员，回复将显示在此处": "Submitted to admins — replies appear here",
    "回复已发送，对方可在设置页面查看": "Reply sent — visible in their Settings page",
    "您也可以通过 Ask Me 反馈，内容将转交管理员": "You can also send feedback via Ask Me",
    "请填写您的使用意见或功能需求。管理员将予以查阅，回复将显示在此处。": "Share feedback or feature requests. Admins will reply here.",
    "请输入回复内容": "Please enter a reply",
    "请输入更详细的内容": "Please provide more detail",
    "平台级配置": "Platform Settings",
    "仅管理员可见 · 控制更新频率、内容保留与外部服务凭证": "Admin only · Sync intervals, retention, and API credentials",
    "更新频率": "Sync Intervals",
    "控制各渠道多久检查一次新岗位，以及每次自动浏览多少条招聘网站岗位。": "Control check frequency per channel and max job views per run.",
    "后台定时任务由系统 cron 触发；调整间隔用于节流或跳过未到期的唤醒。": "Scheduled by system cron; intervals throttle or skip runs not yet due.",
    "内容保留": "Retention",
    "决定您隐藏的岗位保留多久，以及过期岗位多久后自动清理。": "Set how long hidden jobs stay suppressed and when old jobs expire.",
    "隐藏岗位保留天数": "Hidden job retention (days)",
    "岗位最大保留天数": "Max job retention (days)",
    "短期状态保留（天）": "Short-term state retention (days)",
    "统一控制全站对话软记忆、隐藏记录归纳与关注公司共同点的开关与容量上限。": "Control site-wide soft memory, hide/follow summaries, and size caps.",
    "切换前将弹出影响说明；点击下方「保存平台配置」后正式生效": "Prompts impact summary on toggle; takes effect after clicking Save platform settings.",
    "每人最大行数": "Max lines per user",
    "每人最大字节数": "Max bytes per user",
    "静默整理延迟（秒）": "Idle distill delay (sec)",
    "打分摘要字符上限": "Scoring summary char limit",
    "推荐摘要字符上限": "Recommendation summary char limit",
    "Ask Me 对话压缩": "Ask Me Context Compaction",
    "仅对普通对话生效（访谈不受影响）；后台预压后在下一轮静默切换，点击下方「保存平台配置」后即时生效。": "Applies to regular chats only (interviews unaffected). Summarizes in the background and rotates silently on the next turn; takes effect immediately after saving.",
    "启用 Ask Me 对话压缩": "Enable Ask Me context compaction",
    "关闭后不再触发预压与静默轮换；点击下方「保存平台配置」后即时生效": "When off, stops background summarization and silent rotation; takes effect immediately after saving",
    "保留最近原文轮数": "Recent turns kept verbatim",
    "后台预压字符数": "Background summary trigger (chars)",
    "静默切换字符数": "Silent rotation trigger (chars)",
    "强制补压字符数": "Hard sync threshold (chars)",
    "大文档摘录阈值（字）": "Large doc digest threshold (chars)",
    "摘要长度软上限（字）": "Summary soft limit (chars)",
    "外部服务连接状态": "External Services",
    "飞书推送": "Feishu Sync",
    "飞书表格与 X 接入凭证（仅写入，不回显明文）": "Feishu Base & X credentials (write-only, never echoed)",
    "飞书 Bearer Token": "Feishu Bearer Token",
    "飞书多维表格 App Token": "Feishu Base App Token",
    "飞书多维表格 Table ID": "Feishu Base Table ID",
    "清除数据库中保存的飞书 Token": "Clear saved Feishu token from DB",
    "清除数据库中保存的 X Token": "Clear saved X token from DB",
    "X Bearer Token 状态：": "X Bearer Token:",
    "未配置，输入新密钥": "Not set — enter a new key",
    "已保存平台级配置": "Platform settings saved",
    "（可在数据源页右上角的「平台级配置」中管理密钥）。": " (manage keys in Platform Settings at top-right of Sources).",
    "费用": "Cost",
    "费用构成": "Cost Breakdown",
    "费用与 Ask Me 为近 14 天数据": "Cost and Ask Me stats cover the last 14 days",
    "统计项目": "Metric",
    "操作记录": "Activity Log",
    "登录、上传、推送与变更": "Sign-ins, uploads, syncs, and changes",
    "预计需要数分钟，您可先浏览其他内容": "Takes a few minutes — feel free to browse meanwhile",
    "系统将持续跟踪招聘信息，为您匹配合适的岗位。": "Continuously tracks hiring sources and matches roles to your profile.",

    // API error details
    "请求来源无效": "Invalid request origin",
    "请先登录": "Please sign in first",
    "仅限管理员操作": "Admin access required",
    "该岗位不存在": "Job not found",
    "该对话不存在": "Conversation not found",
    "该对话正在回复，请稍后再删除": "Cannot delete while a reply is in progress",
    "上一条消息正在回复，请稍候": "Previous message is still generating",
    "该修改不存在": "Change proposal not found",
    "上下文压缩阈值须满足：后台预压字符数 <= 静默切换字符数 <= 强制补压字符数": "Compaction thresholds must satisfy: background trigger <= silent rotation trigger <= hard sync threshold",
    "该修改已处理": "Change proposal already handled",
    "该记录不存在": "Record not found",
    "该账号不存在": "Account not found",
    "该待审核账号不存在": "Pending account not found",
    "无法移除当前账号": "Cannot remove the currently signed-in account",
    "无法修改当前账号的身份": "Cannot change your own role",
    "原密码有误": "Current password is incorrect",
    "账号或密码有误": "Incorrect username or password",
    "创建过于频繁，请稍后重试": "Too many sign-ups. Please try again later.",
    "验证码发送过于频繁，请稍后重试": "Too many code requests. Please try again later.",
    "验证码发送失败，请稍后重试": "Failed to send code. Please try again later.",
    "验证码有误或已过期": "Code is incorrect or expired",
    "操作已过期，请重新登录": "Session expired. Please sign in again.",
    "请先绑定其他登录方式或设置密码，再解绑当前方式": "Link another sign-in method or set a password before unlinking this one",
    "今日上传次数已达上限，请明日再试": "Daily upload limit reached. Try again tomorrow.",
    "今日对话次数已达上限，请明日再试": "Daily chat limit reached. Try again tomorrow.",
    "今日推荐次数已达上限，请明日再试": "Daily recommendation limit reached. Try again tomorrow.",
    "今日提交次数已达上限，请明日再试": "Daily submission limit reached. Try again tomorrow.",
    "今日添加次数已达上限，请明日再试": "Daily add limit reached. Try again tomorrow.",
    "不支持的处理动作": "Unsupported action",
    "未能识别公司与岗位，请手动填写": "Could not extract company & role. Please fill them in manually.",
    "X 尚未完成配置": "X is not configured yet",
    "请先启用 X 直招": "Please enable X Direct first",
    "X 尚未接入，暂无法推荐博主": "X is not connected — cannot recommend accounts yet",
    "X 尚未接入，暂无法关注博主": "X is not connected — cannot follow accounts yet",
    "不支持配置该数据源": "This source cannot be configured",
    "不支持配置该共享数据源": "This shared source cannot be configured",
    "该自定义数据源不存在": "Custom source not found",
    "不支持该网站": "Unsupported site",
    "请先启用该数据源": "Please enable this source first",
    "请先登录该网站": "Please sign in to this site first",
    "飞书尚未完成配置": "Feishu is not configured yet",
    "该推荐不存在": "Recommendation not found",
    "该公司不存在": "Company not found",
    "该公司已关注，或关注数量已达上限": "Company already followed or follow limit reached",

    // Extra UI fragments
    "与数据源": "and sources",
    "、数据源与 Ask Me": ", sources, and Ask Me",
    "都": "both",
    "多数": "most",
    "，当前折叠数不变": ", hidden count unchanged",
    "，当前折叠数不变（权重变更于下次评分生效）": ", hidden count unchanged (weights apply on next scoring)",
    "推荐新公司": "Recommended Companies",
    "配置公司官网": "Configure Company Careers",
    "公司官网列表": "Company Careers List",
    "提交": "Submit",
    "设为成员": "Make member",
    "设为管理员": "Make admin",
    "已移除的账号": "Removed account",
    "提交意见": "Submit feedback",
    "匹配评分": "Scoring",
    "公司推荐": "Company picks",
    "X 招聘帖": "X hiring posts",
    "为您推荐的公司与博主": "Recommended companies and accounts",
    "重新浏览看板、筛选、岗位详情、数据源与 Ask Me的基本操作": "Replay the basics of Board, Filters, Job Details, Sources, and Ask Me.",
    "请求超时，请稍后重试": "Request timed out. Please retry.",
    "已启用": "Enabled",
    "已停用": "Disabled",
    "取消收藏": "Unstar",
    "收藏": "Star",
    "恢复显示": "Restore",
    "已推送至飞书": "Synced to Feishu",
    "切换到中文": "Switch to Chinese",
    "招聘": "Hiring",
    "前往设置查看待确认建议": "Review pending suggestions in Settings",
    "该公司已有历史岗位，已改为停用": "Company has historical jobs and was disabled instead",
    "招聘页面链接须为有效的 http(s) 公网地址": "Careers URL must be a valid public http(s) address",
    "公司名称不能为空": "Company name cannot be empty",
    "该公司已存在": "Company already exists",
    "该公司名称已被占用": "Company name is already in use",
    "浏览服务暂无响应，请稍后重试": "Browser service is unavailable. Please retry.",
    "页面连接已中断，请重新打开": "Connection closed. Please reopen the page.",
    "系统异常，请稍后重试": "System error. Please retry.",
    "该冲突提醒已处理或已失效": "This suggestion has already been resolved or expired",
    "当前设置已变更或建议值不合法，该提醒已失效": "Settings changed or suggested value is invalid; suggestion expired",
    "当前环境未配置文件存储目录": "File storage directory is not configured",
    "非法的记忆文件名": "Invalid memory filename",
    "记忆文件名不得包含路径分隔符或上级目录": "Memory filename cannot contain path separators or parent references",
    "记忆文件名格式不合法": "Invalid memory filename format",
    "记忆文件路径超出允许目录": "Memory file path is outside the allowed directory",
    "未能从页面内容中识别公司与岗位": "Could not extract company and role from page content",
    "缺少公司、岗位及页面内容": "Missing company, role, and page content",
    "数据库": "Database",
    "环境变量": "Env vars",
    "页面连接已中断": "Connection closed",
    "每日": "Daily",
    "抓取中": "Fetching",
    "脱敏处理中": "Redacting PII",
    "正在根据您的偏好进行匹配评分": "Scoring against your preferences",
    "姓名、电话等个人信息将自动脱敏，原文件不予保存": "Personal details (name, phone, etc.) are redacted automatically; originals are not stored.",
    "请问主要原因是？后续的推荐与评分将予以参考。": "What's the main reason? Future picks and scores will take this into account.",
    "回答": "Reply",
    "审核通过账号": "Approved account",
    "手动检索 X": "Manual X search",
    "手动检索招聘网站": "Manual board search",
    "待审核的人": "Pending review",
  };

  // Helper: format RMB wan numbers cleanly (e.g. 90 -> ¥900k, 150 -> ¥1.5M).
  function fmtWanNum(raw) {
    const n = Number(raw);
    if (!Number.isFinite(n)) return raw;
    if (n >= 100) return `${+(n / 100).toFixed(2)}M`;
    return `${+(n * 10).toFixed(0)}k`;
  }

  // Helper: translate known metadata/token pieces inside dynamic strings.
  function trToken(s) {
    const t = String(s || "").trim();
    if (!t) return "";
    if (!CJK_RE.test(t)) return t;
    if (EXACT[t]) return EXACT[t];
    // Handle nested small patterns like `70 万元/年`, `12 万`, `2 小时前`, or `北京/上海`
    for (const [re, fn] of [
      [/^([\d.]+)\s*万元\/年$/, (_, n) => `¥${fmtWanNum(n)}/yr`],
      [/^(\d+)\s*分钟前$/, (_, n) => `${n}m ago`],
      [/^(\d+)\s*小时前$/, (_, n) => `${n}h ago`],
      [/^(\d+)\s*天前$/, (_, n) => `${n}d ago`],
      [/^(\d+)\s*个月前$/, (_, n) => `${n}mo ago`],
      [/^(\d+)\s*周前$/, (_, n) => `${n}w ago`],
      [/^(\d+)\s*年前$/, (_, n) => `${n}y ago`],
      [/^(\d+)\s*秒前$/, (_, n) => `${n}s ago`],
      [/^(\d{1,2})\s*月\s*(\d{1,2})\s*日$/, (_, m, d) => `${MONTHS_EN[Number(m) - 1] || m} ${Number(d)}`],
    ]) {
      const m = t.match(re);
      if (m) return fn(...m);
    }
    if (t.includes("/")) {
      const parts = t.split("/").map(p => trToken(p));
      if (parts.every(p => !CJK_RE.test(p))) return parts.join("/");
    }
    return t;
  }

  function joinCities(raw) {
    const parts = raw.split(/[、,，]\s*/).map(p => p.trim()).filter(Boolean);
    return parts.map(p => EXACT[p] || p).join(", ");
  }

  function joinList(raw) {
    const parts = raw.split(/[、]\s*/).map(p => p.trim()).filter(Boolean);
    return parts.map(p => trToken(p)).join(", ");
  }

  // Ordered regex rules for dynamic strings (counts, dates, durations, toasts, API f-strings).
  const PATTERNS = [
    // Full multi-line outreach email template
    [
      /^主题：应聘「(.+?)」\n\n您好，\n\n获悉(.+?)正在招聘该岗位，我近期的工作与岗位要求较为契合：\n· (.*)\n· (.*)\n\n如您方便，希望能与您进行 20 分钟的沟通，简历请见附件。\n\n此致\n敬礼\n\[您的姓名\]$/,
      (_, title, co, p1, p2) =>
        `Subject: Application for ${title}\n\nHi,\n\nI saw ${co} is hiring for this role. My recent work aligns closely with what you're looking for:\n· ${p1}\n· ${p2}\n\nIf convenient, I'd love a brief 20-minute chat. My resume is attached.\n\nBest regards,\n[Your Name]`,
    ],
    // Multi-line Ask Me greeting
    [
      /^您好，今日为您推荐 (\d+) 个岗位，其中 (\d+) 个精选，建议优先查看 (.+?)。\n如需调整，请直接告知。$/,
      (_, n, main, spot) =>
        `Hi! ${n} jobs recommended today (${main} top picks). Start with ${spot}.\nLet me know if you'd like any adjustments.`,
    ],
    // Dates & time ago
    [/^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日$/, (_, y, m, d) => `${MONTHS_EN[Number(m) - 1] || m} ${Number(d)}, ${y}`],
    [/^(\d{1,2})\s*月\s*(\d{1,2})\s*日$/, (_, m, d) => `${MONTHS_EN[Number(m) - 1] || m} ${Number(d)}`],
    [/^(\d{4})\s*年$/, (_, y) => y],
    [/^(\d+)\s*秒后重新发送$/, (_, s) => `Resend in ${s}s`],
    [/^(\d+)\s*分钟前$/, (_, n) => `${n}m ago`],
    [/^(\d+)\s*小时前$/, (_, n) => `${n}h ago`],
    [/^(\d+)\s*天前$/, (_, n) => `${n}d ago`],
    [/^(\d+)\s*个月前$/, (_, n) => `${n}mo ago`],
    [/^(刚刚|时间未知|今天|昨天|\d+\s*(?:秒|分钟|小时|天|周|个月|年)前|\d{4}[-\/]\d{1,2}[-\/]\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*日)\s*创建$/, (_, ago) => `Created ${trToken(ago)}`],
    [/^(刚刚|时间未知|今天|昨天|\d+\s*(?:秒|分钟|小时|天|周|个月|年)前|\d{4}[-\/]\d{1,2}[-\/]\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*日)\s*登录$/, (_, ago) => `Last seen ${trToken(ago)}`],
    [/^(刚刚|时间未知|今天|昨天|\d+\s*(?:秒|分钟|小时|天|周|个月|年)前|\d{4}[-\/]\d{1,2}[-\/]\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*日)\s*同步$/, (_, ago) => `Synced ${trToken(ago)}`],
    [/^第\s*(\d+)\s*\/\s*(\d+)\s*步(.*)$/, (_, a, b, rest) => `Step ${a} / ${b}${rest ? " " + translate(rest) : ""}`],

    // Hero headlines with or without <em> tags (rendered text nodes are plain text)
    [/^为您锁定\s*(\d+)\s*个契合度较高的机会$/, (_, n) => `${n} strong matches found for you`],
    [/^今天共有\s*(\d+)\s*个岗位值得优先关注$/, (_, n) => `${n} roles worth prioritizing today`],
    [/^今天筛选出\s*(\d+)\s*个最贴合您背景的机会$/, (_, n) => `${n} roles tailored to your background`],
    [/^今日为您精选\s*(\d+)\s*个高匹配岗位$/, (_, n) => `${n} top-matched picks for today`],
    [/^今日有\s*(\d+)\s*个强烈建议投递的岗位$/, (_, n) => `${n} high-priority roles to apply to today`],
    [/^今日重点推荐\s*(\d+)\s*个岗位，不妨先看看$/, (_, n) => `${n} highlighted picks to start with today`],
    [/^眼下有\s*(\d+)\s*个岗位与您的目标最为接近$/, (_, n) => `${n} roles closest to your goals right now`],
    [/^综合评估后，有\s*(\d+)\s*个岗位值得优先投递$/, (_, n) => `${n} roles stand out for priority application`],
    [/^您名单中\s*(\d+)\s*家公司的共同特征：(.+)$/, (_, n, traits) => `Common traits across your ${n} followed companies: ${joinList(traits)}`],
    [/^您隐藏的\s*(\d+)\s*家公司的共同特征：(.+)$/, (_, n, traits) => `Common traits across your ${n} hidden companies: ${joinList(traits)}`],

    // Topbar / badges / counters
    [/^(\d+)\s*条待处理意见$/, (_, n) => `${n} feedback pending`],
    [/^(\d+)\s*个账号待审核$/, (_, n) => `${n} accounts pending`],
    [/^(\d+)\s*条待处理$/, (_, n) => `${n} pending`],
    [/^(\d+)\s*条建议待确认$/, (_, n) => `${n} suggestions to review`],
    [/^有\s*(\d+)\s*条建议待您确认$/, (_, n) => `${n} suggestion${n === "1" ? "" : "s"} to review`],
    [/^有\s*(\d+)\s*条冲突待确认$/, (_, n) => `${n} conflict${n === "1" ? "" : "s"} to resolve`],
    [/^有\s*(\d+)\s*条调整建议$/, (_, n) => `${n} suggestion${n === "1" ? "" : "s"} available`],
    [/^调整建议\s*(\d+)$/, (_, n) => `Suggestions (${n})`],
    [/^涉及\s*(\d+)\s*家公司$/, (_, n) => `${n} compan${n === "1" ? "y" : "ies"}`],
    [/^涉及\s*(\d+)\s*个岗位$/, (_, n) => `${n} job${n === "1" ? "" : "s"}`],
    [/^跨\s*(\d+)\s*批次$/, (_, n) => `Across ${n} batch${n === "1" ? "" : "es"}`],
    [/^跨\s*(\d+)\s*天$/, (_, n) => `Across ${n} day${n === "1" ? "" : "s"}`],
    [/^其中\s*(\d+)\s*家因同类原因被隐藏$/, (_, n) => `${n} hidden for similar reasons`],
    [/^建议\s*·\s*(\d+)$/, (_, n) => `Suggestions · ${n}`],
    [/^隐藏记录\s*·\s*(\d+)$/, (_, n) => `Hidden · ${n}`],
    [/^([\d.]+)\s*万关注者$/, (_, n) => `${Number(n) * 10}k followers`],
    [/^(\d+)\s*关注者$/, (_, n) => `${n} followers`],
    [/^([\d.]+)\s*([–-])\s*([\d.]+)\s*万$/, (_, a, dash, b) => `¥${fmtWanNum(a)}${dash}${fmtWanNum(b)}`],
    [/^([\d.]+)\s*万$/, (_, n) => (Number(n) >= 10 ? `¥${fmtWanNum(n)}` : `${n}×10k`)],
    [/^([\d.]+)\s*亿$/, (_, n) => `${n}00M`],
    [/^(\d+)\s*个岗位$/, (_, n) => `${n} job${n === "1" ? "" : "s"}`],
    [/^5 个以上匹配岗位$/, () => "5+ matching jobs"],
    [/^(\d+)\s*个匹配岗位$/, (_, n) => `${n} matching job${n === "1" ? "" : "s"}`],
    [/^(\d+)\s*个地区轮流检索$/, (_, n) => `${n} regions rotated`],
    [/^(\d+)\s*个城市轮流检索$/, (_, n) => `${n} cities rotated`],
    [/^·\s*(\d+)\s*个城市轮流检索$/, (_, n) => `· ${n} cities rotated`],
    [/^今日\s*(\d+)\s*个$/, (_, n) => `${n} today`],
    [/^查看全部\s*(\d+)\s*个$/, (_, n) => `View all ${n}`],
    [/^共\s*(\d+)\s*个账号(.*)$/, (_, n, rest) => `${n} accounts${rest ? " " + translate(rest) : ""}`],
    [/^共\s*(\d+)\s*家公司，其中\s*(\d+)\s*家自动更新$/, (_, a, b) => `${a} companies (${b} auto-synced)`],
    [/^共导入\s*(\d+)\s*个，新增\s*(\d+)\s*个，收录\s*(\d+)\s*个$/, (_, a, b, c) => `Imported ${a} (${b} new, ${c} kept)`],
    [/^抓取完成：解析\s*(\d+)\s*条，新增\s*(\d+)\s*个岗位$/, (_, a, b) => `Fetch complete: ${a} parsed, ${b} new`],
    [/^浏览\s*(\d+)\s*个，收录\s*(\d+)\s*个$/, (_, a, b) => `Viewed ${a}, kept ${b}`],
    [/^检索\s*(\d+)\s*条，(\d+)\s*条为招聘$/, (_, a, b) => `Scanned ${a}, ${b} hiring posts`],
    [/^上次抓取\s*(\d+)\s*条$/, (_, n) => `Last fetch: ${n} items`],
    [/^飞书名单共\s*(\d+)\s*家，可在飞书中增删$/, (_, n) => `${n} companies in Feishu list (manage in Feishu)`],
    [/^已启用\s*(\d+)\s*\/\s*(\d+)$/, (_, a, b) => `${a} / ${b} enabled`],
    [/^已达上限\s*(\d+)\s*个$/, (_, n) => `Limit reached (${n})`],
    [/^最多\s*(\d+)\s*个$/, (_, n) => `Max ${n}`],
    [/^最多关注\s*(\d+)\s*个博主$/, (_, n) => `Maximum ${n} followed accounts`],
    [/^保留\s*(\d+)\s*天$/, (_, n) => `Keep ${n}d`],
    [/^·\s*(\d+)\s*分钟$/, (_, n) => `· ${n} min`],
    [/^(\d+)\s*家更新失败$/, (_, n) => `${n} failed`],
    [/^写入\s*(\d+)\s*条$/, (_, n) => `Write ${n} rows`],
    [/^已写入飞书\s*(\d+)\s*条（演示）$/, (_, n) => `Synced ${n} rows to Feishu (demo)`],
    [/^已写入飞书\s*(\d+)\s*条，(\d+)\s*条已存在$/, (_, a, b) => `Synced ${a} rows to Feishu (${b} already present)`],
    [/^已写入飞书\s*(\d+)\s*条$/, (_, n) => `Synced ${n} rows to Feishu`],
    [/^在库\s*([\d,]+)\s*个\s*·\s*今日评分\s*([\d,]+)\s*个$/, (_, a, b) => `${a} open · ${b} scored today`],
    [/^本月\s*(.+)$/, (_, rest) => `This month ${rest}`],
    [/^仅管理员可见\s*·\s*官网每\s*(\d+)\s*小时\s*·\s*X 每\s*(\d+)\s*小时\s*·\s*隐藏保留\s*(\d+)\s*天$/, (_, a, b, c) => `Admin only · Careers every ${a}h · X every ${b}h · Hidden kept ${c}d`],
    [/^单个隐藏岗位保留\s*(\d+)\s*天（到期后移出隐藏，仍在招的岗位会重新回到看板）；整家公司隐藏持续保留，直至恢复。推荐与评分也会据此避开同类公司。$/, (_, d) => `Single hidden jobs expire after ${d} day${d === "1" ? "" : "s"} (open ones return to the board). Hidden companies stay hidden until restored and steer future picks.`],
    [/^近 7 天检索预览：新增\s*(\d+)\s*条，其中\s*(\d+)\s*条由团队成员发布，已过滤\s*(\d+)\s*条猎头信息$/, (_, a, b, c) => `7-day preview: ${a} new (${b} from team members, ${c} recruiter posts filtered)`],
    [/^检索预览：识别到\s*(\d+)\s*个岗位，名称、地点与职位描述完整$/, (_, n) => `Preview: found ${n} job${n === "1" ? "" : "s"} with complete title, location, and JD`],
    [/^近 7 天每日新增岗位：(.+)$/, (_, rest) => `Daily new jobs (7d): ${rest.replace(/(\d+)\s*个/g, "$1")}`],
    [/^已脱敏\s*(\d+)\s*处$/, (_, n) => `${n} masked`],
    [/^脱敏\s*(\d+)\s*处$/, (_, n) => `Redacted (${n})`],
    [/^([^：·，、]+?)\s*(\d+)\s*处$/, (_, k, n) => (EXACT[k] ? `${EXACT[k]} (${n})` : `${k} (${n})`)],

    // Salary & score
    [/^匹配度：(.+)$/, (_, rest) => `Match: ${rest.split("，").map(p => { const m = p.trim().match(/^(.+?)\s+(\d+)$/); return m ? `${trToken(m[1])} ${m[2]}` : trToken(p.trim()); }).join(", ")}`],
    [/^匹配度\s*(\d+)$/, (_, s) => `Match ${s}`],
    [/^不低于\s*(\d+)\s*分$/, (_, n) => `≥ ${n}`],
    [/^约\s*([\d.–-]+)\s*万\/年以上$/, (_, y) => `~${y}0k CNY/yr+`],
    [/^约\s*([\d.–-]+)\s*万\/年$/, (_, y) => `~${y}0k CNY/yr`],
    [/^约合人民币\s*([\d.–-]+)\s*万\/年$/, (_, y) => `~${y}0k CNY/yr`],
    [/^年薪\s*([\d.]+)\s*万起$/, (_, y) => `${y}0k CNY/yr+`],
    [/^([\d,]+)\s*([^\s]+?)起$/, (_, n, unit) => `${n} ${trToken(unit)}+`],
    [/^刻度\s*([\d.–-]+)\s*万$/, (_, r) => `Scale ${r}×10k`],
    [/^最低接受\s*([^（]+?)（涨幅\s*([^）]+)）$/, (_, floor, delta) => `Min ${floor} (${delta})`],
    [/^最低接受\s*(.+)$/, (_, rest) => `Min ${trToken(rest)}`],
    [/^当前薪资，(.+)$/, (_, u) => `Current salary, ${trToken(u)}`],
    [/^当前薪资\s*(.+)$/, (_, rest) => `Current ${trToken(rest)}`],
    [/^当前最低接受\s*(.+?)；填写当前薪资后可拖动滑块$/, (_, rest) => `Current min ${trToken(rest)}; enter current salary to use the slider`],
    [/^(.+?)（低于薪资下限\s*([\d.]+)\s*万）$/, (_, tip, m) => `${tip} (below min ${m}×10k)`],
    [/^(.+?)，低于薪资下限\s*([\d.]+)\s*万，(.+)$/, (_, tip, m, s) => `${tip}, below min ${m}×10k, ${translate(s)}`],
    [/^自由度：(.+)$/, (_, v) => `WLB: ${trToken(v)}`],
    [/^0–20 人团队：(.+)$/, (_, v) => `0–20 teams: ${trToken(v)}`],
    [/^(.+?)\s*·\s*自由度：(.+?)\s*·\s*0–20 人团队：(.+)$/, (_, a, b, c) => `${translate(a)} · WLB: ${trToken(b)} · 0–20 teams: ${trToken(c)}`],
    [/^同类岗位(.*)$/, (_, rest) => `Comparable roles${rest ? " " + translate(rest) : ""}`],
    [/^薪资未公开，同类岗位(.*)$/, (_, rest) => `Salary undisclosed; comparable roles${rest ? " " + translate(rest) : ""}`],
    [/^该岗位公开薪资为\s*(.+)$/, (_, rest) => `Disclosed salary: ${trToken(rest)}`],

    // JD translation labels
    [/^检测到(.+?)职位描述，正在使用平台模型翻译为中文$/, (_, l) => `Detected ${trToken(l)} JD — translating to Chinese…`],
    [/^检测到(.+?)职位描述$/, (_, l) => `Detected ${trToken(l)} job description`],
    [/^当前为(.+?)原文$/, (_, l) => `Showing original ${trToken(l)}`],
    [/^已由(.+?)译为中文$/, (_, l) => `Translated from ${trToken(l)} to Chinese`],
    [/^(.+?)原文\s*·\s*可翻译$/, (_, l) => `${trToken(l)} original · translatable`],
    [/^(.+?)原文$/, (_, l) => `Original ${trToken(l)}`],

    // Sources, modals, and toasts
    [/^正在打开(.+?)…$/, (_, s) => `Opening ${trToken(s)}…`],
    [/^正在解析\s*(\d+)\s*个岗位并评分…$/, (_, n) => `Parsing & scoring ${n} job${n === "1" ? "" : "s"}…`],
    [/^登录：(.+)$/, (_, s) => `Sign in: ${trToken(s)}`],
    [/^登录(.+)$/, (_, s) => `Sign in to ${trToken(s)}`],
    [/^完成(.+?)安全验证$/, (_, s) => `Complete ${trToken(s)} verification`],
    [/^在(.+?)的页面中输入文字$/, (_, s) => `Type in ${trToken(s)}`],
    [/^(.+?)的页面$/, (_, s) => `${trToken(s)} page`],
    [/^(.+?)不支持自动访问，账号存在被限制的风险。系统仅浏览页面，每页停留\s*(\d+)\s*秒；如遇安全验证将立即停止，等待您处理。$/, (_, s, sec) => `${trToken(s)} does not support automated access and may restrict accounts. We only browse pages (${sec}s pause) and stop immediately on verification checks.`],
    [/^系统将在此窗口打开(.+?)的登录页面，请使用您的个人账号登录，支持手机 App 扫码。登录信息加密保存，仅供您本人检索岗位使用。登录后系统将于(.+?)\s*自动检索并完成匹配评分。$/, (_, s, sched) => `We will open ${trToken(s)} here. Sign in with your personal account (QR code supported). Credentials stay encrypted for your searches only. Auto-search runs ${trToken(sched)}.`],
    [/^已启用(.+?)，首次检索约需\s*(\d+)\s*分钟$/, (_, s, m) => `Enabled ${trToken(s)} — first run takes ~${m} min`],
    [/^已启用\s*(.+)$/, (_, s) => `Enabled ${trToken(s)}`],
    [/^已停用(.+?)：停止检索，相关岗位不再显示$/, (_, s) => `Disabled ${trToken(s)}: search paused and roles hidden`],
    [/^已停用\s*(.+)$/, (_, s) => `Disabled ${trToken(s)}`],
    [/^已保存(.+?)配置$/, (_, s) => `Saved ${trToken(s)} settings`],
    [/^已退出(.*)，系统将不再使用您的账号进行检索$/, (_, s) => `Signed out${s ? " of " + trToken(s) : ""}; your account will no longer be used`],
    [/^已关注\s*@([\w]+)，将于下次检索时同步其最新内容$/, (_, h) => `Followed @${h} — syncs on next check`],
    [/^已关注\s*@([\w]+)$/, (_, h) => `Followed @${h}`],
    [/^已关注\s*(.+?)，并同步至飞书名单$/, (_, c) => `Followed ${c} and synced to Feishu`],
    [/^已关注\s*(.+?)，将于下次更新时同步其岗位$/, (_, c) => `Followed ${c} — syncs on next update`],
    [/^已关注\s*(.+?)，正在检索其招聘页面$/, (_, c) => `Followed ${c} — scanning careers page`],
    [/^已恢复\s*(.+)$/, (_, c) => `Restored ${c}`],
    [/^已解绑(.+)$/, (_, l) => `Unlinked ${trToken(l)}`],
    [/^已加入看板：(.+)$/, (_, r) => `Added to board: ${r}`],
    [/^已隐去：(.+)$/, (_, k) => `Masked: ${joinList(k)}`],
    [/^已记录：(.+)$/, (_, k) => `Noted: ${joinList(k)}`],
    [/^已配置（(数据库|环境变量)\s+(.+?)），留空保留原值$/, (_, src, mask) => `Configured (${src === "数据库" ? "DB" : "env"} ${mask}); leave blank to keep`],
    [/^可使用账号\s*(.+?)\s*及密码登录$/, (_, u) => `Sign in with username ${u} and password`],
    [/^密码设置成功，可使用账号\s*(.+?)\s*登录$/, (_, u) => `Password set. You can sign in as ${u}`],
    [/^(.+?)，账号创建成功。经管理员审核后即可登录。$/, (_, n) => `${n}, account created. Sign in after admin approval.`],
    [/^(.+?)，经管理员审核后，即可使用相同方式登录。$/, (_, n) => `${n}, once approved by an admin you can sign in the same way.`],
    [/^验证码已发送，请查收邮件；如需重新获取，请等待\s*(\d+)\s*秒$/, (_, s) => `Code sent. Wait ${s}s before requesting another.`],
    [/^文件大小不能超过\s*(\d+)\s*MB$/, (_, m) => `File size cannot exceed ${m} MB`],
    [/^未找到「(.+?)」，请使用城市或国家的中文名称$/, (_, v) => `"${v}" not found. Try a city or country name.`],
    [/^回复\s*(.+?)，对方可在设置页面查看$/, (_, u) => `Reply to ${u} (visible in their Settings)`],
    [/^请先绑定其他登录方式或设置密码，再解绑当前(.+)$/, (_, l) => `Link another sign-in method or set a password before unlinking ${trToken(l)}`],
    [/^支持公开网页（HTML \/ JSON-LD）、RSS \/ Atom 订阅或 JSON 接口\s*·\s*(.+)$/, (_, s) => `Public web (HTML / JSON-LD), RSS / Atom, or JSON API · ${translate(s)}`],
    [/^当前岗位来源：(.+?)。如需增加关键词或公司，请直接告知。$/, (_, s) => {
      const items = s.split("、").map(part => {
        const m = part.trim().match(/^(.+?)\s+(\d+)\s*个$/);
        return m ? `${trToken(m[1])} (${m[2]})` : trToken(part.trim());
      });
      return `Current job sources: ${items.join(", ")}. Let me know if you want to add keywords or companies.`;
    }],
    [/^(.+?)\s+已在跟踪范围内，来源为(.+?)，(.+?)同步。$/, (_, co, src, ago) => `${co} is already tracked from ${trToken(src)}, synced ${trToken(ago)}.`],
    [/^邮件已撰写完成，内容依据您的(.+?)选取了契合度最高的两点。发送前请修改署名。$/, (_, r) => `Email drafted using the two strongest matches from your ${trToken(r)}. Please replace the sign-off before sending.`],
    [/^(.+?)\s*的匹配评分为\s*(\d+)\s*分。(.+?)匹配度最高（(\d+)），(.+?)（(\d+)）与(.+?)（(\d+)）相对偏低。([\s\S]*)$/, (_, co, tot, top, topS, l1, l1S, l2, l2S, rest) => `${co} scores ${tot}. Highest: ${trToken(top)} (${topS}); lower: ${trToken(l1)} (${l1S}) and ${trToken(l2)} (${l2S}).${rest.replace(/\n\n投递前建议准备：/, "\n\nPrep tips before applying: ")}`],
    [/^(公开评价较少，暂不评分。)?内容整理自公开网页与员工社区，仅供参考(.*)$/, (_, few, rest) => `${few ? "Limited public reviews — not scored yet. " : ""}Compiled from public web sources and employee communities for reference only${rest ? translate(rest) : ""}`],
    [/^将恢复\s*(\d+)\s*个岗位：(.+)$/, (_, n, list) => `Will restore ${n} job${n === "1" ? "" : "s"}: ${list}`],
    [/^将折叠\s*(\d+)\s*个岗位：(.+)$/, (_, n, list) => `Will hide ${n} job${n === "1" ? "" : "s"}: ${list}`],
    [/^新增折叠\s*(\d+)\s*个可见岗位$/, (_, n) => `Hides ${n} visible job${n === "1" ? "" : "s"}`],
    [/^恢复\s*(\d+)\s*个岗位$/, (_, n) => `Restores ${n} job${n === "1" ? "" : "s"}`],
    [/^，预计新增折叠\s*(\d+)\s*个、恢复\s*(\d+)\s*个岗位$/, (_, f, r) => `, ~${f} hidden and ${r} restored`],
    [/^，预计新增折叠\s*(\d+)\s*个岗位$/, (_, f) => `, ~${f} hidden`],
    [/^，预计恢复\s*(\d+)\s*个岗位$/, (_, r) => `, ~${r} restored`],
    [/^，(\d+)\s*家公司已同步至飞书名单$/, (_, n) => `, ${n} companies synced to Feishu`],
    [/^已保存(.+?)，正在对岗位进行评分$/, (_, l) => `Saved ${l} — scoring jobs`],
    [/^已保存(.+?)，正在根据新的偏好重新评分$/, (_, l) => `Saved ${l} — re-scoring with new preferences`],
    [/^(.+?)，正在检索\s*(\d+)\s*家公司的招聘页面$/, (_, s, n) => `${translate(s)} — scanning ${n} careers page${n === "1" ? "" : "s"}`],
    [/^部分(.+?)删除失败，请稍后重试$/, (_, w) => `Some ${w} failed to delete. Please retry.`],
    [/^仅保留(.+?)的岗位$/, (_, c) => `Keep only jobs in ${joinCities(c)}`],
    [/^排除(.+?)的岗位$/, (_, c) => `Exclude jobs in ${joinCities(c)}`],
    [/^恢复推荐(.+?)的岗位$/, (_, c) => `Resume recommending jobs in ${joinCities(c)}`],
    [/^关键词屏蔽(.+)$/, (_, w) => `Block keywords: ${joinList(w)}`],
    [/^X 增加检索\s*(.+)$/, (_, w) => `Add X keywords: ${w}`],
    [/^可以。X 将增加检索\s*(.+?)，仍仅采纳团队成员及公司招聘专员发布的信息。$/, (_, w) => `Got it. X will also search ${joinList(w)}, keeping only team members and recruiters.`],
    [/^可以。系统将跟踪\s*(.+?)\s*的招聘页面，并在页面改版时自动适配。$/, (_, l) => `Got it. We'll track ${l}'s careers page and adapt if its layout changes.`],
    [/^跟踪\s*(.+?)\s*的招聘页面$/, (_, l) => `Track ${l}'s careers page`],
    [/^请为我撰写一封致\s*(.+?)\s*负责人的邮件$/, (_, co) => `Draft an outreach email to ${co}`],
    [/^请说明「(.+?)」的评分依据，并提供准备建议$/, (_, j) => `Explain the score for "${j}" and prep tips`],
    [/^请说明「(.+?)」岗位的评分依据$/, (_, j) => `Explain the score for "${j}"`],
    [/^查看分析：(.+)$/, (_, s) => `View analysis: ${s}`],
    [/^查看\s*(.+)$/, (_, s) => `View ${s}`],
    [/^关注\s*\+「(.+?)」$/, (_, x) => `Follow +"${x}"`],
    [/^关注\s*−「(.+?)」$/, (_, x) => `Unfollow −"${x}"`],
    [/^删除\s*「(.+?)」$/, (_, x) => `Delete "${x}"`],
    [/^确定删除「(.+?)」$/, (_, x) => `Confirm delete "${x}"`],
    [/^删除\s*(.+)$/, (_, x) => `Delete ${trToken(x)}`],
    [/^移除账号：(.+)$/, (_, u) => `Remove account: ${u}`],
    [/^移除账号$/, () => "Remove account"],
    [/^账号\s*·\s*(\d+)$/, (_, n) => `Accounts · ${n}`],
    [/^移除\s*(.+)$/, (_, x) => `Remove ${trToken(x)}`],
    [/^取消关注\s*(.+)$/, (_, x) => `Unfollow ${x}`],
    [/^停用(.+)$/, (_, k) => `Disable ${trToken(k)}`],
    [/^启用(.+)$/, (_, k) => `Enable ${trToken(k)}`],
    [/^排除(.+)$/, (_, k) => `Exclude ${trToken(k)}`],
    [/^纳入(.+)$/, (_, k) => `Include ${trToken(k)}`],
    [/^(.+?)\s*·\s*点击选择偏好$/, (_, w) => `${trToken(w)} · click to set weight`],
    [/^(.+?)\s*偏好$/, (_, k) => `${trToken(k)} preference`],
    [/^已纳入\s*·\s*点击排除$/, () => "Included · click to exclude"],
    [/^已排除\s*·\s*点击纳入$/, () => "Excluded · click to include"],
    [/^已添加\s*·\s*(.+)$/, (_, m) => `Added · ${translate(m)}`],
    [/^所在地：(.+)$/, (_, c) => `Based in: ${EXACT[c] || c}`],
    [/^备注：(.+)$/, (_, n) => `Note: ${n}`],
    [/^来源：(.+)$/, (_, s) => `Source: ${s}`],
    [/^隐藏原因：(.+)$/, (_, r) => `Hide reason: ${translate(r)}`],
    [/^(.+?)（暂无足够的公开评价，为系统估计）$/, (_, h) => `${translate(h)} (limited public data — estimated)`],
    [/^公司官网(.+?)更新一次；$/, (_, s) => `Company careers sync ${trToken(s).toLowerCase()}; `],
    [/^(公司官网.*?)(招聘网站于)(.+?)自动检索，每次最多浏览\s*(\d+)\s*个岗位。检索使用您的个人账号，登录信息加密保存，仅供您本人使用。$/, (_, head, _mid, sched, n) => `${translate(head)}${head.endsWith("；") ? "" : " "}Job boards auto-search ${trToken(sched).replace(/^Daily/, "daily")} (up to ${n} jobs per run). Searches use your personal account with encrypted credentials.`],
    [/^(.+?)\s*·\s*新发现公司$/, (_, rest) => `${translate(rest)} · New company`],
    [/^·\s*X\s+(.+)$/, (_, k) => `· X ${trToken(k)}`],
    [/^来自聊天\s*·\s*(.+)$/, (_, t) => `From chat · ${t}`],
    [/^来自\s*(\d+)\s*次隐藏\s*·\s*(.+)$/, (_, n, t) => `From ${n} hide${n === "1" ? "" : "s"} · ${trToken(t)}`],
    [/^(.+?)\s*·\s*保留\s*(\d+)\s*天$/, (_, t, d) => `${translate(t)} · Keep ${d}d`],
    [/^(.+?)\s*·\s*不再显示该公司$/, (_, t) => `${translate(t)} · Hide company`],
    [/^(.+?)（3 周内发布）$/, (_, p) => `${p.includes("轮流检索") ? translate(p) : joinCities(p)} (posted within 3 wks)`],
    [/^(.+?)\s*·\s*3 周内发布$/, (_, p) => `${p.includes("轮流检索") ? translate(p) : joinCities(p)} · posted within 3 wks`],
    [/^(.+?)等\s*(\d+)\s*地$/, (_, list, n) => `${joinCities(list)} + ${n} total`],
    [/^(.+?)\s*·\s*已隐藏$/, (_, s) => `${s} · Hidden`],

    // API f-string error details
    [/^X 平台不存在账号 @(.+)$/, (_, h) => `X account @${h} not found`],
    [/^关注数量已达上限（(\d+) 家），请先在设置中移除部分公司$/, (_, n) => `Follow limit reached (${n}). Remove a company in Settings first.`],
    [/^尝试次数过多，请在\s*(\d+)\s*分钟后重试$/, (_, m) => `Too many attempts. Try again in ${m} minute${m === "1" ? "" : "s"}.`],
    [/^写入飞书失败：(.+)$/, (_, e) => `Failed to write to Feishu: ${e}`],
    [/^导入失败：(.+)$/, (_, e) => `Import failed: ${e}`],
    // Additional UI metrics, logs, tooltips, and status patterns
    [/^(\d{1,2})\/(\d{1,2})\s*·\s*(\d+)\s*个$/, (_, m, d, n) => `${MONTHS_EN[Number(m) - 1] || m} ${Number(d)} · ${n} job${n === "1" ? "" : "s"}`],
    [/^(方向|技能|职级|风评|自由|条件)\s*(\d+)$/, (_, k, n) => `${trToken(k)} ${n}`],
    [/^(.+?)\s*·\s*¥([\d.,]+)$/, (_, k, v) => `${trToken(k)} · ¥${v}`],
    [/^每\s*(\d+)\s*小时$/, (_, n) => `Every ${n}h`],
    [/^(\d+)\s*分钟$/, (_, n) => `${n} min`],
    [/^最近\s*(\d+)\s*次$/, (_, n) => `Last ${n} runs`],
    [/^已加载\s*(\d+)\s*\/\s*共\s*(\d+)\s*[次条]$/, (_, a, b) => `Loaded ${a} of ${b}`],
    [/^共\s*(\d+)\s*次$/, (_, n) => `${n} run${n === "1" ? "" : "s"} total`],
    [/^共\s*(\d+)\s*条$/, (_, n) => `${n} entr${n === "1" ? "y" : "ies"} total`],
    [/^加载更早的记录（还有\s*(\d+)\s*[次条]）$/, (_, n) => `Load earlier (${n} more)`],
    [/^(\d+)\s*个待审核$/, (_, n) => `${n} pending review`],
    [/^(\d+)\s*人$/, (_, n) => `${n} user${n === "1" ? "" : "s"}`],
    [/^·\s*(\d+)\s*次调用失败$/, (_, n) => `· ${n} failed call${n === "1" ? "" : "s"}`],
    [/^已修改\s*(\d+)\s*项$/, (_, n) => `Modified ${n} item${n === "1" ? "" : "s"}`],
    [/^手动检索\s*X\s*×\s*(\d+)$/, (_, n) => `Manual X search × ${n}`],
    [/^手动检索招聘网站：(.+)$/, (_, s) => `Manual board search: ${trToken(s)}`],
    [/^浏览\s*(\d+)\s*个，收录\s*(\d+)\s*个，查阅\s*(\d+)\s*家公司$/, (_, a, b, c) => `Viewed ${a}, kept ${b}, checked ${c} companies`],
    [/^检索\s*(\d+)\s*条，其中\s*(\d+)\s*条为招聘信息$/, (_, a, b) => `Scanned ${a}, ${b} hiring posts`],
    [/^更新\s*(\d+)\s*家，新增岗位\s*(\d+)\s*个，(\d+)\s*家失败$/, (_, a, b, c) => `Updated ${a} companies, ${b} new jobs, ${c} failed`],
    [/^更新\s*(\d+)\s*家，新增岗位\s*(\d+)\s*个$/, (_, a, b) => `Updated ${a} companies, ${b} new jobs`],
    [/^(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*·\s*公司官网每\s*(\d+)\s*小时更新一次，X 与招聘网站每日\s*(.+?)\s*更新$/, (_, m, d, h, times) => `${MONTHS_EN[Number(m) - 1] || m} ${Number(d)} · Careers sync every ${h}h; X & job boards daily at ${times.replace(/、/g, ", ")}`],
    [/^审核通过账号：(.+)$/, (_, u) => `Approved account: ${u}`],
    [/^上传文件：(.+)$/, (_, f) => `Upload file: ${translate(f)}`],
    [/^脱敏\s*\((\d+)\)$/, (_, n) => `Redacted (${n})`],
    [/^，参考\s*(.+)$/, (_, s) => `, e.g. ${joinCities(s)}`],
    [/^([^、，]+?)(需登录|待验证|已失效)$/, (_, s, st) => `${trToken(s)} ${st === "需登录" ? "sign-in required" : st === "待验证" ? "verification required" : "expired"}`],
    [/^超出最大行数上限（当前\s*(\d+)\s*行，最多\s*(\d+)\s*行）$/, (_, cur, max) => `Exceeds max line limit (${cur} lines, max ${max})`],
    [/^超出最大体积上限（当前\s*(\d+)\s*字节，最多\s*(\d+)\s*字节）$/, (_, cur, max) => `Exceeds max size limit (${cur} bytes, max ${max})`],
    [/^：(.+)$/, (_, rest) => `: ${translate(rest)}`],
  ];

  // Safe delimiter-based translation for short UI metadata strings only.
  function translateComposite(s) {
    // Strip optional leading/trailing `· ` separator so e.g. `· 香港 · 4 小时前` matches cleanly.
    let pre = "", post = "", body = s;
    const lm = body.match(/^(·\s*)/);
    if (lm) { pre = lm[1]; body = body.slice(lm[1].length); }
    const rm = body.match(/(\s*·)$/);
    if (rm) { post = rm[1]; body = body.slice(0, -rm[1].length); }
    if ((lm || rm) && CJK_RE.test(body)) {
      const solo = translateAtom(body);
      if (solo !== body && !CJK_RE.test(solo)) return pre + solo + post;
    }
    for (const [sep, outSep] of [[" · ", " · "], ["，", ", "], ["、", ", "]]) {
      if (!body.includes(sep)) continue;
      const parts = body.split(sep);
      if (parts.length < 2 || parts.length > 8) continue;
      const mapped = parts.map(p => {
        const t = p.trim();
        if (!t || !CJK_RE.test(t)) return { ok: true, hit: false, val: p };
        const hit = translateAtom(t);
        if (hit !== t && !CJK_RE.test(hit)) return { ok: true, hit: true, val: hit };
        return { ok: false, hit: false, val: p };
      });
      if (mapped.every(x => x.ok)) {
        return pre + mapped.map(x => x.val).join(outSep) + post;
      }
      // For ` · ` metadata tuples (e.g. `阿里巴巴 · 北京 · 薪资未公开`), keep unknown
      // proper nouns untouched while still translating known metadata parts.
      if (sep === " · " && mapped.some(x => x.hit)) {
        return pre + mapped.map(x => x.val).join(outSep) + post;
      }
    }
    return s;
  }

  function translateAtom(s) {
    if (EXACT[s]) return EXACT[s];
    for (const [re, fn] of PATTERNS) {
      const m = s.match(re);
      if (m) return fn(...m);
    }
    // Common trailing punctuation lookup (e.g. `来源：`, `未设置。`)
    const tailMatch = s.match(/^(.+?)([：:。…!！?？])$/);
    if (tailMatch && EXACT[tailMatch[1]]) {
      const pMap = { "：": ":", ":": ":", "。": ".", "…": "…", "!": "!", "！": "!", "?": "?", "？": "?" };
      return EXACT[tailMatch[1]] + pMap[tailMatch[2]];
    }
    return s;
  }

  function translate(raw) {
    if (raw == null) return "";
    const str = String(raw);
    if (!NEEDS_TR_RE.test(str)) return str;
    const m = str.match(/^(\s*)([\s\S]*?)(\s*)$/);
    const lead = m[1], core = m[2], trail = m[3];
    let out = translateAtom(core);
    if (out === core) out = translateComposite(core);
    // Handle `Label：Value` when Label is a known UI key.
    if (out === core) {
      const kv = core.match(/^([^：:]{1,18})([：:])\s*([\s\S]+)$/);
      if (kv && EXACT[kv[1].trim()]) {
        out = `${EXACT[kv[1].trim()]}: ${translateAtom(kv[3].trim())}`;
      }
    }
    return lead + out + trail;
  }

  // Persistence & state
  function readLang() {
    try {
      const v = localStorage.getItem(STORE_KEY);
      return v === "en" ? "en" : "zh";
    } catch {
      return "zh";
    }
  }

  let lang = readLang();
  const listeners = new Set();
  const origText = new WeakMap();
  const lastText = new WeakMap();
  const origAttr = new WeakMap();
  const lastAttr = new WeakMap();
  let observer = null;
  let started = false;
  let applying = false;

  function syncHtmlAttr() {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
    document.documentElement.dataset.lang = lang;
  }

  function isSkippedNode(el) {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (SKIP_TAGS.has(cur.tagName)) return true;
      if (cur.hasAttribute("data-no-i18n")) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function isInNoI18n(el) {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hasAttribute("data-no-i18n")) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function processTextNode(node) {
    const parent = node.parentElement;
    if (!parent || isSkippedNode(parent)) return;
    const cur = node.nodeValue;
    if (!cur || (!origText.has(node) && !NEEDS_TR_RE.test(cur))) return;
    // If app mutated text node directly, refresh original cache.
    if (!origText.has(node) || cur !== lastText.get(node)) {
      origText.set(node, cur);
    }
    const orig = origText.get(node);
    const dataEn = parent.children.length === 0 ? parent.getAttribute("data-en") : null;
    const next = lang === "en" ? (dataEn || translate(orig)) : orig;
    if (cur !== next) node.nodeValue = next;
    lastText.set(node, next);
  }

  function processElementAttrs(el) {
    if (!el || el.nodeType !== 1 || el.tagName === "SCRIPT" || el.tagName === "STYLE" || isInNoI18n(el)) return;
    let oMap = origAttr.get(el);
    let lMap = lastAttr.get(el);
    for (const attr of ATTRS) {
      if (!el.hasAttribute(attr)) continue;
      const cur = el.getAttribute(attr);
      if (cur == null) continue;
      if (!oMap || !(attr in oMap) || cur !== lMap[attr]) {
        if (!NEEDS_TR_RE.test(cur) && (!oMap || !(attr in oMap))) continue;
        if (!oMap) { oMap = {}; origAttr.set(el, oMap); }
        if (!lMap) { lMap = {}; lastAttr.set(el, lMap); }
        oMap[attr] = cur;
      }
      const orig = oMap[attr];
      const next = lang === "en" ? translate(orig) : orig;
      if (cur !== next) el.setAttribute(attr, next);
      lMap[attr] = next;
    }
  }

  function applyTree(root) {
    if (!root) return;
    const prev = applying;
    applying = true;
    try {
      if (root.nodeType === 3) {
        processTextNode(root);
        return;
      }
      if (root.nodeType === 1) {
        processElementAttrs(root);
        if (root.tagName === "TITLE") {
          for (const child of root.childNodes) {
            if (child.nodeType === 3) processTextNode(child);
          }
          return;
        }
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
        let n = walker.nextNode();
        while (n) {
          if (n.nodeType === 3) processTextNode(n);
          else processElementAttrs(n);
          n = walker.nextNode();
        }
      } else if (root.nodeType === 9) {
        const titleEl = root.querySelector("title");
        if (titleEl) applyTree(titleEl);
        if (root.body) applyTree(root.body);
      }
    } finally {
      applying = prev;
    }
  }

  function onMutations(records) {
    if (applying || lang !== "en") return;
    for (const r of records) {
      if (r.type === "characterData") {
        processTextNode(r.target);
      } else if (r.type === "attributes") {
        if (ATTRS.includes(r.attributeName)) processElementAttrs(r.target);
      } else if (r.type === "childList") {
        for (const node of r.addedNodes) applyTree(node);
      }
    }
  }

  function start() {
    if (started) return;
    started = true;
    syncHtmlAttr();
    applyTree(document);
    observer = new MutationObserver(onMutations);
    observer.observe(document.documentElement, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ATTRS,
    });
  }

  function set(next) {
    const target = next === "en" ? "en" : "zh";
    if (target === lang) return;
    lang = target;
    try { localStorage.setItem(STORE_KEY, lang); } catch { /* storage blocked */ }
    syncHtmlAttr();
    if (observer) observer.disconnect();
    applyTree(document);
    if (observer) {
      observer.observe(document.documentElement, {
        subtree: true,
        childList: true,
        characterData: true,
        attributes: true,
        attributeFilter: ATTRS,
      });
    }
    listeners.forEach(fn => {
      try { fn(lang); } catch { /* listener error should not break toggle */ }
    });
  }

  function formatClockDate(d) {
    if (lang === "en") {
      return `${MONTHS_EN[d.getMonth()]} ${d.getDate()}<span class="clock-year">, ${d.getFullYear()}</span>`;
    }
    return `<span class="clock-year">${d.getFullYear()} 年 </span>${d.getMonth() + 1} 月 ${d.getDate()} 日`;
  }

  syncHtmlAttr();

  window.I18N = {
    get lang() { return lang; },
    isEn: () => lang === "en",
    t: s => (lang === "en" ? translate(s) : String(s ?? "")),
    set,
    toggle: () => set(lang === "en" ? "zh" : "en"),
    apply: applyTree,
    start,
    onChange: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    formatClockDate,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
