# Gemini + Codex 多智能体协作与聚宽工程手册

本手册沉淀 **Gemini（指挥官 / 研究主笔）** 与 **Codex CLI（纯工程执行器）** 的分工边界、极速调用方式、聚宽自动化避坑清单与持续提效机制，供后续所有会话中的 Gemini Agent 直接复用。

---

## 一、 核心分工红线（最重要）

### 1. 所有面向人阅读的文档必须由 Gemini 亲自撰写，严禁交给 Codex
- **铁律**：仓库内一切给人看的文字内容——包括根 `README.md`、各策略的 `ANALYSIS.md`、架构设计文档以及对用户的汇报——**必须 100% 由 Gemini 亲自撰写与润色，绝不允许让 Codex 直接写正式文档**。
- **原因**：Codex 生成的中文文档普遍存在句式生硬零碎、缺乏商业与投资洞察、充斥机械防御性免责声明（如反复强调“未控制某某变量”“不足以确认”等套话）的问题，极不适合人类阅读。
- **标准交接界面**：
  - **Codex 只做确定性脏活累活**：写策略 Python 代码、改本地工具脚本、跑 `jq_lint.py`、通过 `jq_backtest.mjs` 创建策略/提交回测/导出五件套、在本地聚合万行 CSV，并将统计结果以 **结构化 JSON 或纯数据简表** 输出到会话临时目录（如 `<scratch>/codex_metrics.json`）。
  - **Gemini 独占思考与表达**：负责提出可证伪的量化假设、在派单前把边界条件想透（资金整手门槛、财务指标口径、除权分红处理）、读取 Codex 回收的紧凑统计数据做深度归因，最后用清晰、直指本质的语言亲自写出研究文档。

### 2. 节省 Gemini 额度的指挥纪律
- **不读原始大表**：绝不在 Gemini 上下文中直接读取数千行的 `daily_positions.csv`、`transactions.csv` 或 `backtest_logs.txt`；统一由 Codex 本地脚本聚合为几十行的核心指标与典型交易明细。
- **不替 Codex 轮询**：将「写码 $\rightarrow$ 静态检查 $\rightarrow$ 批量提交回测 $\rightarrow$ 阻塞等待完成 $\rightarrow$ 导出并统计」打包成单轮原子任务交给后台 Codex，Gemini 仅在收到完成通知后介入分析。

---

## 二、 `codex exec` 极速瘦身启动方案

### 1. 标准一键调用脚本

直接使用仓库封装好的极速执行器 [tools/codex_exec_lean.sh](../tools/codex_exec_lean.sh)，自动完成环境裁剪、JSONL 轨迹落盘与跑后效率体检：

```bash
/Volumes/TI600/projects/quant-research/tools/codex_exec_lean.sh \
  /path/to/scratch/round1 \
  /path/to/scratch/round1_prompt.md \
  medium
```

执行后自动生成三份临时产物并打印审计摘要：
- `<prefix>.report.md`：Codex 返回的数据摘要（供 Gemini 读取分析，不进仓库）；
- `<prefix>.events.jsonl`：全链路命令与 Token 消耗轨迹；
- `<prefix>.stderr.log`：底层网络或运行时异常日志。

### 2. 为什么要这样配？（三个实测大坑）

1. **TOML 空表合并陷阱（为什么 `-c 'plugins={}'` 无效）**：
   `~/.codex/config.toml` 默认启用了 12 个桌面/文档/浏览器插件和 4 个 MCP 服务。若命令行仅传 `-c 'plugins={}'` 或 `-c 'mcp_servers={}'`，TOML 解析器会将其视为“合并空表”，原有子表依然全部加载，导致每一步都携带约 7～10 万 tokens 的无用工具定义！
   - **正确做法**：必须用 `--disable plugins` 从根特性开关整体关闭插件系统，同时显式关闭 `--disable apps --disable computer_use --disable browser_use --disable in_app_browser --disable image_generation --disable goals --disable daemon_auto_start`，设置 `-c 'notify=[]'`，并对每个已配置的 MCP 逐一设置 `-c 'mcp_servers.<name>.enabled=false'`。
2. **推理档位匹配**：
   全局默认 `ultra` 档位在常规工程编码中会造成数倍延迟；确定性编码与回测回收统一传 `medium`，简单参数扫描或数据提取传 `low`。
3. **禁止在多轮对话里轮询慢任务**：
   即使单步基础上下文已从 ~10.4 万 tokens 压降至 **~2.95 万 tokens（削减 71.6%）**，如果让 Codex 拆成 50 个回合每隔 20 秒查一次进度，历史上下文仍会线性滚雪球到数百万缓存 tokens。**所有等待逻辑必须放进单条阻塞命令**（如 `jq_backtest.mjs sweep --timeout 1800`）一次性跑完返回，单次任务总 Shell 步数应控制在 **15 步以内**。

| 调用方式演进 | 单步基础上下文开销 | `stderr` 超时 / WS 报错 | 实测效果 |
| :--- | :---: | :---: | :--- |
| 默认 `codex exec` | ~103,877 tokens | 有超时 | 挂载全量 GUI 插件与 4 个 MCP，上下文臃肿 |
| 仅传 `-c 'plugins={}'` | ~68,080 tokens | 偶发空等 30~60s | 踩中 TOML 空表合并陷阱，子表未真正卸载 |
| **`tools/codex_exec_lean.sh`** | **~29,538 tokens（-71.6%）** | **0 / 0** | 根级剥离冗余特性，启动零阻塞 |

---

## 三、 高密度派单（Prompt）模板要点

给 Codex 下发任务时，把模糊探索消灭在派单之前，明确给出以下要素：
1. **精确作用域**：只读写哪个策略目录与代码文件，严禁通读无关策略目录或顺手创建面向人的文档。
2. **现成聚宽槽位与 CLI 命令**：已知 `algorithmId` 时直接传入，用 `jq_backtest.mjs run` 或 `sweep` 执行，禁止调用任何浏览器 MCP 插件手工点页面。
3. **统一回测规范**：明确起止日期、本金、频率（探索期一律 `--frequency day`）、允许使用聚宽积分（默认自动确认弹窗）。
4. **纯数据交付格式**：要求 Codex 只返回精确指标表、分年度收益、退出分类统计、异常交易样本及日志 `ERROR/WARN` 计数，供 Gemini 撰写分析报告。

---

## 四、 聚宽（JoinQuant）自动化十一大高频避坑清单

以下高频坑点已尽可能固化进静态检查器 [tools/jq_lint.py](../tools/jq_lint.py) 与自动化 CLI [tools/jq_backtest.mjs](../tools/jq_backtest.mjs)：

| # | 常见踩坑场景 | 根因说明 | 标准工程解法 |
| :-: | :--- | :--- | :--- |
| 1 | `sum(d.values())` 运行报错 | `from jqdata import *` 会用 `numpy.sum` 覆盖内置 `sum` | 导入 `builtins` 并统一写 `builtins.sum(...)`（`jq_lint` 已拦截） |
| 2 | 2020年后科创板买/卖被拒单 | 聚宽对 `688` 开头科创板市价单强制要求传保护限价 | `688` 标的下单传入 `MarketOrderStyle(high_limit / low_limit)`，且买单满足 ≥200 股门槛（`jq_lint` 已预警） |
| 3 | 解禁表字段 `AttributeError` | 聚宽限售解禁表无 `unlimit_date` 字段 | 使用真实字段 `finance.STK_LIMITED_SHARES_UNLIMIT.actual_unlimited_date`，且限定 `pub_date <= prev_date` 防未来函数（`jq_lint` 已拦截） |
| 4 | 业绩预告表名 `AttributeError` | 聚宽 API 拼写少一个字母 `E` | 使用 `finance.STK_FIN_FORCAST` 而非 `STK_FIN_FORECAST`（`jq_lint` 已拦截） |
| 5 | 货币 ETF（`511880`）利息被吞或算成巨亏 | ① 默认百分比滑点吃光货基收益；② 银华日利每年初现金分红除息，净值从 ~102 折回 100 | ① 显式设置 `FixedSlippage(0.002, ref='511880.XSHG')` 与零基金佣金；② 归因时必须加回分红现金流，不能只减买卖成交价 |
| 6 | 一季报筛选把白马全误杀 | `indicator.roe` 是**单季** ROE（年化 15% 的白马 Q1 单季仅 ~3.5%） | 用 `valuation.pb_ratio / valuation.pe_ratio` 计算实时无未来函数的 `ROE_TTM`（前提过滤 `pe > 0, pb > 0`） |
| 7 | 贵州茅台等高价龙头漏单 | 100 万本金的 10% 槽位（10 万元）买不起 1 手 2000 元茅台（20 万元） | 涉及高价大盘股或科创板 200 股门槛时，测试本金至少设为 **300 万～1000 万元** |
| 8 | 盘中钩子吃光每日免费算力 | `run_daily(fn, '14:50')` 需跑分钟频，8年算力/积分消耗是日频的 **~15 倍** | 前中期探索一律写纯 `09:30` 日频（`--frequency day`），定型后确有必要再分段验证分钟频（`jq_lint` 已预警） |
| 9 | **日频回测依然跑十多分钟（假慢陷阱）** | 在日频循环内无条件逐日对 800 只成分股调 `get_price(count=21)`（8年拉取超 3200 万行） | **惰性求值原则**：先用单指数或白名单做轻量粗筛，**仅在当日确实出现候选标的时**才去拉取全市场宽度数据（耗时从 13 分钟压回 25 秒内） |
| 10 | 网页详情 DOM 抓不到负指标 | 页面前端异步渲染慢或格式变动导致 DOM 正则为空 | `jq_backtest.mjs` 已改为直连 `/algorithm/backtest/stats` HTTP JSON 接口，**0.26 秒**稳定返回全部 10 项指标 |
| 11 | 免费时长耗尽弹窗与新手浮层卡死 | `.pythonTipDialog` 遮挡改名点击；积分确认弹窗阻塞提交 | `jq_backtest.mjs` 已自动清理新手遮罩，并默认自动勾选确认聚宽积分弹窗（传 `--no-points` 才以退出码 4 拦截） |

---

## 五、 每次跑完后的持续提效闭环

每次 Codex 任务结束后，Gemini 都应查看 [tools/codex_trace_audit.py](../tools/codex_trace_audit.py) 输出的四项指标：
1. **总 Shell 命令步数**（是否超过 15 步？有无把等待拆成手工轮询？有无乱翻无关目录？）；
2. **失败命令（`rc != 0`）**（是聚宽 API 坑、CLI Bug，还是指令没写清？）；
3. **每步平均 Input Tokens**（是否维持在 ~3 万左右的低水位？）；
4. **聚宽云端实际耗时**（日频是否因全市场重查询退化到了分钟级耗时？）。

凡是在轨迹中抓到的可复用规律，当场下沉为 `jq_lint.py` 的静态规则、`jq_backtest.mjs` 的自动处理分支或本手册的新条目，让后续每一次实验都比上一次更快、更稳。
