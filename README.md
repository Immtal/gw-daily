# 引力波每日公告（gw-daily）

每个工作日马德里时间 **08:00**，自动读取 arXiv 的**最新一次公告**，从物理与天文分类里筛出与**引力波**相关的论文，把英文摘要翻成中文，生成静态网站并发布到 GitHub Pages。

不需要你的电脑开着——整条链路跑在 GitHub 的服务器上。

---

## 一、它到底在做哪一批论文

arXiv 的公告节奏（美东时间）：

| 提交窗口（美东） | 公告时间（美东） | 对应的抓取运行（马德里） |
|---|---|---|
| 周一 14:00 – 周二 14:00 | 周二 20:00 | 周三 08:00 |
| 周二 14:00 – 周三 14:00 | 周三 20:00 | 周四 08:00 |
| 周三 14:00 – 周四 14:00 | 周四 20:00 | 周五 08:00 |
| 周四 14:00 – 周五 14:00 | **周日 20:00** | **周一 08:00** |
| 周五 14:00 – 周一 14:00 | **周一 20:00** | **周二 08:00**（量最大） |

**每周五次运行，正好覆盖五次公告，一篇不漏。**周五、周六 arXiv 不公告，所以那两天不运行也不丢东西。

抓取方式：直接读每个分类的 `/list/<分类>/new` 页面，页面顶端写着
`Showing new listings for <日期>`——这就是 arXiv 自己标注的公告日期，程序原样采用，**不涉及任何"提交时间"的推算**。

---

## 二、目录结构

```
gw-daily/
├── .github/workflows/daily.yml   # 定时 + 部署（GitHub 读这个）
├── config/
│   ├── settings.json             # 分类、阈值、模型、站点标题
│   ├── lexicon.json              # 引力波判定词典（可调）
│   └── overrides.json            # 人工修正名单（force_include / force_exclude）
├── scripts/
│   ├── run_daily.py              # 主流程（抓取→判定→翻译→落盘→建站）
│   ├── fetch.py                  # 公告页解析、元数据、OAI 补抓
│   ├── judge.py                  # 引力波判定
│   ├── llm.py                    # DeepSeek 翻译 / 可选复核
│   ├── build_site.py             # 生成 _site/ 静态站点
│   ├── rejudge.py                # 按新规则重判历史（反馈闭环用）
│   └── common.py                 # 工具函数
├── site/                         # 站点源文件（HTML/CSS/JS）
├── data/
│   ├── announcements/<日期>.json # 每次公告的归档（含判定依据）
│   └── state.json                # 已归档的公告日期
└── _site/                        # 构建产物（gitignore，部署时生成）
```

---

## 三、一次运行做了什么

1. **时间守卫**：马德里时间 8–11 点、周一到周五才真正执行（手动触发可绕过）
2. **读公告页**：10 个分类的 `/new` 页面 → 公告日期 + 本批全部 arXiv ID（含交叉列表）
3. **判重**：如果这个公告日期已入库 → 只补译 + 重建站点，直接结束
4. **取元数据**：按 ID 批量调 arXiv API，拿到标题/摘要/作者/分类
5. **引力波判定**：加权词典 + 核心词要求 + 同名词排除（详见第五节）
6. **翻译**：把中文摘要写入数据文件；接口不可用时降级为"待补译"
7. **落盘 + 建站**：写 `data/announcements/<日期>.json`，生成 `_site/`，由 Actions 提交并部署

---

## 四、站点

地址形如 `https://<你的用户名>.github.io/gw-daily/`

采用三段式的极简排版（浅色纸质风格，右上角可切换深色）：

| 页面 | 地址 | 内容 |
|---|---|---|
| **最新** | `#/` | 最近一次公告的全部论文，进站即见 |
| **每月归档** | `#/archive` | 按月分组的"大文件夹"，显示每月公告天数与论文数 |
| **某月** | `#/2026-12` | 该月每个公告日的列表（日期、星期、篇数） |
| **某天** | `#/2026-12-02` | 当天那批论文的完整内容 |

每篇论文包含：arXiv 编号、置信度、分类、标题（衬线字体）、作者、**中文摘要**（超过 8 行可展开）、可展开的英文原文、命中的判定词、摘要页与 PDF 链接。

页面还支持：全文搜索（标题/摘要/作者）、深色模式（记忆选择，也可用 `?theme=dark` 强制）、浏览器前进后退。

---

## 五、引力波是怎么判定的

arXiv 分类只是召回入口——`gr-qc` 里有大量量子引力、修改引力，`astro-ph.HE` 大多与引力波无关。所以做了三层：

1. **覆盖范围**：`gr-qc`、`astro-ph.HE/CO/IM/SR/GA`、`hep-ph`、`hep-th`、`physics.ins-det`、`physics.data-an`。每个分类的公告页还会带出交叉列表到该分类的论文，所以物理天文范围内的引力波论文不会漏在外面。
2. **加权词典**：标题命中按 3 倍计分；必须有**核心词**（权重 ≥ 7，例如 gravitational wave(s)、LIGO、Virgo、KAGRA、LISA、ET、CE、PTA、GWTC、事件编号、铃宕、啁啾质量、标准汽笛）才算数，只靠 `graviton`、`tidal deformability` 这类外围词命中的不算。
3. **同名词否决**：`gravity wave`（大气/海洋重力波）、Alfvén 波、Rossby 波、地震 Rayleigh/Love 波、Virgo 星系团、中间层/电离层波动等会扣分，且在没有强引力波证据时直接排除。

每篇论文的判定分数、命中词、判定方式都会写进数据文件，页面上也能看到"命中：…"，方便你核对。

**人工修正**：`config/overrides.json` 里 `force_include` / `force_exclude` 填 arXiv ID，改完跑一次 `rejudge.py` 就生效，不用动规则。

---

## 六、中文摘要

- 只翻译英文摘要原文：不改写、不总结、不补充
- 仪器名/缩写/事件编号保持原样，术语首次出现用「中文（English）」
- **翻译结果写进数据文件**，同一篇只翻一次，不重复花钱
- 接口 401/402（key 失效、欠费）立即熔断；429/5xx 退避重试；单篇失败只影响该篇
- 失败的文章标记"待补译"，**下一次运行会自动补**；网站照常更新，不会因为翻译失败而没有内容
- 每次最多翻 80 篇（`config/settings.json` 里的 `max_per_run`）

成本量级：每天十几到几十篇摘要，按 DeepSeek 现价约**每天几分钱到一两毛人民币**。

---

## 七、本地运行（不碰 GitHub）

```bash
cd gw-daily
python3 -m pip install -r requirements.txt

# 跑一次真实抓取（忽略时间窗口，不翻译）
python3 scripts/run_daily.py --force --no-translate

# 本地预览站点
python3 -m http.server 8765 -d _site
# 打开 http://127.0.0.1:8765
```

常用参数：

| 命令 | 作用 |
|---|---|
| `run_daily.py --force` | 忽略时间守卫，立即执行 |
| `run_daily.py --no-translate` | 跳过翻译（调试） |
| `run_daily.py --rebuild-only` | 只根据已有数据重建站点 |
| `run_daily.py --backfill 2026-12-01` | 按公告日期补抓某一天（某次运行失败后补救） |
| `rejudge.py` | 按当前规则/名单重判所有历史批次 |
| `rejudge.py --dry-run` | 只报告会新增/移除哪些，不写文件 |

---

## 八、上云：你需要做的 6 件事

1. **建仓库**：GitHub 新建一个 **public** 仓库，名字建议 `gw-daily`，不要勾选 README/模板（要空仓库）。
2. **上传代码**：推荐用命令行（见下），网页拖拽容易漏掉 `.github` 隐藏目录。
   ```bash
   cd gw-daily
   git remote add origin https://github.com/<你的用户名>/gw-daily.git
   git push -u origin main
   ```
3. **加 API key**：仓库 → Settings → Secrets and variables → Actions → New repository secret
   - Name: `LLM_API_KEY`
   - Value: 你的 DeepSeek API key（**不要写进任何文件**）
4. **开 Pages**：仓库 → Settings → Pages → Source 选 **GitHub Actions**
5. **开写权限**：仓库 → Settings → Actions → General → Workflow permissions 选 **Read and write**（否则数据提交不上去）
6. **首次运行**：仓库 → Actions → 左侧 `gw-daily` → 右侧 **Run workflow**。约 1 分钟后刷新 Pages 地址。

之后每个工作日早上自动跑，你不需要做任何事。

---

## 八点五、误判反馈的处理规则

用户指出"这篇不该进 / 那篇漏了"时的处理约定：

1. **只更正最新一批**（当天或最近一次公告）的页面数据，让它立刻正确
2. **规则改动立即生效**于以后每天的检索（词典权重、排除条件、同义词处理）
3. **更早日期的归档保持原样**，不做追溯修改
4. 单篇误判 → 写进 `config/overrides.json` 的 `force_exclude`；同类反复出现 → 改 `config/lexicon.json` 的规则

## 八点六、公告页刷新时间的实测记录

`/list/<cat>/new` 页面由 arXiv 的 CDN 提供，实测新批次出现的时间**不固定**（马德里时间）：

| 日期 | 是否在 07:00 前就绪 |
|---|---|
| 12-09 / 12-10 / 12-11 / 12-14 | ✅ 是 |
| 12-15 | ❌ 否，10:15 才切到新批次 |

所以如果只安排一次 07:00 的触发，偶尔会拿到"暂无新公告"。
建议在 cron-job.org 里把时间设成 `0 7,9,10 * * 1-5`（07:00 / 09:00 / 10:00 各查一次，
每次只发 1 个请求，已入库就 1 秒退出），确保当天最终一定能拿到。

## 九、排错

| 症状 | 原因 | 处理 |
|---|---|---|
| Actions 里看不到 `gw-daily` | `.github/workflows/daily.yml` 路径不对或没上传 | 检查仓库根目录下确实有该文件 |
| 第一次运行失败、日志报 403 | 未开 Workflow permissions 的写权限 | 按第八节第 5 步改 |
| Pages 打开 404 | Pages 的 Source 没选 GitHub Actions，或首次部署还没完成 | 等 1–2 分钟；检查 Settings → Pages |
| 网站有内容但没有中文 | key 未配置/欠费/失效 | 看运行日志里的 `HTTP 402/401`；充值后下一次运行自动补译 |
| 某天没更新 | arXiv 节假日；或当天运行失败 | 页面会显示"今日暂无新公告"或"抓取缺口"，失败可用 `--backfill` 补 |
| 抓不到任何论文 | arXiv 页面结构改了 | 日志会出现"未能解析出公告日期"；需要更新解析逻辑 |

---

## 十、已知限制（明说，不藏着）

- **GitHub 的定时不保证准点**：可能延迟几分钟到十几分钟，也无法指定秒级时间。
- **周末与 arXiv 节假日没有新公告**：页面会明确提示，不是故障。
- **`--backfill` 是近似补抓**：走 OAI 接口取"那一天被修改的记录"，会包含少量旧论文的元数据更新；已用"只保留初版"过滤，但不保证与当天公告完全一致。
- **判定规则需要磨合**：头两三周可能会出现"该进的没进/不该进的进了"，通过 `overrides.json` + `lexicon.json` + `rejudge.py` 调整，改动会同时修正历史批次。
- **机器翻译仅供参考**：专业表述请以英文原文为准。

---

数据来源：[arXiv](https://arxiv.org)。公告时间表见 [Availability of submissions](https://info.arxiv.org/help/availability.html)。
