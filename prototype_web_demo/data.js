// PROTOTYPE — Realistic in-memory mock data for BJ / SG / HK LLM, Post-Training & Self-Evolving Harness search

window.DEMO_RESUMES = [
  {
    id: "cn-posttrain",
    name: "中文主简历 · 后训练与RL (v3.pdf)",
    lang: "中文",
    focus: "后训练 / RLVR / 合成数据",
    pages: 2,
    evidenceCount: 19,
    updatedAt: "2026-12-12",
    summary: "突出强化学习后训练（GRPO/DPO）、推理数据合成管线、代码评测基准搭建与多卡训练稳定性调优。"
  },
  {
    id: "en-harness",
    name: "English Resume · Agent & Harness (v2.pdf)",
    lang: "EN",
    focus: "Self-Evolving Harness / Coding Agent / Evals",
    pages: 2,
    evidenceCount: 17,
    updatedAt: "2026-12-14",
    summary: "Emphasizes autonomous agent loop engineering, trace-driven harness iteration, sandboxed execution evals, and tool-use post-training."
  }
];

window.DEMO_JOBS = [
  {
    id: "job-1",
    company: "Sea AI Lab",
    companyLogo: "SA",
    companyType: "模型公司",
    companySize: "100-499人",
    companyDiscovery: "种子库",
    title: "Post-Training & RL Research Engineer (Reasoning & Agentic)",
    city: "新加坡",
    remote: "线下为主 / 弹性混合",
    visa: true,
    level: "高级",
    directions: ["后训练", "强化学习", "大模型算法"],
    sourceType: "X 团队直招",
    directKind: "团队直招",
    directAuthor: "@lin_sail_rl · Post-Training Tech Lead",
    directUrl: "https://x.com/example_sail_rl/status/1869102",
    directQuote: "We're expanding our Reasoning & Agentic RL group in Singapore. Working on long-horizon verifier-guided RL and self-improving trajectory synthesis. DM or email directly—skip the black-hole ATS.",
    applyUrl: "https://sail.sea.com/careers/post-training-rl",
    postedAgo: "2 小时前",
    postedHours: 2,
    dailyCurated: true,
    verdict: "主投",
    wlbTag: "自由度 良好",
    wlbLevel: "good",
    salaryHint: "S$150k–210k/年（含奖金与股票估算，来自 NodeFlair 公开样本）",
    oneLine: "新加坡少见的一线开源推理模型团队直招，发帖负责人亲自看简历，方向高度贴合 RLVR 与轨迹合成。",
    scoresByResume: {
      "cn-posttrain": {
        total: 94,
        dims: { direction: 96, skills: 95, seniority: 91, reputation: 93, freedom: 93, constraints: 95 }
      },
      "en-harness": {
        total: 89,
        dims: { direction: 90, skills: 88, seniority: 90, reputation: 93, freedom: 93, constraints: 95 }
      }
    },
    analysis: {
      moves: [{ text: "Sea AI Lab 2026 年在开源推理与强化学习方向非常活跃（持续发布数学与代码 RLVR 开源权重与训练框架），新加坡本地核心研发规模稳定，算力供给充足。" }],
      jd: ["JD 表面写 'Reasoning & Agentic RL'，但结合负责人在 X 上的补充，实际最缺的是能解决长程环境反馈稀疏、训练后期 reward hacking 与多轮工具调用轨迹过滤的工程师。"],
      reputation: { summary: "公开社区的评价整体偏研究友好，新加坡本地团队沟通直接。", points: [] },
      freedom: { summary: "工作节奏较国内大型互联网公司温和。", points: [] },
      pay: { refs: [] },
      interview: { summary: "参考 NodeFlair 新加坡 Senior Research Engineer 区间约 S$150k–210k/年，支持 EP 签证办理。常见 4 轮：Hiring Manager 深聊过往训练实验 → 算法/RL 原理与代码 → 开放研究问题设计 → VP/负责人终面。", points: [] },
      fitSummary: "你的 RL 后训练稳定性调优和合成数据经验直接命中痛点；最大短板是英文顶会一作数量若偏少，建议用开源项目/复现报告补强研究说服力。建议直接通过 X 负责人邮件投递。"
    },
    rewritesByResume: {
      "cn-posttrain": {
        strategy: "把后训练项目中“如何抑制 RL 训崩、如何设计可验证奖励信号”提至首屏前两条，弱化通用工程描述。",
        items: [
          {
            anchor: "中文主简历 · 第 1 页 · 经历一 · 第 2 条",
            before: "负责大模型后训练算法优化，使用 GRPO 提升了代码和数学基准效果。",
            after: "主导代码与数学任务的 GRPO 后训练迭代，针对长程推理 reward hacking 设计多粒度规则验证器与动态 KL 调度，在内部评测集上将 Pass@1 提升 7.4% 且训练崩溃率降至 0。",
            why: "原句太泛；改写仅基于你简历已有的验证器与稳定性工作，直接回应负责人在 X 上提到的 long-horizon verifier 痛点。"
          },
          {
            anchor: "中文主简历 · 第 1 页 · 经历二 · 第 1 条",
            before: "搭建了多轮对话与工具调用数据清洗管线，提升模型指令遵循能力。",
            after: "设计可执行沙箱驱动的多轮工具调用轨迹合成与自动筛选管线，过滤低信噪比失败轨迹 38%，支撑 Agentic SFT 与 RL 冷启动阶段稳定收敛。",
            why: "把“数据清洗”升级为团队关心的“轨迹合成与过滤”，仍严格对应原文事实。"
          }
        ],
        gaps: [
          "简历未体现大规模异步 Rollout 调度框架（如 vLLM/SGLang 协同采样）的细节——若面试问到，重点讲你如何定位采样瓶颈，不要夸大没做过的分布式底软。",
          "建议面试前准备 10 分钟英文口述：一个你修过最棘手的 RL 训练发散案例。"
        ]
      },
      "en-harness": {
        strategy: "Use this English version when emailing the HM directly, but promote your post-training & verifier metrics above pure agent-framework plumbing.",
        items: [
          {
            anchor: "English Resume · Page 1 · Experience 1 · Bullet 1",
            before: "Built an automated agent harness and evaluation pipeline for coding tasks.",
            after: "Engineered a sandboxed coding-agent evaluation harness generating verifiable multi-step trajectories, directly feeding rejection-sampling and RLVR post-training loops (+6.8% pass rate).",
            why: "Connects your harness work directly to their RL trajectory synthesis objective without inventing new projects."
          }
        ],
        gaps: [
          "Add concrete scale numbers (model size, GPU count, or trajectory volume) only where already verified in your notes.",
          "Prepare to discuss trade-offs between outcome-only verifiers vs step-level process rewards."
        ]
      }
    }
  },
  {
    id: "job-2",
    company: "Anthropic (APAC / Remote-Hybrid)",
    companyLogo: "AN",
    companyType: "模型公司",
    companySize: "1000人或以上",
    companyDiscovery: "新发现",
    title: "Member of Technical Staff — Self-Improving Coding Agent & Harness",
    city: "香港",
    remote: "香港/新加坡均可办公",
    visa: true,
    level: "高级",
    directions: ["自进化 Harness", "大模型算法", "模型评测"],
    sourceType: "X 团队直招",
    directKind: "团队直招",
    directAuthor: "@dev_harness_hk · Coding Agents Group",
    directUrl: "https://x.com/example_harness/status/1869148",
    directQuote: "Hiring engineers obsessed with agent harnesses, trace-based self-improvement, and SWE eval rigor. Open to HK / SG hub. Send me a short note + link to something you built.",
    applyUrl: "https://www.anthropic.com/careers/jobs/coding-agent-harness",
    postedAgo: "4 小时前",
    postedHours: 4,
    dailyCurated: true,
    verdict: "主投",
    wlbTag: "自由度 良好",
    wlbLevel: "good",
    salaryHint: "HK$1.4M–2.1M/年（公开参考有限，按亚太资深工程岗估算）",
    oneLine: "极其稀缺的“自进化 Agent Harness + Trace 评测”原生岗位，发帖人明确接受香港/新加坡落点。",
    scoresByResume: {
      "en-harness": {
        total: 93,
        dims: { direction: 98, skills: 92, seniority: 88, reputation: 91, freedom: 91, constraints: 95 }
      },
      "cn-posttrain": {
        total: 84,
        dims: { direction: 86, skills: 83, seniority: 85, reputation: 91, freedom: 91, constraints: 95 }
      }
    },
    analysis: {
      moves: [{ text: "2026 年持续扩张亚太工程据点，Coding Agent 与可验证评测体系是核心投入方向，最近多篇工程博客公开强调 Harness 设计对模型实际能力的放大效应。" }],
      jd: ["他们不要只会调 API 写 Demo 的应用开发，要的是能从海量失败执行轨迹（Execution Trace）里系统性归因、设计更深层工具接口并避免在单一基准过拟合的人。"],
      reputation: { summary: "对代码与研究品味要求严格，员工自主权较高。", points: [] },
      freedom: { summary: "工作密度较高，但无强制加班文化。", points: [] },
      pay: { refs: [] },
      interview: { summary: "亚太区无官方固定薪资表，高阶工程岗总包通常具强竞争力。面试极重实战：带真实代码库改 Bug / 设计 Agent 评测体系 / 现场拆解失败 Trace。", points: [] },
      fitSummary: "方向匹配度接近满分，英文简历最合适；最大竞争压力在于全球同台筛选，建议随邮件附一份你公开的 Harness 评测对比笔记或开源项目。"
    },
    rewritesByResume: {
      "en-harness": {
        strategy: "Lead with trace-driven diagnosis, anti-overfitting evaluation splits, and concrete harness-vs-model attribution.",
        items: [
          {
            anchor: "English Resume · Page 1 · Project 1 · Bullet 2",
            before: "Iterated on prompts and tools to improve coding benchmark scores.",
            after: "Built a trace-indexed harness iteration loop separating held-out validation tasks from error mining, lifting multi-file bug-fix success by 11% through tool-interface simplification rather than prompt bloat.",
            why: "Directly mirrors the team's engineering philosophy (clean tool seams + strict held-out eval)."
          }
        ],
        gaps: [
          "Prepare a crisp 2-minute live walkthrough of how you detect benchmark contamination or eval gaming.",
          "Brush up on clean Python/TypeScript systems coding under time pressure (no boilerplate)."
        ]
      },
      "cn-posttrain": {
        strategy: "此岗强烈建议直接投英文主简历；中文版仅作备选参考，需补充更多 Agent 沙箱与评测体系描述。",
        items: [
          {
            anchor: "中文主简历 · 第 1 页 · 经历一 · 第 3 条",
            before: "维护模型评测脚本，跟踪各版本训练指标变化。",
            after: "搭建自动化代码沙箱评测与失败轨迹归因系统，将评测误差归因到模型能力与外部 Harness 策略两层，指导后续训练与工具迭代。",
            why: "把评测角色从被动“跑分”还原为系统性归因能力。"
          }
        ],
        gaps: ["建议优先用英文简历投递该岗位。"]
      }
    }
  },
  {
    id: "job-3",
    company: "月之暗面 Moonshot AI",
    companyLogo: "MS",
    companyType: "模型公司",
    companySize: "100-499人",
    companyDiscovery: "种子库",
    title: "大模型后训练算法工程师（Agent / 长程推理方向）",
    city: "北京",
    remote: "北京线下",
    visa: false,
    level: "高级",
    directions: ["后训练", "强化学习", "自进化 Harness"],
    sourceType: "官网直采",
    directKind: null,
    applyUrl: "https://job.mokahr.com/moonshot/post-training-agent",
    postedAgo: "6 小时前",
    postedHours: 6,
    dailyCurated: true,
    verdict: "主投",
    wlbTag: "自由度 中等",
    wlbLevel: "mid",
    salaryHint: "90–150 万人民币/年（含期权估算，脉脉/猎头公开区间）",
    oneLine: "北京本土最聚焦长上下文与 Agent 强化学习的团队之一，岗位直接写明环境交互与自改进数据飞轮。",
    scoresByResume: {
      "cn-posttrain": {
        total: 91,
        dims: { direction: 95, skills: 92, seniority: 90, reputation: 80, freedom: 80, constraints: 98 }
      },
      "en-harness": {
        total: 86,
        dims: { direction: 90, skills: 86, seniority: 87, reputation: 80, freedom: 80, constraints: 95 }
      }
    },
    analysis: {
      moves: [{ text: "持续在长上下文推理与深度搜索/编码 Agent 的端到端强化学习发力，技术团队扁平、对训练基础设施与数据质量极其较真。" }],
      jd: ["关键词虽写“后训练”，实则希望候选人同时懂环境构造（沙箱/工具返回）和 RL 策略更新，能把 Agent 跑出来的真实反馈接回训练。"],
      reputation: { summary: "团队氛围偏技术导向，管理层级扁平。", points: [] },
      freedom: { summary: "整体强度在同类创业公司中属中等偏忙，版本发布前较为紧张。", points: [] },
      pay: { refs: [] },
      interview: { summary: "北京资深算法岗现金+期权处于第一梯队。面试常考：手写 PPO/GRPO 关键细节、长程信用分配（credit assignment）思路、现场拷打过往实验消融。", points: [] },
      fitSummary: "你的中文主简历与北京属地完全匹配，且兼有后训练与 Harness 视角是稀缺加分项；注意提前把每个实验的基线和消融数据记牢。"
    },
    rewritesByResume: {
      "cn-posttrain": {
        strategy: "突出端到端“环境构造 → 轨迹采样 → RL 更新”整条链条的实战数字，放在第一段。",
        items: [
          {
            anchor: "中文主简历 · 第 1 页 · 经历一 · 第 1 条",
            before: "参与公司基础大模型后训练工作，负责数学与代码方向效果提升。",
            after: "负责代码与推理方向 Agentic 后训练，打通沙箱环境反馈到 GRPO 策略更新的训练流程，在长步骤任务上将端到端解决率提升 9.1%。",
            why: "原句没有体现你最稀缺的“环境+RL”交叉优势。"
          }
        ],
        gaps: [
          "若未参与过千卡以上多机训练框架改造，面试时坦诚说明边界，把话题引回奖励建模、数据配比与训练诊断。"
        ]
      },
      "en-harness": {
        strategy: "北京本土团队优先投中文主简历即可，英文版可作 GitHub/主页补充。",
        items: [
          {
            anchor: "English Resume · Page 1 · Experience 1 · Bullet 3",
            before: "Reduced agent failure rate through better error recovery prompts.",
            after: "Diagnosed recurring multi-turn tool failures from execution traces and introduced structured recovery policies, cutting unrecoverable loop failures by 41%.",
            why: "Quantifies trace-driven engineering discipline."
          }
        ],
        gaps: ["建议主投中文主简历。"]
      }
    }
  },
  {
    id: "job-4",
    company: "Microsoft Research Asia (MSRA)",
    companyLogo: "MR",
    companyType: "大厂研究院",
    companySize: "1000人或以上",
    companyDiscovery: "种子库",
    title: "Senior Research Engineer — Self-Evolving AI Systems",
    city: "北京",
    remote: "混合办公（每周 2 天居家）",
    visa: false,
    level: "高级",
    directions: ["自进化 Harness", "大模型算法", "模型评测"],
    sourceType: "官网直采",
    directKind: null,
    applyUrl: "https://careers.microsoft.com/us/en/job/msra-self-evolving",
    postedAgo: "11 小时前",
    postedHours: 11,
    dailyCurated: true,
    verdict: "可试",
    wlbTag: "自由度 良好",
    wlbLevel: "good",
    salaryHint: "75–115 万人民币/年（微软北京 L63–64 公开参考区间）",
    oneLine: "北京 WLB 标杆研究院，明确招募自进化 Agent 系统方向高级研究工程师，支持混合办公。",
    scoresByResume: {
      "en-harness": {
        total: 88,
        dims: { direction: 93, skills: 86, seniority: 85, reputation: 98, freedom: 98, constraints: 95 }
      },
      "cn-posttrain": {
        total: 85,
        dims: { direction: 85, skills: 86, seniority: 85, reputation: 98, freedom: 98, constraints: 95 }
      }
    },
    analysis: {
      moves: [{ text: "MSRA 系统与基础模型组 2026 年在多智能体进化、自动化代码优化和 LLM-as-Optimizer 方向持续发表顶会并开源工具链。" }],
      jd: ["Research Engineer 偏重把研究员的想法做成扎实可扩展的实验平台与开源系统，同时有机会共同署名论文。"],
      reputation: { summary: "北京外资研究机构中口碑稳定，合作开放，注重长期研究。", points: [] },
      freedom: { summary: "几乎无强制加班，休假制度完善。", points: [] },
      pay: { refs: [] },
      interview: { summary: "现金+RSU 略低于顶级独角兽最高档，但时薪和稳定度极高。流程 4–5 轮：两轮 Coding/系统设计 + 两轮研究项目深挖 + 组长面。", points: [] },
      fitSummary: "如果你看重 WLB 和研究自由度，这是北京极好的选项；注意微软 Coding 面试对标准算法题仍有一定要求，需提前刷一周手感。"
    },
    rewritesByResume: {
      "en-harness": {
        strategy: "Highlight reproducible experiment infrastructure, open-source engineering rigor, and measurable ablation methodology.",
        items: [
          {
            anchor: "English Resume · Page 1 · Project 2 · Bullet 1",
            before: "Developed an evaluation dashboard for comparing model checkpoints.",
            after: "Architected a reproducible benchmark runner with snapshot versioning and blind test splits, enabling statistically sound comparisons across 40+ model and harness variants.",
            why: "Resonates strongly with research engineering teams who care about experiment rigor."
          }
        ],
        gaps: ["确认是否需要刷常规中等偏难算法题（图/DP/树），避免在首轮编程面意外失分。"]
      },
      "cn-posttrain": {
        strategy: "强化实验可复现性、消融分析和开源协作经历。",
        items: [
          {
            anchor: "中文主简历 · 第 2 页 · 开源与技术输出 · 第 1 条",
            before: "维护个人大模型评测与微调脚本仓库。",
            after: "开源可复现的后训练与评测脚手架，支持版本快照回溯与多维消融对比，获社区复现验证。",
            why: "研究院看重开源工程影响力与实验严谨性。"
          }
        ],
        gaps: ["外企面试沟通偏英文/中英混合，建议同时备一份英文主简历。"]
      }
    }
  },
  {
    id: "job-5",
    company: "HKGAI (香港生成式人工智能研发中心)",
    companyLogo: "HK",
    companyType: "模型公司",
    companySize: "100-499人",
    companyDiscovery: "新发现",
    title: "大模型后训练与多语言对齐算法专家",
    city: "香港",
    remote: "香港科学园线下",
    visa: true,
    level: "高级",
    directions: ["后训练", "大模型算法", "安全与对齐"],
    sourceType: "地区招聘站",
    directKind: null,
    applyUrl: "https://hkgai.org/careers/post-training-lead",
    postedAgo: "1 天前",
    postedHours: 24,
    dailyCurated: true,
    verdict: "可试",
    wlbTag: "自由度 良好",
    wlbLevel: "good",
    salaryHint: "HK$850k–1.3M/年（参考香港科研机构资深算法岗，暂无官方公开表）",
    oneLine: "香港本土旗舰大模型研发平台，提供来港工作签/高才配套，缺资深后训练与对齐实战人才。",
    scoresByResume: {
      "cn-posttrain": {
        total: 86,
        dims: { direction: 88, skills: 90, seniority: 91, reputation: 88, freedom: 88, constraints: 92 }
      },
      "en-harness": {
        total: 76,
        dims: { direction: 74, skills: 78, seniority: 85, reputation: 88, freedom: 88, constraints: 92 }
      }
    },
    analysis: {
      moves: [{ text: "由港科大等高校联合牵头，2026 年持续迭代港产大模型及垂直行业应用，算力与政府经费稳定。" }],
      jd: ["需要能独当一面把 SFT/DPO/RL 流程规范化落地的人，并且兼顾中英粤语安全对齐与幻觉控制。"],
      reputation: { summary: "兼具科研院所与工程中心的特点，经费与团队较为稳定。", points: [] },
      freedom: { summary: "节奏较内地商业公司宽松，节假日按香港标准执行。", points: [] },
      pay: { refs: [] },
      interview: { summary: "香港低税率是优势，但总包上限不如顶级商业 Lab。面试偏技术深聊与过往代表作展示，通常 3 轮较快出结果。", points: [] },
      fitSummary: "你的后训练背景在这个池子里很有竞争力、拿面概率高；短板是研究前沿度略逊于最头部商业 Lab，适合作为香港稳健保底或对比选项。"
    },
    rewritesByResume: {
      "cn-posttrain": {
        strategy: "突出多语言对齐、安全拒答平衡与端到端交付能力。",
        items: [
          {
            anchor: "中文主简历 · 第 1 页 · 经历二 · 第 3 条",
            before: "优化了偏好数据标注标准，使用 DPO 提升回答质量。",
            after: "建立中英双语偏好数据质检规范与迭代式 DPO 对齐流程，在保持通用推理能力不降的前提下将有害/幻觉回复率降低 32%。",
            why: "切合机构对双语对齐与可控性的刚需。"
          }
        ],
        gaps: ["如果对粤语语料无直接经验，提前说明跨方言/低资源迁移的通用做法即可，无需硬凑。"]
      },
      "en-harness": {
        strategy: "此岗优先中文主简历即可。",
        items: [],
        gaps: ["建议使用中文主简历投递。"]
      }
    }
  },
  {
    id: "job-6",
    company: "Manus AI (Singapore HQ)",
    companyLogo: "MN",
    companyType: "AI 应用",
    companySize: "100-499人",
    companyDiscovery: "新发现",
    title: "Staff Agent Harness & Runtime Engineer",
    city: "新加坡",
    remote: "新加坡线下",
    visa: true,
    level: "Staff 及以上",
    directions: ["自进化 Harness", "推理与平台", "模型评测"],
    sourceType: "X 团队直招",
    directKind: "招聘专员",
    directAuthor: "@manus_talent · In-house Tech Recruiter",
    directUrl: "https://x.com/example_manus/status/1869211",
    directQuote: "Growing our Singapore Agent Runtime & Self-Improving Harness team. Looking for builders who shipped real multi-step autonomous execution systems. EP sponsored.",
    applyUrl: "https://manus.im/careers/agent-harness-sg",
    postedAgo: "5 小时前",
    postedHours: 5,
    dailyCurated: false,
    verdict: "可试",
    wlbTag: "自由度 偏低",
    wlbLevel: "warn",
    salaryHint: "S$160k–230k/年（含期权估算，公开数据有限）",
    oneLine: "新加坡 Agent 头部团队直招 Harness 与沙箱运行时专家，方向极贴合，但公开反馈节奏偏快需面试核实。",
    scoresByResume: {
      "en-harness": {
        total: 87,
        dims: { direction: 95, skills: 90, seniority: 86, reputation: 68, freedom: 68, constraints: 94 }
      },
      "cn-posttrain": {
        total: 79,
        dims: { direction: 80, skills: 78, seniority: 84, reputation: 68, freedom: 68, constraints: 94 }
      }
    },
    analysis: {
      moves: [{ text: "总部迁至新加坡后持续扩张通用 Agent 执行环境与浏览器/终端工具链团队，业务迭代速度很快。" }],
      jd: ["极度看重真实线上长程任务成功率、沙箱容错、上下文压缩与自动纠错，不是纯研究岗。"],
      reputation: { summary: "业务迭代速度快，外部社区反馈创业氛围较强。", points: [] },
      freedom: { summary: "工作节奏偏快，建议在面试时确认日常工作时间与值班频率。", points: [] },
      pay: { refs: [] },
      interview: { summary: "新加坡 EP 支持齐全，薪资偏一线创业标准。常见 3 轮技术面 + 架构设计实战。", points: [] },
      fitSummary: "方向非常贴合你的自进化 Harness 兴趣，因节奏偏快扣了部分 WLB 分，建议先面一轮看真实团队氛围。"
    },
    rewritesByResume: {
      "en-harness": {
        strategy: "Emphasize long-horizon fault tolerance, context compaction, and trace-driven harness reliability.",
        items: [
          {
            anchor: "English Resume · Page 1 · Experience 1 · Bullet 2",
            before: "Improved agent tool-calling stability in production.",
            after: "Designed stateful sandbox recovery and context-window compaction hooks for multi-step agents, raising 20+ step task completion rate from 61% to 78%.",
            why: "Directly speaks to production Agent Runtime challenges."
          }
        ],
        gaps: ["面试时记得反问团队当前工时与值班机制，确认是否符合你的 WLB 底线。"]
      },
      "cn-posttrain": {
        strategy: "优先投英文主简历，突出工程落地与沙箱评测。",
        items: [],
        gaps: ["建议使用英文主简历。"]
      }
    }
  },
  {
    id: "job-7",
    company: "Kinetix RL Labs",
    companyLogo: "KX",
    companyType: "模型公司",
    companySize: "0-20人",
    companyDiscovery: "新发现",
    title: "Founding Post-Training & Self-Play Researcher",
    city: "新加坡",
    remote: "新加坡 / 混合",
    visa: true,
    level: "高级",
    directions: ["后训练", "强化学习", "自进化 Harness"],
    sourceType: "X 团队直招",
    directKind: "团队直招",
    directAuthor: "@alex_kinetix · Co-founder (ex-DeepMind)",
    directUrl: "https://x.com/example_kinetix/status/1869300",
    directQuote: "We are a 15-person seed lab in Singapore building open-ended self-play RL agents. Looking for founding researchers—reach out directly.",
    applyUrl: "https://kinetixrl.ai/jobs/founding-rl",
    postedAgo: "3 小时前",
    postedHours: 3,
    dailyCurated: false,
    verdict: "观望",
    wlbTag: "自由度 偏低",
    wlbLevel: "warn",
    salaryHint: "暂无可靠公开薪资数据（早期团队多为现金+较高期权）",
    oneLine: "技术方向极纯正的前 DeepMind 班底直招，但团队仅 15 人，系统已按你的偏好自动降权并保留供参考。",
    scoresByResume: {
      "en-harness": {
        total: 78,
        dims: { direction: 95, skills: 88, seniority: 86, reputation: 60, freedom: 60, constraints: 62 }
      },
      "cn-posttrain": {
        total: 79,
        dims: { direction: 96, skills: 90, seniority: 86, reputation: 60, freedom: 60, constraints: 62 }
      }
    },
    analysis: {
      moves: [{ text: "刚完成 Seed 轮融资的 15 人新加坡研究小团队，专注开放式自博弈 RL。" }],
      jd: ["早期创始研发岗，需要高度自驱且承担一定早期不确定性。"],
      reputation: { summary: "早期团队，公开评价较少。", points: [] },
      freedom: { summary: "公开信息较少，暂不足以判断。", points: [] },
      pay: { refs: [] },
      interview: { summary: "暂无可靠公开数据，早期团队通常现金偏保守、期权占比高。", points: [] },
      fitSummary: "方向很好但规模偏小，除非你特别看重创始团队背景，否则优先级排在中大型 Lab 之后。"
    },
    rewritesByResume: {
      "en-harness": { strategy: "若决定联系，发一段 4 行技术自我介绍 + 英文主简历即可。", items: [], gaps: ["先核实融资金额、算力规模和现金区间。"] },
      "cn-posttrain": { strategy: "建议英文沟通。", items: [], gaps: [] }
    }
  },
  {
    id: "job-8",
    company: "FinPulse Cloud",
    companyLogo: "FP",
    companyType: "AI 应用",
    companySize: "500-999人",
    companyDiscovery: "新发现",
    title: "Senior Applied AI Engineer (Enterprise RAG & Copilot)",
    city: "香港",
    remote: "香港中环混合",
    visa: true,
    level: "高级",
    directions: ["大模型算法"],
    sourceType: "CUA / LinkedIn",
    directKind: null,
    applyUrl: "https://linkedin.com/jobs/view/example-finpulse",
    postedAgo: "18 小时前",
    postedHours: 18,
    dailyCurated: false,
    verdict: "观望",
    wlbTag: "自由度 中等",
    wlbLevel: "mid",
    salaryHint: "HK$900k–1.15M/年（LinkedIn 区间）",
    oneLine: "虽标题带 Senior AI，但实际偏向企业 RAG 与工作流编排，后训练与底层算法含量较低，故排在靠后位置。",
    scoresByResume: {
      "en-harness": {
        total: 67,
        dims: { direction: 52, skills: 82, seniority: 88, reputation: 85, freedom: 85, constraints: 92 }
      },
      "cn-posttrain": {
        total: 64,
        dims: { direction: 48, skills: 78, seniority: 88, reputation: 85, freedom: 85, constraints: 92 }
      }
    },
    analysis: {
      moves: [{ text: "香港金融科技中大型企业，正在把内部合规问答与客服接上大模型 API。" }],
      jd: ["核心工作是 RAG 检索调优、Prompt 模板维护和业务系统对接，不涉及模型训练或深度 Agent 进化。"],
      reputation: { summary: "管理较为规范，偏金融科技外企文化。", points: [] },
      freedom: { summary: "作息规律，通常为朝九晚六。", points: [] },
      pay: { refs: [] },
      interview: { summary: "薪资稳定但技术天花板明显低于模型公司。", points: [] },
      fitSummary: "属于偏应用套壳岗，系统在“方向匹配”给了 52 分将其压低；若你不想看此类岗位，直接点「隐藏」即可让系统记住。"
    },
    rewritesByResume: {
      "en-harness": { strategy: "非核心目标，不建议花时间专项改简历。", items: [], gaps: [] },
      "cn-posttrain": { strategy: "非核心目标，不建议花时间专项改简历。", items: [], gaps: [] }
    }
  }
];

window.DEMO_SYNC = {
  syncedAgo: "18 分钟前",
  repaired: [
    { source: "月之暗面招聘页", detail: "页面改版，解析器已自动修复，校验通过，重新抓回 3 个岗位" }
  ]
};

// 偏好的演示数据。设置页直接改它；你的很匹配、隐藏和聊天会被整理成建议，采纳后才生效。
// 权重：3 优先 / 2 可以 / 1 少推 / 0 不看。「不看」和底线会立刻收起岗位，其余权重在下次同步时参与打分。
// 隐藏记录: what was hidden, why, and what it has in common. The server's comes from app/memory.py.
window.DEMO_HIDES = {
  avoid: ["以外包交付为主的 AI 应用公司", "不注明公司名称的匿名招聘"],
  items: [
    { id: 1, kind: "job", ref: 901, company: "某大型互联网公司", title: "大模型算法专家", jobs: 1, reasons: [], words: "", why: "匿名发布，未注明公司名称", guessed: true, whole: false, nameless: true },
    { id: 2, kind: "job", ref: 902, company: "云帆数智科技", title: "企业知识库工程师", jobs: 2, reasons: ["岗位方向不符"], words: "以外包交付为主", why: "岗位方向不符；以外包交付为主", guessed: false, whole: true },
    { id: 3, kind: "company", ref: 903, company: "晴川智能", title: "", jobs: 0, suggested: true, reasons: ["工作强度较大"], words: "", why: "工作强度较大", guessed: false, whole: false }
  ]
};

window.DEMO_PREFS = {
  settings: {
    directions: { "后训练": 3, "自进化 Harness": 3, "强化学习": 2, "大模型算法": 2, "模型评测": 2, "推理与平台": 1, "安全与对齐": 1 },
    companyTypes: { "模型公司": 3, "大厂研究院": 3, "AI 应用": 2 },
    cities: { "北京": true, "新加坡": true, "香港": true },
    smallTeams: "downrank", // keep | downrank | hide
    salaryFloor: 0, // 万元人民币 / 年，0 表示不限
    wlbMin: "any", // any | mid | good
    needVisa: false,
    sources: { "X 直招": true, "官网": true, "地区招聘站": true, "LinkedIn": true },
    agencyFilter: true,
    blocked: ["外包派遣", "第三方猎头"],
    penalty: ["客服机器人", "Prompt 模板维护"],
    notes: ["新加坡的岗位优先看能办 EP 的中大型实验室"] // agent 在聊天里记下的话，不在界面上单独展示
  },
  suggestions: [
    {
      id: "s-1",
      kind: "note",
      title: "少推 AI 应用公司的纯应用岗",
      from: "来自聊天 · 12-15 21:40",
      effect: { companyTypes: { "AI 应用": 1 } }
    },
    {
      id: "s-2",
      kind: "hide",
      title: "降低企业 RAG / Copilot 岗的方向分",
      from: "来自 3 次隐藏 · 本周",
      effect: { penaltyAdd: ["enterprise rag", "copilot integration", "prompt template maintenance"] }
    }
  ]
};
