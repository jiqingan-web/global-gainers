# 动量罗盘 / 全球涨幅榜 — 项目简报

> 全部投资看板项目的交接文档在私有仓库 `jiqingan-web/smart-money` 的 `docs/交接文档-全部项目.md`（服务器 `~/claude-work/交接文档.md`），接手先读它。本仓库是**公开**仓库：这里只写技术内容，不要写用户个人信息。

用户中文沟通。成果给 PDF 放 Mac 桌面，不发 claude.ai 链接；公开网页链接可以给。

## 是什么
7 个市场（美股、加密、日、A 股、港、韩、台）30/90/120/180 天及 1/2/3/5 年（365/730/1095/1825 天）涨幅前十，4 档市值门槛（≥1 亿/10 亿/50 亿/100 亿美元），每小时更新：https://jiqingan-web.github.io/global-gainers/ 。定位是**发现工具 / 全球动量温度计，不是买入信号**（回测：7 个市场中位数都为负；按分块自助法只有 A 股 90 天榜显著跑输）。

## 文件
- `gainers.py`：核心（TradingView 初筛候选 80 只 → Yahoo / 加密用 data-api.binance.vision→OKX→Kraken 日线精算涨幅 → 前十 + 候补 11–30 + `drops` 丢弃记录 + `others` 30 名外）。
- `build.py`：每小时入口；写 `site/data/`；每日快照 `history/snap/`；模拟买入（`paper.py`）；**自检哨兵**（对账 TradingView 前十、数量哨兵 → `meta.json` 的 `alerts`，网页顶部和早报显示）。`sentinel_ignore.json`：人工核实确认是 TradingView 数据错的代码（写明日期和理由）。
- `paper.py`：价格记录 `history/px/<市场>/<当地交易日>.json`（上过前 30 的股票，250 天）；规则自动模拟（每天北京 7 点后 90 天榜 ≥10 亿前十各买 1 万：A 持有 60 交易日、B −5%/+20%）→ `history/paper/ledger.json`、`site/data/paper.json`。
- `push.py`：微信早报（PushPlus，Secret `PUSHPLUS_TOKEN`）：8 点后一条，热点雷达一句话（读 money-flow-radar-site 的 themes.json）+ 长周期榜变动 + 自检问题；出错不影响更新。
- `backtest.py`（每周日）：上榜前十次日买、20/60 天相对抽样池等权超额，分块自助法区间；`rankbt.py`：美股市值排名突破研究。
- `report.py`：每日简报。`site/`：index（选股表）、sim（模拟买入）、report、theme、rank、method（方法说明，口径改了要同步改这里）。
- `tests/`：边界测试（新股、极端日、极低价币、数据源失败、加密收盘时刻），`update.yml` 每小时先跑，不过就不更新网站。

## 主题热力 2.0（2026-12-19，三个 agent 讨论后改版）
- `heatx.py`（report.py 调用 → report.json 的 `heatx`）：收缩热度倍数（K=20 往市场平均拉）、二项 z、全球主题（合并 z≥3 且 ≥3 个市场 z≥1.5）、7 天趋势（N≥40、强势股变化≥3 只、近 5 天≥3 同向、且变化 ≥1.5 倍日波动）、阶段（共识/萌芽/拥挤/退潮/平淡，N<30 一律平淡）、领头股（market_scan 导出每行业 RS≥90 最强 5 只 + 真实 3 月涨幅 r90；HL 名单 12 小时缓存 history/hl_names.json）。
- `site/theme.html`：总开关（各市场状态 + 热点雷达标普 200 日线）→ 一句话结论 → 四象限图 → 排行卡片 → 升温/降温（只列趋势成立的）→ 全表。
- 每日快照只在各市场收盘状态下写入（build.py market_open），"较昨日"和趋势不再混入盘中数据。
- 注意：快照 12-06 起才有，趋势只有约 2 周；没有证据表明有预测力，仍是发现工具。

## 运行
- `update.yml` 由服务器 cron `37 * * * *` 用 `gh workflow run` 触发（GitHub 自带定时不可靠）。history 分支 = 快照、价格、模拟账本、回测结果，由 workflow 提交。
- 本地试跑：`python3 -c "import gainers as g; print(g.top_list('us',30,1e9,fresh=True)['items'][:3])"`（只做少量请求）。

## 2026-12-19 审核
三路 agent 审核（核心逻辑 / 数据对账 / 页面回测）后修复了：加密数据源、新股口径、候选池、极端日误杀、历史胜算套错类别、显著性过度、快照覆盖、推送拖垮更新等；对账 agent 复核全部修好。以后任何改动：**丢弃要留原因、要能被对账发现**。

## 模拟买入口径（2026-12-20 修订）
- 价格文件按**交易日**存（`paper.session_day`：周末归周五、开盘前归上一工作日、加密按 UTC 日）；`history/px/_status.json` 记各市场最新交易日和是否盘中。
- 自动模拟只在该市场**有新交易日且已收盘**时开仓（`ledger.last_day`）；A股/台股涨停跳过（`skipped`）。
- 收益扣往返成本（`COST` 单边×2），对照同期指数 ETF（`BENCH`）算超额；持仓永远带 `now/now_date/now_live`。
- `migrate()` 修正 12-19（周六）错标：价格文件并入 12-18、账本日期改回、11 笔"假止损"恢复持仓；浏览器里的"我的模拟"在 sim.html 加载时同样修正。
- 自检：`paper.stale_markets()` 股票市场 ≥2 个工作日没新价 → 网站顶部和早报报警。测试见 tests/test_paper.py。

## 排名突破研究（rank.html，2026-12-20 改版）
- 已移出主导航，入口在首页底部和方法说明页的"研究存档"。
- **结论不再手写**：build.py 每小时用 `rbsum.attach()` 给 rankbt.json 加 `summary`（判决、红黄绿灯、计数）和每个统计块的 `sig/few`。显著标准全站唯一：`rbsum.sig()`（区间整段在 0 一侧且中位数同向）。可靠 = 全样本显著且两段都显著同向；线索 = 两段同向但不都显著；不稳 = 两段相反。
- 分级历史存 history/bt/rbsum_hist.json；每周重算后，有检验在"可靠/线索"之间变化就进自检报警（网页顶部 + 早报）。
- rankbt.py 修正：速度研究的自助法区块长度 = 持有天数（以前一律 60 天）；策略 t 值按不重叠的 60 天区块算（`t`），旧算法留作 `t_daily`。
- **美股周末也能交易（2026-12 起 IBKR 周末盘；HL 股票永续一直 7×24）**：TradingView 只有交易所收盘价，所以 `paper.hl_capture()` 每小时另取 HL 标记价（各 dex 取成交额最大、≥10 万美元/天、与交易所收盘差 ≤30%）→ history/px/_hl.json，网页显示"HL 实时"列并提示碰止损/止盈线。**开仓、止损止盈仍按交易所价格判定**（周末盘薄、价差大）。"周末=休市"只指交易所。
- **K 线（2026-12-21）**：模拟买入页所有表格：每行 220×64 日线缩略图；**点股票代码或缩略图弹出大 K 线图**（lightweight-charts 4.1.3，带价格轴、买入/止损/止盈/HL 线，Esc 或点空白关）。用户嫌 120×34 缩略图"看不出 K 线"——别再缩小。`kline.py`：每只上过榜的股票从 Yahoo 补一次 6 个月日线 → history/k/<市场>/<交易所_代码>.json（只补一次、不重下，每小时最多 300 只，失败 3 天后重试，记 _fail.json）；买入后的 K 线直接用 history/px 每日价格文件拼接（同日以 px 为准）。部分加密代码（TV 带后缀字母，如 HYPEHUSD）Yahoo 对不上，页面会提示去 TradingView 看。
- **账本不变量（2026-12-22）**：同一玩法+标的+买入日只有一笔、同时只持有一笔（`paper.dup_trades`，进自检报警）。起因：12-20 恢复 11 笔假止损时没发现系统已重买，玩法 B 重复记账两天。手工改账本后必须跑这个检查。
