# 详细开发步骤：0 成本验证 → 门禁 → 再考虑付费

本文与 `docs/PRD.md` 配套，默认使用本机已有工具：**Python 3.12（首选）/3.11（兼容）+ MySQL**，单人开发、**先不写自动下单**。

---

## 0. 准备（第 0 天，0 成本）

### 0.1 工具与环境

- 本机检测结果（2026-04-17）：`python3.12=3.12.13`、`python3.11=3.11.0`、`mysql/mysqld=9.5.0`。  
- 解释器约定：优先用 `python3.12`，若兼容性问题再切 `python3.11`。  
- 创建虚拟环境（避免下载，先只用标准库跑通）：`python3.12 -m venv .venv && source .venv/bin/activate`（Windows 用 `.\.venv\Scripts\activate`）。  
- 依赖策略（网络差优先）：  
  - 第一优先：标准库（`urllib`、`json`、`logging`、`mysql` 通过命令行导入）。  
  - 第二优先：仅在必要时安装少量包（如 `requests`/`httpx`、`rapidfuzz`、`pandas`）。  
  - 第三优先：LLM/可视化类依赖放到后期，不作为 Phase A-E 阻塞项。

### 0.2 仓库结构（建议）

```text
投资工作流/
  docs/
    PRD.md
    DEVELOPMENT_PLAN.md
  src/
    config.py              # 从环境变量读取，无密钥入库
    db/
      schema.sql            # MySQL 表结构
      models.py             # 可选：轻量 ORM 或手写 SQL
    ingest/
      polymarket_client.py
      pinnacle_client.py    # 或 stub：仅读公开/已授权端点
    monitor/
      latency_probe.py
    matching/
      event_index.py        # 共同赛事候选
      rule_matcher.py       # 结构化 + 人工队列导出
    sim/
      depth_vwap.py         # 档位吃单模拟
      paper_engine.py       # 信号 → 模拟成交 → 写库
    report/
      backtest_report.py    # 从 DB 出图/出表
  data/                     # 本地 DB 与导出（gitignore）
  scripts/
    run_monitor.sh
    run_ingest_once.py
    cleanup_data.py          # TTL 清理（默认 30 天）
    alert_notifier.py        # 本地告警（Webhook/Telegram）
    run_report.py
  .env.example              # 仅示例键名，无真实值
  .gitignore                # .venv, data/, .env
```

### 0.3 配置约定

- `.env` 本地存在即可：`POLYMARKET_*`、`PINNACLE_*`（若有）、`MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`。  
- `.env.example` 列出键名与说明，**禁止提交真实密钥**。

---

## 1. Phase A：连通性与延迟基线

### 1.1 目标

证明「你这台机器 + 当前网络」到各端点的延迟分布与超时率可接受；识别盲区（未鉴权路径 vs 真实路径）。

### 1.2 实现步骤

1. 实现 `monitor/latency_probe.py`：  
   - 对 Polymarket 公开 `health`/`time` 类端点循环 GET（间隔 10s～60s 可配置）。  
   - 对 Pinnacle：若你无账号，则跳过或仅记录「无权限」；若有，则对**最小只读**接口采样（遵守频率限制）。  
   - 可选：对 Polygon 公共 JSON-RPC `eth_blockNumber` 做采样（免费公共节点，注意限额）。  
2. 结果写入 MySQL 表 `latency_samples`：`ts`, `target`, `ms`, `status`, `error`。  
3. 写一个 `scripts/run_report.py` 子命令或独立脚本：输出最近 24h 的 p50/p95、超时率。

### 1.3 验收

- [ ] 连续运行 ≥ 24h 无未处理异常崩溃（异常写入日志并继续）。  
- [ ] 报表可复现（同 DB 再跑一遍数字一致）。  
- [ ] 文档中写明：**healthcheck RTT ≠ 下单 RTT**，并列出后续要替换的端点清单。

---

## 2. Phase B：数据采集与落库

### 2.1 目标

稳定抓取双方「市场列表 + 订单簿/报价 + 元数据」，带统一时间戳，可重放，并记录盘口存活性（是否锁盘）。

### 2.2 表结构（最小）

在 `db/schema.sql` 中定义（MySQL，名称可调整，但需有等价字段）：

- `events`：`external_id`, `source`, `name`, `start_time`, `sport`, `raw_json`  
- `markets`：`external_id`, `event_id`, `source`, `question`, `rules_text`, `raw_json`  
- `orderbook_snapshots`：`market_id`, `source`, `ts`, `bids_json`, `asks_json`（或规范化多行 `book_levels`）  
- `quotes`（可选简化）：`market_id`, `ts`, `best_bid`, `best_ask`, `mid`
- `market_liveness`：`market_id`, `source`, `ts`, `is_suspended`, `suspension_reason`, `resume_ts`（若源端可观测）

### 2.3 实现步骤

1. `ingest/polymarket_client.py`：拉取市场列表与指定 `token_id` 的 CLOB 快照；写入 `markets` / `orderbook_snapshots`。  
2. `ingest/pinnacle_client.py`：  
   - **有 API**：按官方文档拉取fixtures与赔率；  
   - **无 API**：提供 `scripts/import_pinnacle_csv.py`，从手工导出 CSV 导入同一 schema（列映射写死在 README 或脚本 `-h` 说明）。  
3. 若数据源可提供盘口状态，落库 `market_liveness` 并在数据缺失时标注不可观测区间。  
4. `scripts/run_ingest_once.py`：单次拉取用于调试；cron 或循环由你本机任务调度。
5. `scripts/cleanup_data.py`：实现 TTL 清理（默认 30 天），仅清理高频快照表（如 `orderbook_snapshots`、可选 `quotes`），保留 `paper_trades`、结算与门禁统计。清理日志需记录：执行时间、删除行数、耗时。
6. 并发策略：Phase B 先用同步抓取跑通闭环；若单轮采集耗时长期超过采样周期的 70%，或盘口数量增长导致漏采，升级为 `asyncio + httpx/aiohttp`。

### 2.4 验收

- [ ] 任意一条 `market` 可从 MySQL 还原出当时盘口 JSON。  
- [ ] 时间戳全部为 UTC，并与各源 `server_time`（若有）对比记录 clock skew 字段（可选）。
- [ ] 可按赛事类型汇总 `suspension_ratio`（锁盘时长 / 可交易窗口），用于后续门禁。
- [ ] TTL 清理任务可重复执行且不影响关键表（`paper_trades`、结算、门禁统计）。

---

## 3. Phase C：共同赛事索引 + 规则结构化

### 3.1 目标

生成「候选匹配对」+ 规则一致性标签 + 映射置信度；**不匹配或低置信度未复核的不进模拟池**。

### 3.2 实现步骤

1. `matching/event_index.py`：  
   - 归一化队名/时间窗（例如开赛前 ±6h）做候选键；  
   - 引入模糊匹配（建议 `rapidfuzz`，也可 `fuzzywuzzy`/Levenshtein）做候选召回；  
   - 输出表 `match_candidates`：`poly_market_id`, `pinnacle_market_id`, `score`, `mapping_method`, `mapping_confidence`, `status`（`auto`/`manual`）。  
2. `matching/rule_matcher.py`：  
   - 从 `rules_text` 抽取结构化字段（正则 + 关键词优先，LLM 仅辅助）；  
   - 写入 `rule_tags`：`market_id`, `source`, `ot_included`, `void_rules`, `confidence`。  
3. 导出 `exports/manual_review.csv`：含 `LIKELY/UNKNOWN` 与低 `mapping_confidence` 行，供你人工打勾。

### 3.3 验收

- [ ] 随机抽取 20 对候选，人工核对与自动标签一致率 ≥ 你设定阈值。  
- [ ] `CONFLICT` 对在报表中**零**出现在盈利曲线里（硬断言或 SQL 检查）。
- [ ] 低置信度映射（低于阈值）若未人工确认，必须被 SQL 断言排除在 `paper_trades` 之外。

---

## 4. Phase D：纸面信号 + 深度加权模拟

### 4.1 目标

用保守价格计算「若当时下单，吃到多少滑点」，并记账；**不调用链上 write、不调用下注 API**。

### 4.2 核心逻辑

1. `sim/depth_vwap.py`：输入 `asks` 列表与 `notional_usd`，输出 `vwap_ask`、`filled_notional`、`unfilled_notional`。  
2. `sim/paper_engine.py`：  
   - 输入：对齐市场对、费率配置、目标名义、深度档位数 N。  
   - 当纸面利润（扣费后）> 阈值且 `latency_guard`（`stale_threshold_ms`）通过，且链上可执行性过滤（RPC 延迟/确认异常代理指标）通过时，插入 `paper_trades`：  
     `id`, `ts_open`, `poly_vwap`, `pinnacle_equiv`, `fees`, `edge_model`, `scenario`（`A` 两腿成 / `B` 第二腿失败平仓，可先只做 A，B 用固定滑点假设占位）。  
3. 赛后结算脚本：拉取或导入赛果，更新 `paper_trades.settlement_pnl`。

### 4.3 验收

- [ ] 同一快照重复运行 `paper_engine`，产生相同 `paper_trades`（确定性）。  
- [ ] 任意一笔可打印人类可读解释（价格来源、档位、费率）。
- [ ] 命中 `stale_threshold_ms`、链上可执行性过滤、或锁盘状态时，样本被标记为 `not_tradeable`，且不进入开仓统计。

---

## 5. Phase E：回测报表与门禁检查

### 5.1 目标

一键生成 `report/` 输出：指标 + 归因 + holdout（若你划分了时间段）。

### 5.2 实现步骤

1. `report/backtest_report.py`：  
   - 汇总：笔数、毛利、净利、费用占比、最大回撤（按笔累计净值简易计算即可）。  
   - 分桶：按运动类型、按时间段、按 `edge_model` 版本。  
   - 归因：失效报价占比、锁盘放弃占比、低置信度映射被拦截占比。  
2. `scripts/run_report.py --from ... --to ...`：导出 `data/report_YYYYMMDD.html` 或 `md/csv`。

### 5.4 本地异常报警（0 成本）

1. `scripts/alert_notifier.py`：支持至少一种低成本通道（Telegram Bot 或飞书/钉钉 Webhook）。  
2. 与 ingest 主流程集成：维护连续失败计数器；达到阈值（默认 5）触发告警并附带最近错误摘要。  
3. 可选增加恢复通知：失败恢复后推送 `RECOVERED`，避免误判持续故障。

### 5.3 验收（对齐 PRD 门禁）

- [ ] 样本量达标或文档声明「未达标故不进入实盘」。  
- [ ] holdout（最后 20% 时间）指标记录在案。  
- [ ] 列明已知偏差：未建模的 Pinnacle 限额、未建模的链上失败等。
- [ ] 输出存活性门禁指标：按赛事类型的 `suspension_ratio`，并形成黑名单建议。  
- [ ] 输出映射质量门禁指标：`mapping_method` 分布、人工复核通过率、低置信度占比。
- [ ] 告警演练通过：人为制造连续 5 次失败，手机端可收到通知。

---

## 6. Phase F/G（仅规划，本期不写业务代码）

| 步骤 | 内容 | 付费可能 |
|------|------|----------|
| F.1 | 极小仓位手动复制系统信号 | 无 |
| F.2 | 半自动：系统只推送，人点确认 | 无 |
| F.3 | 自动下单 + 熔断 + 对账 | RPC/服务器按需 |

**进入 F 的前置**：书面通过 `docs/PRD.md` 第 6 节全部门禁（含存活性与映射质量门禁）。

---

## 7. 推荐开发顺序（里程碑）

| 顺序 | 里程碑 | 预估（单人） |
|------|--------|----------------|
| M1 | 项目骨架 + MySQL schema + `.gitignore` | 0.5～1 天 |
| M2 | Phase A 监控 + 24h 报表 | 1～2 天 |
| M3 | Polymarket ingest 全链路 | 2～4 天 |
| M4 | Pinnacle ingest 或 CSV 降级 | 1～3 天 |
| M5 | 匹配索引 + 人工 CSV 闭环 | 3～7 天 |
| M6 | VWAP 模拟 + paper_trades | 2～5 天 |
| M7 | 结算回填 + 回测报表 | 2～4 天 |

实际随 API 熟悉程度波动。

---

## 8. 测试清单（不写单元测试时的最低限度）

- [ ] 断网 / 429 / 超时：ingest 不崩溃，写 `ingest_errors`。  
- [ ] MySQL 连接失败/断开：重连与重试（指数退避，避免打爆本地服务）。  
- [ ] 空订单簿：信号引擎跳过并计数。
- [ ] TTL 清理后数据完整性检查：关键表记录数不下降、外键/关联查询正常。  
- [ ] 异常告警防抖：同一故障窗口内不重复刷屏（可设置最小间隔）。

---

## 9. 完成后你应拥有的产物

1. 本地 MySQL：连续历史行情与纸面交易记录。  
2. 可复现报表：同一 DB → 同一数字。  
3. 一份「失败样本表」：映射失败、规则冲突、延迟失效——用于迭代策略而非自我安慰。

---

## 10. 变更记录

| 日期 | 版本 | 说明 |
|------|------|------|
| 2026-04-17 | v0.4 | 增补：TTL 清理脚本、本地异常告警、异步升级触发条件 |
| 2026-04-17 | v0.3 | 切换为本机优先：Python 3.12/3.11 + MySQL；弱网减少下载依赖 |
| 2026-04-17 | v0.2 | 同步 PRD：Latency Decay、Shadow Monitoring、映射置信度与门禁 |
| 2026-04-17 | v0.1 | 初版：开发步骤与目录约定 |
