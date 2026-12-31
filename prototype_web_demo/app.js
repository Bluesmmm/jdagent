// 您的专属求职助手：看板、问询、Ask Me、设置、数据源和管理员的平台页（配色和格调参考 Anthropic 官网）。
// 由后端提供时（data.js 里 DEMO_API = true）读写服务器；直接打开文件时是纯前端演示，状态只在内存里。
(function () {
  "use strict";

  /* ---------- Constants ---------- */
  // Places and salary units come from the server: each account has its own directions, company types and regions
  // (any profession, anywhere), and its own salary unit. Opened as a plain file, the demo falls back to a few.
  const PLACES = window.DEMO_PLACES || [];
  const COUNTRIES = window.DEMO_COUNTRIES || [];
  const UNITS = window.DEMO_UNITS || [{ key: "CNY-year", label: "万元/年", cnyYear: 10000, max: 150, step: 1 }];
  const OWN_MAX = { directions: 12, companyTypes: 10, cities: 16, following: 30, bloggers: 30 };
  const DIMS = [
    ["direction", "方向", "岗位方向与您的目标方向的一致程度"],
    ["skills", "技能", "职位要求与您简历内容的契合程度"],
    ["seniority", "职级", "您的资历与该职级的匹配程度"],
    ["reputation", "公司风评", "公司实力、管理与团队氛围的公开评价"],
    ["freedom", "自由度", "工作强度、作息弹性与远程办公的公开评价"],
    ["constraints", "硬性条件", "地区、工签、语言等硬性要求的满足情况"]
  ];
  const WEAK_DIM = 70;
  // 公司风评 and 自由度 have a scale of their own (75 良好, 60 中等: prefs.freedom_level).
  function isWeak(key, v) { return v < (key === "reputation" || key === "freedom" ? 60 : WEAK_DIM); }
  const DEFAULT_LIMIT = 6;
  // "Today" follows the real date, so the clock, the report header and the report file name agree. The jobs are demo data.
  const NOW = new Date();
  const TODAY = {
    iso: `${NOW.getFullYear()}-${pad2(NOW.getMonth() + 1)}-${pad2(NOW.getDate())}`,
    day: String(NOW.getDate()),
    month: ["一月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "十一月", "十二月"][NOW.getMonth()],
    week: ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][NOW.getDay()]
  };
  const TRACKED_COMPANIES = window.DEMO_SYNC?.trackedCompanies ?? 68;
  const SHORT_NAMES = {
    "Microsoft Research Asia (MSRA)": "MSRA",
    "月之暗面 Moonshot AI": "月之暗面",
    "Anthropic (APAC / Remote-Hybrid)": "Anthropic",
    "HKGAI (香港生成式人工智能研发中心)": "HKGAI",
    "Manus AI (Singapore HQ)": "Manus AI"
  };
  const SOURCE_LABELS = { "X 团队直招": "X 直招", "官网直采": "官网", "地区招聘站": "招聘站", "CUA / LinkedIn": "LinkedIn", "手动添加": "手动添加" };
  const reducedMotion = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  const ICONS = {
    star: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
    thumbsUp: '<path d="M14 9V5a3 3 0 0 0-3-3l-4 9v11h11.28a2 2 0 0 0 2-1.7l1.38-9a2 2 0 0 0-2-2.3zM7 22H4a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2h3"/>',
    eyeOff: '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/>',
    send: '<line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>',
    arrowUpRight: '<line x1="7" y1="17" x2="17" y2="7"/><polyline points="7 7 17 7 17 17"/>',
    x: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
    check: '<polyline points="20 6 9 17 4 12"/>',
    search: '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.2" y2="16.2"/>',
    sliders: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
    sun: '<circle cx="12" cy="12" r="4.5"/><line x1="12" y1="1.5" x2="12" y2="3.5"/><line x1="12" y1="20.5" x2="12" y2="22.5"/><line x1="4.2" y1="4.2" x2="5.6" y2="5.6"/><line x1="18.4" y1="18.4" x2="19.8" y2="19.8"/><line x1="1.5" y1="12" x2="3.5" y2="12"/><line x1="20.5" y1="12" x2="22.5" y2="12"/><line x1="4.2" y1="19.8" x2="5.6" y2="18.4"/><line x1="18.4" y1="5.6" x2="19.8" y2="4.2"/>',
    moon: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
    chevronDown: '<polyline points="6 9 12 15 18 9"/>',
    chevronLeft: '<polyline points="15 18 9 12 15 6"/>',
    chevronRight: '<polyline points="9 18 15 12 9 6"/>',
    info: '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>',
    rotate: '<polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>',
    play: '<polygon points="6 4 20 12 6 20 6 4"/>',
    fileText: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
    upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>',
    copy: '<rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    shieldCheck: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 10"/>',
    code: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    target: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
    arrowRight: '<line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/>',
    message: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    trash: '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
    plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    pin: '<path d="M20 10c0 6.5-8 12-8 12s-8-5.5-8-12a8 8 0 0 1 16 0z"/><circle cx="12" cy="10" r="3"/>',
    building: '<rect x="5" y="2.5" width="14" height="19" rx="2"/><path d="M9.5 21.5v-4h5v4"/><path d="M9 7h.01M12 7h.01M15 7h.01M9 10.5h.01M12 10.5h.01M15 10.5h.01M9 14h.01M12 14h.01M15 14h.01"/>',
    compass: '<circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>',
    arrowUp: '<line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/>',
    plug: '<path d="M9 2v6"/><path d="M15 2v6"/><path d="M12 17v5"/><path d="M5 8h14"/><path d="M6 11V8h12v3a6 6 0 1 1-12 0z"/>',
    chart: '<line x1="5" y1="20" x2="5" y2="13"/><line x1="12" y1="20" x2="12" y2="5"/><line x1="19" y1="20" x2="19" y2="10"/>',
    github: '<path d="M9 19c-4.3 1.4-4.3-2.5-6-3m12 5v-3.5c0-1 .1-1.4-.5-2 2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1.1-.3-3.5 1.3a12.3 12.3 0 0 0-6.2 0C6.5 2.8 5.4 3.1 5.4 3.1a4.2 4.2 0 0 0-.1 3.2A4.6 4.6 0 0 0 4 9.5c0 4.6 2.7 5.7 5.5 6-.6.6-.6 1.2-.5 2V21"/>',
    mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><polyline points="3 7 12 13 21 7"/>',
    download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    alert: '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>',
    menu: '<line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/>',
    paperclip: '<path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
    loader: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>'
  };

  /* ---------- State ---------- */
  const prefersDark = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const PREFS = window.DEMO_PREFS;
  // Served by the backend, data.js sets DEMO_API and DEMO_STATE; opened as a plain file it stays a demo.
  const API = window.DEMO_API === true;
  const SAVED = window.DEMO_STATE || null;
  const SYNC = window.DEMO_SYNC;

  const state = {
    theme: prefersDark ? "dark" : "light",
    jobs: window.DEMO_JOBS.map(j => ({ ...j })),
    resumes: window.DEMO_RESUMES.map(r => ({ ...r })),
    prefSuggestions: PREFS.suggestions.map(s => ({ ...s })),
    settings: cloneSettings(PREFS.settings), // the saved preferences
    settingsDraft: null, // editable copy while 设置 is open, or was left with changes not saved
    footShown: false,
    chatOpen: false,
    chat: [],
    chatTyping: false,
    chatToEnd: false,
    bubble: { side: "right", y: null }, // where the Ask Me bubble is docked; y = null means the default bottom corner
    bookmarked: new Set(SAVED ? SAVED.bookmarked : ["job-1", "job-2"]),
    hidden: new Set(SAVED ? SAVED.hidden : []),
    liked: new Set(SAVED ? SAVED.liked : ["job-1"]),
    pushed: new Set(SAVED ? SAVED.pushed : ["job-3"]),
    seg: "all", // all | pick (精选) | bookmarked | hidden
    fCity: "", // 筛选: one city, or "" for all
    fSource: "", // web | x | boss | maimai | linkedin | manual, or ""
    fCond: "", // new (新发现公司) | visa (支持工签), or ""
    search: "",
    sortBy: "match", // match | latest
    showAll: false,
    filterOpen: false,
    drawerJobId: null,
    sheet: null, // "report" | "prefs": the other two things the drawer can show
    detailTab: "overview", // overview | resume
    openFacts: new Set(),
    looking: null, // the job whose company and pay the server is looking into (loadFacts)
    jdByJob: {}, // {lang, langLabel, needsTranslation, original, translated, looking, error, loading, showOriginal}
    resumeByJob: {},
    feishuIds: null,
    addOpen: false,
    manualCity: null, // null = read it from the pasted page
    companySuggestions: ((window.DEMO_NEW_COMPANIES || {}).items || []).map(s => ({ ...s })), // 推荐新公司: the batch on the page
    companyPick: window.DEMO_NEW_COMPANIES || {}, // and what your list has in common, the batch's kind, whether the next is being found
    following: (window.DEMO_FOLLOWING || []).map(f => ({ ...f })), // 关注的公司, with what the board found for each
    hides: window.DEMO_HIDES || { items: [], avoid: [] }, // 隐藏记录: what was hidden, why, and what it has in common
    asking: null, // the one the panel at the foot of the page asks about: a hides item, with `undo` or `everywhere`
    weightMenu: null, // {field, key} while a 求职意向 weight menu is open
    placeOpen: false, // whether the region picker dropdown is open
    placeQuery: "",
    tour: null, // {step} while the first-time feature tutorial is open
    bloggers: (window.DEMO_BLOGGERS || []).map(b => ({ ...b })), // X 博主 you follow
    bloggerPick: window.DEMO_BLOGGER_PICK || { items: (window.DEMO_BLOGGER_SUGGESTIONS || []).map(b => ({ ...b })), looking: "", note: "" },
    bloggerSuggestions: ((window.DEMO_BLOGGER_PICK && window.DEMO_BLOGGER_PICK.items) || window.DEMO_BLOGGER_SUGGESTIONS || []).map(b => ({ ...b })),
    bloggerKind: "curator",
    bloggerPickOpen: false,
    addingBlogger: false,
    draftDropped: new Set(), // recommended companies unticked on the interview's card
    sources: (window.DEMO_SOURCES || demoSources()).map(s => ({ ...s })),
    sourceModal: null, // {key, name, kind: "login"|"shared", data, loading, saving, flags}
    companies: null, // admin company careers URLs list inside the web source modal
    companyEdit: null, // id being edited, or null when adding
    customSources: [],
    customOpen: false,
    customForm: null, // {id: null|number, kind: "url"|"rss"|"api", saving}
    customRunning: new Set(),
    platformCfg: null,
    platformOpen: false,
    platformAdvOpen: false,
    platformCfgFlags: { clearFeishuToken: false, clearXBearerToken: false, memoryEnabled: true, chatCompactEnabled: true },
    memory: null,
    memoryLoading: false,
    memorySaving: false,
    memoryConfirm: null, // {kind: "memory"|"clear"|"platform", nextVal}
    memoryConflicts: [],
    memoryConflictOpen: false,
    memoryConflictIdx: 0,
    memoryConflictBusy: false,
    behaviorConflicts: [],
    behaviorAdviceOpen: false,
    behaviorAdviceIdx: 0,
    behaviorAdviceBusy: false,
    openSelect: null,
    platformCfgSaving: false,
    login: null, // {key, mode: "login" | "check"} while the 登录 popup is open
    live: null, // the server browser's page shown in that popup: {key, mode, ws, frame, status, message}
    platform: null, // the 平台 page's numbers (admins), loaded when it opens
    platformTab: "spend", // which day series its chart shows: spend | jobs | asks
    platformGen: 0,
    runsLoading: false,
    eventsLoading: false,
    replyId: null, // the 意见 an admin is answering on the 平台 page
    myFeedback: null, // your 意见与建议 and the replies, loaded when 设置 opens
    acctEdit: null, // the 账号 row being changed in 设置: nickname | email | password
    emailStep: null, // binding an email: {email, sent}
    view: "board", // board | interview (a new account's first visit); set at start
    convs: [], // your Ask Me conversations, newest first
    conv: null, // the open one, Ask Me's or the interview: {id, kind, title, messages}
    histOpen: false, // the Ask Me panel lists past conversations
    ivTalk: false, // 问询: past its opening page without a résumé (没有准备简历？)
    sure: null, // the delete button pressed once, as "action key" (a second press deletes)
    reply: null, // the agent's reply while it is being written: {convId, text, status}
    sending: false,
    files: [], // attachments for the next message: {name, status: reading | ready, id, chars, masked, maskedKinds}
    privacy: null, // {files} while the 传之前 reminder is open: the dropped files, or null when picking
    picks: new Set(), // options picked on an interview question
    scoring: null, // {running, done, total} while your jobs are being scored
    askJob: null, // the job a question is about (from its detail page)
    removeId: null, // the account an admin pressed 移除 on once (a second press removes it)
    drafts: {}, // keeps typed text alive across re-renders
    // one-shot motion flags, cleared after each render
    animPage: false,
    flip: false,
    enter: null, // "drawer" | "dialog" | "add" | "pop" | "md"
    popId: null,
    toast: "",
    toastTimer: null
  };
  state.settings.following = state.following.map(f => f.name); // edited and saved with the other settings

  /* ---------- Helpers ---------- */
  function esc(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function icon(name, size = 16, cls = "", stroke = 2) {
    return `<svg class="ic ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${stroke}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;
  }

  function topResumeId(job) {
    let best = state.resumes[0].id;
    let bestScore = -1;
    for (const r of state.resumes) {
      const s = job.scoresByResume[r.id]?.total ?? -1;
      if (s > bestScore) {
        bestScore = s;
        best = r.id;
      }
    }
    return best;
  }
  function bestResumeId(job) { return state.resumeByJob[job.id] || topResumeId(job); }
  function resumeById(id) { return state.resumes.find(r => r.id === id) || state.resumes[0]; }
  function scoreOf(job, rid) {
    const id = rid || bestResumeId(job);
    return job.scoresByResume[id] || job.scoresByResume[topResumeId(job)] || Object.values(job.scoresByResume)[0];
  }
  function byScore(a, b) { return scoreOf(b).total - scoreOf(a).total; }
  function tier(n) { return n >= 85 ? "hi" : n >= 78 ? "mid" : "lo"; }

  function shortName(j) { return j.companyShort || SHORT_NAMES[j.company] || j.company; }
  function shortSalary(j) {
    const s = j.salaryHint.split("（")[0].replace("/年", "").replace(" 万人民币", "万").trim();
    return s.startsWith("暂无") ? "薪资未公开" : s;
  }
  function salaryNote(j) {
    const m = j.salaryHint.match(/（(.+)）/);
    return m ? m[1] : "";
  }
  function wlbValue(j) { return j.wlbTag.split("（")[0].trim().replace(/^自由度\s*/, ""); }
  function sourceLabel(j) {
    if (j.directKind === "团队直招") return "X 直招";
    if (j.directKind === "招聘专员") return "X 招聘专员";
    if (j.directKind === "博主推荐") return "X 博主推荐";
    return SOURCE_LABELS[j.sourceType] || j.sourceType;
  }
  function resumeShort(r) { return r && r.lang === "EN" ? "英文简历" : "中文简历"; }
  function resumeTitle(r) { return r ? r.name.replace(/\s*\([^)]*\)\s*$/, "") : ""; }
  function authorParts(j) {
    const [handle = "", role = ""] = String(j.directAuthor || "").split("·").map(s => s.trim());
    return { handle, role };
  }
  // The model's top verdict (主投 in the data) is shown as 精选; the others carry no label.
  const PICK = "主投";
  function isPick(j) { return j.verdict === PICK; }
  function verdictChip(v) { return v === PICK ? `<span class="chip v-main">精选</span>` : ""; }
  function verdictDot(v) { return v === PICK ? `<span class="v-dot main">精选</span>` : ""; }
  // Number that counts up from 0 when the page or drawer is entering.
  function countNum(n, animate, delay = 300) {
    return animate && !reducedMotion ? `data-count="${n}" data-delay="${delay}"` : "";
  }
  function pad2(n) { return String(n).padStart(2, "0"); }
  function toggleSet(set, value) {
    if (set.has(value)) set.delete(value);
    else set.add(value);
  }

  /* ---------- Small charts ---------- */
  const FX_TO_CNY = { "S$": 5.3, "HK$": 0.92 }; // 演示用近似汇率，只用来把薪资放到同一把刻度上比较
  const SALARY_SCALE = 200; // 万元 / 年
  const DIM_SHORT = { direction: "方向", skills: "技能", seniority: "职级", reputation: "风评", freedom: "自由", constraints: "条件" };

  // Annual salary range converted to 万元人民币, or null when the source has no number. The server reads any currency
  // (payCny); the demo data's few formats are read here.
  function salaryCny(j) {
    if (Array.isArray(j.payCny)) return j.payCny;
    if (API) return null;
    const s = j.salaryHint.split("（")[0];
    if (s.includes("万人民币")) {
      const m = s.match(/(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)/);
      return m ? [Number(m[1]), Number(m[2])] : null;
    }
    const cur = s.startsWith("HK$") ? "HK$" : s.startsWith("S$") ? "S$" : null;
    if (!cur) return null;
    const nums = [...s.matchAll(/(\d+(?:\.\d+)?)\s*([kKmM])/g)].map(m => Number(m[1]) * (/[mM]/.test(m[2]) ? 1e6 : 1e3));
    if (nums.length < 2) return null;
    return nums.slice(0, 2).map(v => Math.round((v * FX_TO_CNY[cur]) / 1e4));
  }

  function salaryBar(j) {
    const r = salaryCny(j);
    if (!r) return `<span class="salary-track is-empty" data-tip="薪资未公开"></span>`;
    const floor = Math.max(0, floorCny(state.settings) || 0);
    const scaleMin = floor > 0 ? floor : 0;
    const scaleMax = floor > 0 ? Math.max(SALARY_SCALE, Math.ceil((floor + 50) / 50) * 50) : SALARY_SCALE;
    const span = Math.max(1, scaleMax - scaleMin);
    const minLbl = +scaleMin.toFixed(1);
    const tip = r[0] === r[1] ? `约合人民币 ${r[0]} 万/年` : `约合人民币 ${r[0]}–${r[1]} 万/年`;
    const scaleTip = floor > 0 ? `刻度 ${minLbl}–${scaleMax} 万` : `刻度 0–${scaleMax} 万`;
    if (r[1] < scaleMin) {
      return `<span class="salary-track is-below" data-tip="${tip}（低于薪资下限 ${minLbl} 万）" aria-label="${tip}，低于薪资下限 ${minLbl} 万，${scaleTip}"></span>`;
    }
    const lo = Math.max(scaleMin, Math.min(r[0], scaleMax));
    const hi = Math.max(lo, Math.min(r[1], scaleMax));
    const width = Math.min(100, Math.max(2, ((hi - lo) / span) * 100));
    const left = Math.min(100 - width, ((lo - scaleMin) / span) * 100);
    return `<span class="salary-track" data-tip="${tip}（${scaleTip}）" aria-label="${tip}，${scaleTip}"><i style="left:${left}%;width:${width}%"></i></span>`;
  }

  function dimMeters(dims) {
    return `
      <div class="meters" role="img" aria-label="匹配度：${DIMS.map(([k, label]) => `${label} ${dims[k]}`).join("，")}">
        ${DIMS.map(([k], m) => {
          const v = dims[k];
          return `<span class="meter ${isWeak(k, v) ? "is-weak" : ""}" style="--m:${m}" data-tip="${DIM_SHORT[k]} ${v}"><span class="meter-track"><i style="height:${v}%"></i></span><span class="meter-label">${DIM_SHORT[k]}</span></span>`;
        }).join("")}
      </div>`;
  }

  /* ---------- Preferences ---------- */
  const WEIGHTS = ["不考虑", "次要", "可接受", "优先"];
  const WEIGHT_HINTS = ["立即折叠", "降低权重", "默认权重", "提高权重"];
  const SMALL_TEAM_OPTS = [["keep", "正常"], ["downrank", "次要"], ["hide", "不考虑"]];
  const WLB_OPTS = [["any", "不限"], ["mid", "中等及以上"], ["good", "仅限良好"]];
  const WLB_SCORES = { any: 0, mid: 60, good: 75 };
  function wlbScoreOf(v) {
    if (typeof v === "string" && v in WLB_SCORES) return WLB_SCORES[v];
    const n = Number(v);
    return Number.isFinite(n) ? Math.max(0, Math.min(100, Math.round(n))) : 0;
  }
  function wlbLabel(v) {
    const n = wlbScoreOf(v);
    return n > 0 ? `不低于 ${n} 分` : "不限";
  }
  const SOURCE_KEY = { "X 团队直招": "X 直招", "官网直采": "官网", "BOSS直聘": "BOSS直聘", "脉脉": "脉脉", "CUA / LinkedIn": "LinkedIn", "LinkedIn": "LinkedIn", "小红书": "小红书", "一亩三分地": "一亩三分地" };

  function cloneSettings(s) { return JSON.parse(JSON.stringify(s)); }
  // New settings, from the server or changed elsewhere: in an open 设置, what isn't edited follows them and what is stays.
  function setSettings(next) {
    const before = state.settings, draft = state.settingsDraft;
    state.settings = next;
    if (draft) Object.keys({ ...draft, ...next }).forEach(k => {
      if (JSON.stringify(draft[k]) === JSON.stringify(before[k])) draft[k] = next[k] === undefined ? undefined : cloneSettings(next[k]);
    });
  }

  // Places: a region is a city or a whole country; a job is placed at its city and that city's country.
  function placeLabel(name) {
    const v = String(name || "").replace(/\s+/g, " ").trim();
    if (!v) return null;
    if (!PLACES.length) return v; // the plain demo file knows no places: take what was typed
    const low = v.toLowerCase();
    const hit = PLACES.find(p => p.label === v || p.en.toLowerCase() === low || p.en.toLowerCase().split(",")[0] === low)
      || PLACES.find(p => ["市", "省", "都"].some(x => v === p.label + x));
    return hit ? hit.label : null;
  }
  function countryOf(label) { const p = PLACES.find(x => x.label === label); return p ? p.country : null; }
  function regionMatch(regions, city, country) {
    if (city && city in regions) return !!regions[city];
    if (country && country in regions) return !!regions[country];
    return null;
  }
  function needsVisa(j, s) {
    const country = j.country || countryOf(j.city);
    return !!country && country !== (s.homeCountry || "中国");
  }
  function visaNo(j) { return j.visaNo ?? !j.visa; } // the demo data only says yes or no
  function myRegions(s = state.settings) { return Object.keys(s.cities || {}).filter(k => s.cities[k]); }
  // The region a job counts under for you (日本 for a job in 东京 when you picked 日本), for the 城市 filter.
  function regionOf(j) {
    const r = state.settings.cities || {};
    if (j.city in r) return j.city;
    const c = j.country || countryOf(j.city);
    return c && c in r ? c : j.city;
  }

  // Salary floors are in the account's own unit (万元/年, 新币/月 …); jobs are compared on 万元人民币 a year.
  function unitOf(s) { return UNITS.find(u => u.key === (s.salaryUnit || "CNY-year")) || UNITS[0]; }
  function floorCny(s) { return s.salaryFloor > 0 ? (s.salaryFloor * unitOf(s).cnyYear) / 1e4 : 0; }
  // A mark on the salary scale: 50 万, 8,000, 15 万 — one style along each scale.
  function moneyShort(v, u) {
    if (/^万/.test(u.label)) return v >= 10000 ? `${+(v / 10000).toFixed(1)} 亿` : `${Math.round(v)} 万`;
    if (u.max < 100000) return Math.round(v).toLocaleString("en-US");
    return `${+(v / 10000).toFixed(1)} 万`;
  }
  function salaryLabel(s) {
    const v = s.salaryFloor || 0;
    return v ? `${v.toLocaleString("en-US")} ${unitOf(s).label}起` : "不限";
  }

  // Hard rules (不考虑 and the floors) fold a job away right now; the other weights only re-rank at the next sync.
  function prefVisibleWith(j, s) {
    if (j.sourceType === "手动添加") return true;
    const regions = s.cities || {};
    if (Object.keys(regions).length && !j.nowhere && regionMatch(regions, j.city, j.country || countryOf(j.city)) !== true) return false;
    if (s.smallTeams === "hide" && j.companySize === "0-20人") return false;
    // Not knowing never hides a job: a posting that doesn't mention visas, a company whose WLB isn't looked up yet.
    // The server folds the same way (prefs.py); backend/tests/test_page_rules.py keeps the two in step.
    if (s.needVisa && needsVisa(j, s) && visaNo(j)) return false;
    const wlbWanted = wlbScoreOf(s.wlbMin);
    const rawWlb = j.analysis && j.analysis.freedom && typeof j.analysis.freedom.score === "number" ? j.analysis.freedom.score : null;
    const wlbScore = rawWlb !== null ? rawWlb : (!API && j.wlbLevel ? ({ good: 75, mid: 60, warn: 50 }[j.wlbLevel] ?? null) : null);
    if (wlbWanted > 0 && wlbScore !== null && wlbScore < wlbWanted) return false;
    const src = SOURCE_KEY[j.sourceType];
    if (src && s.sources[src] === false) return false;
    const pay = salaryCny(j);
    const floor = floorCny(s);
    if (floor > 0 && pay && pay[1] < floor) return false;
    if (j.directions.length && j.directions.every(d => s.directions[d] === 0)) return false;
    if (s.companyTypes[j.companyType] === 0) return false;
    return true;
  }
  function prefVisible(j) { return prefVisibleWith(j, state.settings); }
  function prefHidden(s) { return state.jobs.filter(j => !prefVisibleWith(j, s || state.settings)); }
  function prefDiff(a, b) {
    const before = new Set(prefHidden(a).map(j => j.id));
    const after = new Set(prefHidden(b).map(j => j.id));
    let fold = 0, restore = 0;
    after.forEach(id => { if (!before.has(id)) fold++; });
    before.forEach(id => { if (!after.has(id)) restore++; });
    return { fold, restore };
  }
  function weightNudgeOnly(a, b) {
    if (a.smallTeams !== b.smallTeams && a.smallTeams !== "hide" && b.smallTeams !== "hide") return true;
    return ["directions", "companyTypes"].some(f => {
      const A = a[f] || {}, B = b[f] || {};
      return Object.keys(B).some(k => k in A && A[k] !== B[k] && A[k] > 0 && B[k] > 0);
    });
  }

  function applyEffect(effect, s) {
    Object.entries(effect || {}).forEach(([k, v]) => {
      if (k === "blockedAdd" || k === "notesAdd") {
        const field = k.replace("Add", "");
        v.forEach(x => { if (!s[field].includes(x)) s[field].push(x); });
      } else if (v && typeof v === "object") {
        s[k] = { ...s[k], ...v };
      } else {
        s[k] = v;
      }
    });
    return s;
  }

  // Human-readable list of what differs between two settings objects.
  function describeChanges(a, b) {
    const out = [];
    // Directions, company types and regions are the account's own lists: names come and go, weights change.
    [["directions", "方向"], ["companyTypes", "公司"], ["cities", "地区"]].forEach(([key, label]) => {
      const A = a[key] || {}, B = b[key] || {};
      Object.keys(B).forEach(k => {
        if (!(k in A)) out.push(`${label} +「${k}」`);
        else if (A[k] !== B[k]) out.push(key === "cities" ? (B[k] ? `纳入${k}` : `排除${k}`) : `${k}：${WEIGHTS[B[k]]}`);
      });
      Object.keys(A).forEach(k => { if (!(k in B)) out.push(`${label} −「${k}」`); });
    });
    const followA = a.following || [], followB = b.following || [];
    followB.filter(x => !followA.includes(x)).forEach(x => out.push(`关注 +「${x}」`));
    followA.filter(x => !followB.includes(x)).forEach(x => out.push(`关注 −「${x}」`));
    if (a.smallTeams !== b.smallTeams) out.push(`0–20 人团队：${SMALL_TEAM_OPTS.find(o => o[0] === b.smallTeams)[1]}`);
    if ((a.currentSalary || 0) !== (b.currentSalary || 0)) out.push(b.currentSalary ? `当前薪资 ${b.currentSalary.toLocaleString("en-US")} ${unitOf(b).label}` : "清除当前薪资");
    if (a.salaryFloor !== b.salaryFloor || unitOf(a) !== unitOf(b)) out.push(b.salaryFloor ? `最低接受 ${salaryLabel(b)}` : "最低薪资不限");
    if (wlbScoreOf(a.wlbMin) !== wlbScoreOf(b.wlbMin)) out.push(`自由度：${wlbLabel(b.wlbMin)}`);
    if ((a.homeCountry || "中国") !== (b.homeCountry || "中国")) out.push(`所在地：${b.homeCountry}`);
    if (a.needVisa !== b.needVisa) out.push(b.needVisa ? "需提供工签" : "不限工签");
    Object.keys(b.sources).forEach(k => { if (a.sources[k] !== b.sources[k]) out.push(b.sources[k] ? `启用${k}` : `停用${k}`); });
    if (a.agencyFilter !== b.agencyFilter) out.push(b.agencyFilter ? "过滤猎头" : "不过滤猎头");
    [["blocked", "关键词屏蔽"], ["notes", "备注"]].forEach(([field, label]) => {
      b[field].filter(x => !a[field].includes(x)).forEach(x => out.push(`${label} +「${x}」`));
      a[field].filter(x => !b[field].includes(x)).forEach(x => out.push(`${label} −「${x}」`));
    });
    return out;
  }

  /* ---------- Filtering ---------- */
  // 筛选 has three dropdowns (城市, 来源, 条件) and the order (按匹配度 / 按时间).
  const SOURCE_FILTERS = [["web", "公司官网"], ["x", "X 直招"], ["boss", "BOSS直聘"], ["maimai", "脉脉"], ["linkedin", "LinkedIn"], ["xhs", "小红书"], ["1p3a", "一亩三分地"], ["manual", "手动添加"]];
  const COND_FILTERS = [["new", "新发现公司"], ["visa", "支持工签"]];
  const SOURCE_OF_TYPE = { "官网直采": "web", "X 团队直招": "x", "BOSS直聘": "boss", "脉脉": "maimai", "LinkedIn": "linkedin", "CUA / LinkedIn": "linkedin", "小红书": "xhs", "一亩三分地": "1p3a", "手动添加": "manual" };
  function sourceKey(j) { return j.directKind ? "x" : SOURCE_OF_TYPE[j.sourceType] || "web"; }
  function visibleJobs() { return state.jobs.filter(j => !state.hidden.has(j.id) && prefVisible(j)); }
  function curatedJobs() { return visibleJobs().filter(j => j.dailyCurated).sort(byScore); }
  function filterCount() {
    return [state.fCity, state.fSource, state.fCond].filter(Boolean).length + (state.sortBy !== "match" ? 1 : 0);
  }
  function isDefaultFilter() { return state.seg === "all" && !filterCount() && !state.search.trim(); }
  // `skip` leaves one dropdown out, to count what each of its options would show.
  function matches(j, skip) {
    if (state.seg === "hidden") {
      if (!state.hidden.has(j.id)) return false;
    } else if (state.hidden.has(j.id) || !prefVisible(j)) {
      return false;
    }
    if (state.seg === "pick" && !isPick(j)) return false;
    if (state.seg === "bookmarked" && !state.bookmarked.has(j.id)) return false;
    if (skip !== "fCity" && state.fCity && regionOf(j) !== state.fCity) return false;
    if (skip !== "fSource" && state.fSource && sourceKey(j) !== state.fSource) return false;
    if (skip !== "fCond" && state.fCond === "new" && j.companyDiscovery !== "新发现") return false;
    if (skip !== "fCond" && state.fCond === "visa" && !j.visa) return false;
    const q = state.search.trim().toLowerCase();
    if (q) {
      const hay = [j.company, j.title, j.city, j.sourceType, j.directions.join(" "), j.oneLine, j.directQuote || ""].join(" ").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }
  function filteredJobs() {
    const list = state.jobs.filter(j => matches(j));
    if (state.sortBy === "latest") list.sort((a, b) => a.postedHours - b.postedHours);
    else list.sort(byScore);
    return list;
  }
  function spotlightJob() {
    const visible = visibleJobs().sort(byScore);
    return visible.find(isPick) || visible[0];
  }

  const HELLO_LINES = [
    n => `今日有 <em>${n}</em> 个强烈建议投递的岗位`,
    n => `今日为您精选 <em>${n}</em> 个高匹配岗位`,
    n => `今天共有 <em>${n}</em> 个岗位值得优先关注`,
    n => `为您锁定 <em>${n}</em> 个契合度较高的机会`,
    n => `今日重点推荐 <em>${n}</em> 个岗位，不妨先看看`,
    n => `综合评估后，有 <em>${n}</em> 个岗位值得优先投递`,
    n => `今天筛选出 <em>${n}</em> 个最贴合您背景的机会`,
    n => `眼下有 <em>${n}</em> 个岗位与您的目标最为接近`,
  ];
  const HELLO_PICK = (() => {
    const total = HELLO_LINES.length;
    let prev = -1;
    try { prev = Number(sessionStorage.getItem("hello-idx") ?? -1); } catch (e) { prev = -1; }
    let idx = Math.floor(Math.random() * total);
    if (total > 1 && idx === prev) idx = (idx + 1 + Math.floor(Math.random() * (total - 1))) % total;
    try { sessionStorage.setItem("hello-idx", String(idx)); } catch (e) { /* storage off */ }
    return idx;
  })();
  function helloTitle(n) {
    return n ? HELLO_LINES[HELLO_PICK % HELLO_LINES.length](n) : "今日暂无强烈建议投递的岗位";
  }

  /* ---------- Board ---------- */
  function renderBoard() {
    const visible = visibleJobs();
    const main = visible.filter(isPick);
    const spot = spotlightJob();
    const isDefault = isDefaultFilter();
    let list = filteredJobs();
    if (isDefault && spot) list = list.filter(j => j.id !== spot.id);
    const shown = isDefault && !state.showAll ? list.slice(0, DEFAULT_LIMIT) : list;
    const anim = state.animPage;
    const folded = state.seg === "hidden" ? 0 : prefHidden().length;

    return `
      <main class="page ${anim ? "anim-page" : ""}">
        <header class="hello reveal" style="--i:0">
          <h1 class="hello-title">${helloTitle(main.length)}</h1>
        </header>
        ${renderBehaviorDivergenceBanner()}
        <section class="hero-row">
          ${spot ? renderSpotlight(spot, anim) : ""}
          ${renderSummary(visible, anim)}
        </section>
        ${renderToolbar(visible)}
        ${shown.length ? `<div class="cards">${shown.map(renderCard).join("")}</div>` : renderEmpty()}
        ${isDefault && list.length > DEFAULT_LIMIT ? `
          <div class="more">
            <button class="pill pill-light" data-action="show-all" aria-expanded="${state.showAll}">${state.showAll ? "收起" : `查看全部 ${list.length} 个${icon("chevronDown", 15, "", 2.2)}`}</button>
          </div>` : ""}
        ${folded ? `
          <div class="pref-note">
            <button data-action="open-prefs">${icon("sliders", 14)}<span>另有 ${folded} 个岗位与您的偏好不符，已折叠</span><b>调整</b></button>
          </div>` : ""}
      </main>`;
  }

  // A hand-drawn paper plane on the day's best job. Each stroke draws itself in on the page entrance.
  const PLANE = `
    <svg class="spot-art" viewBox="0 0 200 160" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path pathLength="1" style="--d:0" d="M12 150C44 120 80 96 96 110C110 122 94 138 82 126C68 112 90 82 116 64" />
      <path pathLength="1" style="--d:4" d="M186 30L165 90L153 63L126 51Z" />
      <path pathLength="1" style="--d:5" d="M186 30L153 63" />
    </svg>`;

  function renderSpotlight(j, anim) {
    const s = scoreOf(j).total;
    const isPushed = state.pushed.has(j.id);
    return `
      <article class="spot reveal" style="--i:1" data-action="open-drawer" data-id="${j.id}" role="button" tabindex="0" aria-label="查看分析：${esc(shortName(j))} ${esc(j.title)}">
        ${PLANE}
        <div class="ring ${anim ? "anim" : ""}" style="--p:${s}"><div class="ring-num"><b ${countNum(s, anim, 300)}>${s}</b><small>匹配度</small></div></div>
        <div class="spot-body">
          <span class="spot-tag">今日首选</span>
          <h2 class="spot-title clamp-3">${esc(j.title)}</h2>
          <div class="spot-meta">${esc(shortName(j))} · ${esc(j.city)} · ${esc(shortSalary(j))}</div>
          <div class="spot-actions">
            <a class="pill pill-spot" href="${esc(j.applyUrl)}" target="_blank" rel="noreferrer" data-action="noop" data-behavior-event="apply_click" data-behavior-job-id="${esc(j.id)}" data-behavior-surface="spotlight">官网投递${icon("arrowUpRight", 15, "", 2.4)}</a>
            <button class="pill pill-spot-line" data-action="open-feishu" data-id="${j.id}">${icon(isPushed ? "check" : "send", 15, "", 2.4)}${isPushed ? "已推送" : "推送飞书"}</button>
          </div>
        </div>
      </article>`;
  }

  function renderSummary(visible, anim) {
    const curated = curatedJobs().length;
    const fresh = visible.filter(j => j.companyDiscovery === "新发现").length;
    // On the server, what waits for your answer is the companies and X 博主 recommended to you (数据源 page).
    const pending = API ? state.companySuggestions.length + state.bloggerSuggestions.length : state.prefSuggestions.length;
    const num = (n, i) => `<b ${countNum(n, anim, 380 + i * 80)}>${n}</b>`;
    return `
      <aside class="summary reveal" style="--i:2" aria-label="今日概况">
        <div class="summary-head"><span>今日概况</span><span class="summary-sync"><i class="live-dot"></i>${esc(SYNC.syncedAgo)}同步</span></div>
        <div class="summary-list">
          <button class="sum-row" data-action="open-report" title="查看求职日报"><span>今日推荐</span>${num(curated, 0)}</button>
          <button class="sum-row ${state.fCond === "new" ? "is-on" : ""}" data-action="toggle-new" aria-pressed="${state.fCond === "new"}" title="仅显示新发现公司"><span>新发现公司</span>${num(fresh, 1)}</button>
          <button class="sum-row ${pending ? "is-attn" : ""}" data-action="${API ? "open-sources" : "open-prefs"}" title="${API ? "为您推荐的公司与博主" : "前往设置查看待确认建议"}"><span>待确认建议</span>${num(pending, 2)}</button>
        </div>
      </aside>`;
  }

  function renderToolbar(visible) {
    const segs = [
      ["all", "全部", visible.length],
      ["pick", "精选", visible.filter(isPick).length],
      ["bookmarked", "已收藏", state.bookmarked.size]
    ];
    if (state.hidden.size) segs.push(["hidden", "已隐藏", state.hidden.size]);
    const n = filterCount();
    return `
      <div class="toolbar reveal" style="--i:3">
        <div class="seg" data-indicator="seg-board" role="group" aria-label="岗位范围">
          <span class="indicator" aria-hidden="true"></span>
          ${segs.map(([k, label, count]) => `<button class="${state.seg === k ? "is-on" : ""}" data-action="set-seg" data-val="${k}" aria-pressed="${state.seg === k}">${label}<span>${count}</span></button>`).join("")}
        </div>
        <label class="search-mini">${icon("search", 16)}<input class="field" id="job-search" type="text" value="${esc(state.search)}" placeholder="搜索" autocomplete="off" aria-label="搜索岗位" /></label>
        <div class="filter-wrap">
          <button class="pill pill-light filter-btn ${n ? "is-active" : ""}" data-action="toggle-filter" aria-expanded="${state.filterOpen}">${icon("sliders", 15)}筛选${n ? `<span class="filter-count">${n}</span>` : ""}</button>
          ${state.filterOpen ? renderFilterPop() : ""}
        </div>
      </div>`;
  }

  // Shared custom dropdown matching the board's floating menu style.
  function customSelect({ key, id, value, options, ariaLabel, disabled = false, cls = "" }) {
    const open = state.openSelect === key && !disabled;
    const active = options.find(([v]) => v === value) || options[0] || ["", "", null];
    const [, activeText, activeMeta] = active;
    return `
      <div class="csel-wrap ${cls} ${open ? "is-open" : ""}">
        <button type="button" class="field csel-btn" ${id ? `id="${esc(id)}"` : ""} data-action="csel-toggle" data-key="${esc(key)}" aria-haspopup="listbox" aria-expanded="${open}" aria-label="${esc(ariaLabel)}" ${disabled ? "disabled" : ""}>
          <span class="csel-text">${esc(activeText)}</span>
          ${activeMeta != null && activeMeta !== "" ? `<span class="csel-meta">${esc(activeMeta)}</span>` : ""}
          ${icon("chevronDown", 15, `select-caret csel-caret ${open ? "is-open" : ""}`, 2.2)}
        </button>
        ${open ? `<div class="csel-menu" role="listbox" aria-label="${esc(ariaLabel)}">
          ${options.map(([val, text, meta]) => {
            const on = val === value;
            return `<button type="button" class="csel-opt ${on ? "is-on" : ""}" role="option" aria-selected="${on}" data-action="csel-pick" data-key="${esc(key)}" data-val="${esc(val)}">
              <span class="csel-opt-text">${esc(text)}</span>
              <span class="csel-opt-tail">${meta != null && meta !== "" ? `<span class="csel-opt-meta">${esc(meta)}</span>` : ""}${on ? icon("check", 14, "csel-check", 2.4) : ""}</span>
            </button>`;
          }).join("")}
        </div>` : ""}
      </div>`;
  }

  // A dropdown of the 筛选 popover. Each option says how many jobs it would show; empty ones are left out.
  function filterSelect(key, label, all, options) {
    const pool = state.jobs.filter(j => matches(j, key));
    const count = val => pool.filter(j => key === "fCity" ? regionOf(j) === val : key === "fSource" ? sourceKey(j) === val
      : val === "new" ? j.companyDiscovery === "新发现" : !!j.visa).length;
    const shown = options.map(([val, text]) => [val, text, count(val)]).filter(([val, , n]) => n || state[key] === val);
    return `
      <div class="pop-row">
        <span class="pop-label">${label}</span>
        ${customSelect({
          key,
          value: state[key],
          ariaLabel: label,
          options: [["", all, pool.length], ...shown.map(([val, text, n]) => [val, text, n])]
        })}
      </div>`;
  }
  // The regions your jobs are in, most jobs first.
  function cityOptions() {
    const counts = new Map();
    state.jobs.forEach(j => { const r = regionOf(j); if (r) counts.set(r, (counts.get(r) || 0) + 1); });
    return [...counts.keys()].sort((a, b) => counts.get(b) - counts.get(a)).map(c => [c, c]);
  }
  function renderFilterPop() {
    return `
      <div class="filter-pop ${state.enter === "pop" ? "is-entering" : ""}" data-action="noop" role="dialog" aria-label="筛选">
        ${filterSelect("fCity", "地区", "全部地区", cityOptions())}
        ${filterSelect("fSource", "来源", "全部来源", SOURCE_FILTERS)}
        ${filterSelect("fCond", "条件", "不限", COND_FILTERS)}
        <div class="pop-row">
          <span class="pop-label">排序</span>
          <div class="seg seg-sm" data-indicator="seg-sort" role="group" aria-label="排序">
            <span class="indicator" aria-hidden="true"></span>
            ${[["match", "按匹配度"], ["latest", "按时间"]].map(([k, label]) => `<button class="${state.sortBy === k ? "is-on" : ""}" data-action="set-sort" data-val="${k}" aria-pressed="${state.sortBy === k}">${label}</button>`).join("")}
          </div>
        </div>
        <div class="pop-foot">
          <button class="link-btn" data-action="reset-filters">清除筛选</button>
          <button class="pill pill-dark pill-sm" data-action="toggle-filter">完成</button>
        </div>
      </div>`;
  }

  function renderCard(j, i) {
    const sc = scoreOf(j);
    const s = sc.total;
    const isBook = state.bookmarked.has(j.id);
    const isHid = state.hidden.has(j.id);
    const isPushed = state.pushed.has(j.id);
    const pop = state.popId === j.id ? "pop" : "";
    const ringCls = isPick(j) ? "hi" : s < 78 ? "lo" : "mid";
    return `
      <article class="card ${isHid ? "is-muted" : ""}" style="--i:${i}" data-flip="${j.id}" data-action="open-drawer" data-id="${j.id}" role="button" tabindex="0">
        <div class="ring ring-card ${ringCls}" style="--p:${s}" data-tip="匹配度 ${s}"><div class="ring-num"><b>${s}</b></div></div>
        <div class="card-main">
          <div class="card-co"><b>${esc(shortName(j))}</b> · ${esc(j.city)} · ${esc(j.postedAgo)}</div>
          <h3 class="card-title clamp-2">${esc(j.title)}</h3>
        </div>
        ${dimMeters(sc.dims)}
        <div class="salary">
          <div class="salary-top"><span class="salary-label">薪资</span><b class="salary-val">${esc(shortSalary(j))}</b></div>
          ${salaryBar(j)}
        </div>
        <div class="card-side">
          ${verdictDot(j.verdict)}
          <span class="card-src">${esc(sourceLabel(j))}</span>
        </div>
        <div class="card-actions" data-action="noop">
          <button class="icon-btn ${isBook ? "is-on" : ""}" data-action="toggle-book" data-id="${j.id}" title="${isBook ? "取消收藏" : "收藏"}" aria-label="${isBook ? "取消收藏" : "收藏"}">${icon("star", 16, `${isBook ? "is-filled" : ""} ${pop}`)}</button>
          <button class="icon-btn" data-action="toggle-hide" data-id="${j.id}" title="${isHid ? "恢复显示" : "不感兴趣"}" aria-label="${isHid ? "恢复显示" : "不感兴趣"}">${icon(isHid ? "rotate" : "eyeOff", 16)}</button>
          <button class="icon-btn ${isPushed ? "is-done" : ""}" data-action="open-feishu" data-id="${j.id}" title="${isPushed ? "已推送至飞书" : "推送至飞书"}" aria-label="${isPushed ? "已推送至飞书" : "推送至飞书"}">${icon(isPushed ? "check" : "send", 16)}</button>
        </div>
      </article>`;
  }

  function renderEmpty() {
    const msg = state.seg === "bookmarked" ? "暂无收藏岗位" : state.seg === "hidden" ? "暂无隐藏岗位" : "暂无符合条件的岗位";
    return `
      <div class="tile empty">
        <div class="empty-icon">${icon("search", 22)}</div>
        <div class="empty-title">${msg}</div>
        ${isDefaultFilter() ? "" : `<button class="pill pill-dark pill-sm" data-action="reset-filters">清除筛选</button>`}
      </div>`;
  }

  /* ---------- Drawer: job detail, daily report, preferences ---------- */
  function renderDrawer() {
    const entering = state.enter === "drawer";
    let label;
    let key;
    let body;
    if (state.drawerJobId) {
      const job = state.jobs.find(j => j.id === state.drawerJobId);
      if (!job) return "";
      label = `${shortName(job)}：${job.title}`;
      key = `drawer-${job.id}`;
      body = renderDetail(job, entering);
    } else if (state.sheet === "report") {
      label = "求职日报";
      key = "sheet-report";
      body = renderReportSheet();
    } else {
      return "";
    }
    return `
      <div class="scrim ${entering ? "is-entering" : ""}" data-action="close-drawer"></div>
      <aside class="drawer ${entering ? "is-entering" : ""}" role="dialog" aria-modal="true" aria-label="${esc(label)}">
        <div class="drawer-scroll" data-scroll="${key}">${body}</div>
      </aside>`;
  }

  // 公司图标: its own, as the server found it (research.py), or a building where a posting won't say whose it is.
  function companyIcon(job) {
    return `<span class="d-logo" aria-hidden="true">${job.logo ? `<img src="${esc(job.logo)}" alt="" />` : icon("building", 22, "", 1.8)}</span>`;
  }

  // The same in a list, small: a company without an icon shows the first letter or character of its name.
  const CITY_FIRST = /^(北京|上海|深圳|广州|杭州|南京|苏州|成都|武汉|西安|香港)(?!大学|理工|科技大学|师范|银行|市)(?=[\u4e00-\u9fff]{2})/;
  function companyMark(name, logo) {
    const first = /^某/.test(name) ? "" : (String(name || "").replace(CITY_FIRST, "").match(/[\p{L}\p{N}]/u) || [""])[0].toUpperCase();
    return `<span class="co-mark ${logo ? "" : "is-plain"}" aria-hidden="true">${logo ? `<img src="${esc(logo)}" alt="" />` : first ? `<b>${esc(first)}</b>` : icon("building", 18, "", 1.8)}</span>`;
  }

  function renderDetail(job, entering) {
    const rid = bestResumeId(job);
    const sc = scoreOf(job, rid);
    const rw = job.rewritesByResume[rid] || { strategy: "", items: [], gaps: [] };
    const isBook = state.bookmarked.has(job.id);
    const isLiked = state.liked.has(job.id);
    const isHid = state.hidden.has(job.id);
    const isPushed = state.pushed.has(job.id);
    const tab = state.detailTab;
    return `
      <article class="detail">
        <header class="d-head">
          <div class="d-top d-reveal" style="--i:0">
            ${companyIcon(job)}
            <div class="d-co"><b>${esc(job.company)}</b><span>${esc(job.city)} · ${esc(job.postedAgo)}${job.companyDiscovery === "新发现" ? " · 新发现公司" : ""}</span></div>
            <button class="icon-btn icon-btn-lg" data-action="close-drawer" title="关闭（Esc）" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <h2 class="d-title d-reveal" style="--i:1">${esc(job.title)}</h2>
          <div class="d-score d-reveal" style="--i:2">
            <div class="ring ${tier(sc.total)}" style="--p:${sc.total}"><div class="ring-num"><b ${countNum(sc.total, entering, 250)}>${sc.total}</b><small>匹配度</small></div></div>
            <div class="d-score-side">
              <div class="d-verdict">${verdictChip(job.verdict)}<span>建议使用${esc(resumeShort(resumeById(rid)))}</span>${job.directKind ? `<span>· X ${esc(job.directKind)}</span>` : ""}</div>
              <div class="d-actions">
                <a class="pill pill-dark" href="${esc(job.applyUrl)}" target="_blank" rel="noreferrer" data-behavior-event="apply_click" data-behavior-job-id="${esc(job.id)}" data-behavior-surface="drawer">官网投递${icon("arrowUpRight", 15, "", 2.4)}</a>
                <button class="pill pill-light ${isPushed ? "is-done" : ""}" data-action="open-feishu" data-id="${job.id}">${icon(isPushed ? "check" : "send", 15, "", 2.2)}${isPushed ? "已推送" : "推送飞书"}</button>
                <span class="d-icons">
                  <button class="icon-btn ${isBook ? "is-on" : ""}" data-action="toggle-book" data-id="${job.id}" aria-pressed="${isBook}" title="${isBook ? "取消收藏" : "收藏"}" aria-label="${isBook ? "取消收藏" : "收藏"}">${icon("star", 18, `${isBook ? "is-filled" : ""} ${state.popId === job.id ? "pop" : ""}`)}</button>
                  <button class="icon-btn ${isLiked ? "is-on" : ""}" data-action="toggle-like" data-id="${job.id}" aria-pressed="${isLiked}" title="高度匹配" aria-label="高度匹配">${icon("thumbsUp", 18)}</button>
                  <button class="icon-btn" data-action="toggle-hide" data-id="${job.id}" title="${isHid ? "恢复显示" : "不感兴趣"}" aria-label="${isHid ? "恢复显示" : "不感兴趣"}">${icon(isHid ? "rotate" : "eyeOff", 18)}</button>
                </span>
              </div>
            </div>
          </div>
        </header>
        <div class="d-tabs d-reveal" style="--i:3">
          <div class="tab-group" data-indicator="drawer-tabs" role="tablist">
            <span class="indicator" aria-hidden="true"></span>
            <button class="${tab === "overview" ? "is-on" : ""}" role="tab" aria-selected="${tab === "overview"}" data-action="detail-tab" data-tab="overview">概览</button>
            <button class="${tab === "resume" ? "is-on" : ""}" role="tab" aria-selected="${tab === "resume"}" data-action="detail-tab" data-tab="resume">简历优化${rw.items.length ? `<span>${rw.items.length}</span>` : ""}</button>
          </div>
        </div>
        <div class="d-body">${tab === "overview" ? renderOverview(job, sc) : renderRewrites(job, rid, rw)}</div>
      </article>`;
  }

  // 深度分析: what is known beyond the posting. A part is null until it was looked up, and empty when nothing was found.
  function dayLabel(iso) {
    const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
    return m ? `${m[1] === TODAY.iso.slice(0, 4) ? "" : `${m[1]} 年 `}${Number(m[2])} 月 ${Number(m[3])} 日` : "";
  }
  function outLink(url, text) {
    return /^https?:\/\//.test(url || "") ? `<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(text)}</a>` : esc(text);
  }
  function factWait(job, none) {
    return state.looking === job.id
      ? `<p class="fact-wait"><i class="live-dot"></i>正在查阅公开资料，约需两至三分钟</p>`
      : `<p class="fact-none">${none}</p>`;
  }
  // 知乎、微信公众号（1、2）: several pages of one site share its name.
  function sourceLinks(from) {
    const bySite = new Map();
    from.forEach(f => bySite.set(f.name, [...(bySite.get(f.name) || []), f.url]));
    return [...bySite].map(([name, urls]) => urls.length === 1 ? outLink(urls[0], name) : `${esc(name)}（${urls.map((u, i) => outLink(u, String(i + 1))).join("、")}）`).join("、");
  }
  // Points with their sources; said once below them when they all come from the same one.
  function factPoints(points, note = "") {
    const all = new Map(points.flatMap(p => p.from || []).map(f => [f.url, f]));
    const each = all.size > 1;
    const foot = [all.size === 1 ? `来源：${sourceLinks([...all.values()])}。` : "", note].join("");
    return `<ul class="fact-list">${points.map(p => `
      <li><p>${esc(p.text)}</p>${each && (p.from || []).length ? `<span class="fact-src">来源：${sourceLinks(p.from)}</span>` : ""}</li>`).join("")}</ul>${foot ? `<p class="fact-note">${foot}</p>` : ""}`;
  }
  function movesBody(job) {
    const moves = job.analysis.moves;
    if (!moves) return factWait(job, "暂未查阅该公司的近期动态。");
    if (!moves.length) return `<p class="fact-none">公司官网与领英近期暂无可供参考的动态。</p>`;
    return `<ul class="fact-list">${moves.map(m => `
      <li><p>${esc(m.text)}</p><span class="fact-src">${[dayLabel(m.date), m.url ? outLink(m.url, m.source || "原文") : ""].filter(Boolean).join(" · ")}</span></li>`).join("")}</ul>`;
  }
  function reviewBody(job, key) {
    const r = job.analysis[key];
    if (!r) return factWait(job, "暂未查阅该公司的公开评价。");
    if (!r.summary && !(r.points || []).length) return `<p class="fact-none">公开评价较少，暂不足以判断。</p>`;
    const few = "score" in r && r.score == null;
    const note = !API ? "" : `${few ? "公开评价较少，暂不评分。" : ""}内容整理自公开网页与员工社区，仅供参考${job.analysis.at ? `，更新于 ${dayLabel(job.analysis.at)}` : ""}。`;
    return `
      ${r.summary ? `<p class="fact-sum">${esc(r.summary)}</p>` : ""}
      ${factPoints(r.points || [], note)}`;
  }
  function yearText(y) { return !y ? "" : y[1] == null ? `约 ${y[0]} 万/年以上` : y[0] === y[1] ? `约 ${y[0]} 万/年` : `约 ${y[0]}–${y[1]} 万/年`; }
  function statesPay(job) { return /\d/.test(shortSalary(job)); } // 面议 and the like say nothing
  function payBody(job) {
    const known = salaryCny(job), pay = job.analysis.pay, met = job.analysis.interview, note = salaryNote(job);
    const refs = (pay && pay.refs) || [];
    const money = statesPay(job)
      ? `<p class="fact-sum">该岗位公开薪资为 ${esc(shortSalary(job))}${known ? `，${esc(yearText(known).replace("约 ", "约合人民币 "))}` : ""}。${note ? esc(`${note}。`) : ""}</p>`
      : !pay ? `<p class="fact-sum">该岗位未公开薪资。</p>${factWait(job, "暂未查阅同类岗位的薪资。")}`
        : !refs.length ? `<p class="fact-sum">该岗位未公开薪资，暂未找到工作内容、公司规模与职级均相近且写明薪资的岗位。</p>`
          : `<p class="fact-sum">该岗位未公开薪资。以下${refs.length > 1 ? ` ${refs.length} 个` : ""}岗位的工作内容、公司规模与职级相近${pay.year ? `，${refs.length > 1 ? "多数" : ""}折合人民币${esc(yearText(pay.year))}` : ""}，供您参考。</p>
            <ul class="ref-list">${refs.map(r => `
              <li>
                <b class="clamp-2">${esc(r.title)}</b><b>${esc(r.pay)}</b>
                <span>${esc([r.company || "公司未注明", r.city, r.about].filter(Boolean).join(" · "))}</span><span>${esc(yearText(r.year))}</span>
                <p>${r.why ? `${esc(r.why.replace(/[。；;.]$/, ""))}。` : ""}来源：${outLink(r.url, r.source || "原文")}</p>
              </li>`).join("")}</ul>`;
    const talk = !met ? factWait(job, "暂未查阅该公司的面试信息。")
      : !met.summary && !(met.points || []).length ? `<p class="fact-none">暂无可靠的公开面试信息。</p>`
        : `${met.summary ? `<p class="fact-sum">${esc(met.summary)}</p>` : ""}${(met.points || []).length ? factPoints(met.points) : ""}`;
    return `<h4>薪资</h4>${money}<h4>面试</h4>${talk}`;
  }
  // What a closed row already says, beside its name.
  function factHint(job, key) {
    const a = job.analysis;
    const none = state.looking === job.id ? "正在查阅" : "";
    if (key === "moves") return !a.moves ? none : a.moves[0] ? (a.moves[0].date ? `${a.moves[0].date} · ${a.moves[0].text}` : a.moves[0].text) : "近期暂无动态";
    if (key === "jd") return a.jd && a.jd[0] ? a.jd[0] : "";
    if (key === "jdText") {
      if (!API) return job.description ? "查看全文" : "暂无全文";
      const jd = state.jdByJob[job.id];
      if (!jd || jd.loading) return "正在加载";
      if (jd.looking) return "正在翻译为中文";
      if (jd.error && !jd.translated) return "翻译失败";
      if (!jd.original) return "暂无全文";
      if (jd.needsTranslation && jd.translated) return jd.showOriginal ? `${jd.langLabel || "外文"}原文` : "已译为中文";
      if (jd.needsTranslation) return `${jd.langLabel || "外文"}原文 · 可翻译`;
      return "中文原文";
    }
    if (key === "reputation" || key === "freedom") return !a[key] ? none : a[key].summary || (a[key].points && a[key].points[0] ? a[key].points[0].text : "公开评价较少");
    const refs = a.pay && a.pay.refs && a.pay.refs.length;
    return statesPay(job) ? shortSalary(job) : refs && a.pay.year ? `薪资未公开，同类岗位${yearText(a.pay.year)}` : "薪资未公开";
  }

  // Original JD and on-demand Chinese translation for non-Chinese postings.
  function formatJdText(text) {
    const blocks = String(text || "").replace(/\r\n?/g, "\n").trim().split(/\n{2,}/);
    return blocks.map(raw => {
      const lines = raw.split("\n").map(l => l.trim()).filter(Boolean);
      if (!lines.length) return "";
      if (lines.every(l => /^(?:[-*•]|\d+[.)、])\s+/.test(l))) {
        return `<ul class="jd-list">${lines.map(l => `<li>${esc(l.replace(/^(?:[-*•]|\d+[.)、])\s+/, ""))}</li>`).join("")}</ul>`;
      }
      if (lines.length === 1 && /^#{1,4}\s+/.test(lines[0])) {
        return `<h4>${esc(lines[0].replace(/^#{1,4}\s+/, ""))}</h4>`;
      }
      if (lines.length === 1 && lines[0].length <= 42 && /[:：]$/.test(lines[0])) {
        return `<h4>${esc(lines[0].replace(/[:：]$/, ""))}</h4>`;
      }
      return `<p>${lines.map(l => esc(l)).join("<br>")}</p>`;
    }).join("");
  }
  function jdBody(job) {
    if (!API) return job.description ? `<div class="jd-text" data-no-i18n>${formatJdText(job.description)}</div>` : `<p class="fact-none">暂无原始职位描述。</p>`;
    const jd = state.jdByJob[job.id];
    if (!jd || jd.loading) return `<p class="fact-wait"><i class="live-dot"></i>正在读取职位描述</p>`;
    if (!jd.original && !jd.error) return `<p class="fact-none">暂无原始职位描述。</p>`;
    if (jd.needsTranslation && jd.looking) {
      return `<p class="fact-wait"><i class="live-dot"></i>检测到${esc(jd.langLabel || "外文")}职位描述，正在使用平台模型翻译为中文</p><div class="jd-text is-muted" data-no-i18n>${formatJdText(jd.original)}</div>`;
    }
    if (jd.error && !jd.translated) {
      return `<div class="jd-bar"><span class="jd-err">${esc(jd.error)}</span><button class="pill pill-light pill-sm" data-action="retry-jd" data-id="${job.id}">重试</button></div>${jd.original ? `<div class="jd-text" data-no-i18n>${formatJdText(jd.original)}</div>` : ""}`;
    }
    if (jd.needsTranslation && jd.translated) {
      const orig = !!jd.showOriginal;
      return `
        <div class="jd-bar">
          <span class="jd-meta">${orig ? `当前为${esc(jd.langLabel || "外文")}原文` : `已由${esc(jd.langLabel || "外文")}译为中文`}</span>
          <button class="pill pill-light pill-sm" data-action="set-jd-lang" data-id="${job.id}" data-val="${orig ? "zh" : "orig"}">${orig ? "显示译文" : "显示原文"}</button>
        </div>
        <div class="jd-text" data-no-i18n>${formatJdText(orig ? jd.original : jd.translated)}</div>`;
    }
    if (jd.needsTranslation) {
      return `
        <div class="jd-bar">
          <span class="jd-meta">检测到${esc(jd.langLabel || "外文")}职位描述</span>
          <button class="pill pill-light pill-sm" data-action="translate-jd" data-id="${job.id}">翻译</button>
        </div>
        <div class="jd-text" data-no-i18n>${formatJdText(jd.original)}</div>`;
    }
    return `<div class="jd-text" data-no-i18n>${formatJdText(jd.original)}</div>`;
  }
  let jdTimer = null;
  function loadJd(id, opts = {}) {
    const { start = false, retry = false, times = 0 } = opts;
    clearTimeout(jdTimer);
    if (!API) return;
    const prev = state.jdByJob[id] || {};
    const trigger = start || retry;
    if (trigger || (!prev.original && !prev.error)) {
      state.jdByJob[id] = { ...prev, loading: !prev.original, error: trigger ? "" : prev.error || "", looking: trigger ? true : prev.looking };
    }
    const qs = retry ? "?retry=1" : start ? "?start=1" : "";
    api("GET", `/api/jobs/${id}/jd${qs}`).then(out => {
      if (state.drawerJobId !== id) return;
      const cur = state.jdByJob[id] || {};
      const next = { ...out, loading: false, showOriginal: trigger ? false : !!cur.showOriginal };
      const changed = JSON.stringify({ ...cur, showOriginal: undefined }) !== JSON.stringify({ ...next, showOriginal: undefined });
      state.jdByJob[id] = next;
      if (changed) renderWhenIdle();
      if (out.looking) {
        if (times >= 120) {
          state.jdByJob[id] = { ...next, looking: false, error: "翻译超时，请点击重试" };
          renderWhenIdle();
          return;
        }
        jdTimer = setTimeout(() => loadJd(id, { times: times + 1 }), 2500);
      }
    }).catch(err => {
      if (state.drawerJobId !== id) return;
      const cur = state.jdByJob[id] || {};
      state.jdByJob[id] = { ...cur, loading: false, looking: false, error: err.message || "加载职位描述失败，请重试" };
      renderWhenIdle();
    });
  }

  // The server looks into a job's company and pay when nobody has yet: asked when the job is opened, and again until
  // it is there.
  let factsTimer = null;
  function loadFacts(id, times = 0) {
    clearTimeout(factsTimer);
    if (!API) return;
    api("GET", `/api/jobs/${id}/facts`).then(out => {
      const job = state.jobs.find(j => j.id === id);
      if (!job || state.drawerJobId !== id) return;
      const { looking, ...found } = out;
      const said = () => JSON.stringify([state.looking, ...Object.keys(found).map(k => job[k])]);
      const before = said();
      Object.assign(job, found);
      state.looking = looking && times < 120 ? id : null;
      if (said() !== before) renderWhenIdle();
      if (state.looking) factsTimer = setTimeout(() => loadFacts(id, times + 1), 4000);
    }).catch(() => {
      if (state.looking === id) {
        state.looking = null;
        renderWhenIdle();
      }
    });
  }

  function renderOverview(job, sc) {
    const deep = [
      ["moves", "公司动态", () => movesBody(job)],
      ["jd", "职位解读", () => (job.analysis.jd || []).length ? factPoints(job.analysis.jd.map(text => ({ text }))) : `<p class="fact-none">暂无职位解读。</p>`],
      ["jdText", "职位描述", () => jdBody(job)],
      ["reputation", "公司风评", () => reviewBody(job, "reputation")],
      ["freedom", "自由度", () => reviewBody(job, "freedom")],
      ["interview", "薪资与面试", () => payBody(job)]
    ];
    const pay = job.analysis.pay;
    const { handle, role } = authorParts(job);
    return `
      <section class="callout d-reveal" style="--i:4">
        <span class="callout-label">综合评价</span>
        <p>${esc(job.analysis.fitSummary)}</p>
      </section>
      <section class="d-reveal" style="--i:5">
        <h3 class="sec-title">匹配度分析</h3>
        <div class="dims">
          ${DIMS.map(([key, label, hint], i) => {
            const v = sc.dims[key];
            // Until its reviews were looked up, these two are the model's estimate.
            const guess = API && (key === "reputation" || key === "freedom") && (job.analysis[key] || {}).score == null;
            const weak = isWeak(key, v) && !guess;
            return `
              <div class="dim ${weak ? "is-weak" : ""} ${guess ? "is-guess" : ""}" title="${esc(guess ? `${hint}（暂无足够的公开评价，为系统估计）` : hint)}">
                <span class="dim-name">${label}</span>
                <span class="dim-track" role="meter" aria-label="${label}" aria-valuenow="${v}" aria-valuemin="0" aria-valuemax="100"><i style="width:${v}%;--i:${i}"></i></span>
                <span class="dim-val">${v}</span>
                <span class="dim-flag">${weak ? "偏低" : guess ? "待核实" : ""}</span>
              </div>`;
          }).join("")}
        </div>
      </section>
      <section class="kv d-reveal" style="--i:6">
        <div class="kv-salary"><span>薪资</span><b>${esc(shortSalary(job))}</b>${salaryBar(job)}${pay && pay.year && !statesPay(job) ? `<small>同类岗位${esc(yearText(pay.year))}</small>` : ""}</div>
        <div class="${job.wlbLevel === "warn" ? "is-warn" : ""}"><span>自由度</span><b>${esc(wlbValue(job))}</b></div>
        <div><span>职级</span><b>${esc(job.level)}</b></div>
        <div><span>工签</span><b>${job.visa ? "支持" : visaNo(job) ? "不提供" : "未注明"}</b></div>
      </section>
      ${job.directQuote ? `
        <section class="quote d-reveal" style="--i:7">
          <p>${esc(job.directQuote)}</p>
          <div class="quote-by"><span class="d-mono sm">${esc(handle.replace("@", "").slice(0, 1).toUpperCase())}</span><b>${esc(handle)}</b><span>${esc(role)}</span><a href="${esc(job.directUrl)}" target="_blank" rel="noreferrer" data-behavior-event="direct_click" data-behavior-job-id="${esc(job.id)}" data-behavior-surface="drawer_direct">X 原帖${icon("arrowUpRight", 13, "", 2.4)}</a></div>
        </section>` : ""}
      <section class="d-reveal" style="--i:8">
        <h3 class="sec-title">深度分析</h3>
        <div class="acc-list">
          ${deep.map(([key, label, body]) => {
            const k = `${job.id}:${key}`;
            const open = state.openFacts.has(k);
            return `
              <div class="acc-row ${open ? "is-open" : ""}">
                <button class="acc-head" data-action="toggle-fact" data-key="${k}" aria-expanded="${open}"><b>${label}</b><span>${open ? "" : esc(factHint(job, key))}</span>${icon("chevronDown", 16, "", 2.2)}</button>
                ${open ? `<div class="acc-body">${body()}</div>` : ""}
              </div>`;
          }).join("")}
        </div>
      </section>
      <section class="d-reveal" style="--i:9">
        <button class="ask-btn" data-action="ask-about" data-id="${job.id}">
          <span class="chat-avatar sm">${icon("compass", 15)}</span>
          <span class="ask-text"><b>Ask Me</b><span>了解评分依据与准备建议</span></span>
          ${icon("arrowRight", 16, "", 2.2)}
        </button>
      </section>`;
  }

  function renderRewrites(job, rid, rw) {
    const top = topResumeId(job);
    return `
      <section class="resume-pick d-reveal" style="--i:4">
        ${state.resumes.map(r => {
          const s = job.scoresByResume[r.id]?.total;
          const scored = s != null;
          return `
            <button class="resume-opt ${r.id === rid ? "is-on" : ""}" data-action="select-resume" data-id="${job.id}" data-resume="${r.id}" aria-pressed="${r.id === rid}" ${scored ? "" : "disabled"}>
              <span class="resume-opt-main"><b>${esc(resumeTitle(r))}</b><span>${!scored ? "将于下次更新后评分" : r.id === top ? "最匹配" : r.lang === "EN" ? "英文" : "中文"}</span></span>
              <span class="score">${scored ? s : "—"}</span>
            </button>`;
        }).join("")}
      </section>
      ${rw.strategy ? `<section class="d-reveal" style="--i:5"><h3 class="sec-title">优化策略</h3><p class="strategy">${esc(rw.strategy)}</p></section>` : ""}
      <section class="d-reveal" style="--i:6">
        <h3 class="sec-title">逐项优化 · 仅基于简历中的真实经历</h3>
        ${rw.items.length ? `
          <div class="rewrites">
            ${rw.items.map(it => `
              <div class="rewrite">
                <div class="rewrite-anchor">${icon("fileText", 14)}${esc(it.anchor)}</div>
                <div class="diff del"><span>原文</span><p>${esc(it.before)}</p></div>
                <div class="diff add"><span>优化后</span><p>${esc(it.after)}</p></div>
                <p class="rewrite-why">${esc(it.why)}</p>
              </div>`).join("")}
          </div>` : `<div class="empty-inline">该简历无需针对此岗位大幅调整，或建议改用另一份简历投递。</div>`}
      </section>
      ${rw.gaps.length ? `
        <section class="d-reveal" style="--i:7">
          <h3 class="sec-title">面试准备</h3>
          <ul class="checklist">${rw.gaps.map(g => `<li>${esc(g)}</li>`).join("")}</ul>
        </section>` : ""}`;
  }

  /* ---------- 日报 ---------- */
  // The day's report, laid out like the rest of the app.
  function renderReportPreview() {
    const curated = curatedJobs();
    const main = curated.filter(isPick).length;
    const pending = state.prefSuggestions.length;
    const where = placesOf(curated);
    return `
      <div class="rp">
        <header class="rp-head">
          <div class="rp-date"><b>${TODAY.day}</b><span>${TODAY.month}<br />${TODAY.week}</span></div>
          <div class="rp-title">
            <h1>今日推荐</h1>
            ${where ? `<p>${icon("pin", 14)}${esc(where)}</p>` : ""}
          </div>
        </header>
        <div class="rp-stats">
          <div><b>${curated.length}</b><span>推荐岗位</span></div>
          <div><b>${main}</b><span>精选</span></div>
          <div><b>${visibleJobs().filter(isNewToday).length}</b><span>今日新增</span></div>
          <div><b>${TRACKED_COMPANIES}</b><span>跟踪公司</span></div>
        </div>
        ${pending || SYNC.repaired.length ? `
        <div class="rp-notes">
          ${pending ? `<button class="rp-note" data-action="open-prefs">${icon("sliders", 15)}<span>有 ${pending} 条建议待您确认</span>${icon("arrowRight", 14, "", 2.2)}</button>` : ""}
          ${SYNC.repaired.map(r => `<div class="rp-note ok">${icon("shieldCheck", 15)}<span>${esc(r.source)}：${esc(r.detail)}</span></div>`).join("")}
        </div>` : ""}
        <section class="rp-sec">
          <h2 class="rp-h2">概览</h2>
          ${curated.length ? `<div class="ov">${renderReportRows(curated)}</div>` : `<p class="empty-inline">今日暂无推荐岗位，新岗位将于下次更新后呈现</p>`}
        </section>
        ${renderCompanySuggestions()}
        <section class="rp-sec">
          <h2 class="rp-h2">岗位详情</h2>
          <div class="rp-jobs">${curated.map(renderReportJob).join("")}</div>
        </section>
      </div>`;
  }

  // 概览: the day's jobs at a glance, the 精选 ones first. A line each, with every column in its place.
  function renderReportRows(jobs) {
    const row = j => `
      <button class="ov-row" data-action="open-drawer" data-id="${j.id}">
        ${companyMark(shortName(j), j.logo)}
        <span class="ov-main"><span><b>${esc(shortName(j))}</b>${esc(j.city)}</span><b>${esc(j.title)}</b></span>
        <b class="ov-score">${scoreOf(j).total}</b>
      </button>`;
    const picks = jobs.filter(isPick), rest = jobs.filter(j => !isPick(j));
    return [[picks, "精选", "is-pick"], [rest, picks.length ? "其他推荐" : "推荐岗位", ""]].filter(([list]) => list.length).map(([list, label, cls], n) => `
      <div class="ov-group ${cls}">
        <div class="ov-label"><span>${label}<b>${list.length}</b></span>${n ? "" : "<span>匹配度</span>"}</div>
        ${list.map(row).join("")}
      </div>`).join("");
  }

  // Where the day's jobs are, the places with most of them first.
  function placesOf(jobs) {
    const n = new Map();
    jobs.filter(j => !j.nowhere).forEach(j => n.set(j.city, (n.get(j.city) || 0) + 1));
    const list = [...n].sort((x, y) => y[1] - x[1]).map(([city]) => city);
    return list.length > 3 ? `${list.slice(0, 3).join("、")}等 ${list.length} 地` : list.join("、");
  }
  // On the board since today, by the reader's own clock.
  function isNewToday(j) { return new Date(j.foundAt || NOW - j.postedHours * 3600e3).toDateString() === NOW.toDateString(); }

  // 推荐新公司: what the companies on your list have in common, then new ones like them, a batch at a time.
  const PICK_POLL_MS = 4000;
  const COMPANY_PICK_MAX_WAIT_MS = 13 * 60 * 1000;
  const BLOGGER_PICK_MAX_WAIT_MS = 5 * 60 * 1000;
  const PICK_MAX_ERRORS = 5;
  const isPickErr = note => /超时|失败|异常/.test(note || "");
  const isPickRetry = note => /超时|失败|异常|未找到/.test(note || "");
  const visiblePickNote = (list, note) => (list.length && /超时/.test(note || "")) ? "" : (note || "");
  function renderCompanySuggestions() {
    if (!API) return "";
    const list = state.companySuggestions, p = state.companyPick;
    const note = visiblePickNote(list, p.note);
    const retry = !list.length && isPickRetry(note);
    const next = p.looking
      ? `<span class="pick-wait" role="status"><i class="fdot is-new" aria-hidden="true"></i>${esc(p.looking)}</span>`
      : `<button class="pill pill-light pill-sm" data-action="next-companies">${icon("rotate", 14)}${list.length ? "换一批" : retry ? "重新获取" : "获取推荐"}</button>`;
    const hint = p.looking ? (list.length ? "" : "预计需要数分钟，您可先浏览其他内容") : note || (list.length ? "" : p.listed >= 3 ? "系统将根据您名单中的公司，推荐同类型的优质企业" : "关注 3 家及以上公司后，系统将根据其共同特征为您推荐");
    const basis = [
      (p.traits || []).length && ["推荐依据", `您名单中 ${p.listed} 家公司的共同特征：${esc(p.traits.join("、"))}`],
      (state.hides.avoid || []).length && ["避开特征", `您隐藏的 ${state.hides.items.length} 家公司的共同特征：${esc(state.hides.avoid.join("、"))} <button class="link-btn" data-action="open-hides">查看记录</button>`],
      list.length && p.theme && ["本批方向", `<b>${esc(p.theme)}</b>${p.alike.length ? `，参考 ${esc(p.alike.join("、"))}` : ""}`]
    ].filter(Boolean);
    return `
      <section class="rp-sec">
        <div class="pick-head"><h2 class="rp-h2">推荐新公司${list.length ? `<small>${list.length}</small>` : ""}</h2>${next}</div>
        ${basis.length ? `<dl class="pick-basis">${basis.map(([dt, dd]) => `<div><dt>${dt}</dt><dd>${dd}</dd></div>`).join("")}</dl>` : ""}
        ${hint ? `<p class="pick-hint${!p.looking && isPickErr(note) ? " is-err" : ""}">${esc(hint)}</p>` : ""}
        <div class="co-grid">
          ${p.looking && !list.length ? [0, 1, 2, 3].map(k => `<div class="co-card is-coming" style="--k:${k}" aria-hidden="true"><i></i><i></i><i></i></div>`).join("") : list.map(renderCompanyCard).join("")}
        </div>
        ${list.length > 2 && !p.looking ? `<button class="pill pill-light pick-end" data-action="next-companies" data-val="end">${icon("rotate", 15)}换一批</button>` : ""}
      </section>`;
  }

  // Some companies' hiring pages can't be found from outside; the link then opens their home page, and says so.
  const CAREERS_PAGE = /career|job|recruit|hire|hiring|talent|join|employ|vacanc|saiyo|zhaopin|招聘|加入|採用/i;
  function renderCompanyCard(c) {
    const n = c.evidence.length, fits = c.state === "fits";
    return `
      <article class="co-card">
        <div class="co-top">
          ${companyMark(c.name, c.logo)}
          <div class="co-id"><b>${esc(c.name)}</b><span>${esc([c.regions.join("、"), c.companyType].filter(Boolean).join(" · "))}</span></div>
        </div>
        ${c.why ? `<p class="co-why">${esc(c.why)}</p>` : ""}
        <div class="co-open">
          <span class="${fits ? "is-ok" : ""}">${fits ? `${n >= 5 ? "5 个以上" : `${n} 个`}匹配岗位` : c.state === "none" ? "暂无匹配岗位" : "在招岗位请前往官网查看"}</span>
          ${c.evidence.slice(0, 3).map(e => `<a href="${esc(e.url)}" target="_blank" rel="noreferrer"><span>${esc(e.title)}</span>${icon("arrowUpRight", 13, "", 2.2)}</a>`).join("")}
        </div>
        <div class="co-foot">
          <button class="pill pill-dark pill-sm" data-action="accept-company" data-id="${c.id}">${icon("plus", 14, "", 2.4)}关注</button>
          <button class="pill pill-ghost pill-sm" data-action="dismiss-company" data-id="${c.id}">不感兴趣</button>
          ${c.careersUrl ? `<a class="co-site" href="${esc(c.careersUrl)}" target="_blank" rel="noreferrer">${CAREERS_PAGE.test(c.careersUrl) ? "招聘页面" : "公司官网"}${icon("arrowUpRight", 13, "", 2.2)}</a>` : ""}
        </div>
      </article>`;
  }

  function setNewCompanies(out) {
    if (!out || !Array.isArray(out.items)) return;
    state.companySuggestions = out.items;
    state.companyPick = out;
  }
  function nextCompanies(fromTheEnd) {
    pickPollStarted = Date.now();
    pickPollErrors = 0;
    state.companyPick = { ...state.companyPick, looking: "正在分析公司名单", note: "" };
    render();
    if (fromTheEnd) document.querySelector(".pick-head")?.scrollIntoView({ block: "start" }); // where the next batch begins
    api("POST", "/api/company-suggestions/next").then(out => {
      setNewCompanies(out);
      if (!state.companyPick.looking) {
        pickPollStarted = 0;
        pickPollErrors = 0;
      }
      render();
      awaitNewCompanies();
    }).catch(err => {
      pickPollStarted = 0;
      pickPollErrors = 0;
      const msg = err.message || "获取失败，请稍后重试";
      state.companyPick = { ...state.companyPick, looking: "", note: state.companySuggestions.length ? state.companyPick.note || "" : msg };
      render();
      toast(msg);
    });
  }
  // While a batch is being found: asks every few seconds, stopping after a bounded wait or repeated errors.
  let pickTimer = null, pickPollStarted = 0, pickPollErrors = 0;
  function stopPickPolling(note) {
    clearTimeout(pickTimer);
    pickTimer = null;
    pickPollStarted = 0;
    pickPollErrors = 0;
    if (note) {
      state.companyPick = { ...state.companyPick, looking: "", note };
      renderWhenIdle();
    }
  }
  function awaitNewCompanies() {
    clearTimeout(pickTimer);
    if (!state.companyPick.looking) {
      pickPollStarted = 0;
      pickPollErrors = 0;
      return;
    }
    if (!pickPollStarted) pickPollStarted = Date.now();
    if (Date.now() - pickPollStarted >= COMPANY_PICK_MAX_WAIT_MS) {
      stopPickPolling("加载超时，暂未获取到推荐结果，请稍后重试");
      return;
    }
    pickTimer = setTimeout(() => {
      api("GET", "/api/company-suggestions").then(out => {
        if (!out || typeof out !== "object" || !Array.isArray(out.items)) throw new Error("bad response");
        pickPollErrors = 0;
        if (!out.looking) {
          setNewCompanies(out);
          stopPickPolling("");
          renderWhenIdle();
          return;
        }
        if (out.looking !== state.companyPick.looking) {
          state.companyPick = { ...state.companyPick, looking: out.looking }; // a step further
          renderWhenIdle();
        }
        awaitNewCompanies();
      }).catch(() => {
        pickPollErrors += 1;
        if (pickPollErrors >= PICK_MAX_ERRORS) {
          stopPickPolling("网络异常，暂无法获取推荐状态，请稍后重试");
          return;
        }
        awaitNewCompanies();
      });
    }, PICK_POLL_MS);
  }

  function decideCompany(id, decision) {
    const c = state.companySuggestions.find(x => String(x.id) === String(id));
    if (!c) return;
    const done = out => {
      const inFeishu = !!(out && out.feishu);
      if (inFeishu && USER.feishuList != null) USER.feishuList += 1;
      state.companySuggestions = state.companySuggestions.filter(x => x.id !== c.id);
      if (!state.companySuggestions.length && !state.companyPick.looking) { // the batch is done: the next one, if it's waiting
        api("GET", "/api/company-suggestions").then(out => { setNewCompanies(out); render(); awaitNewCompanies(); }).catch(() => {});
      }
      if (API) refreshHides(); // followed: no longer hidden; turned down: kept, with a reason
      if (decision !== "accept" && out && out.hide) {
        askWhy(out.hide, { undo: true, twice: out.hide.whole });
        return;
      }
      render();
      toast(decision !== "accept" ? "已不再推荐该公司" : inFeishu ? `已关注 ${c.name}，并同步至飞书名单`
        : `已关注 ${c.name}${c.supported ? "，将于下次更新时同步其岗位" : "，正在检索其招聘页面"}`);
    };
    if (!API) return done();
    api("POST", `/api/company-suggestions/${c.id}/${decision}`)
      .then(out => (decision === "accept" ? refreshFollowing().then(() => out) : out))
      .then(done)
      .catch(err => toast(err.message || "保存失败，请稍后重试"));
  }

  function renderReportJob(j) {
    const rid = bestResumeId(j);
    const s = scoreOf(j, rid).total;
    const rw = j.rewritesByResume[rid];
    const it = rw?.items?.[0];
    return `
      <article class="rp-job">
        <div class="rp-job-head">
          <div class="ring ring-card ${isPick(j) ? "hi" : s < 78 ? "lo" : "mid"}" style="--p:${s}"><div class="ring-num"><b>${s}</b></div></div>
          <div class="rp-job-id">
            <div class="rp-job-meta">${verdictChip(j.verdict)}<span>${esc(shortName(j))} · ${esc(j.city)} · ${esc(sourceLabel(j))}</span></div>
            <h3>${esc(j.title)}</h3>
          </div>
        </div>
        <div class="rp-facts">
          <span class="chip">${esc(shortSalary(j))}</span>
          <span class="chip">自由度 ${esc(wlbValue(j))}</span>
          <span class="chip">建议使用${esc(resumeShort(resumeById(rid)))}</span>
        </div>
        <p class="rp-verdict">${esc(j.analysis.fitSummary)}</p>
        ${rw?.strategy ? `
          <div class="rp-rewrite">
            <span class="rp-label">简历优化</span>
            <p>${esc(rw.strategy)}</p>
            ${it ? `<div class="diff del"><span>原文</span><p>${esc(it.before)}</p></div><div class="diff add"><span>优化后</span><p>${esc(it.after)}</p></div>` : ""}
          </div>` : ""}
        <div class="rp-links">
          <a class="pill pill-dark pill-sm" href="${esc(j.applyUrl)}" target="_blank" rel="noreferrer" data-behavior-event="apply_click" data-behavior-job-id="${esc(j.id)}" data-behavior-surface="report">官网投递${icon("arrowUpRight", 14, "", 2.4)}</a>
          ${j.directUrl ? `<a class="pill pill-light pill-sm" href="${esc(j.directUrl)}" target="_blank" rel="noreferrer" data-behavior-event="direct_click" data-behavior-job-id="${esc(j.id)}" data-behavior-surface="report_direct">X 原帖${icon("arrowUpRight", 14, "", 2.4)}</a>` : ""}
          <button class="pill pill-ghost pill-sm" data-action="open-drawer" data-id="${j.id}">完整分析</button>
        </div>
      </article>`;
  }

  function renderReportSheet() {
    return `
      <div class="sheet">
        <div class="sheet-top">
          <header class="sheet-head">
            <span class="sheet-icon">${icon("fileText", 19, "", 2.2)}</span>
            <div class="sheet-id"><b>求职日报</b></div>
            <button class="icon-btn icon-btn-lg" data-action="close-drawer" title="关闭（Esc）" aria-label="关闭">${icon("x", 18)}</button>
          </header>
        </div>
        <div class="sheet-body">${renderReportPreview()}</div>
      </div>`;
  }

  /* ---------- 数据源 ---------- */
  // Where jobs come from: company careers sites the server reads every 3 hours, sites you log in to with your own
  // account (the agent reads them in the server's browser at 9:30 and 15:30), and X. Each has a switch. Members see
  // only the sites they log in to; 官网 and X belong to the whole board.
  function demoSources() {
    const days = [...Array(7)].map((_, i) => { const d = new Date(NOW); d.setDate(d.getDate() - 6 + i); return `${d.getMonth() + 1}/${d.getDate()}`; });
    const words = ["后训练", "Agent", "强化学习"];
    const idle = { loggedIn: false, risk: null, running: false, phase: null, done: 0, total: 0 };
    const login = (key, name, home, url, extra) => ({ key, name, kind: "login", enabled: false, maxOpen: 10, places: [], home, login: home, schedule: "每日 9:30、15:30",
      searches: words.map(w => ({ label: w, url: url(w) })), onBoard: 0, week: [0, 0, 0, 0, 0, 0, 0], days, lastRun: null, state: { ...idle }, ...extra });
    return [
      { key: "web", name: "公司官网", kind: "auto", enabled: true, companies: 51, auto: 36, schedule: "每 3 小时", onBoard: 64, week: [6, 9, 4, 12, 7, 10, 8], days, lastRun: { ago: "2 小时前", failed: 0 } },
      login("boss", "BOSS直聘", "https://www.zhipin.com/web/geek/job", w => `https://www.zhipin.com/web/geek/job?query=${encodeURIComponent(w)}&city=101010100`, { pauseSeconds: 45, where: "北京" }),
      login("maimai", "脉脉", "https://maimai.cn/n/platform/homepage/jobs", w => `https://maimai.cn/web/search_center?type=job&query=${encodeURIComponent(w)}`, { pauseSeconds: 30 }),
      login("linkedin", "LinkedIn", "https://www.linkedin.com/jobs/", w => `https://www.linkedin.com/jobs/search/?keywords=${encodeURIComponent(w)}`, { pauseSeconds: 20, places: ["香港", "新加坡", "日本", "韩国", "马来西亚", "澳大利亚", "新西兰"] }),
      login("xhs", "小红书", "https://www.xiaohongshu.com/explore", w => `https://www.xiaohongshu.com/search_result?keyword=${encodeURIComponent(w + " 招聘")}&type=51`, { pauseSeconds: 45 }),
      login("1p3a", "一亩三分地", "https://www.1point3acres.com/bbs/", w => `https://www.1point3acres.com/bbs/search.php?mod=forum&srchtxt=${encodeURIComponent(w)}&searchsubmit=yes`, { pauseSeconds: 35 }),
      { key: "x", name: "X 直招", kind: "soon", enabled: false, schedule: "每日 9:30、15:30", onBoard: 0, week: [0, 0, 0, 0, 0, 0, 0], days, lastRun: null }
    ];
  }
  function sourceSwitch(src) { return src.key === "web" ? "官网" : src.key === "x" ? "X 直招" : src.name; }
  function quoteWords(list) { return list.map(w => `「${w}」`).join(""); }
  // What a source looks at, in a few words; what they all have in common is said once, under the table.
  function sourceSub(src) {
    if (src.key === "x") return "团队成员与招聘专员发布的招聘信息";
    if (src.kind === "auto") return `共 ${src.companies} 家公司，其中 ${src.auto} 家自动更新`;
    if (!src.enabled) return "使用您的个人账号检索";
    if (src.key === "linkedin") {
      if (!src.places.length) return "您的目标地区不含中国大陆以外的地区，暂无检索内容";
      return `${src.places.length > 3 ? `${src.places.length} 个地区轮流检索` : src.places.join("、")}（3 周内发布）`;
    }
    if (src.key === "xhs" || src.key === "1p3a") {
      return src.searches.length ? src.searches.map(x => x.label).join("、") : "暂未设置检索关键词";
    }
    if (!src.searches.length) return "您的目标地区不含中国大陆，暂无检索内容";
    // 脉脉's lists are named after their place already: 人工智能 · 北京
    const where = bossWhere(src).replace(" · ", "");
    return `${src.searches.map(x => x.label.replace(/ · (.+)$/, "（$1）")).join("、")}${where ? `（${where}）` : ""}${src.key === "maimai" ? "，并查阅员工评价" : ""}`;
  }
  // BOSS直聘 searches one of your mainland cities each time, in turn.
  function bossWhere(src) {
    if (src.key !== "boss" || !src.where) return "";
    const cities = src.where.split("、");
    return cities.length > 3 ? ` · ${cities.length} 个城市轮流检索` : ` · ${src.where}`;
  }
  // What the helper searches there, for the 登录 popup's subtitle.
  function sourceScope(src) {
    if (src.key === "linkedin") return src.places.length ? `${src.places.length > 3 ? `${src.places.length} 个地区轮流检索` : src.places.join("、")} · 3 周内发布` : "";
    return src.searches.length ? `检索${quoteWords(src.searches.map(x => x.label))}${bossWhere(src)}${src.key === "maimai" ? "，并查阅匹配公司的员工评价" : ""}` : "";
  }
  // The last look: when, what came of it, and whether something went wrong.
  function lastRun(src) {
    const r = src.lastRun;
    if (!r) return [src.kind === "auto" ? "尚未更新" : "尚未检索", "", false];
    if (src.key === "x") return [r.ago, r.status === "error" ? "检索失败" : r.status === "stopped" ? "已中止" : `检索 ${r.fetched} 条，${r.jobs} 条为招聘`, r.status === "error"];
    if (src.kind === "auto") return [r.ago, r.failed ? `${r.failed} 家更新失败` : "全部更新成功", !!r.failed];
    const said = {
      ok: r.note === "暂无新岗位" ? "暂无新岗位" : `浏览 ${r.opened || 0} 个，收录 ${r.kept || 0} 个`,
      nothing: r.note || "暂无检索内容",
      login: "需重新登录",
      verify: "需完成安全验证",
      stopped: "已中止",
      error: "检索异常"
    }[r.status] || "";
    return [r.ago, said, r.status === "login" || r.status === "verify" || r.status === "error"];
  }
  // What a site's row says and offers, from the server's view of it.
  function sourceState(src) {
    if (src.kind === "soon") return { chip: ["即将支持", "muted"] };
    if (src.key === "x" && src.enabled) {
      return src.state && src.state.running
        ? { chip: ["检索中", "accent"], actions: [["xstop", "停止"], ["xdisable", "停用检索"]] }
        : { chip: ["每日自动", "ok"], actions: [["xrun", "立即检索"], ["xdisable", "停用检索"]] };
    }
    if (src.kind === "auto") return { chip: src.enabled ? ["自动", "ok"] : null };
    if (!src.enabled) return { chip: null };
    const st = src.state || {};
    if (st.running) return { chip: ["检索中", "accent"], running: true, actions: [["stop", "停止"]] };
    if (st.risk === "verify") return { chip: ["待验证", "bad"], actions: [["check", "前往处理"], ["clear", "已完成处理"]] };
    if (st.risk === "login" || st.loggedIn === false) return { chip: ["需登录", "warn"], actions: [["login", "前往登录"]] };
    if (st.loggedIn === null) return { chip: ["登录待确认", "warn"], actions: [["login", "前往登录"]] };
    return { chip: ["已登录", "ok"], actions: [["run", "立即检索"], ["logout", "退出登录"]] };
  }
  const SOURCE_MARKS = { boss: "B", maimai: "脉", linkedin: "in", xhs: "红", "1p3a": "地", x: "X" };
  function xActive() {
    if (!API) return true;
    const bp = state.bloggerPick || {};
    return bp.xReady === true && bp.xEnabled === true;
  }
  function renderSourceRow(src) {
    const st = sourceState(src), on = !!src.enabled, run = st.running ? src.state : null;
    const idle = src.kind === "soon" || (!on && !src.onBoard); // nothing to count yet
    const max = Math.max(1, ...src.week), week = src.week.reduce((x, y) => x + y, 0);
    const [when, said, bad] = lastRun(src);
    const acts = on ? st.actions || [] : src.kind === "login" && src.state && src.state.loggedIn === true ? [["logout", "退出登录"]] : [];
    const canConfig = API && (src.kind === "login" || (ADMIN && (src.key === "web" || src.key === "x")));
    const main = new Set(["run", "xrun", "xstop", "login", "check", "stop"]);
    return `
      <article class="src-row ${on ? "is-on" : ""}">
        <span class="co-mark is-plain" aria-hidden="true">${src.key === "web" ? icon("building", 19, "", 1.8) : `<b>${SOURCE_MARKS[src.key] || esc(src.name[0])}</b>`}</span>
        <div class="src-main">
          <div class="src-head"><b>${esc(src.name)}</b>${st.chip ? `<span class="src-state is-${st.chip[1]}">${esc(st.chip[0])}</span>` : ""}</div>
          <p>${esc(sourceSub(src))}</p>
        </div>
        <div class="src-num ${idle ? "is-idle" : ""}" data-label="看板岗位"><b>${idle ? "—" : src.onBoard}</b></div>
        <div class="src-week ${idle ? "is-idle" : ""}" data-label="近 7 天新增">
          ${idle ? "—" : `<span class="src-spark" role="img" aria-label="近 7 天每日新增岗位：${src.week.map((n, i) => `${src.days[i]} ${n} 个`).join("，")}">${src.week.map((n, i) => `<i style="--h:${n ? Math.max(16, Math.round(n / max * 100)) : 0}%" title="${src.days[i]} · ${n} 个"></i>`).join("")}</span><b>${week}</b>`}
        </div>
        <div class="src-last ${idle ? "is-idle" : ""}" data-label="最近检索">
          ${run ? `<b>${esc(run.phase)}${run.total ? `<small>${run.done}/${run.total}</small>` : ""}</b><span class="src-bar" role="progressbar" aria-valuemin="0" aria-valuemax="${run.total}" aria-valuenow="${run.done}"><i style="width:${Math.round(100 * run.done / Math.max(1, run.total))}%"></i></span>`
            : idle ? "—" : `<b>${esc(when)}</b>${said ? `<span class="${bad ? "is-bad" : ""}">${esc(said)}</span>` : ""}`}
        </div>
        <div class="src-actions">${acts.map(([act, label]) => `<button class="${main.has(act) ? "pill pill-light pill-sm" : "link-btn"}" data-action="source-${act}" data-key="${src.key}">${act === "stop" || act === "xstop" ? icon("stop", 13, "", 2.4) : act === "check" || act === "login" ? icon("arrowUpRight", 13, "", 2.4) : ""}${esc(label)}</button>`).join("")}${canConfig ? `<button class="link-btn" data-action="source-config" data-key="${src.key}">配置</button>` : ""}</div>
        <button class="src-switch" role="switch" aria-checked="${on}" aria-label="${esc(src.name)}" data-action="source-toggle" data-key="${src.key}" ${src.kind === "soon" ? "disabled" : ""}><span class="switch ${on ? "is-on" : ""}" aria-hidden="true"></span></button>
      </article>`;
  }
  function renderSources() {
    const list = state.sources.filter(x => x.key !== "x" || (x.kind !== "soon" && (ADMIN || x.enabled)));
    const live = list.filter(x => x.kind !== "soon"), on = live.filter(x => x.enabled);
    const hasX = list.some(x => x.key === "x" && x.enabled) || xActive();
    const sum = f => list.reduce((n, x) => n + f(x), 0);
    // What waits for the person: a site to log in to, or a verification to pass.
    const stuck = on.map(x => [x, sourceState(x).chip]).filter(([, c]) => c && (c[1] === "warn" || c[1] === "bad"));
    const loginList = list.filter(x => x.kind === "login");
    const looks = Math.max(0, ...loginList.map(x => x.maxOpen || 0));
    const webSrc = list.find(x => x.key === "web");
    const webSched = (webSrc && webSrc.schedule) || "每 3 小时";
    const loginSched = (loginList[0] && loginList[0].schedule) || "每日 9:30、15:30";
    const kpi = (label, n, note, cls = "") => `<div class="kpi"><span>${label}</span><b>${n}</b><em class="${cls}">${note}</em></div>`;
    return `
      <main class="page src-page ${state.animPage ? "anim-page" : ""}">
        <header class="hello src-page-head reveal" style="--i:0">
          <h1 class="hello-title">数据源</h1>
          ${API && ADMIN ? `<button class="pill pill-light pill-sm" data-action="plat-modal-open">${icon("sliders", 14, "", 2.1)}平台级配置</button>` : ""}
        </header>
        <section class="kpis reveal" style="--i:1">
          ${kpi("看板岗位", sum(x => x.onBoard || 0), "当前在招且符合您的偏好")}
          ${kpi("近 7 天新增", sum(x => x.week.reduce((p, q) => p + q, 0)), `今日 ${sum(x => x.week[x.week.length - 1] || 0)} 个`)}
          ${kpi("已启用来源", `${on.length}<small>/ ${live.length}</small>`, "按计划自动检索")}
          ${kpi("待您处理", stuck.length, stuck.length ? stuck.map(([x, c]) => `${esc(x.name)}${esc(c[0])}`).join("、") : "各来源运行正常", stuck.length ? "is-accent" : "")}
        </section>
        <section class="rp-sec reveal" style="--i:2">
          <div class="pick-head">
            <h2 class="rp-h2">岗位来源</h2>
            ${API ? `<button class="pill pill-light pill-sm" data-action="cs-modal-open">${icon("plug", 14, "", 2.1)}自定义数据源${(state.customSources || []).length ? `<span class="head-count">${(state.customSources || []).length}</span>` : ""}</button>` : ""}
          </div>
          <div class="src-table">
            <div class="src-scroll">
              <div class="src-row src-th" aria-hidden="true"><span></span><span>来源</span><span>看板岗位</span><span>近 7 天新增</span><span>最近检索</span><span></span><span>启用</span></div>
              ${list.map(renderSourceRow).join("")}
            </div>
          </div>
          <p class="src-foot">${icon("shieldCheck", 14)}<span>${ADMIN ? `公司官网${esc(webSched)}更新一次；` : hasX ? "公司官网与 X 直招由管理员统一管理，相关岗位已同步至您的看板。" : "公司官网由管理员统一管理，相关岗位已同步至您的看板。"}招聘网站于${esc(loginSched)}自动检索，每次最多浏览 ${looks} 个岗位。检索使用您的个人账号，登录信息加密保存，仅供您本人使用。</span></p>
        </section>
        ${API ? `<div class="reveal" style="--i:3">${renderCompanySuggestions()}</div>${renderBloggers()}` : ""}
      </main>`;
  }

  // A delete button that asks first: the trash can turns into 确定删除, and that deletes.
  function delButton(action, key, name) {
    const sure = state.sure === `${action} ${key}`;
    return `<button class="del-btn ${sure ? "pill pill-sm is-sure" : "icon-btn"}" data-action="${action}" data-key="${esc(key)}" title="删除" aria-label="${sure ? "确定删除" : "删除"}「${esc(name)}」">${sure ? "确定删除" : icon("trash", 16)}</button>`;
  }
  function pressedTwice(el) {
    const me = `${el.dataset.action} ${el.dataset.key}`;
    if (state.sure === me) {
      state.sure = null;
      return true;
    }
    state.sure = me;
    render();
    document.querySelector(".del-btn.is-sure")?.focus({ preventScroll: true });
    return false;
  }
  // Leaves the page's list at once; when the server couldn't delete it, it comes back and the page says so.
  function deleteFrom(list, isIt, path, done) {
    const before = state[list];
    state[list] = before.filter(x => !isIt(x));
    render();
    api("DELETE", path).then(done).catch(err => {
      state[list] = before;
      render();
      toast(err.message);
    });
  }
  // A blogger you no longer follow: the jobs that came from it leave the board.
  function unfollowed() {
    return reloadJobs().then(relayout).catch(() => {}); // it is deleted either way; the jobs follow at the next load
  }

  // X 博主 on the 数据源 page: add by @handle or profile link, review followed accounts, and browse recommendations in batches.
  function bloggerKindBadge(kind) {
    const hiring = kind === "hiring";
    return `<span class="blg-kind ${hiring ? "is-hiring" : ""}">${hiring ? "团队/HR直招" : "行业汇总"}</span>`;
  }
  function renderBloggerCard(b) {
    const fans = n => (n == null ? "" : n >= 10000 ? `${+(n / 10000).toFixed(1)} 万关注者` : `${n} 关注者`);
    const meta = [`@${b.username}`, fans(b.followers)].filter(Boolean).join(" · ");
    const initial = ((b.name || b.username).match(/[\p{L}\p{N}]/u) || ["X"])[0].toUpperCase();
    return `
      <article class="co-card">
        <div class="co-top">
          <span class="co-mark is-plain" aria-hidden="true"><b>${esc(initial)}</b></span>
          <div class="co-id"><div class="blg-card-head"><b>${esc(b.name || b.username)}</b>${bloggerKindBadge(b.kind)}</div><span>${esc(meta)}</span></div>
        </div>
        ${b.why || b.description ? `<p class="co-why">${esc(b.why || b.description)}</p>` : ""}
        <div class="co-foot">
          <button class="pill pill-dark pill-sm" data-action="accept-blogger" data-id="${b.id}">${icon("plus", 14, "", 2.4)}关注</button>
          <button class="pill pill-ghost pill-sm" data-action="dismiss-blogger" data-id="${b.id}">不感兴趣</button>
          ${b.sampleUrl ? `<a class="co-site" href="${esc(b.sampleUrl)}" target="_blank" rel="noreferrer">查看示例${icon("arrowUpRight", 13, "", 2.2)}</a>` : ""}
        </div>
      </article>`;
  }
  function renderBloggerPickModal() {
    if (!API || !state.bloggerPickOpen || !xActive()) return "";
    const enter = state.enter === "dialog" ? "is-entering" : "";
    const list = state.bloggerSuggestions, p = state.bloggerPick || {};
    const note = visiblePickNote(list, p.note);
    const xReady = p.xReady !== false;
    const retry = !list.length && isPickRetry(note);
    const curators = list.filter(b => b.kind !== "hiring");
    const hiring = list.filter(b => b.kind === "hiring");
    const next = p.looking
      ? `<span class="pick-wait" role="status"><i class="fdot is-new" aria-hidden="true"></i>${esc(p.looking)}</span>`
      : `<button class="pill pill-light pill-sm" data-action="next-bloggers" ${xReady ? "" : "disabled"}>${icon("rotate", 14)}${list.length ? "换一批" : retry ? "重新获取" : "获取推荐"}</button>`;
    const hint = p.looking
      ? (list.length ? "" : "正在从 X 检索行业汇总博主与活跃招聘的团队负责人、Staff 及公司 HR，预计需要一分钟")
      : !xReady
        ? "X 尚未接入，暂无法推荐博主"
        : note || (list.length ? "" : "系统将根据您的求职方向与画像，拆分为「行业汇总博主」与「活跃招聘的团队负责人 / Staff」（含公司 HR）两类进行推荐");
    const renderGroup = (title, sub, items, emptyText) => `
      <div class="blg-group">
        <div class="blg-group-head"><h3>${title}<small>${items.length}</small></h3>${sub ? `<span>${sub}</span>` : ""}</div>
        ${items.length ? `<div class="co-grid">${items.map(renderBloggerCard).join("")}</div>` : `<p class="blg-group-empty">${emptyText}</p>`}
      </div>`;
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="blg-pick-close">
        <div class="dialog dialog-src is-wide blg-pick-dialog ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="blogger-pick-head">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("target", 20, "", 2.1)}</span>
            <div><h2 id="blogger-pick-head">推荐 X 博主${list.length ? `<small>${list.length}</small>` : ""}</h2><p>按「行业汇总博主」与「活跃招聘的团队负责人 / Staff」两类推荐</p></div>
            <button class="icon-btn icon-btn-lg" data-action="blg-pick-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="modal-subbar">
            ${hint ? `<p class="pick-hint${!p.looking && isPickErr(note) ? " is-err" : ""}">${esc(hint)}</p>` : `<span></span>`}
            ${next}
          </div>
          ${p.looking && !list.length
            ? `<div class="co-grid">${[0, 1, 2, 3].map(k => `<div class="co-card is-coming" style="--k:${k}" aria-hidden="true"><i></i><i></i><i></i></div>`).join("")}</div>`
            : list.length
              ? renderGroup("行业汇总博主", "持续整理并转发多公司岗位机会", curators, "本批暂未筛出符合条件的行业汇总博主")
                + renderGroup("活跃招聘的团队负责人 / Staff", "含团队负责人、核心成员及公司 HR / 招聘专员", hiring, "本批暂未筛出活跃招聘的团队负责人、Staff 或公司 HR")
              : ""}
          ${list.length > 2 && !p.looking ? `<button class="pill pill-light pick-end" data-action="next-bloggers" data-val="end">${icon("rotate", 15)}换一批</button>` : ""}
        </div>
      </div>`;
  }
  function renderBloggers() {
    if (API && !xActive()) return "";
    const mine = state.bloggers;
    const full = mine.length >= OWN_MAX.bloggers;
    const bp = state.bloggerPick || {};
    const blgPickCount = (state.bloggerSuggestions || []).length;
    const row = (b, name, sub, note, acts) => `
      <div class="blg-row">
        <span class="co-mark is-plain" aria-hidden="true"><b>${esc(((name || b.username).match(/[\p{L}\p{N}]/u) || ["X"])[0].toUpperCase())}</b></span>
        <div class="blg-main"><b>${esc(name || b.username)}<em>@${esc(b.username)}</em>${bloggerKindBadge(b.kind)}</b><span>${sub}</span></div>
        <span class="blg-note">${note}</span>
        <div class="blg-acts">${acts}</div>
      </div>`;
    return `
      <section class="rp-sec reveal" style="--i:4">
        <div class="pick-head">
          <h2 class="rp-h2">X 博主${mine.length ? `<small>${mine.length}</small>` : ""}</h2>
          <div class="pick-head-acts">
            ${full ? `<span class="blg-limit">已达上限 ${OWN_MAX.bloggers} 个</span>` : ""}
            ${API ? `<button class="pill pill-light pill-sm" data-action="blg-pick-open">${icon("target", 14, "", 2.1)}推荐 X 博主${bp.looking ? `<i class="fdot is-new" aria-hidden="true"></i>` : blgPickCount ? `<span class="head-count">${blgPickCount}</span>` : ""}</button>` : ""}
          </div>
        </div>
        <div class="src-table">
          <div class="blg-add">
            ${customSelect({
              key: "bloggerKind",
              id: "blogger-kind",
              value: state.bloggerKind === "hiring" ? "hiring" : "curator",
              options: [["curator", "行业汇总"], ["hiring", "团队/HR直招"]],
              ariaLabel: "博主类别",
              disabled: full || state.addingBlogger,
              cls: "is-blg-kind"
            })}
            <input class="field blg-input" id="blogger-input" data-draft value="${esc(state.drafts["blogger-input"] || "")}" placeholder="输入 @账号 或 X 主页链接，例如 @ai_jobs" autocomplete="off" autocapitalize="none" spellcheck="false" maxlength="120" aria-label="X 博主账号" ${full || state.addingBlogger ? "disabled" : ""} />
            <button class="pill pill-dark pill-sm" data-action="add-blogger" ${full || state.addingBlogger ? "disabled" : ""}>${state.addingBlogger ? `${icon("loader", 14, "spin")}添加中` : `${icon("plus", 14, "", 2.4)}添加`}</button>
          </div>
          <div class="blg-scroll">
            ${mine.map(b => row(b, b.name, esc(b.description || "已关注"), b.jobs ? `${b.jobs} 个岗位` : "暂无岗位", delButton("del-blogger", b.username, `@${b.username}`))).join("")}
            ${!mine.length ? `<p class="blg-empty">暂未关注 X 博主。添加后，系统将定期读取其最新内容并同步相关招聘信息。</p>` : ""}
          </div>
        </div>
      </section>`;
  }
  function setBloggerPick(out) {
    if (!out || !Array.isArray(out.items)) return;
    state.bloggerSuggestions = out.items;
    state.bloggerPick = out;
  }
  function nextBloggers(fromTheEnd) {
    bloggerPollStarted = Date.now();
    bloggerPollErrors = 0;
    state.bloggerPick = { ...(state.bloggerPick || {}), looking: "正在检索 X 帖子", note: "" };
    render();
    if (fromTheEnd) {
      const dlg = document.querySelector(".blg-pick-dialog");
      if (dlg) dlg.scrollTop = 0;
      else document.getElementById("blogger-pick-head")?.scrollIntoView({ block: "start" });
    }
    api("POST", "/api/blogger-suggestions/next").then(out => {
      setBloggerPick(out);
      if (!(state.bloggerPick && state.bloggerPick.looking)) {
        bloggerPollStarted = 0;
        bloggerPollErrors = 0;
      }
      render();
      awaitNewBloggers();
    }).catch(err => {
      bloggerPollStarted = 0;
      bloggerPollErrors = 0;
      const msg = err.message || "获取失败，请稍后重试";
      state.bloggerPick = { ...(state.bloggerPick || {}), looking: "", note: state.bloggerSuggestions.length ? (state.bloggerPick.note || "") : msg };
      render();
      toast(msg);
    });
  }
  let bloggerTimer = null, bloggerPollStarted = 0, bloggerPollErrors = 0;
  function stopBloggerPolling(note) {
    clearTimeout(bloggerTimer);
    bloggerTimer = null;
    bloggerPollStarted = 0;
    bloggerPollErrors = 0;
    if (note) {
      state.bloggerPick = { ...(state.bloggerPick || {}), looking: "", note };
      renderWhenIdle();
    }
  }
  function awaitNewBloggers() {
    clearTimeout(bloggerTimer);
    const p = state.bloggerPick || {};
    if (!p.looking) {
      bloggerPollStarted = 0;
      bloggerPollErrors = 0;
      return;
    }
    if (!bloggerPollStarted) bloggerPollStarted = Date.now();
    if (Date.now() - bloggerPollStarted >= BLOGGER_PICK_MAX_WAIT_MS) {
      stopBloggerPolling("加载超时，暂未获取到推荐结果，请稍后重试");
      return;
    }
    bloggerTimer = setTimeout(() => {
      api("GET", "/api/bloggers").then(out => {
        if (!out || !Array.isArray(out.followed)) throw new Error("bad response");
        bloggerPollErrors = 0;
        const pick = out.pick || { items: out.suggestions || [], looking: "", note: "" };
        if (!pick.looking) {
          state.bloggers = out.followed;
          setBloggerPick(pick);
          stopBloggerPolling("");
          renderWhenIdle();
          return;
        }
        if (pick.looking !== (state.bloggerPick && state.bloggerPick.looking)) {
          state.bloggerPick = { ...(state.bloggerPick || {}), looking: pick.looking };
          renderWhenIdle();
        }
        awaitNewBloggers();
      }).catch(() => {
        bloggerPollErrors += 1;
        if (bloggerPollErrors >= PICK_MAX_ERRORS) {
          stopBloggerPolling("网络异常，暂无法获取推荐状态，请稍后重试");
          return;
        }
        awaitNewBloggers();
      });
    }, PICK_POLL_MS);
  }
  function addBlogger() {
    if (!API || state.addingBlogger) return;
    const input = document.getElementById("blogger-input");
    const raw = (input ? input.value : state.drafts["blogger-input"] || "").trim();
    if (!raw) {
      toast("请输入 X 账号或主页链接");
      input?.focus({ preventScroll: true });
      return;
    }
    if (state.bloggers.length >= OWN_MAX.bloggers) {
      toast(`最多关注 ${OWN_MAX.bloggers} 个博主`);
      return;
    }
    const m = raw.match(/(?:x|twitter)\.com\/@?([A-Za-z0-9_]{1,15})/i);
    const handle = (m ? m[1] : raw).replace(/^@/, "").toLowerCase();
    if (!/^[a-z0-9_]{1,15}$/.test(handle)) {
      toast("X 账号仅可包含字母、数字和下划线，例如 @ai_jobs");
      return;
    }
    if (state.bloggers.some(b => b.username.toLowerCase() === handle)) {
      state.drafts["blogger-input"] = "";
      toast(`已关注 @${handle}`);
      render();
      return;
    }
    state.drafts["blogger-input"] = raw;
    state.addingBlogger = true;
    render();
    api("POST", "/api/bloggers", { username: handle, kind: state.bloggerKind || "curator" }).then(() => refreshBloggers()).then(() => {
      state.drafts["blogger-input"] = "";
      toast(`已关注 @${handle}，将于下次检索时同步其最新内容`);
      return reloadJobs().catch(() => {});
    }).catch(err => {
      toast(err.message || "添加失败，请稍后重试");
    }).finally(() => {
      state.addingBlogger = false;
      render();
    });
  }
  function decideBlogger(id, decision) {
    const b = state.bloggerSuggestions.find(x => String(x.id) === String(id));
    if (!b) return;
    api("POST", `/api/blogger-suggestions/${b.id}/${decision}`).then(() => refreshBloggers()).then(() => {
      render();
      awaitNewBloggers();
      toast(decision === "accept" ? `已关注 @${b.username}，将于下次检索时同步其最新内容` : "已不再推荐该博主");
    }).catch(err => toast(err.message || "保存失败，请稍后重试"));
  }

  /* ---------- 数据源配置、自定义数据源与平台级配置 ---------- */
  const CUSTOM_KIND_LABEL = { url: "网页抓取", rss: "RSS / Atom", api: "JSON 接口" };
  const API_FIELD_KEYS = [
    ["itemsPath", "列表路径", "例如 data.jobs"],
    ["titleField", "职位字段", "例如 title"],
    ["companyField", "公司字段", "例如 company.name"],
    ["urlField", "链接字段", "例如 url"],
    ["cityField", "城市字段", "例如 location"],
    ["descriptionField", "描述字段", "例如 description"],
    ["salaryField", "薪资字段", "例如 salary"],
    ["postedAtField", "时间字段", "例如 published_at"],
    ["idField", "ID 字段", "例如 id"]
  ];
  function parseLines(raw) {
    return String(raw || "").split(/[\n,，、;；]+/).map(s => s.trim()).filter(Boolean);
  }
  function draftOr(id, fallback) {
    return Object.prototype.hasOwnProperty.call(state.drafts, id) ? state.drafts[id] : String(fallback ?? "");
  }
  function loadPlatformConfig(onError) {
    if (!API || !ADMIN) return;
    api("GET", "/api/admin/platform-config").then(cfg => {
      if (cfg && typeof cfg === "object") {
        state.platformCfg = cfg;
        seedPlatformDrafts(cfg);
        renderWhenIdle();
      }
    }).catch(err => {
      if (onError) onError(err);
    });
  }
  function loadSourcesExtras() {
    if (!API) return;
    api("GET", "/api/custom-sources").then(list => {
      if (Array.isArray(list)) {
        state.customSources = list;
        renderWhenIdle();
      }
    }).catch(() => {});
    loadPlatformConfig();
  }
  function seedPlatformDrafts(cfg) {
    const set = (id, v) => { state.drafts[id] = v == null ? "" : String(v); };
    set("plat-feishu-app", cfg.feishuApp);
    set("plat-feishu-table", cfg.feishuTable);
    set("plat-feishu-token", "");
    set("plat-x-token", "");
    set("plat-x-max", cfg.xMaxPerQuery);
    set("plat-x-interval", cfg.xIntervalHours);
    set("plat-web-interval", cfg.careersIntervalHours);
    set("plat-agent-times", Array.isArray(cfg.agentTimes) ? cfg.agentTimes.join(", ") : cfg.agentTimes);
    set("plat-agent-max", cfg.agentDefaultMaxOpen);
    set("plat-hide-days", cfg.hideRetentionDays);
    set("plat-job-age", cfg.jobMaxAgeDays);
    set("plat-mem-lines", cfg.memoryMaxLines ?? 200);
    set("plat-mem-bytes", cfg.memoryMaxBytes ?? 25600);
    set("plat-mem-idle", cfg.memoryIdleSeconds ?? 300);
    set("plat-mem-ttl", cfg.memoryTtlDays ?? 45);
    set("plat-mem-score-chars", cfg.memoryScoringMaxChars ?? 800);
    set("plat-mem-disc-chars", cfg.memoryDiscoveryMaxChars ?? 800);
    set("plat-compact-keep-turns", cfg.chatCompactKeepTurns ?? 4);
    set("plat-compact-soft-chars", cfg.chatCompactSoftChars ?? 18000);
    set("plat-compact-switch-chars", cfg.chatCompactSwitchChars ?? 32000);
    set("plat-compact-hard-chars", cfg.chatCompactHardChars ?? 50000);
    set("plat-compact-large-doc-chars", cfg.chatCompactLargeDocChars ?? 10000);
    set("plat-compact-summary-chars", cfg.chatCompactSummaryMaxChars ?? 1500);
    state.platformCfgFlags = {
      clearFeishuToken: false,
      clearXBearerToken: false,
      memoryEnabled: cfg.memoryEnabled !== false,
      chatCompactEnabled: cfg.chatCompactEnabled !== false
    };
  }
  function clearDraftPrefix(prefix) {
    Object.keys(state.drafts).forEach(k => { if (k.startsWith(prefix)) delete state.drafts[k]; });
  }
  function openSourceConfig(key) {
    const src = state.sources.find(x => x.key === key);
    if (!src || !API) return;
    const isShared = key === "web" || key === "x";
    if (isShared && !ADMIN) return;
    clearDraftPrefix("src-cfg-");
    clearDraftPrefix("co-");
    state.companyEdit = null;
    state.companies = key === "web" ? null : [];
    state.sourceModal = { key, name: src.name, kind: isShared ? "shared" : "login", data: null, loading: true, saving: false, flags: {} };
    state.enter = "dialog";
    render();
    const path = isShared ? `/api/admin/sources/${key}/config` : `/api/sources/${key}/config`;
    api("GET", path).then(cfg => {
      if (!state.sourceModal || state.sourceModal.key !== key) return;
      state.sourceModal.data = cfg;
      state.sourceModal.loading = false;
      if (isShared && key === "x") {
        state.sourceModal.flags = { includeHiringEn: cfg.includeHiringEn !== false, includeHiringCn: cfg.includeHiringCn !== false };
        state.drafts["src-cfg-x-max"] = String(cfg.maxPerQuery ?? 50);
        state.drafts["src-cfg-x-interval"] = String(cfg.intervalHours ?? 24);
        state.drafts["src-cfg-x-extra"] = (cfg.extraQueries || []).join("\n");
      } else if (isShared && key === "web") {
        state.drafts["src-cfg-web-interval"] = String(cfg.intervalHours ?? 3);
        state.drafts["src-cfg-web-age"] = String(cfg.jobMaxAgeDays ?? 21);
        state.drafts["src-cfg-web-timeout"] = String(cfg.timeoutSeconds ?? 25);
      } else {
        state.drafts["src-cfg-keywords"] = (cfg.keywords || []).join("\n");
        state.drafts["src-cfg-cities"] = (cfg.cities || []).join(", ");
        state.drafts["src-cfg-max-open"] = String(cfg.maxOpen ?? 10);
        state.drafts["src-cfg-pause"] = String(cfg.pauseSeconds ?? 30);
        if (key === "maimai") state.drafts["src-cfg-maimai-pages"] = String(cfg.maimaiPages ?? 5);
        if (key === "linkedin") state.drafts["src-cfg-linkedin-per"] = String(cfg.linkedinPerLook ?? 3);
      }
      render();
    }).catch(err => {
      if (state.sourceModal && state.sourceModal.key === key) {
        state.sourceModal.loading = false;
        render();
      }
      toast(err.message || "加载配置失败");
    });
    if (key === "web") loadAdminCompanies();
  }
  function loadAdminCompanies() {
    api("GET", "/api/admin/companies").then(list => {
      if (Array.isArray(list)) {
        state.companies = list;
        if (state.sourceModal && state.sourceModal.key === "web") renderWhenIdle();
      }
    }).catch(err => toast(err.message || "加载公司列表失败"));
  }
  function closeSourceModal() {
    state.sourceModal = null;
    state.companyEdit = null;
    state.sure = null;
    render();
  }
  function saveSourceModal() {
    const M = state.sourceModal;
    if (!M || M.saving || M.loading) return;
    const num = (id, fallback) => {
      const n = Number(String(state.drafts[id] ?? "").trim());
      return Number.isFinite(n) && n > 0 ? Math.round(n) : fallback;
    };
    let body;
    if (M.key === "web") {
      body = {
        intervalHours: num("src-cfg-web-interval", 3),
        jobMaxAgeDays: num("src-cfg-web-age", 21),
        timeoutSeconds: num("src-cfg-web-timeout", 25)
      };
    } else if (M.key === "x") {
      body = {
        maxPerQuery: num("src-cfg-x-max", 50),
        intervalHours: num("src-cfg-x-interval", 24),
        includeHiringEn: !!M.flags.includeHiringEn,
        includeHiringCn: !!M.flags.includeHiringCn,
        extraQueries: String(state.drafts["src-cfg-x-extra"] || "").split(/\n+/).map(s => s.trim()).filter(Boolean)
      };
    } else {
      body = {
        keywords: parseLines(state.drafts["src-cfg-keywords"]),
        cities: parseLines(state.drafts["src-cfg-cities"]),
        maxOpen: num("src-cfg-max-open", 10),
        pauseSeconds: num("src-cfg-pause", 30)
      };
      if (M.key === "maimai") body.maimaiPages = num("src-cfg-maimai-pages", 5);
      if (M.key === "linkedin") body.linkedinPerLook = num("src-cfg-linkedin-per", 3);
    }
    M.saving = true;
    render();
    const path = M.kind === "shared" ? `/api/admin/sources/${M.key}/config` : `/api/sources/${M.key}/config`;
    api("PUT", path, body).then(() => {
      toast(`已保存${M.name}配置`);
      closeSourceModal();
      refreshSources(false);
    }).catch(err => {
      if (state.sourceModal === M) { M.saving = false; render(); }
      toast(err.message || "保存失败");
    });
  }
  function saveAdminCompany() {
    const name = String(state.drafts["co-name"] || "").trim();
    const careersUrl = String(state.drafts["co-url"] || "").trim();
    if (!name) { toast("请输入公司名称"); return; }
    if (!careersUrl) { toast("请输入招聘页地址"); return; }
    const body = {
      name,
      shortName: String(state.drafts["co-short"] || "").trim() || undefined,
      companyType: String(state.drafts["co-type"] || "").trim() || undefined,
      companySize: String(state.drafts["co-size"] || "").trim() || undefined,
      careersUrl
    };
    const editId = state.companyEdit;
    const req = editId ? api("PATCH", `/api/admin/companies/${editId}`, body) : api("POST", "/api/admin/companies", body);
    req.then(() => {
      toast(editId ? "已更新公司信息" : "已添加公司官网");
      state.companyEdit = null;
      clearDraftPrefix("co-");
      loadAdminCompanies();
      refreshSources(false);
    }).catch(err => toast(err.message || "保存公司失败"));
  }
  function startEditCompany(cid) {
    const c = (state.companies || []).find(x => String(x.id) === String(cid));
    if (!c) return;
    state.companyEdit = c.id;
    state.drafts["co-name"] = c.name || "";
    state.drafts["co-short"] = c.shortName || "";
    state.drafts["co-type"] = c.companyType || "";
    state.drafts["co-size"] = c.companySize || "";
    state.drafts["co-url"] = c.careersUrl || "";
    render();
    document.getElementById("co-name")?.focus({ preventScroll: true });
  }
  function renderSourceModal() {
    const M = state.sourceModal;
    if (!M) return "";
    const enter = state.enter === "dialog" ? "is-entering" : "";
    let body = "";
    if (M.loading) {
      body = `<div class="login-wait">${icon("rotate", 16, "spin", 2.2)}正在加载配置…</div>`;
    } else if (M.key === "web") {
      const cos = state.companies;
      body = `
        <div class="form">
          <div class="form-3">
            <label class="form-row"><span>检索间隔（小时）</span><input class="field" id="src-cfg-web-interval" type="number" min="1" max="72" data-draft value="${esc(draftOr("src-cfg-web-interval", 3))}" /></label>
            <label class="form-row"><span>岗位最大保留天数</span><input class="field" id="src-cfg-web-age" type="number" min="7" max="90" data-draft value="${esc(draftOr("src-cfg-web-age", 21))}" /></label>
            <label class="form-row"><span>请求超时（秒）</span><input class="field" id="src-cfg-web-timeout" type="number" min="10" max="60" data-draft value="${esc(draftOr("src-cfg-web-timeout", 25))}" /></label>
          </div>
          <div class="co-admin">
            <div class="co-admin-head"><b>公司官网列表${Array.isArray(cos) ? `<small>${cos.length}</small>` : ""}</b><span>修改后于下次自动更新生效</span></div>
            <div class="co-admin-form">
              <input class="field" id="co-name" data-draft value="${esc(draftOr("co-name", ""))}" placeholder="公司名称" />
              <input class="field" id="co-short" data-draft value="${esc(draftOr("co-short", ""))}" placeholder="简称（选填）" />
              <input class="field" id="co-type" data-draft value="${esc(draftOr("co-type", ""))}" placeholder="类型（选填）" />
              <input class="field" id="co-size" data-draft value="${esc(draftOr("co-size", ""))}" placeholder="规模（选填）" />
              <input class="field co-url-input" id="co-url" data-draft value="${esc(draftOr("co-url", ""))}" placeholder="招聘页链接（https://...）" />
              <div class="co-form-acts">
                <button class="pill pill-dark pill-sm" data-action="co-save">${state.companyEdit ? "保存修改" : "添加公司"}</button>
                ${state.companyEdit ? `<button class="pill pill-ghost pill-sm" data-action="co-cancel-edit">取消</button>` : ""}
              </div>
            </div>
            <div class="co-admin-list">
              ${cos === null ? `<p class="blg-group-empty">正在加载公司列表…</p>`
                : !cos.length ? `<p class="blg-group-empty">暂无公司官网记录</p>`
                : cos.map(c => `
                  <div class="co-admin-row ${c.active ? "" : "is-off"}">
                    <div class="co-admin-main">
                      <b>${esc(c.name)}${c.shortName ? `<em>${esc(c.shortName)}</em>` : ""}<span class="src-chip ${c.active ? "ok" : ""}">${c.active ? "已启用" : "已停用"}</span>${c.ats ? `<span class="src-chip">${esc(c.ats)}</span>` : ""}</b>
                      <span>${esc(c.careersUrl || "未配置链接")}</span>
                    </div>
                    <div class="co-admin-acts">
                      <button class="link-btn" data-action="co-edit" data-id="${c.id}">编辑</button>
                      <button class="link-btn" data-action="co-toggle" data-id="${c.id}">${c.active ? "停用" : "启用"}</button>
                      ${delButton("co-del", c.id, c.name)}
                    </div>
                  </div>`).join("")}
            </div>
          </div>
        </div>`;
    } else if (M.key === "x") {
      const cfg = M.data || {};
      body = `
        <div class="form">
          <p class="pick-hint">X Bearer Token 状态：<b>${cfg.tokenConfigured ? "已配置" : "未配置"}</b>（可在数据源页右上角的「平台级配置」中管理密钥）。</p>
          <div class="form-2">
            <label class="form-row"><span>每次查询条数（10–100）</span><input class="field" id="src-cfg-x-max" type="number" min="10" max="100" data-draft value="${esc(draftOr("src-cfg-x-max", 50))}" /></label>
            <label class="form-row"><span>检索间隔（小时，1–72）</span><input class="field" id="src-cfg-x-interval" type="number" min="1" max="72" data-draft value="${esc(draftOr("src-cfg-x-interval", 24))}" /></label>
          </div>
          <div class="cfg-checks">
            <label class="cfg-check"><input type="checkbox" data-src-flag="includeHiringEn" ${M.flags.includeHiringEn ? "checked" : ""} /><span>包含英文招聘查询</span></label>
            <label class="cfg-check"><input type="checkbox" data-src-flag="includeHiringCn" ${M.flags.includeHiringCn ? "checked" : ""} /><span>包含中文招聘查询</span></label>
          </div>
          <label class="form-row"><span>附加查询语句（每行一条，选填）</span><textarea class="field" id="src-cfg-x-extra" rows="3" data-draft placeholder="例如: &quot;LLM engineer&quot; hiring -is:retweet">${esc(draftOr("src-cfg-x-extra", ""))}</textarea></label>
        </div>`;
    } else {
      body = `
        <div class="form">
          <label class="form-row"><span>搜索关键词（每行或逗号分隔，留空按画像自动生成）</span><textarea class="field" id="src-cfg-keywords" rows="3" data-draft placeholder="例如：大模型算法、AI Agent、后训练">${esc(draftOr("src-cfg-keywords", ""))}</textarea></label>
          <label class="form-row"><span>目标城市（逗号分隔，留空按求职偏好自动生成）</span><input class="field" id="src-cfg-cities" data-draft value="${esc(draftOr("src-cfg-cities", ""))}" placeholder="例如：北京, 上海, 新加坡" /></label>
          <div class="form-2">
            <label class="form-row"><span>每次最多浏览岗位数（1–30）</span><input class="field" id="src-cfg-max-open" type="number" min="1" max="30" data-draft value="${esc(draftOr("src-cfg-max-open", 10))}" /></label>
            <label class="form-row"><span>每页停留时间（秒，10–180）</span><input class="field" id="src-cfg-pause" type="number" min="10" max="180" data-draft value="${esc(draftOr("src-cfg-pause", 30))}" /></label>
          </div>
          ${M.key === "maimai" ? `<label class="form-row"><span>每个关键词翻页数（1–20）</span><input class="field" id="src-cfg-maimai-pages" type="number" min="1" max="20" data-draft value="${esc(draftOr("src-cfg-maimai-pages", 5))}" /></label>` : ""}
          ${M.key === "linkedin" ? `<label class="form-row"><span>每个地区浏览岗位数（1–10）</span><input class="field" id="src-cfg-linkedin-per" type="number" min="1" max="10" data-draft value="${esc(draftOr("src-cfg-linkedin-per", 3))}" /></label>` : ""}
        </div>`;
    }
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="source-cfg-close">
        <div class="dialog dialog-src ${M.key === "web" ? "is-wide" : ""} ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="src-cfg-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("sliders", 20, "", 2.1)}</span>
            <div><h2 id="src-cfg-title">配置${esc(M.name)}</h2><p>${M.kind === "shared" ? "平台共享配置，仅管理员可修改" : "仅对您个人的检索任务生效"}</p></div>
            <button class="icon-btn icon-btn-lg" data-action="source-cfg-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          ${body}
          <div class="dialog-foot">
            <button class="pill pill-light" data-action="source-cfg-close">取消</button>
            <button class="pill pill-dark" data-action="source-cfg-save" ${M.loading || M.saving ? "disabled" : ""}>${M.saving ? "保存中…" : "保存配置"}</button>
          </div>
        </div>
      </div>`;
  }
  function openCustomForm(item) {
    clearDraftPrefix("cs-");
    state.customOpen = true;
    state.customForm = { id: item ? item.id : null, kind: item ? item.kind : "url", saving: false };
    state.drafts["cs-name"] = item ? item.name || "" : "";
    state.drafts["cs-url"] = item ? item.url || "" : "";
    state.drafts["cs-company"] = item ? item.companyName || "" : "";
    state.drafts["cs-city"] = item ? item.city || "" : "";
    state.drafts["cs-interval"] = String(item ? item.intervalHours || 24 : 24);
    const cfg = (item && item.config) || {};
    API_FIELD_KEYS.forEach(([k]) => { state.drafts[`cs-${k}`] = cfg[k] || ""; });
    render();
    document.getElementById("cs-name")?.focus({ preventScroll: true });
  }
  function saveCustomSource() {
    const F = state.customForm;
    if (!F || F.saving) return;
    const name = String(state.drafts["cs-name"] || "").trim();
    const url = String(state.drafts["cs-url"] || "").trim();
    if (!name) { toast("请输入数据源名称"); return; }
    if (!url) { toast("请输入数据源链接"); return; }
    const interval = Number(String(state.drafts["cs-interval"] || "24").trim());
    const config = {};
    if (F.kind === "api") {
      API_FIELD_KEYS.forEach(([k]) => {
        const v = String(state.drafts[`cs-${k}`] || "").trim();
        if (v) config[k] = v;
      });
    }
    const body = {
      name,
      kind: F.kind,
      url,
      companyName: String(state.drafts["cs-company"] || "").trim(),
      city: String(state.drafts["cs-city"] || "").trim(),
      intervalHours: Number.isFinite(interval) && interval >= 1 ? Math.min(72, Math.round(interval)) : 24,
      config
    };
    F.saving = true;
    render();
    const req = F.id ? api("PUT", `/api/custom-sources/${F.id}`, body) : api("POST", "/api/custom-sources", body);
    req.then(() => {
      toast(F.id ? "已更新自定义数据源" : "已添加自定义数据源");
      state.customForm = null;
      clearDraftPrefix("cs-");
      loadSourcesExtras();
    }).catch(err => {
      if (state.customForm === F) { F.saving = false; render(); }
      toast(err.message || "保存失败");
    });
  }
  function runCustomSourceNow(cid) {
    const id = Number(cid);
    if (state.customRunning.has(id)) return;
    state.customRunning.add(id);
    render();
    api("POST", `/api/custom-sources/${id}/run`).then(res => {
      if (res.status === "ok") {
        toast(`抓取完成：解析 ${res.parsed || 0} 条，新增 ${res.new || 0} 个岗位`);
        if (res.new) reloadJobs().catch(() => {});
      } else {
        toast(res.error || "抓取失败");
      }
      loadSourcesExtras();
    }).catch(err => toast(err.message || "抓取失败")).finally(() => {
      state.customRunning.delete(id);
      render();
    });
  }
  function renderCustomSourcesModal() {
    if (!API || !state.customOpen) return "";
    const enter = state.enter === "dialog" ? "is-entering" : "";
    const list = state.customSources || [];
    const F = state.customForm;
    const enabledCount = list.filter(s => s.enabled).length;
    const summary = list.length ? `已启用 ${enabledCount} / ${list.length}` : "支持公开网页（HTML / JSON-LD）、RSS / Atom 订阅或 JSON 接口";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="cs-modal-close">
        <div class="dialog dialog-src is-wide ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="cs-modal-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("plug", 20, "", 2.1)}</span>
            <div><h2 id="cs-modal-title">自定义数据源${list.length ? `<small>${list.length}</small>` : ""}</h2><p>${esc(list.length ? `支持公开网页（HTML / JSON-LD）、RSS / Atom 订阅或 JSON 接口 · ${summary}` : summary)}</p></div>
            <button class="icon-btn icon-btn-lg" data-action="cs-modal-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          ${F ? "" : `<div class="modal-subbar"><span class="pick-hint">修改后将按各自刷新间隔自动抓取，也可点击「立即抓取」马上更新</span><button class="pill pill-dark pill-sm" data-action="cs-new">${icon("plus", 14, "", 2.4)}新增数据源</button></div>`}
          ${F ? `
            <div class="cs-form form">
              <div class="form-3">
                <label class="form-row"><span>名称</span><input class="field" id="cs-name" data-draft value="${esc(draftOr("cs-name", ""))}" placeholder="例如：某实验室招聘订阅" /></label>
                <label class="form-row"><span>类型</span><select class="field" id="cs-kind" data-select="csKind">
                  <option value="url" ${F.kind === "url" ? "selected" : ""}>网页抓取（HTML / JSON-LD）</option>
                  <option value="rss" ${F.kind === "rss" ? "selected" : ""}>RSS / Atom 订阅</option>
                  <option value="api" ${F.kind === "api" ? "selected" : ""}>JSON 接口</option>
                </select></label>
                <label class="form-row"><span>刷新间隔（小时）</span><input class="field" id="cs-interval" type="number" min="1" max="72" data-draft value="${esc(draftOr("cs-interval", 24))}" /></label>
              </div>
              <label class="form-row"><span>目标链接（仅允许公开 HTTPS/HTTP 地址）</span><input class="field" id="cs-url" data-draft value="${esc(draftOr("cs-url", ""))}" placeholder="https://example.com/jobs.xml" /></label>
              <div class="form-2">
                <label class="form-row"><span>默认公司名（选填）</span><input class="field" id="cs-company" data-draft value="${esc(draftOr("cs-company", ""))}" placeholder="留空则从内容中提取" /></label>
                <label class="form-row"><span>默认城市（选填）</span><input class="field" id="cs-city" data-draft value="${esc(draftOr("cs-city", ""))}" placeholder="例如：上海 / Remote" /></label>
              </div>
              ${F.kind === "api" ? `
                <div class="cs-api-fields">
                  <p class="pick-hint">JSON 字段映射（点路径，均选填，留空时按常见字段名自动识别）</p>
                  <div class="form-3">
                    ${API_FIELD_KEYS.map(([k, label, ph]) => `<label class="form-row"><span>${label}</span><input class="field" id="cs-${k}" data-draft value="${esc(draftOr(`cs-${k}`, ""))}" placeholder="${ph}" /></label>`).join("")}
                  </div>
                </div>` : ""}
              <div class="cs-form-acts">
                <button class="pill pill-dark pill-sm" data-action="cs-save" ${F.saving ? "disabled" : ""}>${F.saving ? "保存中…" : F.id ? "保存修改" : "添加数据源"}</button>
                <button class="pill pill-ghost pill-sm" data-action="cs-cancel">取消</button>
              </div>
            </div>` : ""}
          <div class="cs-modal-list">
            ${list.map(s => {
              const running = state.customRunning.has(s.id);
              const statusText = s.lastStatus === "ok"
                ? `上次抓取 ${s.lastCount || 0} 条`
                : s.lastStatus === "error"
                  ? (s.lastError || "抓取失败")
                  : "尚未抓取";
              return `
                <div class="cs-row ${s.enabled ? "is-on" : ""}">
                  <div class="cs-main">
                    <div class="src-head"><b>${esc(s.name)}</b><span class="src-chip">${esc(CUSTOM_KIND_LABEL[s.kind] || s.kind)}</span><span class="src-chip ${s.lastStatus === "error" ? "bad" : s.lastStatus === "ok" ? "ok" : ""}">${esc(statusText)}</span></div>
                    <span>${esc(s.url)} · 每 ${s.intervalHours} 小时${s.companyName ? ` · ${esc(s.companyName)}` : ""}${s.city ? ` · ${esc(s.city)}` : ""}</span>
                  </div>
                  <div class="cs-acts">
                    <button class="pill pill-light pill-sm" data-action="cs-run" data-id="${s.id}" ${running ? "disabled" : ""}>${running ? `${icon("rotate", 13, "spin", 2.2)}抓取中` : "立即抓取"}</button>
                    <button class="link-btn" data-action="cs-edit" data-id="${s.id}">编辑</button>
                    ${delButton("cs-del", s.id, s.name)}
                  </div>
                  <button class="src-switch" role="switch" aria-checked="${!!s.enabled}" aria-label="${esc(s.name)}" data-action="cs-toggle" data-id="${s.id}"><span class="switch ${s.enabled ? "is-on" : ""}" aria-hidden="true"></span></button>
                </div>`;
            }).join("")}
            ${!list.length && !F ? `<p class="blg-empty">暂未添加自定义数据源。支持接入公开招聘网页（HTML / JSON-LD）、RSS / Atom 订阅或 JSON 接口，系统将定期抓取并归入您的看板。</p>` : ""}
          </div>
        </div>
      </div>`;
  }
  function closePlatformModal() {
    state.platformOpen = false;
    state.platformAdvOpen = false;
    if (state.platformCfg) seedPlatformDrafts(state.platformCfg);
    render();
  }
  function savePlatformConfig() {
    if (!ADMIN || state.platformCfgSaving) return;
    const num = (id, fallback) => {
      const n = Number(String(state.drafts[id] ?? "").trim());
      return Number.isFinite(n) && n >= 1 ? Math.round(n) : fallback;
    };
    const flags = state.platformCfgFlags || {};
    const body = {
      feishuApp: String(state.drafts["plat-feishu-app"] ?? "").trim(),
      feishuTable: String(state.drafts["plat-feishu-table"] ?? "").trim(),
      feishuToken: String(state.drafts["plat-feishu-token"] ?? ""),
      clearFeishuToken: !!flags.clearFeishuToken,
      xBearerToken: String(state.drafts["plat-x-token"] ?? ""),
      clearXBearerToken: !!flags.clearXBearerToken,
      xMaxPerQuery: num("plat-x-max", 100),
      xIntervalHours: num("plat-x-interval", 6),
      careersIntervalHours: num("plat-web-interval", 3),
      agentTimes: parseLines(state.drafts["plat-agent-times"]),
      agentDefaultMaxOpen: num("plat-agent-max", 10),
      hideRetentionDays: num("plat-hide-days", 3),
      jobMaxAgeDays: num("plat-job-age", 21),
      memoryEnabled: flags.memoryEnabled !== false,
      memoryMaxLines: num("plat-mem-lines", 200),
      memoryMaxBytes: num("plat-mem-bytes", 25600),
      memoryIdleSeconds: num("plat-mem-idle", 300),
      memoryTtlDays: num("plat-mem-ttl", 45),
      memoryScoringMaxChars: num("plat-mem-score-chars", 800),
      memoryDiscoveryMaxChars: num("plat-mem-disc-chars", 800),
      chatCompactEnabled: flags.chatCompactEnabled !== false,
      chatCompactKeepTurns: num("plat-compact-keep-turns", 4),
      chatCompactSoftChars: num("plat-compact-soft-chars", 18000),
      chatCompactSwitchChars: num("plat-compact-switch-chars", 32000),
      chatCompactHardChars: num("plat-compact-hard-chars", 50000),
      chatCompactLargeDocChars: num("plat-compact-large-doc-chars", 10000),
      chatCompactSummaryMaxChars: num("plat-compact-summary-chars", 1500)
    };
    state.platformCfgSaving = true;
    render();
    api("PUT", "/api/admin/platform-config", body).then(cfg => {
      state.platformCfg = cfg;
      seedPlatformDrafts(cfg);
      state.platformOpen = false;
      state.platformAdvOpen = false;
      toast("已保存平台级配置");
      refreshSources(false);
      refreshHides();
      loadMemory();
    }).catch(err => toast(err.message || "保存平台配置失败")).finally(() => {
      state.platformCfgSaving = false;
      render();
    });
  }
  function renderPlatformConfigModal() {
    if (!API || !ADMIN || !state.platformOpen) return "";
    const enter = state.enter === "dialog" ? "is-entering" : "";
    const cfg = state.platformCfg;
    const flags = state.platformCfgFlags || {};
    const advOpen = state.platformAdvOpen;
    const sub = cfg
      ? `仅管理员可见 · 官网每 ${cfg.careersIntervalHours} 小时 · X 每 ${cfg.xIntervalHours} 小时 · 隐藏保留 ${cfg.hideRetentionDays} 天`
      : "仅管理员可见 · 控制更新频率、内容保留与外部服务凭证";
    const feishuTok = cfg && cfg.secrets && cfg.secrets.feishuToken;
    const xTok = cfg && cfg.secrets && cfg.secrets.xBearerToken;
    const feishuReady = !!(cfg && cfg.feishuApp && cfg.feishuTable && feishuTok && feishuTok.configured);
    const xReady = !!(xTok && xTok.configured);
    const secretPlaceholder = s => s && s.configured ? `已配置（${s.source === "db" ? "数据库" : "环境变量"} ${s.masked || "***"}），留空保留原值` : "未配置，输入新密钥";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="plat-modal-close">
        <div class="dialog dialog-src is-wide ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="plat-modal-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("sliders", 20, "", 2.1)}</span>
            <div><h2 id="plat-modal-title">平台级配置</h2><p>${esc(sub)}</p></div>
            <button class="icon-btn icon-btn-lg" data-action="plat-modal-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="plat-cfg-body">
            ${!cfg ? `<p class="blg-empty">正在加载平台配置…</p>` : `
              <div class="plat-status" aria-label="外部服务连接状态">
                <div class="plat-status-item"><span>飞书推送</span><span class="src-chip ${feishuReady ? "ok" : ""}">${feishuReady ? "已连接" : "未配置完整"}</span></div>
                <div class="plat-status-item"><span>X 检索</span><span class="src-chip ${xReady ? "ok" : ""}">${xReady ? "已连接" : "未连接"}</span></div>
              </div>
              <div class="plat-group">
                <div class="plat-group-head"><h3>更新频率</h3><p>控制各渠道多久检查一次新岗位，以及每次自动浏览多少条招聘网站岗位。</p></div>
                <div class="form-2">
                  <label class="form-row"><span>官网检索间隔（小时）</span><input class="field" id="plat-web-interval" type="number" min="1" max="72" data-draft value="${esc(draftOr("plat-web-interval", cfg.careersIntervalHours))}" /></label>
                  <label class="form-row"><span>X 检索间隔（小时）</span><input class="field" id="plat-x-interval" type="number" min="1" max="72" data-draft value="${esc(draftOr("plat-x-interval", cfg.xIntervalHours))}" /></label>
                </div>
                <div class="form-2">
                  <label class="form-row"><span>招聘站每天更新时刻</span><input class="field" id="plat-agent-times" data-draft value="${esc(draftOr("plat-agent-times", (cfg.agentTimes || []).join(", ")))}" placeholder="09:30, 15:30" /></label>
                  <label class="form-row"><span>招聘站默认每次浏览数</span><input class="field" id="plat-agent-max" type="number" min="1" max="30" data-draft value="${esc(draftOr("plat-agent-max", cfg.agentDefaultMaxOpen))}" /></label>
                </div>
              </div>
              <div class="plat-group">
                <div class="plat-group-head"><h3>内容保留</h3><p>决定您隐藏的岗位保留多久，以及过期岗位多久后自动清理。</p></div>
                <div class="form-2">
                  <label class="form-row"><span>隐藏岗位保留天数</span><input class="field" id="plat-hide-days" type="number" min="1" max="90" data-draft value="${esc(draftOr("plat-hide-days", cfg.hideRetentionDays))}" /></label>
                  <label class="form-row"><span>岗位最大保留天数</span><input class="field" id="plat-job-age" type="number" min="7" max="90" data-draft value="${esc(draftOr("plat-job-age", cfg.jobMaxAgeDays))}" /></label>
                </div>
              </div>
              <div class="plat-group">
                <div class="plat-group-head"><h3>偏好记忆</h3><p>统一控制全站对话软记忆、隐藏记录归纳与关注公司共同点的开关与容量上限。</p></div>
                <div class="mem-plat-switch">
                  <button type="button" class="set-row set-switch mem-inline-switch" role="switch" aria-checked="${flags.memoryEnabled !== false}" data-action="plat-mem-toggle">
                    <span class="set-label">全站启用偏好记忆<small class="mem-sub">切换前将弹出影响说明；点击下方「保存平台配置」后正式生效</small></span>
                    <span class="switch ${flags.memoryEnabled !== false ? "is-on" : ""}" aria-hidden="true"></span>
                  </button>
                </div>
                <div class="form-3">
                  <label class="form-row"><span>每人最大行数</span><input class="field" id="plat-mem-lines" type="number" min="50" max="200" data-draft value="${esc(draftOr("plat-mem-lines", cfg.memoryMaxLines ?? 200))}" /></label>
                  <label class="form-row"><span>每人最大字节数</span><input class="field" id="plat-mem-bytes" type="number" min="4096" max="25600" data-draft value="${esc(draftOr("plat-mem-bytes", cfg.memoryMaxBytes ?? 25600))}" /></label>
                  <label class="form-row"><span>静默整理延迟（秒）</span><input class="field" id="plat-mem-idle" type="number" min="60" max="3600" data-draft value="${esc(draftOr("plat-mem-idle", cfg.memoryIdleSeconds ?? 300))}" /></label>
                </div>
                <div class="form-3">
                  <label class="form-row"><span>短期状态保留（天）</span><input class="field" id="plat-mem-ttl" type="number" min="7" max="180" data-draft value="${esc(draftOr("plat-mem-ttl", cfg.memoryTtlDays ?? 45))}" /></label>
                  <label class="form-row"><span>打分摘要字符上限</span><input class="field" id="plat-mem-score-chars" type="number" min="200" max="4000" data-draft value="${esc(draftOr("plat-mem-score-chars", cfg.memoryScoringMaxChars ?? 800))}" /></label>
                  <label class="form-row"><span>推荐摘要字符上限</span><input class="field" id="plat-mem-disc-chars" type="number" min="200" max="4000" data-draft value="${esc(draftOr("plat-mem-disc-chars", cfg.memoryDiscoveryMaxChars ?? 800))}" /></label>
                </div>
              </div>
              <div class="plat-group" id="plat-compact-group">
                <div class="plat-group-head"><h3>Ask Me 对话压缩</h3><p>仅对普通对话生效（访谈不受影响）；后台预压后在下一轮静默切换，点击下方「保存平台配置」后即时生效。</p></div>
                <div class="mem-plat-switch">
                  <button type="button" class="set-row set-switch mem-inline-switch" role="switch" aria-checked="${flags.chatCompactEnabled !== false}" data-action="plat-compact-toggle">
                    <span class="set-label">启用 Ask Me 对话压缩<small class="mem-sub">关闭后不再触发预压与静默轮换；点击下方「保存平台配置」后即时生效</small></span>
                    <span class="switch ${flags.chatCompactEnabled !== false ? "is-on" : ""}" aria-hidden="true"></span>
                  </button>
                </div>
                <div class="form-3">
                  <label class="form-row"><span>保留最近原文轮数</span><input class="field" id="plat-compact-keep-turns" type="number" min="2" max="10" data-draft value="${esc(draftOr("plat-compact-keep-turns", cfg.chatCompactKeepTurns ?? 4))}" /></label>
                  <label class="form-row"><span>后台预压字符数</span><input class="field" id="plat-compact-soft-chars" type="number" min="6000" max="60000" data-draft value="${esc(draftOr("plat-compact-soft-chars", cfg.chatCompactSoftChars ?? 18000))}" /></label>
                  <label class="form-row"><span>静默切换字符数</span><input class="field" id="plat-compact-switch-chars" type="number" min="10000" max="90000" data-draft value="${esc(draftOr("plat-compact-switch-chars", cfg.chatCompactSwitchChars ?? 32000))}" /></label>
                </div>
                <div class="form-3">
                  <label class="form-row"><span>强制补压字符数</span><input class="field" id="plat-compact-hard-chars" type="number" min="15000" max="120000" data-draft value="${esc(draftOr("plat-compact-hard-chars", cfg.chatCompactHardChars ?? 50000))}" /></label>
                  <label class="form-row"><span>大文档摘录阈值（字）</span><input class="field" id="plat-compact-large-doc-chars" type="number" min="4000" max="30000" data-draft value="${esc(draftOr("plat-compact-large-doc-chars", cfg.chatCompactLargeDocChars ?? 10000))}" /></label>
                  <label class="form-row"><span>摘要长度软上限（字）</span><input class="field" id="plat-compact-summary-chars" type="number" min="500" max="4000" data-draft value="${esc(draftOr("plat-compact-summary-chars", cfg.chatCompactSummaryMaxChars ?? 1500))}" /></label>
                </div>
              </div>
              <div class="plat-group">
                <button type="button" class="plat-adv-toggle ${advOpen ? "is-open" : ""}" data-action="plat-adv-fold" aria-expanded="${advOpen}" aria-controls="plat-adv-panel">
                  ${icon("chevronDown", 15, "cs-chev", 2.4)}
                  <b>高级连接设置</b>
                  <span class="cs-summary">飞书表格与 X 接入凭证（仅写入，不回显明文）</span>
                </button>
                ${advOpen ? `<div class="plat-adv-body" id="plat-adv-panel">
                  <div class="form-2">
                    <label class="form-row"><span>飞书多维表格 App Token</span><input class="field" id="plat-feishu-app" data-draft value="${esc(draftOr("plat-feishu-app", cfg.feishuApp))}" placeholder="留空则使用环境变量" /></label>
                    <label class="form-row"><span>飞书多维表格 Table ID</span><input class="field" id="plat-feishu-table" data-draft value="${esc(draftOr("plat-feishu-table", cfg.feishuTable))}" placeholder="留空则使用环境变量" /></label>
                  </div>
                  <div class="form-2">
                    <div class="form-row">
                      <span>飞书 Bearer Token</span>
                      <input class="field" id="plat-feishu-token" type="password" autocomplete="new-password" data-draft value="${esc(draftOr("plat-feishu-token", ""))}" placeholder="${esc(secretPlaceholder(feishuTok))}" />
                      <label class="cfg-check"><input type="checkbox" data-plat-flag="clearFeishuToken" ${flags.clearFeishuToken ? "checked" : ""} /><span>清除数据库中保存的飞书 Token</span></label>
                    </div>
                    <div class="form-row">
                      <span>X Bearer Token</span>
                      <input class="field" id="plat-x-token" type="password" autocomplete="new-password" data-draft value="${esc(draftOr("plat-x-token", ""))}" placeholder="${esc(secretPlaceholder(xTok))}" />
                      <label class="cfg-check"><input type="checkbox" data-plat-flag="clearXBearerToken" ${flags.clearXBearerToken ? "checked" : ""} /><span>清除数据库中保存的 X Token</span></label>
                    </div>
                  </div>
                  <div class="form-2">
                    <label class="form-row"><span>X 每次查询条数</span><input class="field" id="plat-x-max" type="number" min="10" max="100" data-draft value="${esc(draftOr("plat-x-max", cfg.xMaxPerQuery))}" /></label>
                  </div>
                  <p class="pick-hint">${esc(cfg.cronNote || "后台定时任务由系统 cron 触发；调整间隔用于节流或跳过未到期的唤醒。")}</p>
                </div>` : ""}
              </div>`}
          </div>
          <div class="dialog-foot plat-cfg-foot">
            <p class="pick-hint">保存后立即生效，下次自动更新将按新设置执行。</p>
            <div class="plat-cfg-acts">
              <button class="pill pill-light" data-action="plat-modal-close">取消</button>
              <button class="pill pill-dark" data-action="plat-cfg-save" ${!cfg || state.platformCfgSaving ? "disabled" : ""}>${state.platformCfgSaving ? "保存中…" : "保存平台配置"}</button>
            </div>
          </div>
        </div>
      </div>`;
  }

  // 登录 popup. Asks first; 去登录 shows the site's login page right here, live from the server's browser, and passes
  // your clicks and typing through. Once you're in, the popup closes and the site switches on. The same view handles a
  // verification the agent ran into (mode "check").
  function renderLoginDialog() {
    const L = state.login;
    if (!L) return "";
    const src = state.sources.find(x => x.key === L.key);
    if (!src) return "";
    const enter = state.enter === "login" ? "is-entering" : "";
    const live = state.live && state.live.key === L.key ? state.live : null;
    const check = L.mode === "check";
    const title = check ? `完成${src.name}安全验证` : `登录${src.name}`;
    let body;
    let foot;
    if (live) {
      const waiting = !live.frame && live.status !== "error";
      body = `
        <div class="live ${live.frame ? "" : "is-empty"}">
          ${live.frame ? `<img class="live-img" src="${live.frame}" alt="${esc(src.name)}的页面" draggable="false" />` : ""}
          ${waiting ? `<div class="live-wait">${icon("rotate", 18, "spin", 2.2)}正在打开${esc(src.name)}…</div>` : ""}
          ${live.status === "error" ? `<div class="live-wait">${icon("alert", 18, "", 2.2)}${esc(live.message || "页面连接已中断")}</div>` : ""}
          <textarea class="live-keys" id="live-keys" aria-label="在${esc(src.name)}的页面中输入文字" autocomplete="off" autocapitalize="off" spellcheck="false"></textarea>
        </div>
        <p class="live-tip">${check ? "请在上方页面完成安全验证，然后点击「已完成处理」。" : "请按常规方式登录：可使用手机 App 扫码，或点击输入框输入。登录成功后窗口将自动关闭。"}</p>`;
      foot = check
        ? `<button class="pill pill-light" data-action="login-close">关闭</button><button class="pill pill-dark" data-action="check-done">已完成处理</button>`
        : `<button class="pill pill-light" data-action="login-close">取消</button>${src.loginByCookie === false ? `<button class="pill pill-dark" data-action="login-done">已完成登录</button>` : ""}`;
    } else {
      body = `<p class="login-text">系统将在此窗口打开${esc(src.name)}的登录页面，请使用您的个人账号登录，支持手机 App 扫码。登录信息加密保存，仅供您本人检索岗位使用。登录后系统将于${esc(src.schedule || "每日")} 自动检索并完成匹配评分。</p>`;
      foot = `
        <button class="pill pill-light" data-action="login-close">暂不登录</button>
        <button class="pill pill-dark" data-action="login-go">${icon("arrowUpRight", 15, "", 2.4)}前往登录</button>`;
    }
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="login-close">
        <div class="dialog dialog-login ${live ? "is-live" : ""} ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="login-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("plug", 20, "", 2.2)}</span>
            <div><h2 id="login-title">${esc(title)}</h2>${!check && sourceScope(src) ? `<p>${esc(sourceScope(src))}</p>` : ""}</div>
            <button class="icon-btn icon-btn-lg" data-action="login-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          ${body}
          ${check ? "" : `<p class="login-risk">${icon("alert", 14, "", 2.2)}<span>${esc(src.name)}不支持自动访问，账号存在被限制的风险。系统仅浏览页面，每页停留 ${src.pauseSeconds || 30} 秒；如遇安全验证将立即停止，等待您处理。</span></p>`}
          <div class="dialog-foot">${foot}</div>
        </div>
      </div>`;
  }

  /* ---------- 服务器上的浏览器 ---------- */
  const LIVE_KEYS = new Set(["Enter", "Backspace", "Tab", "Delete", "ArrowLeft", "ArrowUp", "ArrowRight", "ArrowDown"]);
  function openLive(key, mode) {
    closeLive();
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${location.host}/api/browser/${encodeURIComponent(key)}/live?mode=${mode}`);
    const live = { key, mode, ws, frame: null, status: "connecting", message: "" };
    state.live = live;
    ws.onmessage = e => {
      if (state.live !== live) return;
      let m;
      try { m = JSON.parse(e.data); } catch (err) { return; }
      if (m.type === "frame") setFrame(m.data);
      else if (m.type === "loggedIn") finishLogin(key);
      else if (m.type === "error") { live.status = "error"; live.message = m.message; render(); }
    };
    ws.onclose = () => {
      if (state.live !== live || live.status === "error") return;
      live.status = "error";
      live.message = "与服务器的连接已中断，请关闭窗口后重新打开";
      render();
    };
  }
  function closeLive() {
    const live = state.live;
    state.live = null;
    if (live && live.ws && live.ws.readyState <= 1) live.ws.close();
  }
  function liveSend(msg) {
    if (state.live && state.live.ws.readyState === 1) state.live.ws.send(JSON.stringify(msg));
  }
  // Frames replace the picture in place; only the first one renders the popup.
  function setFrame(data) {
    const live = state.live;
    if (!live) return;
    const first = !live.frame;
    live.frame = `data:image/jpeg;base64,${data}`;
    live.status = "live";
    const img = document.querySelector(".live-img");
    if (img && !first) img.src = live.frame;
    else render();
  }
  function reportBehaviorClick(eventType, rawJobId, surface) {
    try {
      if (!API) return;
      if (eventType !== "apply_click" && eventType !== "direct_click") return;
      const m = /^(?:job-)?(\d+)$/.exec(String(rawJobId || ""));
      const jobId = m ? Number(m[1]) : 0;
      if (!Number.isInteger(jobId) || jobId <= 0) return;
      const body = { event_type: eventType, job_id: jobId };
      if (surface && /^[a-z0-9_-]{1,32}$/.test(surface)) body.surface = surface;
      const payload = JSON.stringify(body);
      if (typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
        let sent = false;
        try {
          sent = navigator.sendBeacon("/api/events/behavior", new Blob([payload], { type: "application/json" }));
        } catch (_) {
          sent = false;
        }
        if (sent) return;
      }
      fetch("/api/events/behavior", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: payload,
        keepalive: true,
        credentials: "same-origin",
      }).catch(() => {});
    } catch (_) {
      /* never block external navigation */
    }
  }
  function onBehaviorLinkClick(e) {
    if (e.type === "auxclick" && e.button !== 1) return;
    const link = e.target && e.target.closest && e.target.closest("a[data-behavior-event]");
    if (!link) return;
    reportBehaviorClick(link.dataset.behaviorEvent, link.dataset.behaviorJobId, link.dataset.behaviorSurface);
  }
  document.addEventListener("click", onBehaviorLinkClick);
  document.addEventListener("auxclick", onBehaviorLinkClick);
  document.addEventListener("click", e => {
    const img = e.target.closest && e.target.closest(".live-img");
    if (!img) return;
    const r = img.getBoundingClientRect();
    liveSend({ type: "click", x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height });
    document.getElementById("live-keys")?.focus({ preventScroll: true });
  });
  let lastWheel = 0;
  document.addEventListener("wheel", e => {
    const box = e.target.closest && e.target.closest(".live");
    if (!box) return;
    e.preventDefault();
    if (Date.now() - lastWheel < 40) return;
    lastWheel = Date.now();
    const r = box.getBoundingClientRect();
    liveSend({ type: "wheel", x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height, dy: e.deltaY * 2 });
  }, { passive: false });
  document.addEventListener("keydown", e => {
    if (!e.target.matches || !e.target.matches(".live-keys") || e.isComposing) return;
    if (!LIVE_KEYS.has(e.key)) return;
    e.preventDefault();
    e.stopPropagation();
    liveSend({ type: "key", key: e.key });
  }, true);
  document.addEventListener("input", e => {
    if (!e.target.matches || !e.target.matches(".live-keys") || e.isComposing) return;
    const text = e.target.value;
    e.target.value = "";
    if (text) liveSend({ type: "text", text });
  });
  document.addEventListener("compositionend", e => {
    if (!e.target.matches || !e.target.matches(".live-keys")) return;
    e.target.value = "";
    if (e.data) liveSend({ type: "text", text: e.data });
  });

  function startLogin(key, mode = "login", direct = false) {
    const src = state.sources.find(x => x.key === key);
    if (!src) return;
    const st = src.state || {};
    if (mode === "login" && !direct && st.loggedIn === true && !st.risk) {
      finishLogin(key); // already logged in: no popup, just switch it on
      return;
    }
    state.login = { key, mode };
    state.enter = "login";
    if (direct) openLive(key, mode);
    render();
  }
  // Logged in: close the popup, switch the site on, then let the agent take a first look.
  const finishing = new Set();
  function finishLogin(key) {
    const src = state.sources.find(x => x.key === key);
    if (!src || finishing.has(key)) return;
    finishing.add(key);
    if (state.login && state.login.key === key) {
      closeLive();
      state.login = null;
    }
    const minutes = Math.max(1, Math.round(((src.searches?.length || 3) + (src.maxOpen || 10)) * ((src.pauseSeconds || 30) + 8) / 60));
    saveSources({ ...state.settings.sources, [sourceSwitch(src)]: true }, `已启用${src.name}，首次检索约需 ${minutes} 分钟`)
      .then(() => api("POST", `/api/agent/${key}/run`))
      .then(() => refreshSources(false))
      .catch(err => toast(err.message || "启用失败，请稍后重试"))
      .finally(() => finishing.delete(key));
  }
  function closeLogin() {
    closeLive();
    state.login = null;
    render();
  }
  function refreshSources(withJobs) {
    if (!API) return Promise.resolve();
    const wasRunning = state.sources.filter(x => x.state && x.state.running).map(x => x.key);
    return api("GET", "/api/sources").then(list => {
      if (!Array.isArray(list)) return null;
      state.sources = list;
      const finished = wasRunning.some(k => !(list.find(x => x.key === k)?.state?.running));
      if (withJobs || finished) {
        return api("GET", "/api/jobs").then(jobs => {
          if (Array.isArray(jobs)) state.jobs = jobs;
          relayout();
        });
      }
      renderWhenIdle();
      return null;
    }).catch(() => {});
  }
  // Saves the source switches; turning a site on is saved before the agent is started, so it sees the site on.
  function saveSources(next, message) {
    setSettings({ ...state.settings, sources: next });
    state.sources.forEach(src => { if (src.kind !== "soon") src.enabled = src.key === "web" ? next[sourceSwitch(src)] !== false : next[sourceSwitch(src)] === true; });
    relayout();
    if (message) toast(message);
    if (!API) return Promise.resolve();
    return api("PUT", "/api/preferences", { settings: { sources: next } })
      .then(() => refreshSources(true))
      .catch(err => { toast(err.message || "保存失败，请稍后重试"); throw err; });
  }
  // While the agent is looking and the 数据源 page is open, refresh its progress every few seconds.
  let sourcesPoll = null;
  function syncSourcesPoll() {
    const want = API && state.view === "sources" && state.sources.some(x => x.state && x.state.running);
    if (want && !sourcesPoll) sourcesPoll = setInterval(() => refreshSources(false), 3000);
    if (!want && sourcesPoll) {
      clearInterval(sourcesPoll);
      sourcesPoll = null;
    }
  }

  /* ---------- 账号 ---------- */
  const USER = window.DEMO_USER || null;
  const ADMIN = !API || !USER || !!USER.admin; // the plain demo file can do everything; on the server only admins can
  const PLATFORM = API && !!USER && !!USER.admin; // the 平台 page needs the server's numbers
  const SIGNIN = window.DEMO_SIGNIN || { email: false, github: false };
  // What members may not do: what belongs to the whole board (X, Feishu). The sites they log in to (BOSS直聘, 脉脉,
  // LinkedIn), the companies they follow and their 推荐新公司 are their own.
  const MEMBER_BLOCKED = new Set(["open-feishu", "open-feishu-batch", "confirm-feishu", "source-xrun", "source-xstop", "source-xdisable"]);
  // 设置 → 账号: your 昵称, the ways you sign in (邮箱, GitHub, 密码), 重新定制 and 退出登录. Other accounts are run on
  // the 平台 page.
  function renderAccountGroup() {
    if (!API || !USER) return "";
    const edit = state.acctEdit;
    const rows = [setRow("昵称", edit === "nickname" ? `
      <div class="acct-pw">
        <input class="field" id="acct-nickname" maxlength="20" autocomplete="nickname" placeholder="用于助手与管理员对您的称呼" data-draft value="${esc(state.drafts["acct-nickname"] ?? USER.nickname ?? "")}" />
        <button class="pill pill-light pill-sm" data-action="acct-edit" data-val="">取消</button>
        <button class="pill pill-light pill-sm" data-action="acct-nickname-save">保存</button>
      </div>` : `
      <span class="acct-name">${esc(USER.nickname || USER.username)}</span><span class="chip">${USER.admin ? "管理员" : "成员"}</span>
      <span class="acct-acts">
        <button class="pill pill-light pill-sm" data-action="acct-edit" data-val="nickname">修改昵称</button>
        <button class="pill pill-light pill-sm" data-action="acct-logout">退出登录</button>
      </span>`)];
    const signInCount = (USER.email ? 1 : 0) + (USER.github ? 1 : 0) + (USER.hasPassword ? 1 : 0);
    const unbindBtn = (kind, label) => {
      const sure = state.sure === `acct-unbind ${kind}`;
      const sole = signInCount <= 1;
      return `<button class="pill pill-light pill-sm" data-action="acct-unbind" data-key="${kind}" ${sole ? `disabled title="请先绑定其他登录方式或设置密码，再解绑当前${label}"` : ""}>${sure ? "确定解绑" : "解绑"}</button>`;
    };
    const ways = [];
    if (SIGNIN.email || USER.email) {
      const step = state.emailStep;
      ways.push(setRow("邮箱", edit === "email" ? `
        <div class="acct-pw">
          <input class="field" id="bind-email" type="email" autocomplete="email" placeholder="请输入邮箱" data-draft value="${draftValue("bind-email")}" />
          <button class="pill pill-light pill-sm" data-action="bind-email-code" ${step && step.wait ? "disabled" : ""}>${step && step.wait ? `${step.wait} 秒后重新发送` : step && step.sent ? "重新发送" : "获取验证码"}</button>
          ${step && step.sent ? `
            <input class="field" id="bind-code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="6 位验证码" data-draft value="${draftValue("bind-code")}" />
            <button class="pill pill-light pill-sm" data-action="bind-email-verify">确认</button>` : ""}
          <button class="pill pill-light pill-sm" data-action="acct-edit" data-val="">取消</button>
        </div>` : `
        <span class="acct-name">${USER.email ? esc(USER.email) : `<span class="acct-meta">尚未绑定，绑定后可使用邮箱验证码登录</span>`}</span>
        <span class="acct-acts">${SIGNIN.email ? `<button class="pill pill-light pill-sm" data-action="acct-edit" data-val="email">${USER.email ? "更换" : "绑定"}</button>` : ""}${USER.email ? unbindBtn("email", "邮箱") : ""}</span>`));
    }
    if (SIGNIN.github || USER.github) {
      ways.push(setRow("GitHub", `
        <span class="acct-name">${USER.github ? `${icon("github", 15, "acct-ic")}${esc(USER.github)}` : `<span class="acct-meta">尚未绑定，绑定后可使用 GitHub 登录</span>`}</span>
        <span class="acct-acts">${SIGNIN.github ? `<a class="pill pill-light pill-sm" href="/api/auth/github/start?link=1">${USER.github ? "更换" : "绑定"}</a>` : ""}${USER.github ? unbindBtn("github", "GitHub") : ""}</span>`));
    }
    ways.push(setRow("密码", edit === "password" ? `
      <div class="acct-pw">
        ${USER.hasPassword ? `<input class="field" id="pw-old" type="password" autocomplete="current-password" placeholder="原密码" data-draft value="${draftValue("pw-old")}" />` : ""}
        <input class="field" id="pw-new" type="password" autocomplete="new-password" placeholder="新密码（不少于 8 位）" data-draft value="${draftValue("pw-new")}" />
        <button class="pill pill-light pill-sm" data-action="acct-edit" data-val="">取消</button>
        <button class="pill pill-light pill-sm" data-action="acct-password-save">保存</button>
      </div>` : `
      <span class="acct-meta">${USER.hasPassword ? `可使用账号 ${esc(USER.username)} 及密码登录` : "尚未设置密码，设置后可使用账号密码登录"}</span>
      <span class="acct-acts"><button class="pill pill-light pill-sm" data-action="acct-edit" data-val="password">${USER.hasPassword ? "修改密码" : "设置密码"}</button></span>`));
    rows.push(...ways);
    if (CHAT_APP) {
      rows.push(setRow("重新定制", `
        <span class="acct-meta">通过数分钟的问答，重新设定求职偏好</span>
        <span class="acct-acts"><button class="pill pill-light pill-sm" data-action="redo-interview">开始</button></span>`));
    }
    rows.push(setRow("功能教程", `
      <span class="acct-meta">重新浏览看板、筛选、岗位详情${CHAT_APP ? "、数据源与 Ask Me" : "与数据源"}的基本操作</span>
      <span class="acct-acts"><button class="pill pill-light pill-sm" data-action="start-tour">重新查看</button></span>`));
    const mem = state.memory;
    if (!mem) {
      rows.push(setRow("偏好记忆", `<span class="acct-meta">${state.memoryLoading ? "正在加载…" : "暂无数据"}</span>`));
    } else {
      const memDisabled = !mem.platformEnabled || state.memorySaving;
      const memOn = memoryIsOn(mem);
      const dialogueCnt = Number(mem.pendingConflicts || 0);
      const behaviorCnt = state.behaviorConflicts.length || Number(mem.pendingBehaviorConflicts || 0);
      const memMeta = !mem.platformEnabled
        ? `<span class="acct-meta">管理员已关闭</span>`
        : dialogueCnt > 0
          ? `<span class="acct-meta">有 ${dialogueCnt} 条冲突待确认</span>`
          : behaviorCnt > 0
            ? `<span class="acct-meta">有 ${behaviorCnt} 条调整建议</span>`
            : "";
      rows.push(setRow("偏好记忆", `
        ${memMeta}
        <span class="acct-acts">
          ${dialogueCnt > 0 ? `<button type="button" class="pill pill-light pill-sm" data-action="mem-conflict-open">处理冲突</button>` : ""}
          ${behaviorCnt > 0 ? `<button type="button" class="pill pill-light pill-sm" data-action="beh-advice-open">调整建议 ${behaviorCnt}</button>` : ""}
          <button type="button" class="pill pill-light pill-sm" ${memDisabled ? "disabled" : ""} data-action="mem-switch">${memOn ? "关闭记忆" : "开启记忆"}</button>
          <button type="button" class="pill pill-light pill-sm" data-action="mem-clear-open" ${state.memorySaving ? "disabled" : ""}>清空记忆</button>
        </span>`));
    }
    return setGroup("账号", rows);
  }

  // 设置 → 意见与建议: write to the admins, and read their replies. Ask Me passes on what you tell it about the
  // platform too; those show here as well.
  function renderFeedbackGroup() {
    if (!API || !USER) return "";
    const list = state.myFeedback || [];
    const status = f => f.reply ? "管理员已回复" : f.status === "done" ? "已处理" : f.status === "read" ? "管理员已阅" : "已提交";
    const items = list.slice(0, 6).map(f => `
      <div class="fb-item">
        <p class="fb-text">${esc(f.text)}</p>
        <div class="fb-meta"><span>${esc(f.ago)}${f.source === "askme" ? " · 来自 Ask Me" : ""}</span><span class="fb-status ${f.reply ? "is-replied" : ""}">${status(f)}</span></div>
        ${f.reply ? `<div class="fb-reply ${f.replySeen ? "" : "is-new"}"><b>管理员</b><p>${esc(f.reply)}</p></div>` : ""}
      </div>`).join("");
    const rows = [`
      <div class="fb-compose">
        <textarea class="field" id="fb-text" rows="3" maxlength="2000" placeholder="请填写您的使用意见或功能需求。管理员将予以查阅，回复将显示在此处。" data-draft>${draftValue("fb-text")}</textarea>
        <div class="fb-send"><span>您也可以通过 Ask Me 反馈，内容将转交管理员</span><button class="pill pill-dark pill-sm" data-action="feedback-send">${icon("send", 14, "", 2.2)}提交</button></div>
      </div>`];
    if (items) rows.push(`<div class="fb-list">${items}</div>`);
    return setGroup("意见与建议", rows);
  }
  function loadMyFeedback() {
    if (!API || !USER) return;
    api("GET", "/api/feedback").then(list => {
      if (!Array.isArray(list)) return;
      state.myFeedback = list;
      if (USER.feedbackReplies) USER.feedbackReplies = 0; // read now: the dot on 设置 goes
      if (state.view === "settings") renderWhenIdle();
    }).catch(() => {});
  }
  function sendFeedback() {
    const text = (state.drafts["fb-text"] || "").trim();
    if (text.length < 2) {
      toast("请输入更详细的内容");
      return;
    }
    api("POST", "/api/feedback", { text, context: "设置" }).then(item => {
      state.drafts["fb-text"] = "";
      state.myFeedback = [item, ...(state.myFeedback || [])];
      render();
      toast("已提交至管理员，回复将显示在此处");
    }).catch(err => toast(err.message || "提交失败，请稍后重试"));
  }
  // Binding an email: a code to the address, then the code back.
  let emailTimer = null;
  function bindEmailCode() {
    const email = (state.drafts["bind-email"] || "").trim();
    if (!email) {
      toast("请输入邮箱");
      return;
    }
    api("POST", "/api/me/email/code", { email }).then(res => {
      state.emailStep = { email, sent: true, wait: res.resendIn || 60 };
      render();
      clearInterval(emailTimer);
      emailTimer = setInterval(() => {
        const st = state.emailStep;
        if (!st || !st.wait) {
          clearInterval(emailTimer);
          return;
        }
        st.wait -= 1;
        const btn = document.querySelector('[data-action="bind-email-code"]');
        if (btn) {
          btn.textContent = st.wait ? `${st.wait} 秒后重新发送` : "重新发送";
          btn.disabled = !!st.wait;
        }
      }, 1000);
      toast("验证码已发送至您的邮箱，10 分钟内有效");
    }).catch(err => {
      const wait = /请在 (\d+) 秒后/.exec(err.message || "");
      if (wait) { // one went out less than a minute ago: it still works
        state.emailStep = { email, sent: true, wait: 0 };
        render();
        toast(`验证码已发送，请查收邮件；如需重新获取，请等待 ${wait[1]} 秒`);
        return;
      }
      toast(err.message);
    });
  }
  function bindEmailVerify() {
    const st = state.emailStep;
    const code = (state.drafts["bind-code"] || "").trim();
    if (!st || !code) {
      toast("请输入邮箱验证码");
      return;
    }
    api("POST", "/api/me/email/verify", { email: st.email, code }).then(res => {
      USER.email = res.email;
      state.acctEdit = null;
      state.emailStep = null;
      state.drafts["bind-code"] = "";
      render();
      toast("邮箱绑定成功，可用于登录");
    }).catch(err => toast(err.message));
  }

  /* ---------- 平台 (admins) ---------- */
  // The admins' own page: what the platform spent and did today and over 14 days, the accounts, 意见与建议 to answer,
  // and the logs of every run and every sign-in, upload and push. Numbers come from /api/admin/overview.
  const PLAT_SERIES = [["spend", "费用", "spendByDay"], ["jobs", "新岗位", "newJobsByDay"], ["asks", "Ask Me", "asksByDay"]];
  const RUN_STATUS = { ok: ["正常", "ok"], nothing: ["暂无新增", "muted"], warn: ["部分更新失败", "warn"], error: ["异常", "bad"],
    login: ["需登录", "warn"], verify: ["待验证", "bad"], stopped: ["已中止", "muted"] };
  function yuan(n) { return `¥${n >= 100 ? Math.round(n) : n.toFixed(2)}`; }
  function fmtNum(n) { return Number(n || 0).toLocaleString("en-US"); }
  function loadPlatform() {
    if (!PLATFORM) return Promise.resolve();
    return api("GET", "/api/admin/overview").then(data => {
      if (!data) return;
      const fresh = !state.platform;
      state.platform = data;
      state.platformGen += 1;
      state.runsLoading = false;
      state.eventsLoading = false;
      USER.pendingAccounts = data.accountsCount.pending;
      if (state.view === "platform") {
        if (fresh) state.animPage = !reducedMotion;
        renderWhenIdle();
      }
      if (data.newFeedback) {
        api("POST", "/api/admin/feedback/seen").then(() => { USER.newFeedback = 0; }).catch(() => {});
      }
    }).catch(err => toast(err.message || "平台数据加载失败"));
  }
  function loadMoreRuns() {
    const base = state.platform;
    const gen = state.platformGen;
    if (!PLATFORM || !base || state.runsLoading || !base.runsHasMore || !base.runsNextBeforeId) return;
    state.runsLoading = true;
    render();
    api("GET", `/api/admin/runs?before_id=${encodeURIComponent(base.runsNextBeforeId)}&limit=30`).then(res => {
      if (state.platformGen !== gen || !state.platform || !res) return;
      const curPlat = state.platform;
      const cur = curPlat.runs || [];
      const seen = new Set(cur.map(x => x.id));
      state.platform = {
        ...curPlat,
        runs: cur.concat((res.items || []).filter(x => !seen.has(x.id))),
        runsTotal: res.total,
        runsHasMore: res.hasMore,
        runsNextBeforeId: res.nextBeforeId,
      };
    }).catch(err => toast(err.message || "加载更早记录失败")).finally(() => {
      if (state.platformGen === gen) state.runsLoading = false;
      if (state.view === "platform") render();
    });
  }
  function loadMoreEvents() {
    const base = state.platform;
    const gen = state.platformGen;
    if (!PLATFORM || !base || state.eventsLoading || !base.eventsHasMore || !base.eventsNextBeforeId) return;
    state.eventsLoading = true;
    render();
    api("GET", `/api/admin/events?before_id=${encodeURIComponent(base.eventsNextBeforeId)}&limit=40`).then(res => {
      if (state.platformGen !== gen || !state.platform || !res) return;
      const curPlat = state.platform;
      const cur = (curPlat.events || []).slice();
      (res.items || []).forEach(item => {
        const last = cur[cur.length - 1];
        if (last && last.who === item.who && last.what === item.what && last.detail === item.detail) {
          cur[cur.length - 1] = { ...last, times: (last.times || 1) + (item.times || 1) };
        } else {
          cur.push(item);
        }
      });
      state.platform = {
        ...curPlat,
        events: cur,
        eventsTotal: res.total,
        eventsHasMore: res.hasMore,
        eventsNextBeforeId: res.nextBeforeId,
      };
    }).catch(err => toast(err.message || "加载更早记录失败")).finally(() => {
      if (state.platformGen === gen) state.eventsLoading = false;
      if (state.view === "platform") render();
    });
  }
  const SITE_TITLE = document.title;
  // The pages, each at an address of its own.
  const PAGES = { board: ["岗位", "/"], sources: ["数据源", "/sources"], settings: ["设置", "/settings"], platform: ["平台", "/platform"] };
  function pageAt(path) {
    const view = Object.keys(PAGES).find(v => PAGES[v][1] === path) || "board";
    return view === "platform" && !PLATFORM ? "board" : view;
  }
  function unsavedSettings() {
    return !!state.settingsDraft && describeChanges(state.settings, state.settingsDraft).length > 0;
  }
  // `how`: "push" for a click, "replace" for where the page starts, nothing for the browser's own back and forward.
  function go(view, how = "push") {
    const from = state.view;
    if (from === view && how === "push") { window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" }); return; }
    if (from === "settings" && view !== "settings") {
      if (unsavedSettings()) toast("设置中有未保存的修改，返回设置页面可继续编辑");
      else state.settingsDraft = null;
    }
    state.view = view;
    state.drawerJobId = null;
    state.sheet = null;
    state.filterOpen = false;
    state.weightMenu = null;
    state.sure = null;
    state.acctEdit = null;
    state.animPage = !reducedMotion && from !== view && !state.tour;
    const rawTitle = view === "board" ? SITE_TITLE : `${PAGES[view][0]} · ${SITE_TITLE}`;
    document.title = window.I18N ? window.I18N.t(rawTitle) : rawTitle;
    if (API && how) history[how === "push" ? "pushState" : "replaceState"](null, "", PAGES[view][1]);
    render();
    if (how !== "replace") window.scrollTo(0, 0);
    if (view === "sources") { refreshSources(false); loadSourcesExtras(); }
    if (view === "settings") { loadMyFeedback(); loadMemory(); }
    if (view === "platform") loadPlatform();
  }

  function kpi(label, value, note, i) {
    return `<div class="kpi reveal" style="--i:${i}"><span>${label}</span><b>${value}</b><em>${note}</em></div>`;
  }
  // Columns for one day series: one hue, thin bars from a shared baseline, the peak and today labelled.
  function dayColumns(values, days, fmt) {
    const max = Math.max(...values, 0);
    const peak = values.indexOf(max);
    const last = values.length - 1;
    const label = (v, i) => (i === last || (i === peak && max > 0)) ? `<em>${esc(fmt(v))}</em>` : "";
    return `
      <div class="cols" role="img" aria-label="${esc(values.map((v, i) => `${days[i]} ${fmt(v)}`).join("，"))}">
        ${values.map((v, i) => `
          <div class="col ${i === last ? "is-today" : ""}" tabindex="0" data-tip="${esc(days[i])} · ${esc(fmt(v))}">
            ${label(v, i)}<i style="--h:${max ? Math.max(v ? 4 : 0, Math.round((v / max) * 100)) : 0}%"></i>
          </div>`).join("")}
      </div>
      <div class="cols-axis"><span>${esc(days[0])}</span><span>${esc(days[Math.floor(last / 2)])}</span><span>今日</span></div>`;
  }
  function renderPlatform() {
    const d = state.platform;
    if (!d) {
      return `
        <main class="page plat">
          <header class="hello"><h1 class="hello-title">平台</h1></header>
          <div class="tile empty"><div class="empty-icon">${icon("rotate", 22, "spin", 2.2)}</div><div class="empty-title">正在加载平台数据…</div></div>
        </main>`;
    }
    const anim = state.animPage;
    const series = PLAT_SERIES.find(x => x[0] === state.platformTab) || PLAT_SERIES[0];
    const fmt = series[0] === "spend" ? yuan : v => fmtNum(v);
    const spend14 = d.spendByDay.reduce((a, b) => a + b, 0);
    const maxPurpose = Math.max(0.01, ...d.spendByPurpose.map(x => x.cny));
    const t = d.today;
    const ac = d.accountsCount;
    const newFb = d.feedback.filter(f => f.status === "new").length;
    return `
      <main class="page plat ${anim ? "anim-page" : ""}">
        <header class="hello plat-hello reveal" style="--i:0">
          <h1 class="hello-title">平台</h1>
          <p class="plat-sub">${NOW.getMonth() + 1} 月 ${NOW.getDate()} 日 · 公司官网每 3 小时更新一次，X 与招聘网站每日 9:30、15:30 更新</p>
        </header>
        <section class="kpis">
          ${kpi("今日费用", yuan(t.spend), `本月 ${yuan(d.month.spend)}${t.failedCalls ? ` · ${t.failedCalls} 次调用失败` : ""}`, 1)}
          ${kpi("今日活跃", `${t.activeAccounts}<small>人</small>`, `共 ${ac.active} 个账号${ac.pending ? ` · <a href="#plat-accounts" class="kpi-link">${ac.pending} 个待审核</a>` : ""}`, 2)}
          ${kpi("Ask Me", `${fmtNum(t.asks)}<small>条</small>`, "今日收到的消息", 3)}
          ${kpi("新岗位", fmtNum(t.newJobs), `在库 ${fmtNum(d.openJobs)} 个 · 今日评分 ${fmtNum(t.scored)} 个`, 4)}
        </section>
        <section class="plat-grid reveal" style="--i:5">
          <article class="plat-card">
            <div class="plat-card-head">
              <h2>近 14 天</h2>
              <div class="seg seg-sm" data-indicator="seg-plat" role="group" aria-label="统计项目">
                <span class="indicator" aria-hidden="true"></span>
                ${PLAT_SERIES.map(([k, label]) => `<button class="${series[0] === k ? "is-on" : ""}" data-action="plat-tab" data-val="${k}" aria-pressed="${series[0] === k}">${label}</button>`).join("")}
              </div>
            </div>
            ${dayColumns(d[series[2]], d.days, fmt)}
          </article>
          <article class="plat-card">
            <div class="plat-card-head"><h2>费用构成</h2><span class="plat-note">近 14 天 · ${yuan(spend14)}</span></div>
            ${d.spendByPurpose.length ? `<div class="meters-list">${d.spendByPurpose.map(x => `
              <div class="mrow" tabindex="0" data-tip="${esc(x.label)} · ${yuan(x.cny)}">
                <span class="mrow-name">${esc(x.label)}</span>
                <span class="mrow-bar"><i style="--w:${Math.max(2, Math.round((x.cny / maxPurpose) * 100))}%"></i></span>
                <b>${yuan(x.cny)}</b>
              </div>`).join("")}</div>` : `<p class="plat-empty">近 14 天暂无费用</p>`}
          </article>
        </section>
        ${renderPlatFeedback(d, newFb)}
        ${renderPlatAccounts(d)}
        <section class="plat-grid plat-logs">
          <article class="plat-card">
            <div class="plat-card-head"><h2>采集记录</h2><span class="plat-note">${typeof d.runsTotal === "number" ? (d.runsHasMore ? `已加载 ${d.runs.length} / 共 ${d.runsTotal} 次` : `共 ${d.runsTotal} 次`) : `最近 ${d.runs.length} 次`}</span></div>
            ${d.runs.length ? `<div class="log-list" data-scroll="plat-runs">${d.runs.map(r => {
              const [word, tone] = RUN_STATUS[r.status] || RUN_STATUS.ok;
              return `
                <div class="log-row">
                  <div class="log-main"><b title="${esc(r.label)}">${esc(r.label)}</b><span title="${esc(r.detail)}">${esc(r.detail)}</span></div>
                  <div class="log-side"><span class="src-chip ${tone}">${word}</span><em>${esc(r.ago)}${r.minutes ? ` · ${r.minutes} 分钟` : ""}</em></div>
                </div>`;
            }).join("")}</div>
            ${d.runsHasMore ? `<div class="log-foot"><button class="pill pill-light pill-sm" data-action="plat-runs-more"${state.runsLoading ? " disabled" : ""}>${state.runsLoading ? "正在加载…" : `加载更早的记录（还有 ${Math.max(0, d.runsTotal - d.runs.length)} 次）`}</button></div>` : `<div class="log-foot"><span class="log-end">已显示全部记录</span></div>`}` : `<p class="plat-empty">暂无采集记录</p>`}
          </article>
          <article class="plat-card">
            ${(() => {
              const evShown = d.events.reduce((s, e) => s + (e.times || 1), 0);
              const evNote = typeof d.eventsTotal === "number" ? (d.eventsHasMore ? `已加载 ${evShown} / 共 ${d.eventsTotal} 条` : `共 ${d.eventsTotal} 条`) : "登录、上传、推送与变更";
              return `<div class="plat-card-head"><h2>操作记录</h2><span class="plat-note">${evNote}</span></div>
            ${d.events.length ? `<div class="log-list" data-scroll="plat-events">${d.events.map(e => {
              const what = `${e.what}${e.detail ? `：${e.detail}` : ""}`; // the operation, and what it was done to
              return `
              <div class="log-row">
                <div class="log-main is-event"><b title="${esc(what)}">${esc(e.what)}${e.detail ? `<em>：${esc(e.detail)}</em>` : ""}${e.times ? ` <small>× ${e.times}</small>` : ""}</b><span title="${esc(e.who)}">${esc(e.who)}</span></div>
                <div class="log-side"><em>${esc(e.ago)}</em></div>
              </div>`;
            }).join("")}</div>
            ${d.eventsHasMore ? `<div class="log-foot"><button class="pill pill-light pill-sm" data-action="plat-events-more"${state.eventsLoading ? " disabled" : ""}>${state.eventsLoading ? "正在加载…" : `加载更早的记录（还有 ${Math.max(0, d.eventsTotal - evShown)} 条）`}</button></div>` : `<div class="log-foot"><span class="log-end">已显示全部记录</span></div>`}` : `<p class="plat-empty">暂无记录</p>`}`;
            })()}
          </article>
        </section>
        ${d.siteWishes.length ? `
          <section class="plat-sec">
            <div class="sec-head"><h3 class="sec-title">用户期望接入的招聘网站</h3><span class="plat-note">来自 Ask Me 对话，尚未接入</span></div>
            <div class="set-group">${d.siteWishes.map(w => `
              <div class="wish-row"><b>${esc(w.site)}</b><span class="chip">${w.people} 人</span><p>${esc(w.note)}</p><em>${esc(w.ago)}</em></div>`).join("")}</div>
          </section>` : ""}
      </main>`;
  }
  function renderPlatFeedback(d, newFb) {
    const list = d.feedback;
    return `
      <section class="plat-sec" id="plat-feedback">
        <div class="sec-head"><h3 class="sec-title">意见与建议 · ${list.length}</h3>${newFb ? `<span class="plat-note is-accent">${newFb} 条待处理</span>` : `<span class="plat-note">来自设置页面与 Ask Me 的用户反馈</span>`}</div>
        ${list.length ? `<div class="set-group fbx-list">${list.map(f => `
          <div class="fbx ${f.status === "new" ? "is-new" : ""} ${f.status === "done" ? "is-done" : ""}">
            <div class="fbx-top"><b>${esc(f.user)}</b><span>${esc(f.ago)} · ${f.source === "askme" ? "来自 Ask Me" : "来自设置页面"}</span>${f.status === "done" ? `<span class="src-chip ok">已处理</span>` : f.status === "new" ? `<span class="src-chip accent">待处理</span>` : ""}</div>
            <p class="fbx-text">${esc(f.text)}</p>
            ${f.reply ? `<div class="fb-reply"><b>回复</b><p>${esc(f.reply)}</p></div>` : ""}
            ${state.replyId === f.id ? `
              <div class="fb-compose">
                <textarea class="field" id="reply-${f.id}" rows="2" maxlength="2000" placeholder="回复 ${esc(f.user)}，对方可在设置页面查看" data-draft>${draftValue(`reply-${f.id}`)}</textarea>
                <div class="fb-send"><span></span><button class="pill pill-ghost pill-sm" data-action="plat-reply" data-id="">取消</button><button class="pill pill-dark pill-sm" data-action="plat-reply-send" data-id="${f.id}">${icon("send", 14, "", 2.2)}回复</button></div>
              </div>` : `
              <div class="fbx-acts">
                <button class="pill pill-light pill-sm" data-action="plat-reply" data-id="${f.id}">${f.reply ? "再次回复" : "回复"}</button>
                <button class="pill pill-ghost pill-sm" data-action="plat-done" data-id="${f.id}" data-val="${f.status === "done" ? "read" : "done"}">${f.status === "done" ? "重新打开" : "标记为已处理"}</button>
              </div>`}
          </div>`).join("")}</div>` : `<div class="set-group"><p class="plat-empty">暂无用户反馈</p></div>`}
      </section>`;
  }
  function renderPlatAccounts(d) {
    return `
      <section class="plat-sec" id="plat-accounts">
        <div class="sec-head"><h3 class="sec-title">账号 · ${d.accounts.length}</h3><span class="plat-note">费用与 Ask Me 为近 14 天数据</span></div>
        <div class="acct-table">
          <div class="acct-tr acct-th" aria-hidden="true"><span>账号</span><span>登录方式</span><span>看板岗位</span><span>费用</span><span>Ask Me</span><span>最近登录</span><span></span></div>
          ${d.accounts.map(a => `
            <div class="acct-tr ${a.pending ? "is-pending" : ""}">
              <span class="acct-who"><b>${esc(a.nickname || a.username)}</b><em>${esc(a.username)}</em>${a.pending ? `<span class="src-chip warn">待审核</span>` : a.admin ? `<span class="chip">管理员</span>` : ""}${a.self ? `<span class="chip">当前账号</span>` : ""}</span>
              <span class="acct-ways" data-label="登录方式">${esc(a.ways.join("、") || "—")}</span>
              <span class="acct-num" data-label="看板岗位">${fmtNum(a.onBoard)}</span>
              <span class="acct-num" data-label="费用">${yuan(a.spend)}</span>
              <span class="acct-num" data-label="Ask Me">${fmtNum(a.asks)}</span>
              <span class="acct-when" data-label="最近登录">${a.pending ? `${esc(a.createdAgo)}创建` : a.lastLoginAgo ? `${esc(a.lastLoginAgo)}登录` : "尚未登录"}</span>
              <span class="acct-acts">${a.self ? "" : `
                ${a.pending ? `<button class="pill pill-dark pill-sm" data-action="acct-approve" data-id="${a.id}">通过</button>`
                  : `<button class="pill pill-light pill-sm" data-action="acct-role" data-id="${a.id}" data-val="${a.admin ? "0" : "1"}">${a.admin ? "设为成员" : "设为管理员"}</button>`}
                <button class="pill pill-ghost pill-sm" data-action="acct-remove" data-id="${a.id}">${state.removeId === a.id ? "确定移除" : "移除"}</button>`}</span>
            </div>`).join("")}
        </div>
      </section>`;
  }

  /* ---------- 问询和 Ask Me ---------- */
  // On the server a new account first goes through the interview: a full-screen, six-step conversation that sets up
  // its preferences. After that the board is the home page, and Ask Me (the bubble) talks to the agent, which can
  // change anything the board shows, as a card you confirm.
  const PROFILE = window.DEMO_PROFILE || { summary: "", keywords: [], concerns: [], onboarded: true };
  const CHAT_APP = API && !!USER;
  const ACCEPT_FILES = ".pdf,.docx,.md,.markdown,.txt,.png,.jpg,.jpeg";
  const FILE_TYPES = ["pdf", "docx", "doc", "md", "markdown", "txt", "png", "jpg", "jpeg"]; // .doc gets the server's 另存为 hint
  const MAX_FILE_MB = 10;

  // One file picker for the whole page, outside the re-rendered markup, so a reply arriving while it is open can't
  // swallow the files you picked.
  const filePick = CHAT_APP ? document.createElement("input") : null;
  if (filePick) {
    Object.assign(filePick, { type: "file", accept: ACCEPT_FILES, multiple: true, hidden: true });
    filePick.addEventListener("change", () => {
      const list = [...filePick.files];
      filePick.value = "";
      if (list.length) uploadFiles(list);
    });
    document.body.appendChild(filePick);
  }

  function initialView() {
    return CHAT_APP && !PROFILE.onboarded ? "interview" : "board";
  }
  function openQuestion(msgs) {
    let lastUser = -1;
    msgs.forEach((m, i) => { if (m.role === "user") lastUser = i; });
    for (let i = msgs.length - 1; i > lastUser; i -= 1) if (msgs[i].role === "agent" && (msgs[i].choices || msgs[i].upload)) return msgs[i];
    return null;
  }
  function homePrompts() {
    const top = curatedJobs()[0] || visibleJobs().sort(byScore)[0];
    return [
      top ? `请说明「${shortName(top)}」岗位的评分依据` : "",
      "请评估我的求职偏好是否需要调整",
      "请提供简历优化建议",
      "请不再推荐 0–20 人规模的团队"
    ].filter(Boolean);
  }
  // 14:05 today, otherwise 12月17日.
  function whenShort(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    if (d.toDateString() === new Date().toDateString()) return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    return `${d.getMonth() + 1}月${d.getDate()}日`;
  }

  // While your jobs are being scored (after the interview, or with a new resume): a slim line above the board.
  function renderScoring() {
    const s = state.scoring;
    if (!s || !s.running) return "";
    const pct = s.total ? Math.round((s.done / s.total) * 100) : 0;
    return `
      <div class="scoring" role="status">
        <div class="scoring-inner">
          <span>${icon("rotate", 14, "spin", 2.2)}正在根据您的偏好进行匹配评分</span>
          <em>${s.done}${s.total ? ` / ${s.total}` : ""}</em>
          <i style="--p:${pct}%"></i>
        </div>
      </div>`;
  }

  // The opening page of 问询: one question, and two ways to start on it. It makes way for the conversation with the first
  // answer (a résumé is one), or at 没有准备简历？.
  function onWelcome() {
    return state.view === "interview" && !!state.conv && !state.ivTalk && !state.sending
      && !state.conv.messages.some(m => m.role === "user");
  }
  function ivExit() {
    return PROFILE.onboarded
      ? `<button class="link-btn" data-action="go-board">暂不修改</button>`
      : `<button class="link-btn" data-action="acct-logout">退出登录</button>`;
  }
  function renderWelcome() {
    const file = state.files[0];
    const sheet = `<span class="wel-sheet ${file ? "is-read" : ""}" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>`;
    const jobs = [[92, [96, 88, 82, 90, 94]], [88, [82, 70, 90, 58, 76]], [85, [60, 72, 48, 66, 80]]]; // what comes of it: your matches
    return `
      <div class="iv wel ${state.enter === "welcome" && !reducedMotion ? "is-entering" : ""}" data-drop>
        <div class="wel-top">${ivExit()}</div>
        <div class="wel-main">
          <div class="wel-text">
            <h1>您期望从事<br />怎样的工作？</h1>
            <p class="wel-lead">上传简历并回答 6 个问题，约需三分钟。<br />系统将持续跟踪招聘信息，为您匹配合适的岗位。</p>
            ${file
              ? `<div class="wel-drop" role="status">${sheet}<span class="wel-drop-text"><b>正在解析您的简历</b><span>${esc(file.name)}</span></span>${icon("rotate", 20, "spin", 2.2)}</div>`
              : `<button class="wel-drop" data-action="attach">${sheet}<span class="wel-drop-text"><b>上传简历</b><span>支持 PDF、Word 及图片格式</span></span><span class="pill pill-dark">选择文件</span></button>
                <button class="wel-drop is-second" data-action="iv-talk"><span class="wel-ask" aria-hidden="true">${icon("message", 22)}</span><span class="wel-drop-text"><b>没有准备简历？</b><span>您也可以通过文字介绍工作经历</span></span>${icon("arrowRight", 20)}</button>`}
            <p class="wel-under">${icon("shieldCheck", 15)}姓名、电话等个人信息将自动脱敏，原文件不予保存</p>
          </div>
          <div class="wel-jobs" aria-hidden="true">
            ${jobs.map(([p, bars], i) => `
              <div class="wel-job" style="--i:${i}">
                <div class="wel-ring" style="--p:${p}"><b>${p}</b></div>
                <div class="wel-lines"><i></i><i></i><span>${bars.map(h => `<u style="height:${h}%"></u>`).join("")}</span></div>
              </div>`).join("")}
          </div>
        </div>
      </div>`;
  }

  function renderInterview() {
    if (onWelcome()) return renderWelcome();
    const msgs = state.conv ? state.conv.messages : [];
    const q = [...msgs].reverse().find(m => m.step);
    const step = q ? q.step : 1;
    const total = q ? q.total : 6;
    const drafted = msgs.some(m => m.draft);
    const pct = drafted ? 100 : Math.round(((step - 1) / total) * 100);
    return `
      <div class="iv" data-drop>
        <header class="iv-head">
          <div class="iv-head-inner">
            <div class="iv-title">
              <b>定制求职偏好</b>
              <span>${drafted ? "请确认您的求职偏好" : `第 ${step} / ${total} 步${q && q.stepTitle ? ` · ${esc(q.stepTitle)}` : ""}`}</span>
            </div>
            ${ivExit()}
          </div>
          <div class="iv-bar" aria-hidden="true"><i style="width:${pct}%"></i></div>
        </header>
        <div class="iv-log" id="main-log" data-scroll="main-log">
          <div class="iv-log-inner">${msgs.length ? renderLog(state.conv) : `<div class="typing" aria-label="正在准备"><i></i><i></i><i></i></div>`}</div>
        </div>
        ${renderComposer("interview")}
      </div>`;
  }

  // An agent reply as text: escaped, **bold** kept, and job-12 turned into the job it names.
  // An agent's reply as it is meant to be read: a line in bold is a heading, "- " and "1. " are lists, the rest are
  // paragraphs. A job's number never shows: its name does, and the cards under the reply lead to it.
  function formatText(text) {
    const inline = s => esc(s)
      .replace(/\s*\[\[\s*job-\d+\s*\]\]/gi, "")
      .replace(/\s*[（(]\s*job[\s_-]?\d+\s*[)）]/gi, "")
      .replace(/\bjob[\s_-]?(\d+)\b/gi, (m, n) => {
        const j = state.jobs.find(x => x.id === `job-${n}`);
        return j ? `「${esc(shortName(j))} · ${esc(j.title)}」` : "该岗位";
      })
      .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
    const out = [];
    let list = null;
    const close = () => {
      if (list) out.push(`<${list.tag}${list.tag === "ol" ? ` start="${list.from}"` : ""}>${list.items.map(i => `<li>${i}</li>`).join("")}</${list.tag}>`);
      list = null;
    };
    String(text).split("\n").forEach(raw => {
      const line = raw.trim();
      if (!line) return;
      const head = line.match(/^#{1,4}\s+(.+)$/) || line.match(/^\*\*([^*]+)\*\*[：:]?$/);
      const dot = line.match(/^[-•*]\s+(.+)$/);
      const num = line.match(/^(\d{1,2})[.、)]\s*(.+)$/);
      if (head) {
        close();
        out.push(`<h4>${inline(head[1].replace(/\*\*/g, "").replace(/[：:]$/, ""))}</h4>`);
      } else if (dot || num) {
        const tag = dot ? "ul" : "ol";
        if (!list || list.tag !== tag) {
          close();
          list = { tag, from: num ? Number(num[1]) : 1, items: [] };
        }
        list.items.push(inline(dot ? dot[1] : num[2]));
      } else if (list && /^\s{2,}/.test(raw)) {
        list.items[list.items.length - 1] += `<br>${inline(line)}`;
      } else {
        close();
        out.push(`<p>${inline(line)}</p>`);
      }
    });
    close();
    return out.join("");
  }

  function renderLog(conv) {
    const msgs = conv ? conv.messages : [];
    const open = openQuestion(msgs);
    const lastDraft = [...msgs].reverse().find(m => m.draft);
    const replying = !!(conv && state.reply && state.reply.convId === conv.id);
    return msgs.map(m => renderServerMsg(m, m === open, m === lastDraft)).join("") + (replying ? renderReply() : "");
  }

  function renderServerMsg(m, open, lastDraft) {
    if (m.role === "user") {
      return `
        <div class="msg user">
          ${m.text ? `<div class="msg-bubble" data-no-i18n>${esc(m.text)}</div>` : ""}
          ${m.files && m.files.length ? `<div class="msg-files">${m.files.map(f => `<span class="file-chip is-ready">${icon("fileText", 13)}${esc(f.name)}</span>`).join("")}</div>` : ""}
        </div>`;
    }
    const wide = m.proposal || m.draft || (m.jobRefs && m.jobRefs.length);
    return `
      <div class="msg agent ${wide ? "is-wide" : ""} ${m.error ? "is-error" : ""}">
        ${m.text ? `<div class="msg-bubble is-rich" data-no-i18n>${formatText(m.text)}</div>` : ""}
        ${open && m.choices && m.choices.length ? `
          <div class="choices">${m.choices.map(c => `<button class="choice ${state.picks.has(c) ? "is-on" : ""}" data-action="pick-choice" data-val="${esc(c)}" aria-pressed="${state.picks.has(c)}">${state.picks.has(c) ? icon("check", 13, "", 2.8) : ""}${esc(c)}</button>`).join("")}</div>` : ""}
        ${open && m.upload ? `<button class="pill pill-light pill-sm msg-upload" data-action="attach">${icon("paperclip", 14)}上传简历</button>` : ""}
        ${renderJobRefs(m)}
        ${m.proposal ? renderServerProposal(m) : ""}
        ${m.draft ? renderDraft(m, lastDraft) : ""}
        ${m.feedback ? `<div class="msg-note">${icon("check", 13, "", 2.6)}已转交管理员，回复将显示在设置页面</div>` : ""}
        ${m.wish && m.wish.sites ? `<div class="msg-note">${icon("check", 13, "", 2.6)}已记录：${esc(m.wish.sites.join("、"))}</div>` : ""}
      </div>`;
  }

  // The jobs a reply is about, as cards that open them.
  function renderJobRefs(m) {
    const jobs = (m.jobRefs || []).map(ref => state.jobs.find(j => j.id === ref)).filter(Boolean).slice(0, 4);
    return jobs.length ? `
      <div class="msg-jobs">${jobs.map(j => `
        <button class="msg-job" data-action="open-drawer" data-id="${j.id}"><span><b>${esc(shortName(j))}</b>${esc(j.title)}</span><em>${scoreOf(j).total}</em>${icon("arrowRight", 14, "", 2.2)}</button>`).join("")}
      </div>` : "";
  }

  function renderReply() {
    const r = state.reply;
    if (!r.text) {
      return r.status
        ? `<div class="msg agent"><div class="msg-status">${icon("rotate", 13, "spin", 2.2)}${esc(r.status)}</div></div>`
        : `<div class="typing" aria-label="正在回答"><i></i><i></i><i></i></div>`;
    }
    return `<div class="msg agent"><div class="msg-bubble is-rich" id="reply-text" data-no-i18n><div class="reply-t">${formatText(r.text)}</div><span class="caret" aria-hidden="true"></span></div></div>`;
  }

  function renderServerProposal(m) {
    const p = m.proposal;
    const done = p.status === "applied"
      ? `<span class="prop-status">${icon("check", 14, "", 2.6)}已保存</span>`
      : p.status === "dismissed" ? `<span class="prop-status is-off">未修改</span>` : "";
    const rows = (p.changes || []).map(([label, from, to]) => `
      <div class="prop-row">
        <span class="prop-key">${esc(label)}</span>
        ${from ? `<s>${esc(from)}</s>${icon("arrowRight", 12, "", 2.4)}` : `<span class="prop-plus">+</span>`}
        <b>${esc(to)}</b>
      </div>`).join("");
    return `
      <div class="prop ${p.status ? "is-done" : ""}">
        <div class="prop-head">${icon("sliders", 14)}<span>看板</span>${p.status ? "" : `<span class="prop-tag">待确认</span>`}</div>
        <div class="prop-title">${esc(p.title)}</div>
        <div class="prop-rows">${rows}</div>
        <div class="prop-check">${icon("shieldCheck", 14)}<span>${esc(p.check || "")}</span></div>
        <div class="prop-actions">${done || `
          <button class="pill pill-ghost pill-sm" data-action="proposal-dismiss" data-id="${m.id}">取消</button>
          <button class="pill pill-dark pill-sm" data-action="proposal-apply" data-id="${m.id}">${icon("check", 14, "", 2.6)}确认修改</button>`}
        </div>
      </div>`;
  }

  function renderDraft(m, isLast) {
    const d = m.draft;
    const weights = obj => Object.entries(obj || {}).map(([w, list]) => `<span class="draft-w"><em>${esc(w)}</em>${list.map(esc).join("、")}</span>`).join("");
    const floor = d.salaryText ? (d.salaryText === "不限" ? "薪资不限" : `${d.salaryText}起`) : d.salaryFloor ? `年薪 ${d.salaryFloor} 万起` : "薪资不限";
    const applied = d.status === "applied";
    const row = (label, html) => html ? `<div class="draft-row"><span class="draft-key">${label}</span><div class="draft-val">${html}</div></div>` : "";
    return `
      <div class="draft ${applied ? "is-done" : ""}">
        <div class="draft-head">${icon("compass", 15)}<span>您的求职偏好</span></div>
        ${d.summary ? `<p class="draft-sum">${esc(d.summary)}</p>` : ""}
        <div class="draft-rows">
          ${row("方向", weights(d.directions))}
          ${row("地区", esc((d.cities || []).join("、") || "不限"))}
          ${row("工签", d.needVisa ? esc(d.visaText || "需提供工签") : "")}
          ${row("公司类型", weights(d.companyTypes))}
          ${row("关注", (d.companies || []).map(k => `<span class="chip">${esc(k)}</span>`).join(""))}
          ${row("推荐公司", (d.recommended || []).map(k => {
            const on = !state.draftDropped.has(k);
            return isLast && !applied
              ? `<button class="tchip pick-chip ${on ? "is-on" : ""}" data-action="toggle-draft-pick" data-val="${esc(k)}" aria-pressed="${on}">${on ? icon("check", 12, "", 2.8) : ""}${esc(k)}</button>`
              : `<span class="chip">${esc(k)}</span>`;
          }).join("") + (isLast && !applied && (d.recommended || []).length ? `<span class="draft-note">点击可取消不感兴趣的公司，其余公司将一并关注</span>` : ""))}
          ${row("基本要求", `${floor} · 自由度：${esc(d.wlbMin)} · 0–20 人团队：${esc(d.smallTeams)}`)}
          ${row("关键词屏蔽", (d.blocked || []).map(esc).join("、"))}
          ${row("关键词", (d.keywords || []).map(k => `<span class="chip">${esc(k)}</span>`).join(""))}
          ${row("关注重点", (d.concerns || []).map(k => `<span class="chip">${esc(k)}</span>`).join(""))}
        </div>
        <div class="draft-actions">
          ${applied ? `<span class="prop-status">${icon("check", 14, "", 2.6)}已生效</span>`
            : isLast ? `<span class="draft-hint">如需调整，请直接告知</span><button class="pill pill-dark" data-action="confirm-draft">${icon("check", 15, "", 2.6)}确认并开始匹配</button>`
            : `<span class="draft-hint">已根据您的意见更新，请查看最新版本</span>`}
        </div>
      </div>`;
  }

  function fileChip(f, i) {
    const kinds = Object.entries(f.maskedKinds || {}).map(([k, n]) => `${k} ${n} 处`).join("、");
    const note = f.status === "reading" ? `${icon("rotate", 12, "spin", 2.2)}脱敏处理中`
      : f.masked ? `${icon("shieldCheck", 12)}已脱敏 ${f.masked} 处` : "解析完成";
    return `<span class="file-chip is-${f.status}" ${kinds ? `title="已隐去：${esc(kinds)}"` : ""}>${icon("fileText", 13)}<b>${esc(f.name)}</b><em>${note}</em>
      <button data-action="remove-file" data-id="${i}" aria-label="移除 ${esc(f.name)}">${icon("x", 12, "", 2.6)}</button></span>`;
  }

  function renderComposer(where) {
    const msgs = state.conv ? state.conv.messages : [];
    const open = openQuestion(msgs);
    const picks = [...state.picks];
    const placeholder = where !== "interview" ? "请输入您的问题或需求"
      : open ? (open.upload ? "请介绍您的工作经历，或上传简历" : "请选择上方选项，或直接输入")
      : msgs.some(m => m.draft) ? "如需调整，请在此说明" : "请输入您的回答";
    const note = where === "interview" && open && open.multi ? "支持多选，也可自行补充" : "";
    return `
      <div class="composer-wrap is-${where}">
        <div class="composer">
          ${state.files.length ? `<div class="composer-files">${state.files.map(fileChip).join("")}</div>` : ""}
          ${picks.length ? `<div class="composer-picks">${icon("check", 13, "", 2.6)}<span>${picks.map(esc).join("、")}</span></div>` : ""}
          <div class="composer-row">
            <button class="icon-btn" data-action="attach" title="上传文件（PDF、Word、图片）" aria-label="上传文件">${icon("paperclip", 18)}</button>
            <textarea id="chat-input" data-draft rows="1" placeholder="${placeholder}" aria-label="${where === "interview" ? "回答" : "给 Ask Me 发消息"}">${esc(state.drafts["chat-input"] || "")}</textarea>
            <button class="chat-send" data-action="send-main" ${state.sending ? "disabled" : ""} aria-label="发送">${state.sending ? icon("rotate", 16, "spin", 2.4) : icon("arrowUp", 17, "", 2.4)}</button>
          </div>
        </div>
        ${note ? `<p class="composer-note">${note}</p>` : ""}
      </div>`;
  }

  /* ----- talking to the agent ----- */
  async function streamPost(path, body, onEvent) {
    const resp = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (resp.status === 401) {
      location.href = "/login";
      return;
    }
    if (!resp.ok || !resp.body) {
      const e = await resp.json().catch(() => ({}));
      throw new Error(typeof e.detail === "string" ? e.detail : `HTTP ${resp.status}`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, i).trim();
        buf = buf.slice(i + 1);
        if (line) onEvent(JSON.parse(line));
      }
    }
  }

  function stickToEnd() {
    ["main-log", "chat-log"].forEach(id => {
      const el = document.getElementById(id);
      if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
    });
  }
  // Streamed text goes straight into the reply bubble; only its first piece needs a render.
  function paintReply() {
    const t = document.querySelector("#reply-text .reply-t");
    if (!t) {
      renderWhenIdle();
      return;
    }
    t.innerHTML = formatText(state.reply.text);
    stickToEnd();
  }

  function onAgentEvent(conv, ev) {
    if (ev.type === "message") {
      if (ev.message.role === "user") {
        const i = conv.messages.findIndex(m => m.pending);
        if (i >= 0) conv.messages.splice(i, 1, ev.message);
        else conv.messages.push(ev.message);
      } else {
        conv.messages.push(ev.message);
        state.reply = { convId: conv.id, text: "", status: "" };
      }
      state.chatToEnd = true;
      renderWhenIdle();
    } else if (ev.type === "delta") {
      if (!state.reply) state.reply = { convId: conv.id, text: "", status: "" };
      const fresh = !state.reply.text;
      state.reply.text += ev.text;
      if (fresh) {
        state.chatToEnd = true;
        renderWhenIdle();
      } else {
        paintReply();
      }
    } else if (ev.type === "status") {
      state.reply = { convId: conv.id, text: "", status: ev.text };
      state.chatToEnd = true;
      renderWhenIdle();
    } else if (ev.type === "error") {
      conv.messages.push({ id: `err-${Date.now()}`, role: "agent", text: ev.message, error: true });
      state.chatToEnd = true;
      renderWhenIdle();
    }
  }

  async function sendToAgent(raw) {
    if (state.sending) return;
    if (state.files.some(f => f.status === "reading")) {
      toast("文件正在解析，请稍候");
      return;
    }
    const picks = [...state.picks];
    const typed = String(raw || "").trim();
    const text = [picks.join("、"), typed].filter(Boolean).join("，");
    const ready = state.files.filter(f => f.status === "ready");
    if (!text && !ready.length) return;
    state.sending = true; // before anything is awaited, so a held Enter or a double click sends once
    try {
      if (!state.conv) {
        const created = await api("POST", "/api/chat/conversations");
        state.conv = { id: created.id, kind: "chat", title: null, messages: [] };
      }
    } catch (err) {
      state.sending = false;
      toast(err.message || "发送失败，请稍后重试");
      return;
    }
    const conv = state.conv;
    if (!conv.title && conv.kind === "chat") conv.title = (text || ready[0].name).slice(0, 24);
    conv.messages.push({ id: `pending-${Date.now()}`, role: "user", text, pending: true, files: ready.map(f => ({ name: f.name })) });
    state.picks.clear();
    state.drafts["chat-input"] = "";
    state.files = [];
    state.reply = { convId: conv.id, text: "", status: "" };
    state.chatToEnd = true;
    render();
    const jobId = state.askJob;
    state.askJob = null;
    try {
      await streamPost("/api/chat/send", { conversation_id: conv.id, text, file_ids: ready.map(f => f.id), job_id: jobId || null },
        ev => onAgentEvent(conv, ev));
    } catch (err) {
      const unsent = conv.messages.some(m => m.pending);
      conv.messages = conv.messages.filter(m => !m.pending);
      if (unsent && !state.drafts["chat-input"]) state.drafts["chat-input"] = typed; // keep what you wrote
      toast(err.message || "发送失败，请稍后重试");
    } finally {
      state.sending = false;
      state.reply = null;
      state.chatToEnd = true;
      render();
      if (conv.kind === "chat") loadConversations();
    }
  }

  // The first upload in a visit asks you to take personal details out first, and says what is masked anyway.
  let privacyAgreed = false;
  try { privacyAgreed = sessionStorage.getItem("privacy-ok") === "1"; } catch (e) { privacyAgreed = false; }
  function askBeforeUpload(files) {
    if (privacyAgreed) {
      if (files) uploadFiles(files);
      else filePick?.click();
      return;
    }
    state.privacy = { files: files || null };
    state.enter = "privacy";
    render();
  }
  function agreePrivacy() {
    const files = state.privacy && state.privacy.files;
    privacyAgreed = true;
    try { sessionStorage.setItem("privacy-ok", "1"); } catch (e) { /* storage off: it asks again next visit */ }
    state.privacy = null;
    render();
    if (files) uploadFiles(files);
    else filePick?.click(); // still inside the click, so the browser lets the picker open
  }
  function renderPrivacyDialog() {
    if (!state.privacy) return "";
    const enter = state.enter === "privacy" ? "is-entering" : "";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="privacy-cancel">
        <div class="dialog dialog-privacy ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="privacy-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("shieldCheck", 20)}</span>
            <div><h2 id="privacy-title">上传前请隐去个人信息</h2><p>建议您先行删除姓名、电话、邮箱、住址及证件号码</p></div>
          </div>
          <div class="pv-sample" aria-hidden="true">
            <div class="pv-line"><i class="pv-mask is-lg">姓名</i></div>
            <div class="pv-line"><i class="pv-mask">电话</i><i class="pv-mask">邮箱</i><i class="pv-mask is-wide">住址</i></div>
            <div class="pv-line pv-keep"><span>工作经历</span><span>技能</span><span>学历</span></div>
          </div>
          <p class="dialog-note">${icon("check", 15, "", 2.6)}<span>遗漏的信息将自动脱敏后再解析，照片将被移除，原文件不予保存</span></p>
          <div class="dialog-foot">
            <button class="pill pill-ghost" data-action="privacy-cancel">取消</button>
            <button class="pill pill-dark" data-action="privacy-ok">${state.privacy.files ? "确认并上传" : "确认并选择文件"}</button>
          </div>
        </div>
      </div>`;
  }

  async function uploadFiles(list) {
    const opening = onWelcome();
    for (const file of list) {
      if (state.files.length >= 3) {
        toast("单次最多上传 3 个文件");
        break;
      }
      const ext = (file.name.split(".").pop() || "").toLowerCase();
      if (!FILE_TYPES.includes(ext)) {
        toast("仅支持 PDF、Word、Markdown、TXT 及图片格式");
        continue;
      }
      if (file.size > MAX_FILE_MB * 1024 * 1024) {
        toast(`文件大小不能超过 ${MAX_FILE_MB} MB`);
        continue;
      }
      const entry = { name: file.name, status: "reading" };
      state.files.push(entry);
      render();
      try {
        const resp = await fetch(`/api/chat/upload?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file });
        if (resp.status === 401) {
          location.href = "/login";
          return;
        }
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(typeof data.detail === "string" ? data.detail : "无法解析该文件");
        Object.assign(entry, { id: data.id, chars: data.chars, masked: data.masked || 0, maskedKinds: data.maskedKinds || {}, status: "ready" });
      } catch (err) {
        state.files = state.files.filter(f => f !== entry);
        toast(err.message || "无法解析该文件");
      }
      render();
    }
    // On the opening page the résumé is the first answer: it goes off once it has been read.
    if (opening && onWelcome() && state.files.length && state.files.every(f => f.status === "ready")) sendToAgent("");
  }

  function loadConversations() {
    if (!CHAT_APP) return Promise.resolve();
    return api("GET", "/api/chat/conversations").then(list => {
      if (Array.isArray(list)) {
        state.convs = list;
        if (state.chatOpen && state.histOpen) renderWhenIdle();
      }
    }).catch(() => {});
  }
  function openConversation(id) {
    api("GET", `/api/chat/conversations/${id}`).then(c => {
      state.conv = c;
      state.histOpen = false;
      state.picks.clear();
      state.chatToEnd = true;
      render();
    }).catch(err => toast(err.message));
  }
  function startInterview(again) {
    api("POST", "/api/interview/start", { again: !!again }).then(c => {
      state.conv = c;
      state.view = "interview";
      state.ivTalk = false;
      state.enter = "welcome";
      state.drawerJobId = null;
      state.sheet = null;
      state.chatOpen = false;
      state.picks.clear();
      state.chatToEnd = true;
      render();
    }).catch(err => toast(err.message));
  }
  function confirmInterview() {
    const last = state.conv && [...state.conv.messages].reverse().find(m => m.draft);
    const picked = ((last && last.draft.recommended) || []).filter(c => !state.draftDropped.has(c));
    api("POST", "/api/interview/confirm", { picked }).then(() => {
      toast("设置完成，正在为您匹配岗位");
      setTimeout(() => location.replace("/"), 700);
    }).catch(err => toast(err.message));
  }

  // Your settings and 求职画像 after a change the agent made; the board re-folds with them.
  function reloadMe() {
    return api("GET", "/api/me").then(me => {
      if (!me) return;
      if (Array.isArray(me.following)) state.following = me.following;
      if (Array.isArray(me.bloggers)) state.bloggers = me.bloggers;
      setSettings({ ...cloneSettings(me.settings), following: state.following.map(f => f.name) });
      Object.assign(PROFILE, me.profile, { onboarded: me.onboarded });
      if (USER && typeof me.tourSeen === "boolean") USER.tourSeen = me.tourSeen;
      state.scoring = me.scoring;
    });
  }
  function reloadJobs() {
    return api("GET", "/api/jobs").then(list => { if (Array.isArray(list)) state.jobs = list; });
  }
  let mePoll = null;
  function pollScoring() {
    clearTimeout(mePoll);
    const wasRunning = !!(state.scoring && state.scoring.running);
    api("GET", "/api/me").then(me => {
      if (!me) return;
      state.scoring = me.scoring;
      const running = !!(me.scoring && me.scoring.running);
      const tick = (state.scoringTicks = (state.scoringTicks || 0) + 1);
      // While scoring runs, show what's done every half minute; when it ends, reload once more.
      if ((running && tick % 6 === 0) || (wasRunning && !running)) {
        reloadJobs().then(() => renderWhenIdle());
      } else {
        renderWhenIdle();
      }
      if (running) mePoll = setTimeout(pollScoring, 5000);
    }).catch(() => {});
  }

  function decideServerProposal(mid, decision) {
    const m = state.conv && state.conv.messages.find(x => String(x.id) === String(mid));
    if (!m || !m.proposal || m.proposal.status) return;
    api("POST", `/api/chat/messages/${mid}/${decision}`).then(res => {
      m.proposal.status = decision === "apply" ? "applied" : "dismissed";
      if (decision !== "apply") {
        render();
        return null;
      }
      refreshHides();
      return Promise.all([reloadMe(), reloadJobs()]).then(() => {
        relayout();
        toast(res && res.resume ? "简历已更新，正在重新评分" : res && res.rescore ? "已保存，正在进行匹配评分" : "已保存，看板已同步更新");
        if (res && res.rescore) setTimeout(pollScoring, 1500);
      });
    }).catch(err => toast(err.message));
  }

  /* ---------- 偏好 ---------- */
  function renderSuggestion(s, k) {
    return `
      <div class="sugg" style="--k:${k}">
        <div class="sugg-main"><b>${esc(s.title)}</b><span>${icon(s.kind === "note" ? "message" : "eyeOff", 12)}${esc(s.from)}</span></div>
        <div class="sugg-actions">
          <button class="pill pill-ghost pill-sm" data-action="ignore-pref" data-id="${s.id}">忽略</button>
          <button class="pill pill-dark pill-sm" data-action="accept-pref" data-id="${s.id}">采纳</button>
        </div>
      </div>`;
  }

  // Settings controls. All edits go to state.settingsDraft; nothing changes on the board until 保存.
  // Directions, company types and regions are your own lists: tap a chip to change it, × to take it out, type to add.
  function weightChip(field, key, v) {
    const open = state.weightMenu && state.weightMenu.field === field && state.weightMenu.key === key;
    const menu = open ? `
      <div class="wmenu" role="menu" aria-label="${esc(key)} 偏好">
        ${[3, 2, 1, 0].map(w => `
          <button type="button" class="wmenu-opt w${w} ${v === w ? "is-cur" : ""}" role="menuitemradio" aria-checked="${v === w}" data-action="pick-weight" data-field="${field}" data-key="${esc(key)}" data-val="${w}">
            <span class="wdots" aria-hidden="true"><i></i><i></i><i></i></span>
            <span class="wmenu-label">${WEIGHTS[w]}</span>
            <span class="wmenu-hint">${WEIGHT_HINTS[w]}</span>
            <span class="wmenu-check" aria-hidden="true">${v === w ? icon("check", 13, "", 2.8) : ""}</span>
          </button>`).join("")}
      </div>` : "";
    return `<span class="wchip w${v} ${open ? "is-menu-open" : ""}"><button type="button" class="chip-main" data-action="set-weight" data-field="${field}" data-key="${esc(key)}" title="${WEIGHTS[v]} · 点击选择偏好" aria-label="${esc(key)}：${WEIGHTS[v]}" aria-haspopup="menu" aria-expanded="${!!open}">${esc(key)}<span class="wdots" aria-hidden="true"><i></i><i></i><i></i></span></button>${removeX(field, key)}${menu}</span>`;
  }
  function toggleChip(field, key, on) {
    return `<span class="tchip ${on ? "is-on" : ""}"><button class="chip-main" data-action="set-flag" data-field="${field}" data-key="${esc(key)}" aria-pressed="${on}" title="${on ? "已纳入 · 点击排除" : "已排除 · 点击纳入"}">${on ? icon("check", 13, "", 2.8) : ""}${esc(key)}</button>${removeX(field, key)}</span>`;
  }
  function removeX(field, key) {
    return `<button class="chip-x" data-action="remove-own" data-field="${field}" data-key="${esc(key)}" title="移除" aria-label="移除 ${esc(key)}">${icon("x", 10, "", 3)}</button>`;
  }
  // Interleave countries with their cities even if given a country-first list.
  const PLACE_ITEMS = (() => {
    const isC = p => p.isCountry ?? (p.label === p.country);
    const countries = PLACES.filter(isC);
    const cities = PLACES.filter(p => !isC(p));
    if (!countries.length) return PLACES;
    const byCountry = new Map();
    cities.forEach(c => {
      if (!byCountry.has(c.country)) byCountry.set(c.country, []);
      byCountry.get(c.country).push(c);
    });
    const out = [];
    const seen = new Set();
    countries.forEach(co => {
      out.push({ ...co, isCountry: true });
      seen.add(co.label);
      (byCountry.get(co.label) || []).forEach(c => {
        out.push({ ...c, isCountry: false });
        seen.add(c.label);
      });
    });
    PLACES.forEach(p => { if (!seen.has(p.label)) out.push({ ...p, isCountry: isC(p) }); });
    return out;
  })();
  function filteredPlaces(query) {
    const q = String(query || "").trim().toLowerCase();
    if (!q) return PLACE_ITEMS;
    return PLACE_ITEMS.filter(p =>
      p.label.toLowerCase().includes(q)
      || (p.en || "").toLowerCase().includes(q)
      || (p.country || "").toLowerCase().includes(q)
    );
  }
  function placeMenuHtml(query, s) {
    const selected = (s && s.cities) || {};
    const list = filteredPlaces(query);
    if (!list.length) return `<div class="place-empty">未找到匹配的城市或国家</div>`;
    const searching = !!String(query || "").trim();
    return list.map(p => {
      const added = p.label in selected;
      const meta = p.isCountry ? "国家/地区" : p.country;
      return `<button type="button" class="place-opt ${p.isCountry ? "is-country" : "is-city"} ${searching ? "is-flat" : ""} ${added ? "is-added" : ""}" data-action="pick-place" data-val="${esc(p.label)}" role="option" aria-selected="${added}"><span class="place-name">${esc(p.label)}</span><span class="place-meta">${added ? "已添加 · " : ""}${esc(meta)}</span></button>`;
    }).join("");
  }
  function syncPlaceMenu() {
    const wrap = document.querySelector(".place-wrap");
    if (!wrap) return;
    const input = document.getElementById("own-cities");
    const caret = wrap.querySelector(".place-caret .ic");
    if (input) input.setAttribute("aria-expanded", String(!!state.placeOpen));
    if (caret) caret.classList.toggle("is-open", !!state.placeOpen);
    let menu = document.getElementById("place-menu");
    if (!state.placeOpen) {
      if (menu) menu.remove();
      return;
    }
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "place-menu";
      menu.id = "place-menu";
      menu.setAttribute("role", "listbox");
      wrap.appendChild(menu);
    }
    menu.innerHTML = placeMenuHtml(state.placeQuery, state.settingsDraft || state.settings);
  }
  function ownInput(field, placeholder) {
    if (field === "cities" && PLACE_ITEMS.length) {
      const open = state.placeOpen;
      const q = state.placeQuery || "";
      return `
        <span class="place-wrap">
          <input class="tag-input place-input" id="own-cities" data-own-field="cities" value="${esc(q)}" placeholder="${placeholder}" autocomplete="off" aria-label="${placeholder}" role="combobox" aria-autocomplete="list" aria-expanded="${open}" aria-controls="place-menu" />
          <button type="button" class="place-caret" data-action="toggle-place" tabindex="-1" aria-label="展开城市和国家列表">${icon("chevronDown", 13, open ? "is-open" : "", 2.4)}</button>
          ${open ? `<div class="place-menu" id="place-menu" role="listbox">${placeMenuHtml(q, state.settingsDraft || state.settings)}</div>` : ""}
        </span>`;
    }
    return `<input class="tag-input" id="own-${field}" data-own-field="${field}" placeholder="${placeholder}" autocomplete="off" aria-label="${placeholder}" />`;
  }
  function ownRow(field, s, placeholder) {
    const entries = Object.entries(s[field] || {});
    if (field !== "cities") entries.sort((a, b) => Number(b[1]) - Number(a[1]));
    const chips = entries.map(([k, v]) => (field === "cities" ? toggleChip(field, k, v) : weightChip(field, k, v))).join("");
    return chips + (entries.length < OWN_MAX[field] ? ownInput(field, placeholder) : "");
  }
  // 关注的公司: the board looks for each one's careers page and reads it; the dot says how that went. The first account's
  // are kept in its Feishu list, not here.
  function followCtrl(names) {
    const listed = USER ? USER.feishuList : null;
    const info = name => state.following.find(f => f.name.toLowerCase() === name.toLowerCase());
    return `
      <div class="tags">
        ${names.map(n => {
          const f = info(n);
          const tip = f ? `${f.statusText}${f.note ? ` · ${f.note}` : ""}` : "保存后将检索其招聘页面";
          return `<span class="tag follow-tag" title="${esc(tip)}"><i class="fdot is-${f ? f.status : "new"}" aria-hidden="true"></i>${esc(n)}<button data-action="remove-own" data-field="following" data-key="${esc(n)}" aria-label="取消关注 ${esc(n)}">${icon("x", 12, "", 2.6)}</button></span>`;
        }).join("")}
        ${names.length < OWN_MAX.following ? ownInput("following", "添加公司") : ""}
        ${listed == null ? "" : `<span class="set-hint">飞书名单共 ${listed} 家，可在飞书中增删</span>`}
      </div>`;
  }
  function choiceCtrl(key, field, opts, value) {
    return `
      <div class="seg seg-sm" data-indicator="${key}" role="group">
        <span class="indicator" aria-hidden="true"></span>
        ${opts.map(([v, label]) => `<button class="${value === v ? "is-on" : ""}" data-action="set-choice" data-field="${field}" data-val="${v}" aria-pressed="${value === v}">${label}</button>`).join("")}
      </div>`;
  }
  // A whole settings row that flips a switch: label on the left, switch on the right.
  function switchRow(field, key, on, label) {
    return `<button class="set-row set-switch" role="switch" aria-checked="${on}" data-action="set-switch" data-field="${field}" ${key ? `data-key="${esc(key)}"` : ""}><span class="set-label">${esc(label)}</span><span class="switch ${on ? "is-on" : ""}" aria-hidden="true"></span></button>`;
  }
  function tagsCtrl(field, list, placeholder) {
    return `
      <div class="tags">
        ${list.map(t => `<span class="tag">${esc(t)}<button data-action="remove-tag" data-field="${field}" data-val="${esc(t)}" aria-label="删除 ${esc(t)}">${icon("x", 12, "", 2.6)}</button></span>`).join("")}
        <input class="tag-input" id="tag-${field}" data-tag-field="${field}" placeholder="${placeholder}" autocomplete="off" aria-label="${placeholder}" />
      </div>`;
  }
  // Slider position 0–100 maps piecewise-linearly around currentSalary at the midpoint (50):
  //   0 -> 50% of current (-50%), 50 -> 100% of current (0%), 100 -> 200% of current (+100%).
  function salaryRatioFromPos(pos) {
    const p = Math.max(0, Math.min(100, Number(pos) || 0));
    return p <= 50 ? 0.5 + p / 100 : p / 50;
  }
  function salaryPosFromFloor(cur, floor) {
    if (!(cur > 0) || !(floor > 0)) return 0;
    const ratio = floor / cur;
    if (ratio <= 0.5) return 0;
    if (ratio >= 2) return 100;
    return Math.round(ratio <= 1 ? (ratio - 0.5) * 100 : ratio * 50);
  }
  function salaryDeltaText(cur, floor) {
    const delta = Math.round((floor / cur - 1) * 100);
    return delta > 0 ? `+${delta}%` : `${delta}%`;
  }
  function salaryScaleMarks(cur, u) {
    return cur > 0
      ? [`-50%（${moneyShort(cur * 0.5, u)}）`, `0%（${moneyShort(cur, u)}）`, `+100%（${moneyShort(cur * 2, u)}）`]
      : ["-50%", "0%", "+100%"];
  }
  function salaryReadout(cur, floor, u) {
    if (cur > 0) {
      if (!(floor > 0)) return "最低接受：不限（未公开薪资予以保留）";
      return `最低接受 ${floor.toLocaleString("en-US")} ${esc(u.label)}（涨幅 ${salaryDeltaText(cur, floor)}）<button type="button" class="link-btn" data-action="clear-salary-floor">设为不限</button>`;
    }
    return floor > 0 ? `当前最低接受 ${floor.toLocaleString("en-US")} ${esc(u.label)}；填写当前薪资后可拖动滑块` : "填写当前薪资后可拖动滑块（涨幅 -50% 至 +100%）";
  }
  function salaryCtrl(s) {
    const u = unitOf(s);
    const cur = Math.max(0, Number(s.currentSalary) || 0);
    const floor = Math.max(0, Number(s.salaryFloor) || 0);
    const pct = salaryPosFromFloor(cur, floor);
    const marks = salaryScaleMarks(cur, u);
    const unitPick = UNITS.length > 1 ? `
      <span class="unit-pick">
        <select data-select="salaryUnit" aria-label="薪资单位">${UNITS.map(x => `<option value="${x.key}" ${x.key === u.key ? "selected" : ""}>${esc(x.label)}</option>`).join("")}</select>
        ${icon("chevronDown", 12, "", 2.4)}
      </span>` : `<span class="unit-pick">${esc(u.label)}</span>`;
    return `
      <div class="range">
        <div class="range-top"><span class="range-val">当前薪资 <input type="number" class="salary-num" id="set-current-salary" min="0" step="any" inputmode="decimal" value="${cur ? cur : ""}" placeholder="未填写" aria-label="当前薪资，${esc(u.label)}" />${unitPick}</span><span id="set-salary-readout">${salaryReadout(cur, floor, u)}</span></div>
        <input type="range" id="set-salary" min="0" max="100" step="1" value="${pct}" ${cur > 0 ? "" : "disabled"} style="--pct:${pct}%" aria-label="最低接受薪资（相对当前薪资涨幅 -50% 至 +100%，中点为当前薪资）" />
        <div class="range-scale range-scale-mid" id="set-salary-scale">${marks.map(m => `<span>${m}</span>`).join("")}</div>
      </div>`;
  }
  function wlbCtrl(s) {
    const v = wlbScoreOf(s.wlbMin);
    return `
      <div class="range">
        <div class="range-top"><b id="set-wlb-val">${esc(wlbLabel(v))}</b><span>暂无数据的岗位将予以保留</span></div>
        <input type="range" id="set-wlb" min="0" max="100" step="1" value="${v}" style="--pct:${v}%" aria-label="自由度最低分（0–100）" />
        <div class="range-scale range-scale-at">
          <span class="is-start" style="--at:0">0 不限</span>
          <span style="--at:0.6">60<em class="range-tag"> 中等</em></span>
          <span style="--at:0.75">75<em class="range-tag"> 良好</em></span>
          <span class="is-end" style="--at:1">100</span>
        </div>
      </div>`;
  }
  function homeCtrl(home) {
    const list = COUNTRIES.includes(home) ? COUNTRIES : [home, ...COUNTRIES];
    return `
      <span class="select-wrap select-inline">
        <select class="field select" data-select="homeCountry" aria-label="您目前所在的国家或地区">${list.map(c => `<option value="${esc(c)}" ${c === home ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
        ${icon("chevronDown", 15, "select-caret", 2.2)}
      </span>`;
  }
  function setRow(label, ctrl) {
    return `<div class="set-row"><div class="set-label">${label}</div><div class="set-ctrl">${ctrl}</div></div>`;
  }
  function setGroup(title, rows, extra = "") {
    return `
      <section class="set-sec">
        <div class="sec-head"><h3 class="sec-title">${title}</h3>${extra}</div>
        <div class="set-group">${rows.join("")}</div>
      </section>`;
  }

  function setFootInner(draft) {
    const changes = describeChanges(state.settings, draft);
    if (!changes.length) return "";
    const { fold, restore } = prefDiff(state.settings, draft);
    let effect = "";
    if (fold && restore) effect = `，预计新增折叠 ${fold} 个、恢复 ${restore} 个岗位`;
    else if (fold) effect = `，预计新增折叠 ${fold} 个岗位`;
    else if (restore) effect = `，预计恢复 ${restore} 个岗位`;
    else if (weightNudgeOnly(state.settings, draft)) effect = "，当前折叠数不变（权重变更于下次评分生效）";
    else effect = "，当前折叠数不变";
    return `
      <div class="set-foot-text"><b>已修改 ${changes.length} 项</b>${effect}</div>
      <button class="pill pill-ghost pill-sm" data-action="reset-settings">撤销</button>
      <button class="pill pill-dark pill-sm" data-action="save-settings">${icon("check", 14, "", 2.6)}保存</button>`;
  }
  // The salary slider repaints only the footer so dragging stays smooth.
  function paintSetFoot() {
    const foot = document.getElementById("set-foot");
    if (!foot || !state.settingsDraft) return;
    const dirty = describeChanges(state.settings, state.settingsDraft).length > 0;
    foot.innerHTML = setFootInner(state.settingsDraft);
    foot.classList.toggle("is-entering", dirty && !state.footShown);
    foot.classList.toggle("is-on", dirty);
    state.footShown = dirty;
  }

  const SET_GROUPS = [["want", "求职意向"], ["hidden", "隐藏记录"], ["account", "账号"], ["feedback", "意见与建议"]];
  function renderSettings() {
    const s = state.settingsDraft || (state.settingsDraft = cloneSettings(state.settings));
    const pending = state.prefSuggestions;
    const dirty = describeChanges(state.settings, s).length > 0;
    const footEnter = dirty && !state.footShown;
    state.footShown = dirty;
    const legend = `<span class="wlegend" aria-hidden="true">${[3, 2, 1, 0].map(w => `<span class="w${w}"><span class="wdots"><i></i><i></i><i></i></span>${WEIGHTS[w]}</span>`).join("")}</span>`;
    const part = (id, html) => (html ? `<div class="set-part" id="set-${id}">${html}</div>` : "");
    const parts = {
      want: setGroup("求职意向", [
        setRow("方向", ownRow("directions", s, "添加方向")),
        setRow("公司类型", ownRow("companyTypes", s, "添加类型")),
        setRow("地区", ownRow("cities", s, "添加城市或国家")),
        setRow("薪资", salaryCtrl(s)),
        setRow("自由度", wlbCtrl(s)),
        switchRow("needVisa", "", s.needVisa, "是否提供工签"),
        setRow("关键词屏蔽", tagsCtrl("blocked", s.blocked, "添加关键词或公司")),
        switchRow("agencyFilter", "", s.agencyFilter, "过滤第三方猎头与中介")
      ], legend),
      hidden: renderHides(),
      account: renderAccountGroup(),
      feedback: renderFeedbackGroup()
    };
    return `
      <main class="page set-page ${state.animPage ? "anim-page" : ""}">
        <header class="hello reveal" style="--i:0"><h1 class="hello-title">设置</h1></header>
        <nav class="set-nav reveal" style="--i:1" aria-label="设置分类">
          ${SET_GROUPS.filter(([id]) => parts[id]).map(([id, label]) => `<button data-action="set-jump" data-val="${id}">${label}</button>`).join("")}
        </nav>
        <div class="set-main reveal" style="--i:2">
          ${pending.length ? setGroup(`建议 · ${pending.length}`, pending.map(renderSuggestion)) : ""}
          ${SET_GROUPS.map(([id]) => part(id, parts[id])).join("")}
          <div class="set-foot ${dirty ? "is-on" : ""} ${footEnter ? "is-entering" : ""}" id="set-foot">${dirty ? setFootInner(s) : ""}</div>
        </div>
      </main>`;
  }

  /* ---------- 添加岗位 ---------- */
  const SOURCE_DETECT = ["BOSS 直聘", "脉脉", "X", "LinkedIn", "小红书", "一亩三分地", "官网"];
  function detectSource(url) {
    const u = String(url || "").trim().toLowerCase();
    if (!u) return null;
    if (u.includes("zhipin.com")) return "BOSS 直聘";
    if (u.includes("maimai.cn")) return "脉脉";
    if (/(^|\/\/|\.)(x|twitter)\.com/.test(u)) return "X";
    if (u.includes("linkedin.com")) return "LinkedIn";
    if (u.includes("xiaohongshu.com") || u.includes("xhslink.com")) return "小红书";
    if (u.includes("1point3acres.com")) return "一亩三分地";
    return "官网";
  }
  function draftValue(id) { return esc(state.drafts[id] || ""); }

  function renderAddDialog() {
    if (!state.addOpen) return "";
    const enter = state.enter === "add" ? "is-entering" : "";
    const src = detectSource(state.drafts["manual-url"]);
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="close-add">
        <div class="dialog dialog-add ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="add-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("plus", 20, "", 2.4)}</span>
            <div><h2 id="add-title">添加岗位</h2><p>粘贴岗位页面内容，系统将自动识别公司、岗位与城市</p></div>
            <button class="icon-btn icon-btn-lg" data-action="close-add" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="form">
            <label class="field-icon">${icon("link", 16)}<input class="field" id="manual-url" data-draft value="${draftValue("manual-url")}" placeholder="请粘贴岗位链接" autocomplete="off" aria-label="岗位链接" /></label>
            <div class="det-chips" aria-label="识别到的来源">${SOURCE_DETECT.map(s => `<span class="det-chip ${src === s ? "is-on" : ""}" data-source-chip="${s}">${s}</span>`).join("")}</div>
            <div class="form-2">
              <label class="form-row"><span>公司</span><input class="field" id="manual-company" data-draft value="${draftValue("manual-company")}" placeholder="留空则自动识别" autocomplete="off" /></label>
              <label class="form-row"><span>岗位</span><input class="field" id="manual-title" data-draft value="${draftValue("manual-title")}" placeholder="留空则自动识别" autocomplete="off" /></label>
            </div>
            <label class="form-row">
              <span>城市</span>
              <span class="select-wrap">
                <select class="field select" data-select="manualCity" aria-label="城市">
                  <option value="">自动识别</option>
                  ${myRegions().map(c => `<option value="${esc(c)}" ${state.manualCity === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
                </select>
                ${icon("chevronDown", 15, "select-caret", 2.2)}
              </span>
            </label>
            <label class="form-row"><span>岗位内容</span><textarea class="field" id="manual-jd" data-draft rows="5" placeholder="请在岗位页面全选并复制内容，粘贴至此处">${draftValue("manual-jd")}</textarea></label>
          </div>
          <div class="dialog-foot">
            <button class="pill pill-light" data-action="close-add">取消</button>
            <button class="pill pill-dark" data-action="submit-manual">评分并加入看板</button>
          </div>
        </div>
      </div>`;
  }

  /* ---------- Feishu dialog ---------- */
  function renderFeishu() {
    if (!state.feishuIds) return "";
    const items = state.feishuIds.map(id => state.jobs.find(j => j.id === id)).filter(Boolean);
    const fresh = items.filter(j => !state.pushed.has(j.id));
    const enter = state.enter === "dialog" ? "is-entering" : "";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="close-feishu">
        <div class="dialog ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="feishu-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("send", 20, "", 2.2)}</span>
            <div><h2 id="feishu-title">推送至飞书</h2><p>${API ? "写入您的求职多维表格" : "多维表格「求职投递进度」"}</p></div>
            <button class="icon-btn icon-btn-lg" data-action="close-feishu" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="dialog-list">
            ${items.map(j => {
              const s = scoreOf(j).total;
              return `
                <div class="dialog-item">
                  <div class="dialog-item-main"><b>${esc(j.title)}</b><span>${esc(shortName(j))} · ${esc(j.city)}</span></div>
                  ${state.pushed.has(j.id) ? `<span class="chip">已收录</span>` : `<span class="score">${s}</span>`}
                </div>`;
            }).join("")}
          </div>
          <div class="dialog-note">${icon("shieldCheck", 16)}<span>仅新增尚未收录的岗位，不影响您手动维护的「当前状态」列</span></div>
          <div class="dialog-foot">
            <button class="pill pill-light" data-action="close-feishu">取消</button>
            <button class="pill pill-dark" data-action="confirm-feishu" ${fresh.length ? "" : "disabled"}>${fresh.length ? `写入 ${fresh.length} 条` : "均已收录"}</button>
          </div>
        </div>
      </div>`;
  }

  /* ---------- Chat with the agent ---------- */
  // PROTOTYPE: replies come from a few keyword rules below, not a model. Changes it proposes still need your confirmation.
  let chatSeq = 0;
  let composing = false; // an IME is mid-word: async replies wait so the pinyin isn't cut off
  let renderPending = false;

  function pushChat(m) {
    state.chat.push({ id: `m${++chatSeq}`, isNew: true, ...m });
    state.chatToEnd = true;
  }

  function seedChat() {
    const curated = curatedJobs();
    const main = curated.filter(isPick).length;
    const spot = spotlightJob();
    state.chat = [];
    if (!API) {
      pushChat({ role: "day", text: "12-14" });
      pushChat({ role: "user", text: "请不再推荐第三方猎头在 X 上发布的招聘信息" });
      pushChat({ role: "agent", text: "已记录。X 直招将仅采纳团队成员及公司招聘专员发布的信息。" });
      pushChat({ role: "memo", text: "已保存至求职偏好" });
      pushChat({ role: "day", text: "今日" });
    }
    pushChat(spot ? {
      role: "agent",
      text: `您好，今日为您推荐 ${curated.length} 个岗位，其中 ${main} 个精选，建议优先查看 ${shortName(spot)}。\n如需调整，请直接告知。`,
      links: [[`查看 ${shortName(spot)}`, "open-drawer", spot.id]]
    } : {
      role: "agent",
      text: "今日暂无符合您偏好的岗位。您可以在设置中放宽条件，或告知希望增加的信息来源。"
    });
    state.chat.forEach(m => { m.isNew = false; });
    state.chatToEnd = false;
  }

  function quickPrompts() {
    const manus = API ? spotlightJob() : state.jobs.find(j => j.id === "job-6");
    const mailTo = API ? manus : { companyShort: "Sea AI Lab" };
    return [
      manus ? `请说明「${shortName(manus)}」岗位的评分依据` : "",
      "请不再推荐 0–20 人规模的团队",
      "请在 X 上增加检索 RLVR",
      mailTo ? `请为我撰写一封致 ${shortName(mailTo)} 负责人的邮件` : ""
    ].filter(Boolean);
  }

  const NAME_STOP = new Set(["ai", "lab", "labs", "cloud", "hq", "apac", "singapore", "research", "asia", "the"]);
  const NAME_EXTRA = API ? {} : { "微软": "job-4", "kimi": "job-3", "sail": "job-1" };
  function findJob(text) {
    const t = text.toLowerCase();
    const hit = name => (/^[a-z0-9 .\-]+$/.test(name)
      ? new RegExp(`(^|[^a-z0-9])${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^a-z0-9]|$)`).test(t)
      : t.includes(name));
    for (const [alias, id] of Object.entries(NAME_EXTRA)) {
      if (hit(alias)) return state.jobs.find(j => j.id === id) || null;
    }
    return state.jobs.find(j => {
      const names = [shortName(j), j.company, ...j.company.split(/[\s()（）/]+/)]
        .map(s => s.toLowerCase().trim())
        .filter(s => (s.length >= 3 && !NAME_STOP.has(s)) || /[一-鿿]{2,}/.test(s));
      return names.some(hit);
    }) || null;
  }

  function agentReply(text) {
    const t = text.toLowerCase();
    const job = findJob(text);
    if (job && /邮件|写封|写一封|email|私信|cold/.test(t)) return replyEmail(job);
    if (/抓|扒|爬|来源|招聘页|渠道|关键词|搜|订阅|网站|careers|rss|https?:\/\//.test(t)) return replyScraper(text, job);
    if (/以后|别推|不要|少推|多推|优先|不看|记住|只看|不考虑|别给我|不想/.test(t)) return replyPref(text);
    if (job) return replyExplain(job);
    if (/^(你好|hi|hello|在吗|早)/.test(t.trim())) return { text: "您好。您可以咨询岗位、调整求职偏好，或增加信息来源。" };
    return { text: "演示版本支持：说明评分依据、撰写联系邮件、调整求职偏好与信息来源。" };
  }

  function replyExplain(job) {
    const sc = scoreOf(job);
    const dims = DIMS.map(([k, label]) => [label, sc.dims[k]]).sort((a, b) => a[1] - b[1]);
    const [lo1, lo2] = dims;
    const top = dims[dims.length - 1];
    const prep = job.rewritesByResume[bestResumeId(job)]?.gaps?.[0];
    return {
      text: `${shortName(job)} 的匹配评分为 ${sc.total} 分。${top[0]}匹配度最高（${top[1]}），${lo1[0]}（${lo1[1]}）与${lo2[0]}（${lo2[1]}）相对偏低。\n\n${job.analysis.fitSummary}${prep ? `\n\n投递前建议准备：${prep}` : ""}`,
      links: [["查看完整分析", "open-drawer", job.id]]
    };
  }

  const EMAIL_POINTS = {
    "cn-posttrain": {
      en: ["built a GRPO/DPO post-training pipeline with synthetic reasoning data", "set up code-execution evals and kept multi-GPU runs stable"],
      zh: ["搭建 GRPO/DPO 后训练管线与推理数据合成流程", "构建代码评测基准，优化多卡训练稳定性"]
    },
    "en-harness": {
      en: ["built trace-driven harness iteration for coding agents", "designed sandboxed execution evals and tool-use post-training"],
      zh: ["推进 trace 驱动的 Agent Harness 迭代", "搭建沙箱执行评测与工具调用后训练流程"]
    }
  };
  function replyEmail(job) {
    const rid = bestResumeId(job);
    const p = EMAIL_POINTS[rid] || EMAIL_POINTS["cn-posttrain"];
    const first = authorParts(job).handle.replace("@", "").split("_")[0];
    const name = first.length >= 3 && !/dev|talent|hr|team|manus/.test(first) ? first[0].toUpperCase() + first.slice(1) : "";
    const email = job.city === "北京"
      ? `主题：应聘「${job.title}」\n\n您好，\n\n获悉${shortName(job)}正在招聘该岗位，我近期的工作与岗位要求较为契合：\n· ${p.zh[0]}\n· ${p.zh[1]}\n\n如您方便，希望能与您进行 20 分钟的沟通，简历请见附件。\n\n此致\n敬礼\n[您的姓名]`
      : `Subject: ${job.title}\n\nHi ${name || "there"},\n\nI saw ${job.directKind ? "your post" : "the opening"} for the ${job.title} role at ${shortName(job)}. Two things from my recent work that line up:\n· I ${p.en[0]}\n· I ${p.en[1]}\n\nWould you be open to a 20-minute chat? Resume attached.\n\nBest,\n[Your name]`;
    return { text: `邮件已撰写完成，内容依据您的${resumeShort(resumeById(rid))}选取了契合度最高的两点。发送前请修改署名。`, email };
  }

  function replyScraper(text, job) {
    const t = text.toLowerCase();
    const url = (text.match(/https?:\/\/[^\s，。]+/) || [])[0];
    const onX = /(^|[^a-z])x([^a-z]|$)|推特|twitter|帖/.test(t);
    const words = (text.match(/[A-Za-z][A-Za-z0-9+.\-]{1,}/g) || []).filter(w => !/^(x|twitter|https?|www|com)$/i.test(w) && !(url && url.includes(w)));
    if (onX && words.length) {
      const n = 7 + (words.join("").length % 6);
      return {
        text: `可以。X 将增加检索 ${words.join("、")}，仍仅采纳团队成员及公司招聘专员发布的信息。`,
        proposal: {
          kind: "scraper",
          title: `X 增加检索 ${words.join(" / ")}`,
          changes: [["X 检索关键词", "", words.join("、")]],
          check: `近 7 天检索预览：新增 ${n} 条，其中 ${n - 3} 条由团队成员发布，已过滤 3 条猎头信息`,
          doneText: "检索规则已更新，将于下次同步时生效"
        }
      };
    }
    let name = (text.match(/把\s*([^\s，。的]+)\s*的?(?:招聘页|官网|careers)/) || [])[1];
    if (url) {
      try { name = new URL(url).hostname.replace(/^www\./, "").split(".")[0]; } catch (e) { /* keep the name from the sentence */ }
    }
    if (name && !job) {
      const label = name.charAt(0).toUpperCase() + name.slice(1);
      return {
        text: `可以。系统将跟踪 ${label} 的招聘页面，并在页面改版时自动适配。`,
        proposal: {
          kind: "scraper",
          title: `跟踪 ${label} 的招聘页面`,
          changes: [["跟踪招聘页面", "", label], ...(url ? [["地址", "", url]] : [])],
          check: "检索预览：识别到 6 个岗位，名称、地点与职位描述完整",
          doneText: "已加入跟踪，将于下次同步时更新"
        }
      };
    }
    if (job) return { text: `${shortName(job)} 已在跟踪范围内，来源为${sourceLabel(job)}，${SYNC.syncedAgo}同步。`, links: [["查看该岗位", "open-drawer", job.id]] };
    const counts = {};
    state.jobs.forEach(j => { const k = SOURCE_KEY[j.sourceType]; if (k) counts[k] = (counts[k] || 0) + 1; });
    return {
      text: `当前岗位来源：${Object.entries(counts).map(([k, v]) => `${k} ${v} 个`).join("、")}。如需增加关键词或公司，请直接告知。`,
      links: [["来源设置", "open-prefs"]]
    };
  }

  const DIR_WORDS = [
    [/后训练|post-?training/, "后训练"],
    [/自进化|harness/, "自进化 Harness"],
    [/强化学习|rlvr|(^|[^a-z])rl([^a-z]|$)/, "强化学习"],
    [/评测|eval/, "模型评测"],
    [/推理|infra|serving/, "推理与平台"],
    [/安全|对齐|alignment|safety/, "安全与对齐"],
    [/算法/, "大模型算法"]
  ];
  // Turns a sentence into a settings change. The proposal shows plain before → after rows, no file names or YAML.
  function replyPref(text) {
    const t = text.toLowerCase();
    const cur = state.settings;
    const neg = /别|不要|不看|少推|不考虑|不想|排除/.test(t);
    const soft = /少推|少一点|降低|降权/.test(t);
    const regions = Object.keys(cur.cities);
    const cities = regions.filter(c => t.includes(c));
    const dirs = DIR_WORDS.filter(([re]) => re.test(t)).map(([, k]) => k);
    const optLabel = (opts, v) => (opts.find(o => o[0] === v) || [v, v])[1];
    const effect = {};
    let title;
    let changes;
    if (/0\s*[–\-~到至]\s*20|小团队|早期|初创|创业公司/.test(t)) {
      const v = neg ? (soft ? "downrank" : "hide") : "keep";
      effect.smallTeams = v;
      title = { hide: "不再推荐 0–20 人规模的团队", downrank: "降低 0–20 人规模团队的优先级", keep: "正常推荐 0–20 人规模的团队" }[v];
      changes = [["0–20 人团队", optLabel(SMALL_TEAM_OPTS, cur.smallTeams), optLabel(SMALL_TEAM_OPTS, v)]];
    } else if (cities.length) {
      const only = /只看|只要|只找/.test(t);
      const next = { ...cur.cities };
      regions.forEach(c => { if (only) next[c] = cities.includes(c); else if (cities.includes(c)) next[c] = !neg; });
      effect.cities = next;
      title = only ? `仅保留${cities.join("、")}的岗位` : neg ? `排除${cities.join("、")}的岗位` : `恢复推荐${cities.join("、")}的岗位`;
      changes = regions.filter(c => cur.cities[c] !== next[c]).map(c => [c, cur.cities[c] ? "纳入" : "排除", next[c] ? "纳入" : "排除"]);
    } else if (/签证|visa|(^|[^a-z])ep([^a-z]|$)/.test(t)) {
      effect.needVisa = !/不需要|不用/.test(t);
      title = effect.needVisa ? "需要提供工签" : "不限工签";
      changes = [["工签", cur.needVisa ? "需要" : "不需要", effect.needVisa ? "需要" : "不需要"]];
    } else if (/wlb|加班|996|卷|work.?life/.test(t)) {
      effect.wlbMin = /只看好|很好|必须好/.test(t) ? 75 : 60;
      title = effect.wlbMin >= 75 ? "自由度不低于 75 分" : "自由度不低于 60 分";
      changes = [["自由度", wlbLabel(cur.wlbMin), wlbLabel(effect.wlbMin)]];
    } else if (dirs.length) {
      const v = neg ? (soft ? 1 : 0) : 3;
      effect.directions = Object.fromEntries(dirs.map(d => [d, v]));
      title = `${dirs.join("、")}：${WEIGHTS[v]}`;
      changes = dirs.map(d => [d, WEIGHTS[cur.directions[d] ?? 2], WEIGHTS[v]]);
    } else if (/猎头|中介|外包/.test(t)) {
      const words = ["猎头", "中介", "外包"].filter(w => t.includes(w));
      effect.agencyFilter = true;
      effect.blockedAdd = words;
      title = `关键词屏蔽${words.join("、")}`;
      changes = [["关键词屏蔽", "", words.join("、")]];
    } else {
      const note = text.replace(/^(请|帮我)?(记住|以后)[，,：:\s]*/, "").trim() || text.trim();
      effect.notesAdd = [note];
      title = `备注：${note}`;
      changes = [["备注", "", note]];
    }
    const next = applyEffect(effect, cloneSettings(cur));
    const was = new Set(prefHidden(cur).map(j => j.id));
    const gone = prefHidden(next).filter(j => !was.has(j.id));
    const back = state.jobs.filter(j => was.has(j.id) && prefVisibleWith(j, next));
    const check = gone.length ? `将折叠 ${gone.length} 个岗位：${gone.map(j => shortName(j)).join("、")}`
      : back.length ? `将恢复 ${back.length} 个岗位：${back.map(j => shortName(j)).join("、")}`
      : "当前岗位不受影响，将于下次同步时生效";
    return { text: "请确认以下修改：", proposal: { kind: "pref", title, changes, check, effect } };
  }

  function renderProposal(m) {
    const p = m.proposal;
    const done = p.status === "applied"
      ? `<span class="prop-status">${icon("check", 14, "", 2.6)}${esc(p.doneText)}</span>`
      : p.status === "dismissed" ? `<span class="prop-status is-off">未修改</span>` : "";
    const rows = p.changes.length
      ? p.changes.map(([label, from, to]) => `
          <div class="prop-row">
            <span class="prop-key">${esc(label)}</span>
            ${from ? `<s>${esc(from)}</s>${icon("arrowRight", 12, "", 2.4)}` : `<span class="prop-plus">+</span>`}
            <b>${esc(to)}</b>
          </div>`).join("")
      : `<div class="prop-row"><b>与当前设置一致</b></div>`;
    return `
      <div class="prop ${p.status ? "is-done" : ""}">
        <div class="prop-head">${icon(p.kind === "pref" ? "sliders" : "search", 14)}<span>${p.kind === "pref" ? "求职偏好" : "检索规则"}</span>${p.status ? "" : `<span class="prop-tag">待确认</span>`}</div>
        <div class="prop-title">${esc(p.title)}</div>
        <div class="prop-rows">${rows}</div>
        <div class="prop-check">${icon("shieldCheck", 14)}<span>${esc(p.check)}</span></div>
        <div class="prop-actions">${done || `
          <button class="pill pill-ghost pill-sm" data-action="dismiss-proposal" data-id="${m.id}">取消</button>
          <button class="pill pill-dark pill-sm" data-action="apply-proposal" data-id="${m.id}">${icon("check", 14, "", 2.6)}确认修改</button>`}
        </div>
      </div>`;
  }

  function renderMsg(m) {
    const fresh = m.isNew ? "is-new" : "";
    if (m.role === "day") return `<div class="chat-day">${esc(m.text)}</div>`;
    if (m.role === "memo") return `<div class="memo ${fresh}">${icon("check", 13, "", 2.6)}${esc(m.text)}</div>`;
    if (m.role === "user") return `<div class="msg user ${fresh}"><div class="msg-bubble" data-no-i18n>${esc(m.text)}</div></div>`;
    return `
      <div class="msg agent ${m.proposal || m.email ? "is-wide" : ""} ${fresh}">
        ${m.text ? `<div class="msg-bubble">${esc(m.text)}</div>` : ""}
        ${m.email ? `<div class="msg-email"><pre>${esc(m.email)}</pre><button class="pill pill-light pill-sm" data-action="copy-msg" data-id="${m.id}">${icon("copy", 14)}复制</button></div>` : ""}
        ${m.proposal ? renderProposal(m) : ""}
        ${m.links?.length ? `<div class="msg-links">${m.links.map(([label, action, id]) => `<button class="pill pill-light pill-sm" data-action="${action}" ${id ? `data-id="${id}"` : ""}>${esc(label)}${icon("arrowRight", 13, "", 2.4)}</button>`).join("")}</div>` : ""}
      </div>`;
  }

  function renderChat() {
    const modal = state.drawerJobId || state.sheet || state.feishuIds || state.addOpen || state.login || state.sourceModal || state.platformOpen || state.privacy;
    const left = state.bubble.side === "left";
    if (!state.chatOpen) {
      if (modal) return "";
      const { x, y } = bubbleXY();
      const enter = state.enter === "fab" || (firstRender && !reducedMotion);
      return `<button class="chat-bubble ${left ? "on-left" : ""} ${enter ? "is-entering" : ""}" style="--bx:${x}px;--by:${y}px" data-action="open-chat" aria-label="Ask Me（可拖动至屏幕两侧）" title="点击开始对话，按住可拖动">Ask Me</button>`;
    }
    if (CHAT_APP) return renderAskMe(left);
    return `
      <section class="chat ${left ? "on-left" : ""} ${state.enter === "chat" ? "is-entering" : ""}" role="dialog" aria-label="Ask Me 对话">
        <header class="chat-head">
          <span class="chat-avatar">${icon("compass", 16)}</span>
          <div class="chat-id">
            <b>Agent</b>
            <button class="chat-mem" data-action="open-prefs">您的求职偏好${icon("arrowRight", 12, "", 2.4)}</button>
          </div>
          <button class="icon-btn" data-action="close-chat" title="收起（Esc）" aria-label="收起">${icon("chevronDown", 18, "", 2.2)}</button>
        </header>
        <div class="chat-log" id="chat-log" data-scroll="chat-log">
          ${state.chat.map(renderMsg).join("")}
          ${state.chatTyping ? `<div class="typing" aria-label="agent 正在输入"><i></i><i></i><i></i></div>` : ""}
        </div>
        <div class="chat-chips">${quickPrompts().map(q => `<button class="chat-chip" data-action="quick-chat" data-text="${esc(q)}">${esc(q)}</button>`).join("")}</div>
        <div class="chat-compose">
          <textarea id="chat-input" data-draft rows="1" placeholder="请输入您的问题或需求" aria-label="给 Ask Me 发消息">${esc(state.drafts["chat-input"] || "")}</textarea>
          <button class="chat-send" data-action="send-chat" aria-label="发送">${icon("arrowUp", 17, "", 2.4)}</button>
        </div>
      </section>`;
  }

  // Ask Me on the server: one conversation at a time, past ones a click away, files by the paperclip or dropped on
  // the panel.
  function renderAskMe(left) {
    const conv = state.conv;
    const msgs = conv ? conv.messages : [];
    const busy = state.sending ? "disabled" : "";
    const sub = state.histOpen ? "历史对话" : conv && conv.title ? conv.title : "新对话";
    let body;
    if (state.histOpen) {
      body = `
        <div class="chat-hist" data-scroll="chat-hist">
          ${state.convs.length ? state.convs.map(c => `
            <div class="chat-hist-row ${conv && conv.id === c.id ? "is-on" : ""}">
              <button class="chat-hist-item" data-action="open-conv" data-id="${c.id}"><b>${esc(c.title)}</b><span>${esc(whenShort(c.updatedAt))}</span></button>
              ${delButton("del-conv", c.id, c.title)}
            </div>`).join("") : `<p class="chat-hint">历史对话将显示在此处</p>`}
        </div>`;
    } else {
      const empty = !msgs.length && !(conv && state.reply && state.reply.convId === conv.id);
      body = `
        <div class="chat-log" id="chat-log" data-scroll="chat-log">
          ${empty ? `<p class="chat-hint">您可以咨询岗位与简历相关问题，或提出看板调整需求。所有修改均需经您确认后方可生效。</p>` : renderLog(conv)}
        </div>
        ${empty ? `<div class="chat-chips">${homePrompts().map(q => `<button class="chat-chip" data-action="quick-main" data-text="${esc(q)}">${esc(q)}</button>`).join("")}</div>` : ""}
        ${renderComposer("side")}`;
    }
    return `
      <section class="chat chat-app ${left ? "on-left" : ""} ${state.enter === "chat" ? "is-entering" : ""}" data-drop role="dialog" aria-label="Ask Me">
        <header class="chat-head">
          <span class="chat-avatar">${icon("compass", 16)}</span>
          <div class="chat-id"><b>Ask Me</b><span class="chat-sub">${esc(sub)}</span></div>
          <button class="icon-btn ${state.histOpen ? "is-on" : ""}" data-action="toggle-history" title="历史对话" aria-label="历史对话" aria-pressed="${state.histOpen}" ${busy}>${icon("clock", 18)}</button>
          <button class="icon-btn" data-action="new-chat" title="新对话" aria-label="新对话" ${busy}>${icon("plus", 18, "", 2.2)}</button>
          <button class="icon-btn" data-action="close-chat" title="收起（Esc）" aria-label="收起">${icon("chevronDown", 18, "", 2.2)}</button>
        </header>
        ${body}
      </section>`;
  }

  /* ---------- Ask Me bubble: drag it anywhere, it docks to the nearer side ---------- */
  const BUBBLE = 64;
  let bubbleDrag = null; // live drag: { el, id, ox, oy, sx, sy, x, y, moved }
  let bubbleJustDragged = false; // swallows the click that follows a drag

  function viewW() { return document.documentElement.clientWidth || window.innerWidth; }
  function bubbleMargin() { return viewW() <= 680 ? 12 : 20; }
  function clampBubbleY(y) {
    const top = viewW() <= 680 ? 72 : 84; // stay below the topbar
    return Math.min(Math.max(y, top), window.innerHeight - BUBBLE - bubbleMargin());
  }
  function bubbleXY() {
    const m = bubbleMargin();
    return {
      x: state.bubble.side === "left" ? m : viewW() - BUBBLE - m,
      y: clampBubbleY(state.bubble.y ?? window.innerHeight - BUBBLE - m - 8)
    };
  }
  function placeBubble(el) {
    const { x, y } = bubbleXY();
    el.style.setProperty("--bx", `${x}px`);
    el.style.setProperty("--by", `${y}px`);
    el.classList.toggle("on-left", state.bubble.side === "left");
  }

  /* ---------- Clock ---------- */
  // The year has a span of its own: narrow phones leave it out to make room for the buttons.
  function clockParts(d = new Date()) {
    return {
      date: window.I18N ? window.I18N.formatClockDate(d) : `<span class="clock-year">${d.getFullYear()} 年 </span>${d.getMonth() + 1} 月 ${d.getDate()} 日`,
      time: `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
    };
  }
  function renderClock() {
    const c = clockParts();
    return `<div class="clock" id="clock" aria-label="当前时间"><span class="clock-date">${c.date}</span><span class="clock-time">${c.time}</span></div>`;
  }
  // Ticks on each second boundary and only touches the text, so it never triggers a re-render.
  function tickClock() {
    const c = clockParts();
    const date = document.querySelector("#clock .clock-date");
    const time = document.querySelector("#clock .clock-time");
    if (date && date.innerHTML !== c.date) date.innerHTML = c.date;
    if (time) time.textContent = c.time;
    setTimeout(tickClock, 1000 - (Date.now() % 1000) + 10);
  }

  /* ---------- Topbar & toast ---------- */
  function renderTopbar() {
    const themeLabel = state.theme === "dark" ? "切换到浅色" : "切换到深色";
    const replies = USER ? USER.feedbackReplies || 0 : 0;
    const behCnt = state.behaviorConflicts.length || (state.memory ? Number(state.memory.pendingBehaviorConflicts || 0) : 0);
    const pending = state.prefSuggestions.length + replies + behCnt;
    const platformNews = USER && USER.admin ? (USER.pendingAccounts || 0) + (USER.newFeedback || 0) : 0;
    const tips = {
      settings: replies ? "管理员已回复您的意见" : pending ? `${pending} 条建议待确认` : "",
      platform: platformNews ? [USER.pendingAccounts && `${USER.pendingAccounts} 个账号待审核`, USER.newFeedback && `${USER.newFeedback} 条待处理意见`].filter(Boolean).join("，") : ""
    };
    const icons = { board: "compass", sources: "plug", settings: "sliders", platform: "chart" };
    const tab = view => {
      const on = state.view === view, [label, path] = PAGES[view];
      return `<a class="${on ? "is-on" : ""} ${tips[view] && !on ? "has-dot" : ""}" href="${API ? path : "#"}" data-action="go-page" data-val="${view}" ${on ? 'aria-current="page"' : ""} ${tips[view] ? `title="${label} · ${tips[view]}"` : ""}>${icon(icons[view], 16)}<span>${label}</span></a>`;
    };
    return `
      <header class="topbar">
        <div class="topbar-inner">
          ${renderClock()}
          <nav class="nav" aria-label="页面">${["board", "sources", "settings", ...(PLATFORM ? ["platform"] : [])].map(tab).join("")}</nav>
          <div class="topbar-end">
            ${state.view === "board" ? `
              <button class="pill pill-light" data-action="open-report" title="查看求职日报">${icon("fileText", 15)}<span class="hide-sm">日报</span></button>
              <button class="pill pill-light" data-action="open-add" title="添加岗位">${icon("plus", 15, "", 2.4)}<span class="hide-sm">添加</span></button>` : ""}
            <button class="lang-btn" data-action="toggle-lang" data-no-i18n title="${window.I18N && window.I18N.isEn() ? "切换到中文" : "Switch to English"}" aria-label="${window.I18N && window.I18N.isEn() ? "切换到中文" : "Switch to English"}">${window.I18N && window.I18N.isEn() ? "中文" : "EN"}</button>
            <button class="icon-btn icon-btn-lg" data-action="toggle-theme" title="${themeLabel}" aria-label="${themeLabel}">${icon(state.theme === "dark" ? "sun" : "moon", 18)}</button>
          </div>
        </div>
      </header>`;
  }

  function toastHtml() {
    return state.toast ? `<div class="toast">${icon("check", 16, "", 2.4)}<span>${esc(state.toast)}</span></div>` : "";
  }

  /* ---------- Motion helpers ---------- */
  const indicatorMemory = {};

  // Slide each segmented control's pill from where it was to the active button.
  function placeIndicators() {
    document.querySelectorAll("[data-indicator]").forEach(group => {
      const key = group.dataset.indicator;
      const ind = group.querySelector(":scope > .indicator");
      const active = group.querySelector(":scope > button.is-on");
      if (!ind) return;
      if (!active) {
        ind.style.opacity = "0";
        delete indicatorMemory[key];
        return;
      }
      const next = { x: active.offsetLeft, w: active.offsetWidth };
      const prev = indicatorMemory[key] || next;
      ind.style.transition = "none";
      ind.style.width = `${prev.w}px`;
      ind.style.transform = `translateX(${prev.x}px)`;
      ind.style.opacity = "1";
      void ind.offsetWidth;
      ind.style.transition = "";
      if (prev.x !== next.x || prev.w !== next.w) {
        ind.style.width = `${next.w}px`;
        ind.style.transform = `translateX(${next.x}px)`;
      }
      indicatorMemory[key] = next;
    });
  }

  // FLIP: cards glide from their old spot to the new one; new cards rise in.
  function captureRects() {
    const rects = new Map();
    document.querySelectorAll("[data-flip]").forEach(el => rects.set(el.dataset.flip, el.getBoundingClientRect()));
    return rects;
  }
  function playFlip(before) {
    let fresh = 0;
    document.querySelectorAll("[data-flip]").forEach(el => {
      if (!el.animate) return;
      const prev = before.get(el.dataset.flip);
      const now = el.getBoundingClientRect();
      if (prev) {
        const dx = prev.left - now.left;
        const dy = prev.top - now.top;
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {
          el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "none" }], { duration: 480, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
        }
      } else {
        el.animate([{ opacity: 0, transform: "translateY(14px) scale(0.97)" }, { opacity: 1, transform: "none" }], { duration: 460, delay: Math.min(fresh++, 8) * 45, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)", fill: "backwards" });
      }
    });
  }

  function runCounters() {
    document.querySelectorAll("[data-count]").forEach(el => {
      const to = Number(el.dataset.count);
      const delay = Number(el.dataset.delay || 0);
      const dur = 1100;
      el.textContent = "0";
      const start = performance.now() + delay;
      const step = now => {
        const t = Math.max(0, Math.min(1, (now - start) / dur));
        el.textContent = String(Math.round(to * (1 - Math.pow(1 - t, 3))));
        if (t < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    });
  }

  /* ---------- Render ---------- */
  // Every change draws the page's HTML anew, but only what differs is touched: running animations, hover, focus, scroll
  // and pictures stay as they are. (Replacing it all made the 数据源 page flicker every few seconds while a site was
  // being read.)
  function keyOf(node) {
    if (node.nodeType !== 1) return "";
    const d = node.dataset || {};
    return node.id || d.flip || d.scroll || (d.action && (d.id || d.key || d.val) ? `${d.action} ${d.id || ""} ${d.key || ""} ${d.val || ""}` : "");
  }
  const ENTRANCES = ["anim-page", "is-entering", "anim"]; // stay on until what they started is over
  function stillMoving(el) {
    return !!el.getAnimations && el.getAnimations({ subtree: true }).some(a => a.playState === "running" && a.effect && a.effect.getComputedTiming().iterations !== Infinity);
  }
  function patchNode(old, next, calm) {
    if (old.nodeType !== 1) {
      if (old.data !== next.data) old.data = next.data;
      return;
    }
    if (!old.isEqualNode(next) || old.querySelector("input, textarea, select")) { // what a field holds isn't in its HTML
      for (const { name, value } of [...next.attributes]) {
        if (old.getAttribute(name) === value) continue;
        if (name !== "class") old.setAttribute(name, value);
        else old.setAttribute("class", [value, ...ENTRANCES.filter(c => old.classList.contains(c) && !next.classList.contains(c) && stillMoving(old))].join(" "));
      }
      // Styles the page set itself (the sliding pills, a field grown to its text) are not in the HTML.
      for (const { name } of [...old.attributes]) if (name !== "style" && !next.hasAttribute(name)) old.removeAttribute(name);
      patchChildren(old, next, calm);
    }
    if (calm && old === document.activeElement) return; // someone is typing: an update in the background leaves it
    if (old.nodeName === "SELECT") {
      const at = [...next.options].findIndex(o => o.hasAttribute("selected"));
      if (old.selectedIndex !== Math.max(0, at)) old.selectedIndex = Math.max(0, at);
    } else if (old.nodeName === "INPUT" && /^(checkbox|radio)$/.test(old.type)) {
      old.checked = next.hasAttribute("checked");
    } else if (old.nodeName === "TEXTAREA" || old.nodeName === "INPUT" && old.type !== "file") {
      const value = old.nodeName === "TEXTAREA" ? next.textContent : next.getAttribute("value") || "";
      if (old.value !== value) old.value = value;
    }
  }
  function patchChildren(old, next, calm) {
    const keyed = new Map(), plain = [], kept = new Set();
    for (const n of old.childNodes) {
      const k = keyOf(n);
      if (k && !keyed.has(k)) keyed.set(k, n);
      else plain.push(n);
    }
    const before = [...old.childNodes];
    const alike = (a, b) => a.nodeType === b.nodeType && a.nodeName === b.nodeName && (a.nodeType !== 1 || a.classList[0] === b.classList[0]);
    let at = old.firstChild;
    for (const n of [...next.childNodes]) {
      const k = keyOf(n);
      let have = null;
      if (k) {
        have = keyed.get(k) || null;
        keyed.delete(k);
        if (have && have.nodeName !== n.nodeName) have = null;
      } else {
        const i = n.nodeType === 1 ? plain.findIndex(x => alike(x, n)) : plain.length && alike(plain[0], n) ? 0 : -1;
        if (i >= 0) have = plain.splice(0, i + 1).pop();
      }
      if (!have) {
        old.insertBefore(n, at);
        continue;
      }
      kept.add(have);
      if (have === at) at = at.nextSibling;
      else old.insertBefore(have, at);
      patchNode(have, n, calm);
    }
    before.forEach(n => { if (!kept.has(n)) n.remove(); });
  }
  const VIEWS = { board: () => renderScoring() + renderBoard(), sources: renderSources, settings: renderSettings, platform: renderPlatform };
  let firstRender = true;

  // `calm`: nobody asked for it (an answer came in, a look went on), so a field being typed in is left alone.
  function render(calm = false) {
    if (firstRender) state.animPage = !reducedMotion;
    const keepY = window.scrollY;
    const scrolls = {};
    document.querySelectorAll("[data-scroll]").forEach(el => { scrolls[el.dataset.scroll] = el.scrollTop; });
    const before = state.flip && !reducedMotion ? captureRects() : null;
    // Whatever field you were typing in keeps focus and caret across the full re-render.
    const active = document.activeElement;
    const focusId = active && /^(INPUT|TEXTAREA)$/.test(active.tagName) && active.id ? active.id : null;
    let caret = null;
    try { caret = focusId ? [active.selectionStart, active.selectionEnd] : null; } catch (e) { caret = null; }

    const modal = !!(state.drawerJobId || state.sheet || state.feishuIds || state.addOpen || state.login || state.sourceModal || state.customOpen || state.platformOpen || state.memoryConfirm || state.memoryConflictOpen || state.behaviorAdviceOpen || state.bloggerPickOpen || state.privacy);
    document.documentElement.dataset.theme = state.theme;
    document.body.classList.toggle("is-locked", modal);
    document.body.classList.toggle("chat-open", state.chatOpen);
    document.body.classList.toggle("is-interview", state.view === "interview");
    const html = `
      ${state.view === "interview" ? renderInterview() : `${renderTopbar()}${VIEWS[state.view]()}${renderChat()}`}
      ${renderDrawer()}
      ${renderAddDialog()}
      ${renderLoginDialog()}
      ${renderSourceModal()}
      ${renderCustomSourcesModal()}
      ${renderPlatformConfigModal()}
      ${renderMemoryConflictModal()}
      ${renderBehaviorAdviceModal()}
      ${renderMemoryConfirmModal()}
      ${renderBloggerPickModal()}
      ${renderFeishu()}
      ${renderPrivacyDialog()}
      ${renderWhy()}
      ${renderTour()}
      <div class="toast-slot" id="toast-slot" role="status" aria-live="polite">${toastHtml()}</div>`;
    const app = document.getElementById("app");
    if (firstRender || state.animPage) {
      app.innerHTML = html; // a page of its own: everything comes in
    } else {
      const next = document.createElement("template");
      next.innerHTML = html;
      patchChildren(app, next.content, calm);
    }
    // Apply translations synchronously so sliding indicators measure active button widths accurately.
    if (window.I18N && window.I18N.isEn()) window.I18N.apply(app);

    document.querySelectorAll("[data-scroll]").forEach(el => {
      const y = scrolls[el.dataset.scroll];
      if (y != null) el.scrollTop = y;
    });
    const log = document.getElementById("chat-log");
    if (log && (state.chatToEnd || state.enter === "chat")) log.scrollTop = log.scrollHeight;
    const mainLog = document.getElementById("main-log");
    if (mainLog && state.chatToEnd) mainLog.scrollTop = mainLog.scrollHeight;
    if (!firstRender && Math.abs(window.scrollY - keepY) > 1) window.scrollTo(0, keepY);

    placeIndicators();
    placeWeightMenu();
    if (state.tour) placeTour();
    if (before) playFlip(before);
    if (!reducedMotion) runCounters();
    const chatInput = document.getElementById("chat-input");
    if (chatInput) autoGrow(chatInput);
    const target = focusId && document.getElementById(focusId);
    if (target && target !== document.activeElement && (!modal || target.closest(".drawer, .dialog"))) {
      target.focus({ preventScroll: true });
      try { if (caret && caret[0] != null) target.setSelectionRange(caret[0], caret[1]); } catch (e) { /* range inputs have no caret */ }
    }
    if (state.enter === "add") document.getElementById("manual-url")?.focus({ preventScroll: true });
    if (state.enter === "chat" && !modal) chatInput?.focus({ preventScroll: true });

    firstRender = false;
    state.animPage = false;
    state.flip = false;
    state.enter = null;
    state.popId = null;
    state.chatToEnd = false;
    state.chat.forEach(m => { m.isNew = false; });
    syncSourcesPoll();
  }

  // Async updates (agent replies) wait for an IME to finish the current word.
  function renderWhenIdle() {
    if (composing) renderPending = true;
    else render(true);
  }

  function autoGrow(el) {
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`;
  }

  // Keeps the weight menu inside the viewport and flips it upward above the sticky save bar when needed.
  function placeWeightMenu() {
    const menu = document.querySelector(".wmenu");
    if (!menu) return;
    const chip = menu.closest(".wchip");
    if (!chip) return;
    menu.style.left = "";
    menu.classList.remove("is-up");
    const cr = chip.getBoundingClientRect();
    const mr = menu.getBoundingClientRect();
    const pad = 12;
    const vw = document.documentElement.clientWidth;
    let left = 0;
    if (cr.left + mr.width > vw - pad) left = vw - pad - mr.width - cr.left;
    if (cr.left + left < pad) left = pad - cr.left;
    menu.style.left = `${Math.round(left)}px`;
    const foot = document.getElementById("set-foot");
    const bottomLimit = (foot && foot.classList.contains("is-on") ? foot.getBoundingClientRect().top : window.innerHeight) - pad;
    if (mr.bottom > bottomLimit && cr.top - mr.height - 6 > 72) menu.classList.add("is-up");
  }

  // Re-render the job list with the FLIP glide.
  function relayout() {
    state.flip = state.view === "board"; // only there do things trade places
    render();
  }

  function toast(msg) {
    state.toast = msg;
    paintToast();
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      state.toast = "";
      paintToast();
    }, 2200 + 60 * String(msg).length); // longer ones stay long enough to read
  }
  function paintToast() {
    const slot = document.getElementById("toast-slot");
    if (slot) slot.innerHTML = toastHtml();
  }

  // The new theme grows as a circle from the toggle button where View Transitions exist.
  function switchTheme(button) {
    const apply = () => {
      state.theme = state.theme === "dark" ? "light" : "dark";
      render();
    };
    if (!document.startViewTransition || reducedMotion) {
      apply();
      return;
    }
    const r = button.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const radius = Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y));
    const transition = document.startViewTransition(apply);
    transition.ready.then(() => {
      document.documentElement.animate(
        { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${radius}px at ${x}px ${y}px)`] },
        { duration: 600, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)", pseudoElement: "::view-transition-new(root)" }
      );
    }).catch(() => {});
  }

  // Accepting a suggestion writes it into the settings right away (and into an open draft, so the sheet shows it).
  function resolvePref(id, accept, button) {
    const apply = () => {
      const s = state.prefSuggestions.find(x => x.id === id);
      if (!s) return;
      state.prefSuggestions = state.prefSuggestions.filter(x => x.id !== id);
      if (accept) {
        applyEffect(s.effect, state.settings);
        if (state.settingsDraft) applyEffect(s.effect, state.settingsDraft);
        toast("已采纳，设置已更新");
      } else {
        toast("已忽略该建议");
      }
      relayout();
    };
    const card = button.closest(".sugg");
    if (card && !reducedMotion) {
      card.classList.add("is-leaving");
      setTimeout(apply, 220);
    } else {
      apply();
    }
  }

  function editDraft() {
    if (!state.settingsDraft) state.settingsDraft = cloneSettings(state.settings);
    return state.settingsDraft;
  }

  // Adds to your own lists in the open draft: a direction or company type (starts at 优先), a region (a place the
  // board knows: 上海, Tokyo, 日本), or a company to follow.
  function addOwn(field, raw) {
    const v = String(raw || "").replace(/\s+/g, " ").trim();
    if (!v) return;
    const d = editDraft();
    const n = Array.isArray(d[field]) ? d[field].length : Object.keys(d[field] || {}).length;
    if (n >= OWN_MAX[field]) { toast(`最多 ${OWN_MAX[field]} 个`); return; }
    if (field === "cities") {
      const label = placeLabel(v);
      if (!label) { toast(`未找到「${v}」，请使用城市或国家的中文名称`); return; }
      d.cities = { ...d.cities, [label]: true };
      state.placeQuery = "";
      state.placeOpen = false;
    } else if (field === "following") {
      if (v.length < 2 || v.length > 60) { toast("公司名称须为 2–60 个字符"); return; }
      d.following = d.following || [];
      if (!d.following.some(x => x.toLowerCase() === v.toLowerCase())) d.following.push(v);
    } else {
      if (v.length > 20) { toast("请控制在 20 个字以内"); return; }
      if (!(v in d[field])) d[field] = { ...d[field], [v]: 3 };
    }
    const input = document.getElementById(`own-${field}`);
    if (input) input.value = "";
    render();
  }

  function addTag(field, raw) {
    const v = String(raw || "").trim();
    if (!v) return;
    const d = editDraft();
    if (!d[field].includes(v)) d[field].push(v);
    render();
  }

  function saveSettings() {
    const draft = state.settingsDraft;
    const changes = draft ? describeChanges(state.settings, draft) : [];
    if (!changes.length) return;
    const before = cloneSettings(state.settings);
    const followedBefore = state.settings.following || [];
    state.settings = cloneSettings(draft);
    state.weightMenu = null;
    const { fold, restore } = prefDiff(before, state.settings);
    state.footShown = false;
    relayout();
    const saved = `已保存${fold && restore ? `，已折叠 ${fold} 个、恢复 ${restore} 个岗位` : fold ? `，已折叠 ${fold} 个岗位` : restore ? `，已恢复 ${restore} 个岗位` : ""}`;
    if (!API) { toast(saved); return; }
    const { following = [], bloggers: _bloggers, ...settings } = state.settings;
    const same = (a, b) => a.toLowerCase() === b.toLowerCase();
    const added = following.filter(n => !followedBefore.some(x => same(x, n)));
    const removed = followedBefore.filter(n => !following.some(x => same(x, n)));
    const problems = [];
    // Followed companies are saved one by one, then the board reloads: new regions or names bring new jobs.
    let chain = api("PUT", "/api/preferences", { settings });
    let res = null;
    chain = chain.then(r => { res = r; });
    const failed = err => { problems.push(err.message); };
    const kept = what => () => { problems.push(`部分${what}删除失败，请稍后重试`); }; // still in the draft as removed, so 保存 stays there to try again
    added.forEach(name => { chain = chain.then(() => api("POST", "/api/following", { name }).catch(failed)); });
    removed.forEach(name => { chain = chain.then(() => api("DELETE", `/api/following/${encodeURIComponent(name)}`).catch(kept("公司"))); });
    chain.then(() => Promise.all([refreshFollowing(), reloadJobs()])).then(() => {
      // The first account's companies are on its Feishu list now, so they leave this one, also where it is still open.
      const inFeishu = USER && USER.feishuList != null ? following.filter(n => !state.following.some(f => same(f.name, n))) : [];
      if (inFeishu.length) {
        USER.feishuList += inFeishu.length;
        if (state.settingsDraft) state.settingsDraft.following = (state.settingsDraft.following || []).filter(n => !inFeishu.includes(n));
      }
      relayout();
      if (problems.length) { toast(problems[0]); return; }
      const listed = inFeishu.length ? `，${inFeishu.length} 家公司已同步至飞书名单` : "";
      if (res && res.renamed) toast(`已保存${listed}，正在根据新的偏好重新评分`);
      else if (res && res.rescore) toast(`已保存${listed}，正在对岗位进行评分`);
      else toast(listed ? saved + listed : added.length ? `${saved}，正在检索 ${added.length} 家公司的招聘页面` : saved);
      if (res && res.rescore) setTimeout(pollScoring, 1500);
    }).catch(() => toast("设置保存失败，请稍后重试"));
  }
  function refreshBloggers() {
    return api("GET", "/api/bloggers").then(out => {
      if (!out || !Array.isArray(out.followed)) return;
      state.bloggers = out.followed;
      if (out.pick) setBloggerPick(out.pick);
      else state.bloggerSuggestions = out.suggestions || [];
    });
  }
  function refreshFollowing() {
    return api("GET", "/api/following").then(list => {
      if (!Array.isArray(list)) return;
      state.following = list;
      setSettings({ ...state.settings, following: list.map(f => f.name) });
    });
  }

  /* ---------- Server (only when served by the backend) ---------- */
  function api(method, path, body) {
    if (!API) return Promise.resolve(null);
    return fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined
    }).catch(() => { throw new Error("网络连接失败，请稍后重试"); }).then(r => {
      if (r.status === 401) {
        location.href = "/login"; // signed out (elsewhere, or the session ran out)
        return new Promise(() => {});
      }
      return r.ok
        ? r.json()
        : r.json().catch(() => ({})).then(e => Promise.reject(new Error(typeof e.detail === "string" ? e.detail : `HTTP ${r.status}`)));
    });
  }
  function saveAction(id, kind, on) {
    api("POST", `/api/jobs/${id}/actions`, { kind, on }).catch(() => toast("保存失败，请稍后重试"));
  }

  // Closing the 设置 sheet drops unsaved edits; say so instead of losing them silently.
  function closeDrawer() {
    clearTimeout(factsTimer);
    clearTimeout(jdTimer);
    state.drawerJobId = null;
    state.sheet = null;
    render();
  }

  function sendChat(raw) {
    if (CHAT_APP) {
      sendToAgent(raw);
      return;
    }
    const text = String(raw || "").trim();
    if (!text || state.chatTyping) return;
    pushChat({ role: "user", text });
    state.drafts["chat-input"] = "";
    state.chatTyping = true;
    render();
    const reply = agentReply(text);
    setTimeout(() => {
      state.chatTyping = false;
      pushChat({ role: "agent", ...reply });
      renderWhenIdle();
    }, reducedMotion ? 120 : 650 + Math.min(text.length * 18, 900));
  }

  function applyProposal(id, accept) {
    const m = state.chat.find(x => x.id === id);
    if (!m?.proposal || m.proposal.status) return;
    const p = m.proposal;
    p.status = accept ? "applied" : "dismissed";
    if (accept && p.kind === "pref") {
      applyEffect(p.effect, state.settings);
      if (state.settingsDraft) applyEffect(p.effect, state.settingsDraft);
      p.doneText = "已保存";
      pushChat({ role: "memo", text: "已保存至求职偏好" });
      relayout();
      return;
    }
    if (accept) pushChat({ role: "memo", text: p.doneText });
    render();
  }

  function copyText(text, okMsg) {
    const fallback = () => {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      ta.remove();
      toast(ok ? okMsg : "浏览器不支持自动复制，请手动复制");
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(() => toast(okMsg), fallback);
    else fallback();
  }

  /* ---------- 隐藏记录 ---------- */
  // What was hidden, and why (the server's memory.py). 不感兴趣 asks at the foot of the page, and doesn't insist: where
  // nobody answers, the server works out what it most likely was. 设置 → 隐藏记录 shows it all, to correct or take back.
  const WHY_NOT = {
    job: ["公司信息不明", "公司口碑或稳定性", "工作强度较大", "岗位方向不符", "级别或要求不符", "薪资不符合预期", "工作地点不合适", "已投递或已了解"],
    company: ["业务方向不符", "公司类型或规模不合适", "公司口碑或稳定性", "工作强度较大", "工作地点不合适", "已了解，无需推荐"]
  };
  let whyTimer = null, whySave = null, hidesTimer = null, hidesTries = 0;

  /* ---------- First-time feature tutorial ---------- */
  function tourSteps() {
    const steps = [
      { sel: ".hero-row, .hello", title: "看板与今日推荐", body: "这里汇总今日首选岗位与匹配概况。点击「今日推荐」或顶栏「日报」，即可查阅求职日报。" },
      { sel: ".toolbar", title: "筛选、搜索与排序", body: "按「全部 / 精选 / 已收藏」切换范围，输入关键词搜索，或打开「筛选」按地区、来源、条件和排序方式收窄结果。" },
      { sel: ".cards .card, .empty", title: "岗位详情与操作", body: "点击任意岗位卡片可查看评分拆解、简历匹配分析及非中文职位描述中文翻译；右侧按钮可快速收藏、标记匹配或隐藏。" },
      { sel: '.nav a[data-val="sources"]', title: "数据源与推荐", body: "管理招聘站点、关注公司与 X 博主，并浏览系统为您推荐的新公司和直招博主，随时纳入或排除。" },
      { sel: '.nav a[data-val="settings"]', title: "设置与重新查看", body: "调整评分权重、求职意向和账号信息。今后如需重温本教程，可随时在「设置 → 账号 → 功能教程」点击「重新查看」。" }
    ];
    if (CHAT_APP) {
      steps.push({ sel: ".chat-bubble", title: "Ask Me 助手", body: "随时提问、分析岗位匹配度、调整偏好或提交反馈。拖动气泡即可贴靠屏幕左右两侧。" });
    }
    return steps;
  }
  function tourTarget(step) {
    if (!step) return null;
    for (const sel of step.sel.split(",")) {
      const el = document.querySelector(sel.trim());
      if (!el) continue;
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) return el;
    }
    return null;
  }
  function renderTour() {
    if (!state.tour) return "";
    const steps = tourSteps();
    const idx = Math.min(Math.max(state.tour.step, 0), steps.length - 1);
    const step = steps[idx];
    const last = idx === steps.length - 1;
    const dots = steps.map((_, i) => `<i class="${i === idx ? "is-on" : i < idx ? "is-done" : ""}"></i>`).join("");
    return `
      <div class="tour-layer" id="tour-layer">
        <div class="tour-backdrop" id="tour-backdrop" aria-hidden="true"></div>
        <div class="tour-spot" id="tour-spot" aria-hidden="true"></div>
        <section class="tour-card" id="tour-card" role="dialog" aria-modal="true" aria-labelledby="tour-title">
          <div class="tour-head">
            <span class="tour-step">${idx + 1} / ${steps.length}</span>
            ${last ? "" : `<button class="link-btn tour-skip" data-action="tour-skip">跳过</button>`}
          </div>
          <h2 id="tour-title">${esc(step.title)}</h2>
          <p class="tour-body">${esc(step.body)}</p>
          <div class="tour-foot">
            <div class="tour-dots" aria-hidden="true">${dots}</div>
            <div class="tour-acts">
              ${idx > 0 ? `<button class="pill pill-light pill-sm" data-action="tour-prev">上一步</button>` : ""}
              <button class="pill pill-dark pill-sm" data-action="${last ? "tour-done" : "tour-next"}">${last ? "开始使用" : "下一步"}</button>
            </div>
          </div>
        </section>
      </div>`;
  }
  function scrollTourTarget() {
    if (!state.tour) return;
    const step = tourSteps()[state.tour.step];
    const target = tourTarget(step);
    if (!target || target.closest(".topbar, .chat-bubble")) return;
    const r = target.getBoundingClientRect();
    const bar = document.querySelector(".topbar");
    const topSafe = (bar ? Math.ceil(bar.getBoundingClientRect().height) : 72) + 16;
    const botSafe = window.innerHeight < 700 ? 230 : 120;
    const avail = window.innerHeight - topSafe - botSafe;
    if (r.height > avail) {
      if (Math.abs(r.top - topSafe) > 12) {
        window.scrollTo({ top: Math.max(0, window.scrollY + r.top - topSafe), behavior: "auto" });
      }
      return;
    }
    if (r.top < topSafe || r.bottom > window.innerHeight - botSafe) {
      target.scrollIntoView({ block: "center", behavior: "auto" });
    }
  }
  function placeTour() {
    const layer = document.getElementById("tour-layer");
    const spot = document.getElementById("tour-spot");
    const card = document.getElementById("tour-card");
    const backdrop = document.getElementById("tour-backdrop");
    if (!layer || !spot || !card || !backdrop || !state.tour) return;
    const step = tourSteps()[state.tour.step];
    const target = tourTarget(step);
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    card.classList.remove("is-center", "is-bottom", "is-top");
    card.style.left = "";
    card.style.top = "";
    if (!target) {
      spot.style.display = "none";
      backdrop.style.display = "block";
      card.classList.add("is-center");
      return;
    }
    const r = target.getBoundingClientRect();
    const pad = target.classList.contains("chat-bubble") ? 8 : 6;
    const sl = Math.max(4, Math.round(r.left - pad));
    const st = Math.max(4, Math.round(r.top - pad));
    const sr = Math.min(vw - 4, Math.round(r.right + pad));
    const sb = Math.min(vh - 4, Math.round(r.bottom + pad));
    spot.style.display = "block";
    backdrop.style.display = "none";
    spot.style.left = `${sl}px`;
    spot.style.top = `${st}px`;
    spot.style.width = `${Math.max(16, sr - sl)}px`;
    spot.style.height = `${Math.max(16, sb - st)}px`;
    spot.classList.toggle("is-round", target.classList.contains("chat-bubble"));

    const gap = 14;
    const cw = card.offsetWidth || Math.min(360, vw - 24);
    const ch = card.offsetHeight || 190;
    if (vw < 700) {
      const targetMid = (st + sb) / 2;
      card.classList.add(targetMid > vh * 0.55 ? "is-top" : "is-bottom");
      return;
    }
    if (target.classList.contains("chat-bubble")) {
      const onLeft = (r.left + r.width / 2) < vw / 2;
      const left = onLeft ? Math.min(vw - cw - 16, r.right + 16) : Math.max(16, r.left - cw - 16);
      const top = Math.min(Math.max(16, r.bottom - ch), vh - ch - 16);
      card.style.left = `${Math.round(left)}px`;
      card.style.top = `${Math.round(top)}px`;
      return;
    }
    const left = Math.min(Math.max(16, r.left), Math.max(16, vw - cw - 16));
    let top;
    if (sb + gap + ch <= vh - 16) top = sb + gap;
    else if (st - gap - ch >= 16) top = st - gap - ch;
    else {
      const targetMid = (st + sb) / 2;
      top = targetMid > vh * 0.55 ? 16 : Math.max(16, vh - ch - 16);
    }
    card.style.left = `${Math.round(left)}px`;
    card.style.top = `${Math.round(top)}px`;
  }
  function startTour(fromUser = true) {
    state.drawerJobId = null;
    state.sheet = null;
    state.chatOpen = false;
    state.filterOpen = false;
    state.weightMenu = null;
    state.tour = { step: 0 };
    if (fromUser && state.view !== "board") {
      go("board", "push");
    } else {
      if (fromUser) window.scrollTo(0, 0);
      render();
    }
    scrollTourTarget();
    placeTour();
    requestAnimationFrame(() => placeTour());
  }
  function stepTour(delta) {
    if (!state.tour) return;
    const max = tourSteps().length - 1;
    const next = state.tour.step + delta;
    if (next > max) { finishTour(true); return; }
    state.tour = { step: Math.max(0, next) };
    render();
    scrollTourTarget();
    placeTour();
  }
  function finishTour(persist = true) {
    state.tour = null;
    if (USER) USER.tourSeen = true;
    render();
    if (API && persist) {
      api("POST", "/api/me/tour", { seen: true }).catch(() => {});
    }
  }

  function renderWhy() {
    const a = state.asking;
    if (!a) return "";
    const options = (state.hides.reasons || WHY_NOT)[a.kind] || WHY_NOT.company;
    const chip = (label, on, action) => `<button class="why-chip ${on ? "is-on" : ""}" data-action="${action}" data-val="${esc(label)}" aria-pressed="${on}">${on ? icon("check", 13, "", 2.8) : ""}${esc(label)}</button>`;
    return `
      <section class="why ${state.enter === "why" ? "is-entering" : ""}" role="dialog" aria-labelledby="why-title">
        <header class="why-head">
          <div class="why-id"><b id="why-title">${a.everywhere ? "隐藏原因：" : a.kind === "job" ? "已隐藏：" : "不再推荐："}${esc(a.company)}</b>${a.title ? `<span>${esc(a.title)}</span>` : ""}</div>
          ${a.undo ? `<button class="pill pill-light pill-sm" data-action="why-undo">撤销</button>` : ""}
          <button class="icon-btn" data-action="why-close" title="关闭" aria-label="关闭">${icon("x", 17)}</button>
        </header>
        <p class="why-ask">${a.twice ? "您已多次隐藏该公司，其岗位将不再显示。" : ""}请问主要原因是？后续的推荐与评分将予以参考。</p>
        <div class="why-chips">${a.nameless ? "" : chip("不考虑该公司", a.whole, "why-whole")}${options.map(x => chip(x, a.reasons.includes(x), "why-pick")).join("")}</div>
        <div class="why-words">
          <input class="field" id="why-words" data-draft maxlength="200" value="${esc(state.drafts["why-words"] || "")}" placeholder="补充说明（选填）" autocomplete="off" aria-label="补充说明" />
          <button class="pill pill-dark" data-action="why-done">完成</button>
        </div>
      </section>`;
  }
  function askWhy(h, more) {
    if (whySave) sendWhy(); // several hidden in a row: the last one's answer first
    state.asking = { ...h, ...more };
    state.drafts["why-words"] = h.words || "";
    state.enter = "why";
    render();
    holdWhy(16000);
  }
  // It goes by itself after a while, unless someone is at it. The one opened in 设置 stays.
  function holdWhy(ms) {
    clearTimeout(whyTimer);
    if (!state.asking || state.asking.everywhere) return;
    whyTimer = setTimeout(() => {
      const box = document.querySelector(".why");
      if (box && (box.matches(":hover") || box.contains(document.activeElement))) holdWhy(4000);
      else closeWhy();
    }, ms);
  }
  function answerWhy(change) {
    if (!state.asking) return;
    Object.assign(state.asking, change);
    clearTimeout(whySave);
    whySave = setTimeout(sendWhy, 350); // taps in a row go as one
    render();
    holdWhy(8000);
  }
  function sendWhy() {
    clearTimeout(whySave);
    whySave = null;
    const a = state.asking;
    if (!a) return Promise.resolve();
    a.words = (state.drafts["why-words"] || "").trim();
    if (!API) {
      state.hides = { ...state.hides, items: state.hides.items.map(x => (x.id === a.id ? { ...x, reasons: a.reasons, words: a.words, whole: a.whole, why: [a.reasons.join("、"), a.words].filter(Boolean).join("；"), guessed: false } : x)) };
      return Promise.resolve();
    }
    return api("PUT", `/api/hides/${a.id}`, { reasons: a.reasons, words: a.words, whole: a.whole, everywhere: !!a.everywhere }).then(out => {
      refreshHides();
      if (out && out.board) return reloadJobs().then(relayout);
    }).catch(err => toast(err.message));
  }
  function closeWhy() {
    const a = state.asking;
    clearTimeout(whyTimer);
    if (a && (whySave || (state.drafts["why-words"] || "").trim() !== (a.words || ""))) sendWhy();
    state.asking = null;
    render();
  }
  function undoHide() {
    const a = state.asking;
    clearTimeout(whySave);
    clearTimeout(whyTimer);
    whySave = null;
    state.asking = null;
    if (a.kind === "job") state.hidden.delete(`job-${a.ref}`);
    if (!API) state.hides = { ...state.hides, items: state.hides.items.filter(x => x.id !== a.id) };
    relayout();
    if (!API) return;
    api("DELETE", `/api/hides/${a.id}?undo=true`).then(out => {
      refreshHides();
      return a.kind === "job" ? (out.board ? reloadJobs() : null) : api("GET", "/api/company-suggestions").then(setNewCompanies);
    }).then(() => relayout()).catch(err => toast(err.message));
  }
  function refreshHides() {
    return api("GET", "/api/hides").then(out => {
      if (!out || !Array.isArray(out.items)) return;
      const before = JSON.stringify(state.hides);
      state.hides = out;
      if (before !== JSON.stringify(out)) renderWhenIdle();
      clearTimeout(hidesTimer);
      hidesTries = out.thinking ? hidesTries + 1 : 0;
      if (out.thinking && hidesTries < 25) hidesTimer = setTimeout(refreshHides, 8000); // the reasons are being worked out
    }).catch(() => {});
  }

  /* ---------- 偏好记忆 (soft_memory.py) ---------- */
  const DEFAULT_MEM_IMPACTS = {
    memoryOff: {
      title: "关闭「开启记忆」？",
      effects: [
        "Ask Me、岗位打分和推荐新公司将停止参考对话偏好与隐藏/关注归纳。",
        "停止在对话静默 5 分钟后或每日补漏时提炼新偏好、更新隐藏归纳与关注公司共同点，并暂停检测设置冲突。"
      ],
      retained: "已有偏好记录不会被删除；求职设置、简历、关注公司和整家屏蔽继续生效。",
      cost: "后台将不再产生相应的记忆提炼与归纳模型费用。"
    },
    memoryOn: {
      title: "开启「开启记忆」？",
      effects: [
        "Ask Me、岗位打分和推荐新公司将参考对话偏好以及隐藏/关注归纳。",
        "对话静默 5 分钟后及每日补漏时，将自动提取偏好并检测与硬设置或权重的冲突。"
      ],
      retained: "不会自动改写您的硬性求职设置，遇到冲突会弹窗请您确认，也不会触发历史岗位全量重评。",
      cost: "将使用轻量模型处理未完成对话，并在相关请求中增加少量输入 token。"
    },
    platformOff: {
      title: "关闭全站偏好记忆？",
      effects: [
        "所有账号的偏好记忆读取、后台提炼、隐藏归纳与关注公司共同点注入将同时停止。",
        "用户端记忆开关将置灰不可修改。"
      ],
      retained: "各账号已有偏好记录与硬性求职设置均会保留。",
      cost: "全站停止产生后台记忆提炼与归纳模型费用。"
    },
    platformOn: {
      title: "开启全站偏好记忆？",
      effects: ["恢复所有账号按各自开关使用和提炼偏好记忆（含隐藏归纳与公司共同点）。"],
      retained: "此前关闭期间未处理的对话可在下一次定时补漏时逐步处理。",
      cost: "将恢复相应轻量模型调用费用。"
    }
  };
  function memoryIsOn(m) {
    if (!m) return false;
    return typeof m.enabled === "boolean" ? m.enabled : !!(m.useMemory || m.generateMemory);
  }
  function memConfirmSpec(confirm) {
    const impacts = (state.memory && state.memory.impacts) || DEFAULT_MEM_IMPACTS;
    if (confirm.kind === "clear") {
      return {
        title: "清空全部偏好记忆？",
        effects: [
          "将永久删除您的对话偏好记录、对话摘要、待处理冲突和已拒绝项记录。",
          "后续 Ask Me、岗位打分和推荐新公司将不再带有当前提炼出的偏好。"
        ],
        retained: "硬性求职设置、简历、关注公司和整家屏蔽均不受影响。",
        cost: "不会增加额外费用。",
        okLabel: "确认清空"
      };
    }
    const key = confirm.kind === "platform"
      ? (confirm.nextVal ? "platformOn" : "platformOff")
      : (confirm.nextVal ? "memoryOn" : "memoryOff");
    const spec = impacts[key] || DEFAULT_MEM_IMPACTS[key];
    return { ...spec, okLabel: confirm.nextVal ? "确认开启" : "确认关闭" };
  }
  function loadMemory() {
    if (!API) return Promise.resolve();
    state.memoryLoading = true;
    return api("GET", "/api/memory").then(out => {
      if (!out || typeof out !== "object") return;
      state.memory = out;
      renderWhenIdle();
    }).catch(() => {}).finally(() => {
      state.memoryLoading = false;
    });
  }
  function loadMemoryConflicts(autoOpen = false) {
    if (!API) return Promise.resolve([]);
    return api("GET", "/api/memory/conflicts").then(out => {
      const items = (out && Array.isArray(out.items)) ? out.items : [];
      const dialogue = items.filter(c => c.source !== "behavior_divergence");
      const behavior = items.filter(c => c.source === "behavior_divergence");
      state.memoryConflicts = dialogue;
      state.behaviorConflicts = behavior;
      if (state.memoryConflictIdx >= dialogue.length) state.memoryConflictIdx = 0;
      if (state.behaviorAdviceIdx >= behavior.length) state.behaviorAdviceIdx = 0;
      if (state.memory) {
        state.memory = {
          ...state.memory,
          pendingConflicts: dialogue.length,
          pendingBehaviorConflicts: behavior.length
        };
      }
      if (autoOpen && dialogue.length && state.view !== "interview") {
        state.memoryConflictOpen = true;
        state.enter = "dialog";
      }
      renderWhenIdle();
      return items;
    }).catch(() => []);
  }
  function applyMemorySetting(nextVal) {
    state.memorySaving = true;
    render();
    api("PUT", "/api/memory/settings", { enabled: nextVal }).then(out => {
      state.memory = out;
      toast(nextVal ? "已开启记忆" : "已关闭记忆");
      refreshHides();
    }).catch(err => toast(err.message || "更新记忆设置失败")).finally(() => {
      state.memorySaving = false;
      render();
    });
  }
  function clearMemoryAll() {
    if (state.memorySaving) return;
    state.memorySaving = true;
    render();
    api("DELETE", "/api/memory/items").then(out => {
      if (out && out.memory) state.memory = out.memory;
      state.memoryConflicts = [];
      state.behaviorConflicts = [];
      state.memoryConflictOpen = false;
      state.behaviorAdviceOpen = false;
      toast("已清空全部偏好记忆");
    }).catch(err => toast(err.message || "清空失败")).finally(() => {
      state.memorySaving = false;
      render();
    });
  }
  function resolveMemoryConflict(decision, source = "dialogue") {
    const isBeh = source === "behavior";
    const items = isBeh ? state.behaviorConflicts : state.memoryConflicts;
    const idx = isBeh ? state.behaviorAdviceIdx : state.memoryConflictIdx;
    const c = items[idx];
    const busy = isBeh ? state.behaviorAdviceBusy : state.memoryConflictBusy;
    if (!c || busy) return;
    if (isBeh) state.behaviorAdviceBusy = true;
    else state.memoryConflictBusy = true;
    render();
    api("POST", `/api/memory/conflicts/${c.id}/${decision}`).then(res => {
      const next = items.filter(x => x.id !== c.id);
      if (isBeh) {
        state.behaviorConflicts = next;
        state.behaviorAdviceIdx = Math.min(state.behaviorAdviceIdx, Math.max(0, next.length - 1));
        if (state.memory) state.memory = { ...state.memory, pendingBehaviorConflicts: next.length };
      } else {
        state.memoryConflicts = next;
        state.memoryConflictIdx = Math.min(state.memoryConflictIdx, Math.max(0, next.length - 1));
        if (state.memory) state.memory = { ...state.memory, pendingConflicts: next.length };
      }
      if (decision === "apply") {
        if (res && res.settings) {
          const hadDraftDirty = unsavedSettings();
          const merged = { ...res.settings, following: state.following.map(f => f.name) };
          setSettings(merged);
          if (!hadDraftDirty) state.settingsDraft = cloneSettings(state.settings);
        }
        toast(res && res.rescore ? "已更新设置，正在对岗位重新评分" : "已更新设置");
        reloadJobs().then(() => renderWhenIdle());
        if (res && res.rescore) setTimeout(pollScoring, 1500);
        loadMemoryConflicts(false).then(() => {
          if (isBeh) {
            if (!state.behaviorConflicts.length) state.behaviorAdviceOpen = false;
          } else if (!state.memoryConflicts.length) {
            state.memoryConflictOpen = false;
          }
          render();
        });
      } else if (decision === "snooze") {
        toast("已暂缓该建议，30 天内不再提醒");
        if (isBeh) {
          if (!next.length) state.behaviorAdviceOpen = false;
        } else if (!next.length) {
          state.memoryConflictOpen = false;
        }
      } else if (decision === "reject_and_mute") {
        toast("已保持原设置，90 天内不再提醒此类");
        if (!next.length) state.behaviorAdviceOpen = false;
      } else {
        toast("已保留原设置，后续不再重复提醒该冲突");
        if (!next.length) state.memoryConflictOpen = false;
      }
    }).catch(err => {
      toast(err.message || "处理冲突失败");
      loadMemoryConflicts(false).then(() => {
        if (isBeh) {
          if (!state.behaviorConflicts.length) state.behaviorAdviceOpen = false;
        } else if (!state.memoryConflicts.length) {
          state.memoryConflictOpen = false;
        }
        render();
      });
    }).finally(() => {
      if (isBeh) state.behaviorAdviceBusy = false;
      else state.memoryConflictBusy = false;
      render();
    });
  }
  function renderBehaviorDivergenceBanner() {
    if (!state.behaviorConflicts.length) return "";
    const busy = state.behaviorAdviceBusy;
    return `
      <div id="behavior-divergence-banner" role="status" style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin:0 0 16px;padding:12px 16px;border-radius:14px;border:1px solid var(--line);background:var(--surface);color:var(--ink);font-size:13.5px;">
        <span style="display:inline-flex;align-items:center;gap:8px;">${icon("info", 16, "", 2.1)}<span>我们留意到您近期的操作与当前偏好设置略有不同，是否查看调整建议？</span></span>
        <span style="display:inline-flex;align-items:center;gap:8px;">
          <button type="button" class="pill pill-light pill-sm" data-action="beh-banner-snooze" ${busy ? "disabled" : ""}>暂不调整</button>
          <button type="button" class="pill pill-dark pill-sm" data-action="beh-advice-open" ${busy ? "disabled" : ""}>查看建议</button>
        </span>
      </div>`;
  }
  function renderBehaviorAdviceModal() {
    if (!state.behaviorAdviceOpen || !state.behaviorConflicts.length) return "";
    const list = state.behaviorConflicts;
    const idx = Math.min(state.behaviorAdviceIdx, list.length - 1);
    const c = list[idx];
    const enter = state.enter === "dialog" ? "is-entering" : "";
    const targetTitle = c.targetName ? `${c.settingLabel} · ${c.targetName}` : c.settingLabel;
    const meta = (c.evidence_meta && typeof c.evidence_meta === "object") ? c.evidence_meta : {};
    const stats = [];
    if (meta.distinct_companies > 0) stats.push(`涉及 ${meta.distinct_companies} 家公司`);
    if (meta.distinct_jobs > 0) stats.push(`涉及 ${meta.distinct_jobs} 个岗位`);
    if (meta.distinct_batches > 0) stats.push(`跨 ${meta.distinct_batches} 批次`);
    if (meta.distinct_days > 0) stats.push(`跨 ${meta.distinct_days} 天`);
    if (meta.targeted_hides > 0) stats.push(`其中 ${meta.targeted_hides} 家因同类原因被隐藏`);
    const samples = Array.isArray(meta.samples) ? meta.samples.filter(Boolean).slice(0, 5) : [];
    const imp = c.impact || {};
    const tags = [];
    if (imp.recomputeTotal) tags.push("重算总分");
    if (imp.foldedDelta > 0) tags.push(`新增折叠 ${imp.foldedDelta} 个可见岗位`);
    else if (imp.foldedDelta < 0) tags.push(`恢复 ${Math.abs(imp.foldedDelta)} 个岗位`);
    if (imp.rescore) tags.push("触发重新打分");
    if (!tags.length && c.impactNote) tags.push(c.impactNote);
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="beh-advice-close">
        <div class="dialog dialog-mem ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="beh-advice-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("sliders", 20, "", 2.1)}</span>
            <div><h2 id="beh-advice-title">偏好调整建议</h2><p>系统不会自动改写您的设置，您可以决定是否采纳</p></div>
            <button type="button" class="icon-btn icon-btn-lg" data-action="beh-advice-close" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="mem-conflict-body">
            <div class="mem-conflict-meta"><b>${esc(targetTitle)}</b></div>
            <div class="mem-diff">
              <div class="mem-diff-col"><span>当前设置</span><b>${esc(c.currentLabel || "未设置")}</b></div>
              <span class="mem-diff-arrow" aria-hidden="true">→</span>
              <div class="mem-diff-col is-next"><span>建议改为</span><b>${esc(c.suggestedLabel || "")}</b></div>
            </div>
            ${c.summary ? `<p class="mem-conflict-sum">${esc(c.summary)}</p>` : ""}
            ${stats.length ? `<div class="mem-impact-tags">${stats.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</div>` : ""}
            ${samples.length ? `<p class="mem-conflict-sum" style="margin-top:8px;">代表记录：<span data-no-i18n>${samples.map(s => esc(s)).join("、")}</span></p>` : ""}
            ${tags.length ? `<div class="mem-impact-tags">${tags.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</div>` : ""}
          </div>
          <div class="dialog-foot plat-cfg-foot">
            <button type="button" class="pill pill-ghost" data-action="beh-advice-mute" ${state.behaviorAdviceBusy ? "disabled" : ""}>保持原设置，不再提醒此类</button>
            <div class="plat-cfg-acts">
              <button type="button" class="pill pill-light" data-action="beh-advice-snooze" ${state.behaviorAdviceBusy ? "disabled" : ""}>暂不调整（30 天）</button>
              <button type="button" class="pill pill-dark" data-action="beh-advice-apply" ${state.behaviorAdviceBusy ? "disabled" : ""}>${state.behaviorAdviceBusy ? "处理中…" : "更新设置"}</button>
            </div>
          </div>
        </div>
      </div>`;
  }
  function renderMemoryConfirmModal() {
    if (!state.memoryConfirm) return "";
    const spec = memConfirmSpec(state.memoryConfirm);
    const enter = state.enter === "dialog" ? "is-entering" : "";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="mem-confirm-cancel">
        <div class="dialog dialog-mem ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="mem-confirm-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("info", 20, "", 2.1)}</span>
            <div><h2 id="mem-confirm-title">${esc(spec.title)}</h2><p>请确认以下影响后再继续操作</p></div>
            <button type="button" class="icon-btn icon-btn-lg" data-action="mem-confirm-cancel" aria-label="关闭">${icon("x", 18)}</button>
          </div>
          <div class="mem-confirm-body">
            <div class="mem-confirm-blk">
              <b>受影响的功能</b>
              <ul>${(spec.effects || []).map(x => `<li>${esc(x)}</li>`).join("")}</ul>
            </div>
            <div class="mem-confirm-blk"><b>仍会保留的内容</b><p>${esc(spec.retained || "")}</p></div>
            <div class="mem-confirm-blk"><b>费用影响</b><p>${esc(spec.cost || "")}</p></div>
          </div>
          <div class="dialog-foot plat-cfg-foot">
            <div class="plat-cfg-acts">
              <button type="button" class="pill pill-light" data-action="mem-confirm-cancel">取消</button>
              <button type="button" class="pill pill-dark" data-action="mem-confirm-ok">${esc(spec.okLabel || "确认")}</button>
            </div>
          </div>
        </div>
      </div>`;
  }
  function renderMemoryConflictModal() {
    if (!state.memoryConflictOpen || !state.memoryConflicts.length) return "";
    const list = state.memoryConflicts;
    const idx = Math.min(state.memoryConflictIdx, list.length - 1);
    const c = list[idx];
    const enter = state.enter === "dialog" ? "is-entering" : "";
    const targetTitle = c.targetName ? `${c.settingLabel} · ${c.targetName}` : c.settingLabel;
    const imp = c.impact || {};
    const tags = [];
    if (imp.recomputeTotal) tags.push("重算总分");
    if (imp.foldedDelta > 0) tags.push(`新增折叠 ${imp.foldedDelta} 个可见岗位`);
    else if (imp.foldedDelta < 0) tags.push(`恢复 ${Math.abs(imp.foldedDelta)} 个岗位`);
    if (imp.rescore) tags.push("触发重新打分");
    if (!tags.length && c.impactNote) tags.push(c.impactNote);
    const ts = c.createdAt ? String(c.createdAt).slice(0, 16).replace("T", " ") : "";
    return `
      <div class="scrim scrim-dialog ${enter}"></div>
      <div class="dialog-wrap" data-action="mem-conflict-later">
        <div class="dialog dialog-mem ${enter}" data-action="noop" role="dialog" aria-modal="true" aria-labelledby="mem-conflict-title">
          <div class="dialog-head">
            <span class="dialog-icon">${icon("sliders", 20, "", 2.1)}</span>
            <div><h2 id="mem-conflict-title">检测到偏好与当前设置冲突</h2><p>系统不会自动改写您的设置，请决定是否更新</p></div>
            <button type="button" class="icon-btn icon-btn-lg" data-action="mem-conflict-later" aria-label="稍后处理">${icon("x", 18)}</button>
          </div>
          <div class="mem-conflict-body">
            <div class="mem-conflict-meta">
              <b>${esc(targetTitle)}</b>
              ${list.length > 1 ? `<span class="mem-stepper">
                <button type="button" class="icon-btn" data-action="mem-conflict-prev" ${idx <= 0 ? "disabled" : ""} aria-label="上一条">${icon("chevronLeft", 15, "", 2.4)}</button>
                <em>${idx + 1} / ${list.length}</em>
                <button type="button" class="icon-btn" data-action="mem-conflict-next" ${idx >= list.length - 1 ? "disabled" : ""} aria-label="下一条">${icon("chevronRight", 15, "", 2.4)}</button>
              </span>` : ""}
            </div>
            <div class="mem-diff">
              <div class="mem-diff-col"><span>当前设置</span><b>${esc(c.currentLabel || "未设置")}</b></div>
              <span class="mem-diff-arrow" aria-hidden="true">→</span>
              <div class="mem-diff-col is-next"><span>建议改为</span><b>${esc(c.suggestedLabel || "")}</b></div>
            </div>
            ${c.summary ? `<p class="mem-conflict-sum">${esc(c.summary)}</p>` : ""}
            ${c.evidenceQuote ? `<blockquote class="mem-quote" data-no-i18n>${esc(c.evidenceQuote)}${ts ? `<cite>${esc(ts)}</cite>` : ""}</blockquote>` : ""}
            ${tags.length ? `<div class="mem-impact-tags">${tags.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</div>` : ""}
          </div>
          <div class="dialog-foot plat-cfg-foot">
            <button type="button" class="pill pill-ghost" data-action="mem-conflict-later">稍后处理</button>
            <div class="plat-cfg-acts">
              <button type="button" class="pill pill-light" data-action="mem-conflict-keep" ${state.memoryConflictBusy ? "disabled" : ""}>保留原设置</button>
              <button type="button" class="pill pill-dark" data-action="mem-conflict-apply" ${state.memoryConflictBusy ? "disabled" : ""}>${state.memoryConflictBusy ? "处理中…" : "更新设置"}</button>
            </div>
          </div>
        </div>
      </div>`;
  }

  function renderHides() {
    const { items, avoid = [], thinking } = state.hides;
    const days = Number(state.hides.retentionDays) || 3;
    if (!items.length) return "";
    return setGroup(`隐藏记录 · ${items.length}`, [
      avoid.length || thinking ? setRow("共同特征", `
        <p class="hid-sum">${esc(avoid.join("、"))}${thinking ? `${avoid.length ? " · " : ""}<span class="pick-wait" role="status"><i class="fdot is-new" aria-hidden="true"></i>正在归纳原因</span>` : ""}</p>`) : "",
      `<div class="hid-list">${items.map(h => renderHide(h, days)).join("")}</div>`
    ], `<span class="hid-note">单个隐藏岗位保留 ${days} 天（到期后移出隐藏，仍在招的岗位会重新回到看板）；整家公司隐藏持续保留，直至恢复。推荐与评分也会据此避开同类公司。</span>`);
  }
  function renderHide(h, days) {
    const what = [h.jobs > 1 ? `${h.jobs} 个岗位` : h.title, h.suggested ? "推荐的公司" : ""].filter(Boolean).join("、");
    return `
      <div class="hid-row">
        ${companyMark(h.company, h.logo)}
        <div class="hid-main"><b>${esc(h.company)}</b><span>${esc([what, h.whole ? "不再显示该公司" : `保留 ${days || 3} 天`].filter(Boolean).join(" · "))}</span></div>
        <p class="hid-why ${h.why ? "" : "is-open"}">${h.why ? `${h.guessed ? `<em>推测</em>` : ""}${esc(h.why)}` : "尚未说明原因"}</p>
        <div class="hid-acts">
          <button class="link-btn" data-action="edit-hide" data-id="${h.id}">${h.why && !h.guessed ? "修改" : "说明原因"}</button>
          <button class="link-btn" data-action="restore-hide" data-id="${h.id}">恢复</button>
        </div>
      </div>`;
  }
  function restoreHide(id) {
    const h = state.hides.items.find(x => String(x.id) === String(id));
    if (!h) return;
    const done = out => {
      ((out && out.back) || []).forEach(b => { if (b.kind === "job") state.hidden.delete(`job-${b.ref}`); });
      state.hides = { ...state.hides, items: state.hides.items.filter(x => x.id !== h.id) };
      render();
      toast(`已恢复 ${h.company}`);
      refreshHides();
      if (out && out.board) reloadJobs().then(() => render());
    };
    if (!API) return done();
    api("DELETE", `/api/hides/${h.id}?everywhere=true`).then(done).catch(err => toast(err.message));
  }
  function refuseTrait(trait) {
    state.hides = { ...state.hides, avoid: state.hides.avoid.filter(x => x !== trait) };
    render();
    api("POST", "/api/hides/refuse", { trait }).then(() => toast("已移除，后续不再据此判断")).catch(err => toast(err.message));
  }

  function toggleHide(id, button) {
    const hiding = !state.hidden.has(id);
    const apply = () => {
      if (hiding) {
        state.hidden.add(id);
        state.bookmarked.delete(id);
        state.liked.delete(id);
        if (state.drawerJobId === id) state.drawerJobId = null;
      } else {
        state.hidden.delete(id);
        toast("已恢复显示");
      }
      relayout();
      saveHide(id, hiding);
    };
    const card = button.closest(".card");
    if (card && !reducedMotion) {
      card.classList.add("is-leaving");
      setTimeout(apply, 210);
    } else {
      apply();
    }
  }

  function saveHide(id, hiding) {
    const job = state.jobs.find(j => j.id === id);
    if (!API) {
      if (!hiding || !job) return;
      const h = { id: Date.now(), kind: "job", ref: id.replace("job-", ""), company: shortName(job), title: job.title, jobs: 1, reasons: [], words: "", why: "", whole: false, nameless: /^某/.test(job.company) };
      state.hides = { ...state.hides, items: [h, ...state.hides.items] };
      askWhy(h, { undo: true });
      return;
    }
    api("POST", `/api/jobs/${id}/actions`, { kind: "hide", on: hiding }).then(out => {
      if (hiding && out && out.hide) askWhy(out.hide, { undo: true, twice: out.hide.whole });
      refreshHides();
      if (!hiding || (out && out.hide && out.hide.whole)) return reloadJobs().then(relayout);
    }).catch(() => toast("保存失败，请稍后重试"));
  }

  // A list the browser agent pastes in: [{"url": "...", "text": "<whole page>"}, ...]
  function pastedBatch(text) {
    if (!/^\s*\[/.test(text)) return null;
    try {
      const list = JSON.parse(text);
      return Array.isArray(list) && list.length && list.every(x => x && typeof x === "object") ? list : null;
    } catch (e) {
      return null;
    }
  }
  function clearAddDraft() {
    ["manual-url", "manual-company", "manual-title", "manual-jd"].forEach(k => { state.drafts[k] = ""; });
    state.manualCity = null;
    state.addOpen = false;
  }
  function importBatch(items) {
    state.adding = true;
    toast(`正在解析 ${items.length} 个岗位并评分…`);
    const host = u => String(u || "").toLowerCase();
    const body = { items: items.slice(0, 100).map(x => ({
      source: x.source || (host(x.url).includes("zhipin.com") ? "boss" : host(x.url).includes("maimai.cn") ? "maimai" : host(x.url).includes("linkedin.com") ? "linkedin" : "manual"),
      url: x.url || null, text: String(x.text || x.jd || ""), company: x.company || "", title: x.title || "", city: x.city || "", salary: x.salary || ""
    })) };
    api("POST", "/api/jobs/import", body)
      .then(res => {
        const known = new Set(state.jobs.map(j => j.id));
        res.jobs.filter(j => !known.has(j.id)).forEach(j => state.jobs.unshift(j));
        clearAddDraft();
        relayout();
        toast(`共导入 ${res.received} 个，新增 ${res.new} 个，收录 ${res.jobs.length} 个`);
      })
      .catch(err => toast(err.message || "导入失败，请稍后重试"))
      .finally(() => { state.adding = false; });
  }

  function addManualJob() {
    const d = state.drafts;
    const company = (d["manual-company"] || "").trim();
    const title = (d["manual-title"] || "").trim();
    const jd = (d["manual-jd"] || "").trim();
    const city = state.manualCity;
    const batch = API ? pastedBatch(jd) : null;
    if (batch) {
      if (!state.adding) importBatch(batch);
      return;
    }
    const readsPage = API && jd.length >= 30;
    if ((!company || !title) && !readsPage) {
      toast(API ? "请填写公司与岗位，或粘贴岗位页面内容" : "请填写公司与岗位");
      return;
    }
    const finish = job => {
      state.jobs.unshift(job);
      clearAddDraft();
      state.sheet = null;
      state.drawerJobId = job.id;
      state.enter = "drawer";
      relayout();
      loadFacts(job.id);
      loadJd(job.id);
      toast(`已加入看板：${job.companyShort || job.company} · ${job.title}`);
    };
    if (API) {
      if (state.adding) return;
      state.adding = true;
      toast(company && title && city ? "正在评分，约需 10 秒…" : "正在识别并评分，约需 20 秒…");
      api("POST", "/api/jobs", { company, title, city, url: (d["manual-url"] || "").trim() || null, jd })
        .then(finish)
        .catch(err => toast(err.message || "添加失败，请稍后重试"))
        .finally(() => { state.adding = false; });
      return;
    }
    const job = {
      id: `job-manual-${Date.now()}`,
      company,
      companyLogo: company.replace(/\s+/g, "").slice(0, 2).toUpperCase(),
      companyType: "模型公司",
      companySize: "规模待核实",
      companyDiscovery: "手动添加",
      title,
      city: city || "北京",
      remote: `${city || "北京"}线下`,
      visa: (city || "北京") !== "北京",
      level: "高级",
      directions: ["大模型算法", "后训练"],
      sourceType: "手动添加",
      sourceDetail: detectSource(d["manual-url"]),
      directKind: null,
      applyUrl: (d["manual-url"] || "").trim() || "https://example.com/job",
      postedAgo: "刚刚",
      postedHours: 0,
      dailyCurated: false,
      verdict: "可试",
      wlbTag: "自由度 待核实",
      wlbLevel: null,
      salaryHint: "暂无公开薪资数据",
      oneLine: jd ? jd.slice(0, 88) : "您手动添加的岗位，已完成初步评估。",
      scoresByResume: {
        "cn-posttrain": { total: 84, dims: { direction: 88, skills: 84, seniority: 82, reputation: 78, freedom: 78, constraints: 90 } },
        "en-harness": { total: 81, dims: { direction: 84, skills: 80, seniority: 82, reputation: 78, freedom: 78, constraints: 86 } }
      },
      analysis: {
        moves: [],
        jd: [jd || "补充职位描述后，将提取核心考察要点。"],
        reputation: {},
        freedom: {},
        pay: { refs: [] },
        interview: {},
        fitSummary: "已与您的简历完成初步对照。补充完整职位描述后，将生成逐项优化建议。"
      },
      rewritesByResume: {
        "cn-posttrain": { strategy: "将与该岗位最相关的训练、评测量化成果置于简历首屏。", items: [], gaps: ["补充完整职位描述后，将生成逐项优化建议。"] },
        "en-harness": { strategy: "Lead with reproducible evaluation and agent runtime metrics.", items: [], gaps: [] }
      }
    };
    state.jobs.unshift(job);
    clearAddDraft();
    state.sheet = null;
    state.drawerJobId = job.id;
    state.enter = "drawer";
    relayout();
    toast(`已加入看板：${company} · ${title}`);
  }

  /* ---------- Events ---------- */
  document.addEventListener("error", e => { // an icon that can't be loaded
    if (e.target instanceof Element && e.target.matches(".d-logo img")) e.target.outerHTML = icon("building", 22, "", 1.8);
  }, true);
  document.addEventListener("click", e => {
    // The click that ends a bubble drag is not a tap.
    if (bubbleJustDragged && e.target.closest(".chat-bubble")) {
      bubbleJustDragged = false;
      return;
    }
    // 确定删除 turns back into the trash can when anything else is clicked.
    if (state.sure && !e.target.closest(".del-btn.is-sure")) {
      state.sure = null;
      render();
    }
    // Clicking anywhere outside the filter popover closes it.
    if (state.filterOpen && !e.target.closest(".filter-pop, .filter-btn")) {
      state.filterOpen = false;
      state.openSelect = null;
      render();
    }
    if (state.openSelect && !e.target.closest(".csel-wrap")) {
      state.openSelect = null;
      render();
    }
    if (state.weightMenu && !e.target.closest(".wmenu, [data-action='set-weight']")) {
      state.weightMenu = null;
      render();
    }
    if (state.placeOpen && !e.target.closest(".place-wrap")) {
      state.placeOpen = false;
      syncPlaceMenu();
    }

    const el = e.target.closest("[data-action]");
    if (!el) return;
    if (el.dataset.action === "go-page") {
      if (e.metaKey || e.ctrlKey || e.shiftKey) return; // a new tab or window: the browser opens the address
      e.preventDefault();
    }
    const id = el.dataset.id;
    if (!ADMIN && MEMBER_BLOCKED.has(el.dataset.action)) {
      toast("仅限管理员操作");
      return;
    }

    switch (el.dataset.action) {
      case "noop":
        return;
      case "toggle-theme":
        switchTheme(el);
        break;
      case "toggle-lang":
        window.I18N?.toggle();
        break;
      case "set-seg":
        state.seg = el.dataset.val;
        relayout();
        break;
      case "set-sort":
        state.sortBy = el.dataset.val;
        relayout();
        break;
      case "toggle-new":
        state.fCond = state.fCond === "new" ? "" : "new";
        relayout();
        break;
      case "toggle-filter":
        state.filterOpen = !state.filterOpen;
        if (state.filterOpen) state.enter = "pop";
        else state.openSelect = null;
        render();
        break;
      case "csel-toggle": {
        const key = el.dataset.key;
        state.openSelect = state.openSelect === key ? null : key;
        render();
        break;
      }
      case "csel-pick": {
        const key = el.dataset.key;
        const val = el.dataset.val ?? "";
        state.openSelect = null;
        if (key === "bloggerKind") {
          state.bloggerKind = val === "hiring" ? "hiring" : "curator";
          render();
        } else if (key === "fCity" || key === "fSource" || key === "fCond") {
          state[key] = val;
          relayout();
        } else {
          render();
        }
        break;
      }
      case "reset-filters":
        state.seg = "all";
        state.fCity = "";
        state.fSource = "";
        state.fCond = "";
        state.sortBy = "match";
        state.search = "";
        relayout();
        break;
      case "show-all":
        state.showAll = !state.showAll;
        relayout();
        break;
      case "open-drawer":
        state.drawerJobId = id;
        state.sheet = null;
        state.enter = "drawer";
        render();
        loadFacts(id);
        loadJd(id);
        break;
      case "open-report":
        state.drawerJobId = null;
        state.sheet = "report";
        state.enter = "drawer";
        render();
        break;
      case "open-prefs":
        go("settings");
        break;
      case "open-sources":
        go("sources");
        break;
      case "go-page":
        go(el.dataset.val);
        break;
      case "set-jump":
        document.getElementById(`set-${el.dataset.val}`)?.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "start" });
        break;
      case "source-toggle": {
        const src = state.sources.find(x => x.key === el.dataset.key);
        if (!src || src.kind === "soon") break;
        const name = sourceSwitch(src);
        if (src.kind === "auto") {
          const on = !src.enabled;
          if (src.key === "x" && state.bloggerPick) state.bloggerPick = { ...state.bloggerPick, xEnabled: on };
          saveSources({ ...state.settings.sources, [name]: on }, on ? `已启用${src.name}` : `已停用${src.name}：停止检索，相关岗位不再显示`).catch(() => {});
          if (src.key === "x" && !on && src.state && src.state.running) api("POST", "/api/x/stop").catch(() => {});
        } else if (!src.enabled) {
          startLogin(src.key);
        } else {
          saveSources({ ...state.settings.sources, [name]: false }, `已停用${src.name}：停止检索，相关岗位不再显示`).catch(() => {});
          if (src.state && src.state.running) api("POST", `/api/agent/${src.key}/stop`).catch(() => {});
        }
        break;
      }
      case "source-login":
        startLogin(el.dataset.key, "login", true);
        break;
      case "source-check":
        startLogin(el.dataset.key, "check", true);
        break;
      case "source-xrun":
        api("POST", "/api/x/run").then(() => { toast("已开始检索 X，预计需要两至三分钟"); refreshSources(false); }).catch(err => toast(err.message));
        break;
      case "source-xstop":
        api("POST", "/api/x/stop").then(() => { toast("当前步骤完成后将停止检索 X"); refreshSources(false); }).catch(err => toast(err.message));
        break;
      case "source-xdisable": {
        const src = state.sources.find(x => x.key === "x");
        if (state.bloggerPick) state.bloggerPick = { ...state.bloggerPick, xEnabled: false };
        saveSources({ ...state.settings.sources, "X 直招": false }, "已停用 X 直招：停止检索，相关岗位不再显示").catch(() => {});
        if (src && src.state && src.state.running) api("POST", "/api/x/stop").catch(() => {});
        break;
      }
      case "source-run":
        api("POST", `/api/agent/${el.dataset.key}/run`).then(() => { toast("已开始检索，完成后将自动刷新"); refreshSources(false); }).catch(err => toast(err.message));
        break;
      case "source-stop":
        api("POST", `/api/agent/${el.dataset.key}/stop`).then(() => toast("当前页面浏览完成后将停止")).catch(err => toast(err.message));
        break;
      case "source-logout": {
        const src = state.sources.find(x => x.key === el.dataset.key);
        api("POST", `/api/agent/${el.dataset.key}/logout`).then(() => {
          toast(`已退出${src ? src.name : ""}，系统将不再使用您的账号进行检索`);
          return refreshSources(true);
        }).catch(err => toast(err.message));
        break;
      }
      case "source-clear":
        api("POST", `/api/agent/${el.dataset.key}/clear`).then(() => { toast("已恢复自动检索"); refreshSources(false); }).catch(err => toast(err.message));
        break;
      case "source-config":
        openSourceConfig(el.dataset.key);
        break;
      case "source-cfg-close":
        closeSourceModal();
        break;
      case "source-cfg-save":
        saveSourceModal();
        break;
      case "co-save":
        if (ADMIN) saveAdminCompany();
        break;
      case "co-edit":
        if (ADMIN) startEditCompany(el.dataset.id);
        break;
      case "co-cancel-edit":
        state.companyEdit = null;
        clearDraftPrefix("co-");
        render();
        break;
      case "co-toggle": {
        if (!ADMIN) break;
        const c = (state.companies || []).find(x => String(x.id) === String(el.dataset.id));
        if (!c) break;
        api("PATCH", `/api/admin/companies/${c.id}`, { active: !c.active }).then(() => {
          toast(c.active ? `已停用 ${c.name}` : `已启用 ${c.name}`);
          loadAdminCompanies();
          refreshSources(false);
        }).catch(err => toast(err.message || "操作失败"));
        break;
      }
      case "co-del": {
        if (!ADMIN || !pressedTwice(el)) break;
        api("DELETE", `/api/admin/companies/${el.dataset.key}`).then(res => {
          toast(res && res.message ? res.message : "已删除公司官网");
          loadAdminCompanies();
          refreshSources(false);
        }).catch(err => toast(err.message || "删除失败"));
        break;
      }
      case "cs-fold":
        state.customOpen = !state.customOpen;
        render();
        break;
      case "cs-modal-open":
        state.customOpen = true;
        state.enter = "dialog";
        render();
        break;
      case "cs-modal-close":
        state.customOpen = false;
        state.customForm = null;
        state.sure = null;
        clearDraftPrefix("cs-");
        render();
        break;
      case "blg-pick-open":
        if (API && !xActive()) break;
        state.bloggerPickOpen = true;
        state.enter = "dialog";
        render();
        if (state.bloggerPick && state.bloggerPick.looking) awaitNewBloggers();
        break;
      case "blg-pick-close":
        state.bloggerPickOpen = false;
        render();
        break;
      case "plat-modal-open":
        if (!API || !ADMIN) break;
        state.platformOpen = true;
        state.enter = "dialog";
        if (state.platformCfg) seedPlatformDrafts(state.platformCfg);
        else loadPlatformConfig(err => toast(err.message || "加载平台配置失败"));
        render();
        break;
      case "plat-modal-close":
        closePlatformModal();
        break;
      case "plat-adv-fold":
        state.platformAdvOpen = !state.platformAdvOpen;
        render();
        break;
      case "cs-new":
        openCustomForm(null);
        break;
      case "cs-edit": {
        const s = state.customSources.find(x => String(x.id) === String(el.dataset.id));
        if (s) openCustomForm(s);
        break;
      }
      case "cs-cancel":
        state.customForm = null;
        clearDraftPrefix("cs-");
        render();
        break;
      case "cs-save":
        saveCustomSource();
        break;
      case "cs-toggle": {
        const s = state.customSources.find(x => String(x.id) === String(el.dataset.id));
        if (!s) break;
        api("PUT", `/api/custom-sources/${s.id}`, { enabled: !s.enabled }).then(() => {
          toast(s.enabled ? `已停用 ${s.name}` : `已启用 ${s.name}`);
          loadSourcesExtras();
        }).catch(err => toast(err.message || "操作失败"));
        break;
      }
      case "cs-run":
        runCustomSourceNow(el.dataset.id);
        break;
      case "cs-del":
        if (!pressedTwice(el)) break;
        deleteFrom("customSources", x => String(x.id) === String(el.dataset.key), `/api/custom-sources/${el.dataset.key}`, () => toast("已删除自定义数据源"));
        break;
      case "plat-cfg-save":
        savePlatformConfig();
        break;
      case "plat-mem-toggle":
        state.memoryConfirm = { kind: "platform", nextVal: state.platformCfgFlags.memoryEnabled === false };
        state.enter = "dialog";
        if (!state.memory) loadMemory();
        render();
        break;
      case "plat-compact-toggle":
        state.platformCfgFlags = {
          ...state.platformCfgFlags,
          chatCompactEnabled: state.platformCfgFlags.chatCompactEnabled === false
        };
        render();
        break;
      case "mem-switch":
        if (!state.memory || !state.memory.platformEnabled) break;
        state.memoryConfirm = { kind: "memory", nextVal: !memoryIsOn(state.memory) };
        state.enter = "dialog";
        render();
        break;
      case "mem-clear-open":
        state.memoryConfirm = { kind: "clear", nextVal: false };
        state.enter = "dialog";
        render();
        break;
      case "mem-confirm-cancel":
        state.memoryConfirm = null;
        render();
        break;
      case "mem-confirm-ok": {
        const c = state.memoryConfirm;
        state.memoryConfirm = null;
        if (!c) { render(); break; }
        if (c.kind === "platform") {
          state.platformCfgFlags = { ...state.platformCfgFlags, memoryEnabled: !!c.nextVal };
          render();
        } else if (c.kind === "clear") {
          clearMemoryAll();
        } else {
          applyMemorySetting(!!c.nextVal);
        }
        break;
      }
      case "mem-conflict-open":
        state.enter = "dialog";
        if (state.memoryConflicts.length) {
          state.memoryConflictOpen = true;
          render();
        } else {
          loadMemoryConflicts(true);
        }
        break;
      case "mem-conflict-later":
        if (state.memoryConflicts.length) resolveMemoryConflict("snooze", "dialogue");
        else {
          state.memoryConflictOpen = false;
          render();
        }
        break;
      case "mem-conflict-prev":
        state.memoryConflictIdx = Math.max(0, state.memoryConflictIdx - 1);
        render();
        break;
      case "mem-conflict-next":
        state.memoryConflictIdx = Math.min(state.memoryConflicts.length - 1, state.memoryConflictIdx + 1);
        render();
        break;
      case "mem-conflict-keep":
        resolveMemoryConflict("keep", "dialogue");
        break;
      case "mem-conflict-apply":
        resolveMemoryConflict("apply", "dialogue");
        break;
      case "beh-advice-open":
        state.enter = "dialog";
        if (state.behaviorConflicts.length) {
          state.behaviorAdviceOpen = true;
          render();
        } else {
          loadMemoryConflicts(false).then(() => {
            if (state.behaviorConflicts.length) state.behaviorAdviceOpen = true;
            render();
          });
        }
        break;
      case "beh-advice-close":
        state.behaviorAdviceOpen = false;
        render();
        break;
      case "beh-banner-snooze":
      case "beh-advice-snooze":
        resolveMemoryConflict("snooze", "behavior");
        break;
      case "beh-advice-mute":
        resolveMemoryConflict("reject_and_mute", "behavior");
        break;
      case "beh-advice-apply":
        resolveMemoryConflict("apply", "behavior");
        break;
      case "login-go":
        if (state.login) {
          openLive(state.login.key, state.login.mode);
          render();
        }
        break;
      case "login-done":
        if (state.login) {
          const key = state.login.key;
          api("POST", `/api/agent/${key}/loggedin`).then(() => finishLogin(key)).catch(err => toast(err.message));
        }
        break;
      case "check-done":
        if (state.login) {
          const key = state.login.key;
          api("POST", `/api/agent/${key}/clear`).then(() => { closeLogin(); toast("已恢复自动检索"); refreshSources(false); }).catch(err => toast(err.message));
        }
        break;
      case "login-close":
        closeLogin();
        break;
      case "acct-edit":
        state.acctEdit = el.dataset.val || null;
        if (state.acctEdit !== "email") state.emailStep = null;
        if (state.acctEdit === "nickname") state.drafts["acct-nickname"] = USER.nickname || "";
        render();
        document.getElementById(state.acctEdit === "nickname" ? "acct-nickname" : state.acctEdit === "email" ? "bind-email" : USER.hasPassword ? "pw-old" : "pw-new")?.focus({ preventScroll: true });
        break;
      case "acct-nickname-save": {
        const nickname = (state.drafts["acct-nickname"] || "").trim();
        if (!nickname) {
          toast("请输入昵称");
          break;
        }
        api("PUT", "/api/me", { nickname }).then(res => {
          USER.nickname = res.nickname;
          state.acctEdit = null;
          render();
          toast("昵称已更新");
        }).catch(err => toast(err.message));
        break;
      }
      case "bind-email-code":
        bindEmailCode();
        break;
      case "bind-email-verify":
        bindEmailVerify();
        break;
      case "acct-unbind": {
        const kind = el.dataset.key;
        if ((kind !== "email" && kind !== "github") || !pressedTwice(el)) break;
        const label = kind === "email" ? "邮箱" : "GitHub";
        api("DELETE", `/api/me/${kind}`).then(() => {
          USER[kind] = null;
          if (kind === "email") state.emailStep = null;
          render();
          toast(`已解绑${label}`);
        }).catch(err => toast(err.message));
        break;
      }
      case "feedback-send":
        sendFeedback();
        break;
      case "acct-password-save": {
        const oldPw = state.drafts["pw-old"] || "";
        const newPw = state.drafts["pw-new"] || "";
        if ((USER.hasPassword && !oldPw) || newPw.length < 8) {
          toast(USER.hasPassword && !oldPw ? "请输入原密码" : "新密码不得少于 8 位");
          break;
        }
        api("POST", "/api/auth/password", { old: oldPw, new: newPw }).then(() => {
          state.drafts["pw-old"] = "";
          state.drafts["pw-new"] = "";
          const first = !USER.hasPassword;
          USER.hasPassword = true;
          state.acctEdit = null;
          render();
          toast(first ? `密码设置成功，可使用账号 ${USER.username} 登录` : "密码已更新，其他设备已退出登录");
        }).catch(err => toast(err.message));
        break;
      }
      case "acct-logout":
        api("POST", "/api/auth/logout").finally(() => { location.href = "/login"; });
        break;
      case "acct-approve":
        api("POST", `/api/accounts/${id}/approve`).then(() => { toast("已审核通过，该账号可以登录"); loadPlatform(); }).catch(err => toast(err.message));
        break;
      case "acct-remove":
        if (String(state.removeId) !== String(id)) {
          state.removeId = Number(id);
          render();
          break;
        }
        api("POST", `/api/accounts/${id}/remove`).then(() => { state.removeId = null; toast("已移除该账号及其全部数据"); loadPlatform(); }).catch(err => toast(err.message));
        break;
      case "acct-role": {
        const admin = el.dataset.val === "1";
        api("POST", `/api/accounts/${id}/role`, { admin }).then(() => { toast(admin ? "已设为管理员" : "已设为成员"); loadPlatform(); }).catch(err => toast(err.message));
        break;
      }
      case "plat-tab":
        state.platformTab = el.dataset.val;
        render();
        break;
      case "plat-runs-more":
        loadMoreRuns();
        break;
      case "plat-events-more":
        loadMoreEvents();
        break;
      case "plat-reply":
        state.replyId = id ? Number(id) : null;
        render();
        if (id) document.getElementById(`reply-${id}`)?.focus({ preventScroll: true });
        break;
      case "plat-reply-send": {
        const text = (state.drafts[`reply-${id}`] || "").trim();
        if (!text) {
          toast("请输入回复内容");
          break;
        }
        api("POST", `/api/admin/feedback/${id}/reply`, { text }).then(item => {
          state.drafts[`reply-${id}`] = "";
          state.replyId = null;
          if (state.platform) state.platform.feedback = state.platform.feedback.map(f => f.id === item.id ? { ...f, ...item } : f);
          render();
          toast("回复已发送，对方可在设置页面查看");
        }).catch(err => toast(err.message));
        break;
      }
      case "plat-done": {
        const status = el.dataset.val;
        api("POST", `/api/admin/feedback/${id}/status`, { status }).then(item => {
          if (state.platform) state.platform.feedback = state.platform.feedback.map(f => f.id === item.id ? { ...f, ...item } : f);
          render();
        }).catch(err => toast(err.message));
        break;
      }
      case "close-drawer":
        closeDrawer();
        break;
      case "detail-tab":
        state.detailTab = el.dataset.tab;
        render();
        break;
      case "toggle-fact": {
        const key = el.dataset.key;
        toggleSet(state.openFacts, key);
        if (state.openFacts.has(key) && key.endsWith(":jdText")) {
          const jid = key.slice(0, -":jdText".length);
          if (API && !state.jdByJob[jid]) loadJd(jid);
        }
        render();
        break;
      }
      case "set-jd-lang":
        if (state.jdByJob[id]) {
          state.jdByJob[id] = { ...state.jdByJob[id], showOriginal: el.dataset.val === "orig" };
          render();
        }
        break;
      case "translate-jd":
        loadJd(id, { start: true });
        render();
        break;
      case "retry-jd":
        loadJd(id, { retry: true });
        render();
        break;
      case "select-resume":
        state.resumeByJob[id] = el.dataset.resume;
        render();
        break;
      case "toggle-book":
        if (state.bookmarked.has(id)) {
          state.bookmarked.delete(id);
          toast("已取消收藏");
          saveAction(id, "bookmark", false);
        } else {
          state.bookmarked.add(id);
          state.hidden.delete(id);
          state.popId = id;
          toast("已收藏");
          saveAction(id, "bookmark", true);
        }
        render();
        break;
      case "toggle-like":
        if (state.liked.has(id)) {
          state.liked.delete(id);
          toast("已取消「高度匹配」标记");
          saveAction(id, "like", false);
        } else {
          state.liked.add(id);
          state.hidden.delete(id);
          toast("已标记为高度匹配，将用于优化推荐");
          saveAction(id, "like", true);
        }
        render();
        break;
      case "toggle-hide":
        toggleHide(id, el);
        break;
      case "why-pick": {
        const list = state.asking.reasons, x = el.dataset.val;
        answerWhy({ reasons: list.includes(x) ? list.filter(y => y !== x) : [...list, x] });
        break;
      }
      case "why-whole":
        answerWhy({ whole: !state.asking.whole });
        break;
      case "why-undo":
        undoHide();
        break;
      case "why-close":
        closeWhy();
        break;
      case "why-done": {
        const a = state.asking, said = a.whole || a.reasons.length || (state.drafts["why-words"] || "").trim();
        closeWhy();
        if (said) toast("已记录，后续推荐将予以参考");
        break;
      }
      case "edit-hide":
        askWhy(state.hides.items.find(x => String(x.id) === id), { everywhere: true });
        break;
      case "restore-hide":
        restoreHide(id);
        break;
      case "refuse-trait":
        refuseTrait(el.dataset.val);
        break;
      case "open-hides":
        go("settings");
        requestAnimationFrame(() => document.getElementById("set-hidden")?.scrollIntoView({ block: "start" }));
        break;
      case "open-feishu":
        state.feishuIds = [id];
        state.enter = "dialog";
        render();
        break;
      case "open-feishu-batch":
        if (!state.bookmarked.size) {
          toast("请至少收藏 1 个岗位");
          return;
        }
        state.feishuIds = [...state.bookmarked];
        state.enter = "dialog";
        render();
        break;
      case "close-feishu":
        state.feishuIds = null;
        render();
        break;
      case "confirm-feishu": {
        const fresh = state.feishuIds.filter(x => !state.pushed.has(x));
        if (API) {
          if (state.pushing) return;
          state.pushing = true;
          el.disabled = true;
          api("POST", "/api/feishu/push", { ids: fresh })
            .then(res => {
              fresh.forEach(x => state.pushed.add(x));
              state.feishuIds = null;
              render();
              toast(res.skipped ? `已写入飞书 ${res.created} 条，${res.skipped} 条已存在` : `已写入飞书 ${res.created} 条`);
            })
            .catch(err => { el.disabled = false; toast(err.message || "写入飞书失败，请稍后重试"); })
            .finally(() => { state.pushing = false; });
          return;
        }
        fresh.forEach(x => state.pushed.add(x));
        state.feishuIds = null;
        render();
        toast(`已写入飞书 ${fresh.length} 条（演示）`);
        break;
      }
      case "toggle-place":
        state.placeOpen = !state.placeOpen;
        syncPlaceMenu();
        if (state.placeOpen) document.getElementById("own-cities")?.focus({ preventScroll: true });
        break;
      case "pick-place":
        addOwn("cities", el.dataset.val);
        break;
      case "set-weight": {
        const cur = state.weightMenu;
        const field = el.dataset.field, key = el.dataset.key;
        state.weightMenu = cur && cur.field === field && cur.key === key ? null : { field, key };
        render();
        break;
      }
      case "pick-weight": {
        const d = editDraft()[el.dataset.field];
        d[el.dataset.key] = Number(el.dataset.val);
        state.weightMenu = null;
        render();
        break;
      }
      case "set-flag": {
        const d = editDraft()[el.dataset.field];
        d[el.dataset.key] = !d[el.dataset.key];
        render();
        break;
      }
      case "set-choice":
        editDraft()[el.dataset.field] = el.dataset.val;
        render();
        break;
      case "set-switch": {
        const d = editDraft();
        if (el.dataset.key) d[el.dataset.field][el.dataset.key] = !d[el.dataset.field][el.dataset.key];
        else d[el.dataset.field] = !d[el.dataset.field];
        render();
        break;
      }
      case "remove-tag": {
        const d = editDraft();
        d[el.dataset.field] = d[el.dataset.field].filter(x => x !== el.dataset.val);
        render();
        break;
      }
      case "remove-own": {
        const d = editDraft();
        const field = el.dataset.field;
        if (field === "following") d[field] = (d[field] || []).filter(x => x !== el.dataset.key);
        else {
          d[field] = { ...d[field] };
          delete d[field][el.dataset.key];
        }
        render();
        break;
      }
      case "clear-salary-floor": {
        const d = editDraft();
        d.salaryFloor = 0;
        const cur = Math.max(0, Number(d.currentSalary) || 0);
        const slider = document.getElementById("set-salary");
        if (slider) {
          slider.value = "0";
          slider.style.setProperty("--pct", "0%");
        }
        const readout = document.getElementById("set-salary-readout");
        if (readout) readout.innerHTML = salaryReadout(cur, 0, unitOf(d));
        paintSetFoot();
        break;
      }
      case "reset-settings":
        state.settingsDraft = cloneSettings(state.settings);
        state.weightMenu = null;
        render();
        break;
      case "save-settings":
        saveSettings();
        break;
      case "new-chat":
        if (state.sending) break;
        state.conv = null;
        state.histOpen = false;
        state.picks.clear();
        state.files = [];
        render();
        document.getElementById("chat-input")?.focus({ preventScroll: true });
        break;
      case "toggle-history":
        if (state.sending) break;
        state.histOpen = !state.histOpen;
        if (state.histOpen) loadConversations();
        render();
        break;
      case "del-conv": {
        const cid = Number(el.dataset.key);
        if (pressedTwice(el)) deleteFrom("convs", c => c.id === cid, `/api/chat/conversations/${cid}`, () => {
          if (!state.conv || state.conv.id !== cid) return;
          state.conv = null; // it was the open one
          render();
        });
        break;
      }
      case "del-blogger": {
        const name = el.dataset.key;
        if (pressedTwice(el)) deleteFrom("bloggers", b => b.username === name, `/api/bloggers/${encodeURIComponent(name)}`, unfollowed);
        break;
      }
      case "open-conv":
        openConversation(id);
        break;
      case "go-board":
        // Leaving an interview started again from 设置: nothing changes until 确认并开始匹配.
        state.conv = null;
        state.picks.clear();
        state.files = [];
        go("board");
        break;
      case "iv-talk":
        state.ivTalk = true;
        render();
        document.getElementById("chat-input")?.focus({ preventScroll: true });
        break;
      case "attach":
        askBeforeUpload(null);
        break;
      case "privacy-ok":
        agreePrivacy();
        break;
      case "privacy-cancel":
        state.privacy = null;
        render();
        break;
      case "remove-file":
        state.files.splice(Number(id), 1);
        render();
        break;
      case "pick-choice": {
        const msgs = state.conv ? state.conv.messages : [];
        const open = openQuestion(msgs);
        const val = el.dataset.val;
        if (!open) break;
        if (!open.multi) {
          state.picks.clear();
          state.picks.add(val);
          sendToAgent(state.drafts["chat-input"]);
          break;
        }
        toggleSet(state.picks, val);
        render();
        break;
      }
      case "send-main":
        sendToAgent(state.drafts["chat-input"]);
        break;
      case "quick-main":
        sendToAgent(el.dataset.text);
        break;
      case "proposal-apply":
        decideServerProposal(id, "apply");
        break;
      case "proposal-dismiss":
        decideServerProposal(id, "dismiss");
        break;
      case "confirm-draft":
        confirmInterview();
        break;
      case "redo-interview":
        startInterview(true);
        break;
      case "start-tour":
        startTour(true);
        break;
      case "tour-prev":
        stepTour(-1);
        break;
      case "tour-next":
        stepTour(1);
        break;
      case "tour-skip":
      case "tour-done":
        finishTour(true);
        break;
      case "open-chat":
        state.chatOpen = true;
        state.enter = "chat";
        render();
        break;
      case "close-chat":
        state.chatOpen = false;
        state.enter = "fab";
        render();
        break;
      case "send-chat":
        sendChat(state.drafts["chat-input"]);
        break;
      case "quick-chat":
        sendChat(el.dataset.text);
        break;
      case "apply-proposal":
        applyProposal(id, true);
        break;
      case "accept-company":
        decideCompany(id, "accept");
        break;
      case "add-blogger":
        addBlogger();
        break;
      case "accept-blogger":
        decideBlogger(id, "accept");
        break;
      case "dismiss-blogger":
        decideBlogger(id, "dismiss");
        break;
      case "next-bloggers":
        nextBloggers(el.dataset.val === "end");
        break;
      case "toggle-draft-pick":
        toggleSet(state.draftDropped, el.dataset.val);
        render();
        break;
      case "next-companies":
        nextCompanies(el.dataset.val === "end");
        break;
      case "dismiss-company":
        decideCompany(id, "dismiss");
        break;
      case "dismiss-proposal":
        applyProposal(id, false);
        break;
      case "copy-msg": {
        const m = state.chat.find(x => x.id === id);
        if (m?.email) copyText(m.email, "已复制邮件");
        break;
      }
      case "ask-about": {
        const job = state.jobs.find(j => j.id === id);
        if (!job) return;
        state.drawerJobId = null;
        state.sheet = null;
        state.chatOpen = true;
        state.enter = "chat";
        if (CHAT_APP) {
          if (state.sending) {
            render();
            toast("上一条消息正在回复，请稍候");
            break;
          }
          state.conv = null; // a fresh conversation about this job
          state.histOpen = false;
          state.askJob = job.id;
        }
        sendChat(`请说明「${shortName(job)} · ${job.title}」的评分依据，并提供准备建议`);
        break;
      }
      case "accept-pref":
        resolvePref(id, true, el);
        break;
      case "ignore-pref":
        resolvePref(id, false, el);
        break;
      case "open-add":
        state.addOpen = true;
        state.enter = "add";
        render();
        break;
      case "close-add":
        state.addOpen = false;
        render();
        break;
      case "manual-city":
        state.manualCity = state.manualCity === el.dataset.val ? null : el.dataset.val; // tap again to let the page decide
        render();
        break;
      case "submit-manual":
        addManualJob();
        break;
    }
  });

  // Search re-renders the board. Skip while an IME is composing so pinyin input isn't cut off.
  function rerenderSearch() {
    const cur = document.getElementById("job-search");
    const pos = cur ? cur.selectionStart : null;
    relayout();
    const next = document.getElementById("job-search");
    if (next) {
      next.focus({ preventScroll: true });
      if (pos != null) next.setSelectionRange(pos, pos);
    }
  }

  document.addEventListener("focusin", e => {
    if (e.target && e.target.id === "own-cities" && PLACE_ITEMS.length && !state.placeOpen) {
      state.placeOpen = true;
      syncPlaceMenu();
    }
  });

  document.addEventListener("input", e => {
    const t = e.target;
    if (t.id === "job-search") {
      state.search = t.value;
      if (!e.isComposing) rerenderSearch();
      return;
    }
    if (t.dataset && "draft" in t.dataset) state.drafts[t.id] = t.value;
    if (t.id === "chat-input") autoGrow(t);
    if (t.id === "set-salary") {
      const pct = Math.max(0, Math.min(100, Number(t.value) || 0));
      const d = editDraft();
      const cur = Math.max(0, Number(d.currentSalary) || 0);
      const v = cur > 0 ? Math.round(cur * salaryRatioFromPos(pct) * 10) / 10 : 0;
      d.salaryFloor = v;
      t.style.setProperty("--pct", `${pct}%`);
      const readout = document.getElementById("set-salary-readout");
      if (readout) readout.innerHTML = salaryReadout(cur, v, unitOf(d));
      paintSetFoot();
      return;
    }
    if (t.id === "set-current-salary") {
      const raw = t.value.trim();
      const parsed = raw === "" ? 0 : Number(raw);
      const v = Number.isFinite(parsed) && parsed > 0 ? Math.min(parsed, 1e9) : 0;
      const d = editDraft();
      const cur = Number.isInteger(v) ? v : Math.round(v * 10) / 10;
      d.currentSalary = cur;
      const u = unitOf(d);
      const floor = Math.max(0, Number(d.salaryFloor) || 0);
      const pct = salaryPosFromFloor(cur, floor);
      const slider = document.getElementById("set-salary");
      if (slider) {
        slider.disabled = !(cur > 0);
        slider.value = String(pct);
        slider.style.setProperty("--pct", `${pct}%`);
      }
      const readout = document.getElementById("set-salary-readout");
      if (readout) readout.innerHTML = salaryReadout(cur, floor, u);
      const scale = document.getElementById("set-salary-scale");
      if (scale) scale.innerHTML = salaryScaleMarks(cur, u).map(m => `<span>${m}</span>`).join("");
      paintSetFoot();
      return;
    }
    if (t.id === "set-wlb") {
      const v = wlbScoreOf(t.value);
      const d = editDraft();
      d.wlbMin = v;
      t.style.setProperty("--pct", `${v}%`);
      const label = document.getElementById("set-wlb-val");
      if (label) label.textContent = wlbLabel(v);
      paintSetFoot();
      return;
    }
    if (t.dataset && t.dataset.ownField === "cities" && PLACE_ITEMS.length) {
      state.placeQuery = t.value;
      state.placeOpen = true;
      syncPlaceMenu();
      return;
    }
    if (t.id === "manual-url") {
      // Light up the detected source chip without re-rendering, so typing isn't interrupted.
      const src = detectSource(t.value);
      document.querySelectorAll("[data-source-chip]").forEach(chip => chip.classList.toggle("is-on", chip.dataset.sourceChip === src));
    }
  });

  // The 筛选 dropdowns (and the city of 添加 a job).
  document.addEventListener("change", e => {
    const t = e.target;
    if (t && t.dataset && t.dataset.srcFlag && state.sourceModal) {
      state.sourceModal.flags[t.dataset.srcFlag] = !!t.checked;
      return;
    }
    if (t && t.dataset && t.dataset.platFlag) {
      state.platformCfgFlags[t.dataset.platFlag] = !!t.checked;
      return;
    }
    if (t && t.id === "set-current-salary") {
      const d = editDraft();
      const cur = Math.max(0, Number(d.currentSalary) || 0);
      d.currentSalary = cur;
      if (cur > 0 && (d.salaryFloor || 0) > cur * 2) d.salaryFloor = Math.round(cur * 2 * 10) / 10;
      t.value = cur ? String(cur) : "";
      const u = unitOf(d);
      const floor = Math.max(0, Number(d.salaryFloor) || 0);
      const pct = salaryPosFromFloor(cur, floor);
      const slider = document.getElementById("set-salary");
      if (slider) {
        slider.disabled = !(cur > 0);
        slider.value = String(pct);
        slider.style.setProperty("--pct", `${pct}%`);
      }
      const readout = document.getElementById("set-salary-readout");
      if (readout) readout.innerHTML = salaryReadout(cur, floor, u);
      const scale = document.getElementById("set-salary-scale");
      if (scale) scale.innerHTML = salaryScaleMarks(cur, u).map(m => `<span>${m}</span>`).join("");
      paintSetFoot();
      return;
    }
    const sel = t.closest && t.closest("select[data-select]");
    if (!sel) return;
    const key = sel.dataset.select;
    if (key === "manualCity") {
      state.manualCity = sel.value || null;
      return;
    }
    if (key === "salaryUnit") { // keep about the same amounts in the new unit
      const d = editDraft();
      const from = unitOf(d);
      const to = UNITS.find(u => u.key === sel.value) || from;
      const convert = val => {
        const cny = (val || 0) * from.cnyYear;
        if (!cny) return 0;
        const scaled = cny / to.cnyYear;
        return to.step >= 10 ? Math.round(scaled) : Math.round(scaled * 10) / 10;
      };
      d.salaryUnit = to.key;
      d.currentSalary = convert(d.currentSalary);
      d.salaryFloor = convert(d.salaryFloor);
      if (d.currentSalary > 0 && d.salaryFloor > d.currentSalary * 2) d.salaryFloor = Math.round(d.currentSalary * 2 * 10) / 10;
      render();
      return;
    }
    if (key === "homeCountry") {
      editDraft().homeCountry = sel.value;
      render();
      return;
    }
    if (key === "bloggerKind") {
      state.bloggerKind = sel.value === "hiring" ? "hiring" : "curator";
      return;
    }
    if (key === "csKind" && state.customForm) {
      state.customForm.kind = sel.value;
      render();
      return;
    }
    state[key] = sel.value;
    relayout();
  });

  document.addEventListener("compositionstart", () => { composing = true; });
  document.addEventListener("compositionend", e => {
    composing = false;
    if (e.target.id === "job-search") {
      state.search = e.target.value;
      rerenderSearch();
      return;
    }
    if (renderPending) {
      renderPending = false;
      render();
    }
  });

  document.addEventListener("keydown", e => {
    const active = document.activeElement;
    const tag = active?.tagName;
    const typing = tag === "INPUT" || tag === "TEXTAREA" || active?.isContentEditable;
    // Enter sends a chat message or adds a tag; Shift+Enter and IME confirmation are left alone.
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
      if (active?.id === "chat-input") {
        e.preventDefault();
        sendChat(active.value);
        return;
      }
      if (active?.id === "why-words") {
        e.preventDefault();
        document.querySelector('[data-action="why-done"]')?.click();
        return;
      }
      if (active?.dataset?.tagField) {
        e.preventDefault();
        addTag(active.dataset.tagField, active.value);
        return;
      }
      if (active?.id === "blogger-input") {
        e.preventDefault();
        addBlogger();
        return;
      }
      if (active?.dataset?.ownField) {
        e.preventDefault();
        if (active.dataset.ownField === "cities" && PLACE_ITEMS.length && !placeLabel(active.value)) {
          const hits = filteredPlaces(active.value);
          if (hits.length === 1) { addOwn("cities", hits[0].label); return; }
        }
        addOwn(active.dataset.ownField, active.value);
        return;
      }
    }
    if (e.key === "Escape") {
      if (state.asking) {
        closeWhy();
      } else if (state.tour) {
        finishTour(true);
      } else if (state.privacy) {
        state.privacy = null;
        render();
      } else if (state.login) {
        closeLogin();
      } else if (state.sourceModal) {
        closeSourceModal();
      } else if (state.customOpen) {
        state.customOpen = false;
        state.customForm = null;
        state.sure = null;
        clearDraftPrefix("cs-");
        render();
      } else if (state.platformOpen) {
        closePlatformModal();
      } else if (state.bloggerPickOpen) {
        state.bloggerPickOpen = false;
        render();
      } else if (state.addOpen) {
        state.addOpen = false;
        render();
      } else if (state.feishuIds) {
        state.feishuIds = null;
        render();
      } else if (state.drawerJobId || state.sheet) {
        closeDrawer();
      } else if (state.openSelect) {
        state.openSelect = null;
        render();
      } else if (state.weightMenu) {
        state.weightMenu = null;
        render();
      } else if (state.placeOpen) {
        state.placeOpen = false;
        syncPlaceMenu();
      } else if (state.filterOpen) {
        state.filterOpen = false;
        render();
      } else if (state.chatOpen && state.histOpen) {
        state.histOpen = false;
        render();
      } else if (state.chatOpen) {
        state.chatOpen = false;
        state.enter = "fab";
        render();
      } else if (typing) {
        active.blur();
      }
      return;
    }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (state.tour) {
      if (e.key === "ArrowRight" || e.key === "Enter") { e.preventDefault(); stepTour(1); return; }
      if (e.key === "ArrowLeft") { e.preventDefault(); stepTour(-1); return; }
    }
    if ((e.key === "Enter" || e.key === " ") && e.target.matches?.('[role="button"][data-action]')) {
      e.preventDefault();
      e.target.click();
    }
  });

  // Files dropped on the interview or on the Ask Me panel go with the next message. Dropped anywhere else they are
  // ignored, instead of the browser leaving the board to open them.
  const dragsFiles = e => Array.from(e.dataTransfer?.types || []).includes("Files");
  function dropZone(e) { return e.target instanceof Element ? e.target.closest("[data-drop]") : null; }
  function clearDrop(except) { document.querySelectorAll("[data-drop].is-over").forEach(z => { if (z !== except) z.classList.remove("is-over"); }); }
  document.addEventListener("dragover", e => {
    if (!CHAT_APP || !dragsFiles(e)) return;
    e.preventDefault();
    const zone = dropZone(e);
    e.dataTransfer.dropEffect = zone ? "copy" : "none";
    clearDrop(zone);
    if (zone) zone.classList.add("is-over");
  });
  document.addEventListener("dragleave", e => {
    if (!CHAT_APP) return;
    const zone = dropZone(e);
    if (zone && !zone.contains(e.relatedTarget)) zone.classList.remove("is-over");
  });
  document.addEventListener("drop", e => {
    if (!CHAT_APP || !dragsFiles(e)) return;
    e.preventDefault();
    const zone = dropZone(e);
    clearDrop(null);
    if (zone && e.dataTransfer.files.length) askBeforeUpload([...e.dataTransfer.files]);
  });

  // Ask Me bubble: follow the pointer while dragging, then spring to the nearer screen edge.
  document.addEventListener("pointerdown", e => {
    const el = e.target.closest(".chat-bubble");
    if (!el || e.button !== 0) return;
    const r = el.getBoundingClientRect();
    bubbleDrag = { el, id: e.pointerId, ox: e.clientX - r.left, oy: e.clientY - r.top, sx: e.clientX, sy: e.clientY, x: r.left, y: r.top, moved: false };
    bubbleJustDragged = false;
    try { el.setPointerCapture(e.pointerId); } catch (err) { /* synthetic events have no live pointer */ }
  });
  document.addEventListener("pointermove", e => {
    const d = bubbleDrag;
    if (!d || e.pointerId !== d.id) return;
    if (!d.moved && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) < 5) return;
    d.moved = true;
    const w = viewW();
    d.x = Math.min(Math.max(e.clientX - d.ox, 4), w - BUBBLE - 4);
    d.y = Math.min(Math.max(e.clientY - d.oy, 4), window.innerHeight - BUBBLE - 4);
    d.el.classList.add("is-dragging");
    d.el.classList.remove("is-entering");
    d.el.classList.toggle("on-left", d.x + BUBBLE / 2 < w / 2);
    d.el.style.setProperty("--bx", `${d.x}px`);
    d.el.style.setProperty("--by", `${d.y}px`);
  });
  function endBubbleDrag(e) {
    const d = bubbleDrag;
    if (!d || e.pointerId !== d.id) return;
    bubbleDrag = null;
    if (!d.moved) return; // a plain tap: the click handler opens the chat
    bubbleJustDragged = true;
    setTimeout(() => { bubbleJustDragged = false; }, 0);
    state.bubble = { side: d.x + BUBBLE / 2 < viewW() / 2 ? "left" : "right", y: clampBubbleY(d.y) };
    d.el.classList.remove("is-dragging");
    placeBubble(d.el);
  }
  document.addEventListener("pointerup", endBubbleDrag);
  document.addEventListener("pointercancel", endBubbleDrag);

  window.addEventListener("resize", () => {
    // Keep the sliding pills aligned when the layout reflows.
    Object.keys(indicatorMemory).forEach(k => delete indicatorMemory[k]);
    placeIndicators();
    placeWeightMenu();
    if (state.tour) placeTour();
    const bubble = document.querySelector(".chat-bubble");
    if (bubble && !bubbleDrag) placeBubble(bubble);
  });
  window.addEventListener("scroll", () => { if (state.tour) placeTour(); }, { passive: true });

  seedChat();
  state.view = initialView();
  const bound = new URLSearchParams(location.search).get("bound"); // back from binding GitHub in 设置
  if (state.view === "interview") render();
  else if (bound === "github" || bound === "github-taken") go("settings", "replace");
  else go("board", "replace"); // every load or refresh when signed in starts on 岗位
  window.addEventListener("popstate", () => { if (state.view !== "interview") go(pageAt(location.pathname), ""); });
  function syncLangUi() {
    const rawTitle = state.view === "interview" || state.view === "board"
      ? SITE_TITLE
      : `${PAGES[state.view][0]} · ${SITE_TITLE}`;
    document.title = window.I18N ? window.I18N.t(rawTitle) : rawTitle;
    const en = !!(window.I18N && window.I18N.isEn());
    document.querySelectorAll('[data-action="toggle-lang"]').forEach(btn => {
      btn.textContent = en ? "中文" : "EN";
      const label = en ? "切换到中文" : "Switch to English";
      btn.setAttribute("aria-label", label);
      btn.title = label;
    });
    const date = document.querySelector("#clock .clock-date");
    if (date) date.innerHTML = clockParts().date;
    requestAnimationFrame(() => {
      Object.keys(indicatorMemory).forEach(k => delete indicatorMemory[k]);
      placeIndicators();
      placeWeightMenu();
      if (state.tour) placeTour();
    });
  }
  window.I18N?.onChange(syncLangUi);
  tickClock();
  awaitNewCompanies();
  awaitNewBloggers();
  if (state.hides.thinking) refreshHides();
  if (bound) toast(bound === "github" ? "GitHub 绑定成功，可用于登录" : "该 GitHub 账号已绑定其他账号");
  if (CHAT_APP) {
    if (state.view === "interview") startInterview(false);
    else pollScoring();
  }
  if (API && PROFILE.onboarded && state.view !== "interview") loadMemoryConflicts(true);
  if (API && PROFILE.onboarded && USER && !USER.tourSeen && state.view === "board") {
    setTimeout(() => {
      if (state.view === "board" && !state.tour && !state.drawerJobId && !state.sheet && !state.chatOpen && !state.addOpen && !state.login && !state.sourceModal && !state.privacy && !state.asking && !state.memoryConflictOpen && !state.behaviorAdviceOpen && !state.memoryConfirm) {
        startTour(false);
      }
    }, 450);
  }
})();
