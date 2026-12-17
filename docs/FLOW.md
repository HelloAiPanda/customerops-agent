# Agent 流程

> 本文按“一次真实运行”的顺序说明：Agent 如何决定下一步、每步产出什么、校验失败如何修复、资料缺失如何收敛。

## 1. 端到端流程

```text
用户选择资料 / 上传文件
        │
        ▼
┌───────────────────┐
│  parse_materials  │  编码回退、格式解析、类型识别、sha256 去重
└─────────┬─────────┘
          │ 无可解析资料 → 失败报告（保留 trace）
          ▼
┌───────────────────┐
│  Planner 重新评估  │
└─────────┬─────────┘
          │ 有工单？ ──是──▶ ticket_insight ──▶ SLA/满意度/批次聚类
          │ 有会话？ ──是──▶ conversation_insight ──▶ 负面率/承诺候选
          │ 有文档？ ──是──▶ document_insight ──▶ 隐瞒/产能/质量信号
          │ 有政策？ ──是──▶ policy_check ──▶ 承诺-条款判定
          ▼
┌───────────────────┐
│     risk_scan     │  11 条跨资料规则，生成带证据的风险
└─────────┬─────────┘
          ▼
┌───────────────────┐
│      verify       │  逐字引用 + 记录字段 + 数字复算
└─────────┬─────────┘
          │ 覆盖率<95% 或 有剔除 或 数字不一致
          ├──────────────▶ risk_repair（保守剔除）──▶ verify（第二次）
          │ 通过
          ▼
┌───────────────────┐
│    action_plan    │  责任人/优先级/截止/步骤/验收
└─────────┬─────────┘
          ▼
┌───────────────────┐
│  report_compose   │  Markdown / JSON / CSV
└─────────┬─────────┘
          ▼
   落盘 + 返回 payload
```

## 2. Planner 算法

Planner 不预先写死步骤，而是每次从上下文重新计算：

```python
def next_action(ctx):
    if "parse_materials" not in done:
        return "parse_materials"

    ok = [s for s in ctx.sources if s.status == "ok"]
    if not ok:
        return None                       # 全部失败，结束并输出失败报告

    has_tickets = any(s.kind == "tickets" and s.rows for s in ok)
    has_chat    = bool(ctx.messages)
    has_docs    = any(s.kind in {"notes", "qc", "doc"} and (s.lines or s.rows) for s in ok)
    has_policy  = bool(ctx.policy_sources())

    if has_tickets and "ticket_insight" not in done:       return "ticket_insight"
    if has_chat    and "conversation_insight" not in done: return "conversation_insight"
    if has_docs    and "document_insight" not in done:     return "document_insight"
    if has_policy  and "policy_check" not in done:         return "policy_check"
    if (has_tickets or has_chat or has_docs) and "risk_scan" not in done:
        return "risk_scan"
    if "verify" not in done and verify_count == 0:          return "verify"
    if ctx.needs_repair and not ctx.repair_done:            return "risk_repair"
    if ctx.repair_done and verify_count < 2:                return "verify"
    if ("risk_scan" in done or "verify" in done) and "action_plan" not in done:
        if ctx.risks:                                       return "action_plan"
        if any(i["level"] in {"error", "warn"} for i in ctx.data_issues):
                                                            return "action_plan"
    if "report_compose" not in done:                        return "report_compose"
    return None
```

外层主循环：

```python
while steps < MAX_STEPS:          # MAX_STEPS = 16
    nxt = planner.next_action(ctx)
    if not nxt:
        break
    skill_name, reason = nxt
    planner.record(ctx, skill_name, reason)   # 写 plan + trace
    result = executor.run(registry.get(skill_name), ctx)
    planner.mark_done(skill_name)
    steps += 1
    if not result.ok and skill_name == "parse_materials":
        break
    if not result.ok:
        ctx.warnings.append(...)              # 降级继续
```

`MAX_STEPS` 是硬性收敛保护：即使新增 Skill 的判定条件写错，也不会无限循环。

## 3. 决策表

| 条件 | 选择 | 记录的理由（示例） |
|---|---|---|
| 尚未解析 | `parse_materials` | 接入资料先做格式/编码/结构解析，后续能力依赖解析结果 |
| 有工单且未分析 | `ticket_insight` | 检测到 44 行工单，先计算时效/满意度/批次聚类 |
| 有会话且未分析 | `conversation_insight` | 检测到 29 条会话，抽取承诺并统计负面情绪 |
| 有内部文档/质检且未分析 | `document_insight` | 检测到周会/交接/质检类文档，扫描流程违规与产能信号 |
| 有政策且未核对 | `policy_check` | 检测到政策/制度文档，已有 3 条承诺待核对 |
| 任一业务信号就绪且未扫描 | `risk_scan` | 可用信号已就绪，执行跨资料风险聚合 |
| 首次校验 | `verify` | 已识别 11 项风险，进入证据逐字校验与数值复核 |
| 校验不通过且未修复 | `risk_repair` | 证据覆盖率不足或数值校验失败，执行保守修复后再次校验 |
| 已修复且校验次数 <2 | `verify` | 修复后二次校验，确认只保留可自证的风险 |
| 有风险且有校验结果 | `action_plan` | 按 11 项风险生成责任人/截止时间/验收标准 |
| 无风险但有数据问题 | `action_plan` | 无业务风险，但存在数据质量问题，生成数据修复待办 |
| 报告未生成 | `report_compose` | 风险、证据与待办均已就绪，生成结构化报告 |
| 无下一步 | 结束 | 写 `run_end`，落盘 |

## 4. 一次真实运行的 9 步

以 `samples/` 的 10 份资料（含坏 PDF、GBK、重复政策）为例：

| 步骤 | Skill | 决策理由 | 主要产出 |
|---|---|---|---|
| S01 | `parse_materials` | 先解析格式/编码/结构 | 8 份成功、1 份重复跳过、1 份 PDF 失败；3 条接入问题 |
| S02 | `ticket_insight` | 44 行工单 | 42 张有效工单；首响 82.9%、未解决超时 9 张；批次 20261128 聚类 7 张 |
| S03 | `conversation_insight` | 29 条会话 | 客户 19 / 客服 9；负面率 68.4%；3 条承诺候选；2 次监管词 |
| S04 | `document_insight` | 周会/交接/质检 | 隐瞒 5 条、产能 7 条、质量 3 条 |
| S05 | `policy_check` | 2 份政策 + 3 条承诺 | 17 条条款；2 冲突、1 待确认 |
| S06 | `risk_scan` | 信号就绪 | 11 项风险（7 严重 / 2 高 / 2 中） |
| S07 | `verify` | 11 项风险待校验 | 56/56 证据通过；覆盖率 100%；数字复核通过 |
| S08 | `action_plan` | 11 项风险 | 13 项待办（8 项 P0、10 项需人工复核） |
| S09 | `report_compose` | 风险/证据/待办就绪 | 8 章节报告、JSON、CSV |

实际 trace 中还会出现 `run_start`、每步 `decision`、`tool_start`、`tool_end`、`run_end`，便于前端逐步回放。

## 5. 四种资料组合的规划收敛

| 用例 | 资料 | 实际计划 | 关键行为 |
|---|---|---|---|
| full | 10 份全量 | parse → ticket → conversation → document → policy → risk → verify → action → report | 9 步，11 风险 |
| tickets_only | 2 份工单 | parse → ticket → risk → verify → action → report | 跳过会话/政策/文档；不产生承诺/隐私/流程风险 |
| chat_policy | 会话 + 政策 + 文档 | parse → conversation → document → policy → risk → verify → action → report | 跳过工单；不产生 SLA/退款/流失风险 |
| clean | 3 份干净样本 | parse → ticket → conversation → policy → risk → verify → report | 0 风险、0 待办，跳过 `action_plan` |

这让“资料不全”成为正常路径，而不是异常。

## 6. 校验与修复闭环

### 6.1 校验规则

`verify` 对每一条证据做三件事：

1. `kind="quote"`：`normalize_ws(quote) in normalize_ws(source.text)`；
2. `kind="record"`：`record_ref` 的字段与解析出的 `Ticket` 一致；
3. 政策依据：同样要求逐字出现在政策原文。

同时做数字复核：

- 重算首响达标率，与 `ticket_insight` 写入的指标比较；
- 检查退款/安全风险引用的 `ticket_id` 是否真实存在。

### 6.2 何时进入修复

```text
citation_coverage < 0.95
或 dropped_risks > 0
或 numeric_ok == False
→ needs_repair = True
```

Planner 看到 `needs_repair` 且未修复，插入 `risk_repair`。

### 6.3 修复原则

`risk_repair` 只做保守动作：

- 无证据 → 剔除；
- 置信度 <0.55 → 剔除；
- LLM 推断的越权承诺且无政策依据 → 剔除；
- 单证据且置信度 <0.7 → 轻微降置信度；
- **从不改写 quote 去凑通过**。

修复后再跑一次 `verify`，最多两次，避免无限循环。

### 6.4 一个失败样例

如果在轨迹中看到：

```text
verify: 证据覆盖率 93.8%（15/16），剔除风险 1 项，数值校验 2/2，结论：需修复
risk_repair: 修复完成：剔除 1 项风险，保留 10 项；原始证据未被改写
verify: 证据覆盖率 100.0%（15/15），剔除风险 0 项，结论：通过
```

说明系统选择了“少报一条”，而不是“保留一条无法自证的风险”。

## 7. 失败路径

| 触发 | 行为 | 用户看到什么 |
|---|---|---|
| 无任何文件 | `parse_materials` 抛 `SkillError`，主循环 break | “本次未能完成分析”，保留 trace 与修复建议 |
| 全部文件不可解析 | 同上，错误里带每个文件原因 | 失败报告 + 数据质量表 |
| 单个坏文件 | 标记 `status=error`，继续 | 报告“5、数据质量与局限”列出原因 |
| 重复文件 | `status=skipped` | 报告注明 sha256 重复 |
| 工具超时 | 重试 2 次，成功则继续 | trace 出现 `tool_retry` |
| 工具重试后仍失败 | `degraded=True`，写 warning，继续后续步骤 | 报告标注“本次运行存在工具降级” |
| 无政策文档 | 跳过 `policy_check` | 报告写“未提供政策，不能判定是否越权” |
| 无工单 | 跳过 `ticket_insight` | 不输出 SLA/退款/流失类结论 |
| 校验失败 | `risk_repair` + 二次校验 | 报告列出驳回记录与人工复核项 |
| 结果落盘失败 | 捕获 `OSError`，写 warning | 接口仍返回 payload，不 500 |

## 8. 产物与数据流

```text
runtime/runs/{run_id}/
├─ report.md      # 人读：8 章节 Markdown
├─ report.json    # 机读：完整 payload（风险/证据/指标/轨迹/报告）
├─ todos.csv      # Excel 可打开：待办清单（UTF-8 BOM）
├─ trace.json     # 审计：每步决策、工具调用、重试、耗时
└─ manifest.json  # 运行元信息：文件 sha256、类型、状态
```

`Agent.run(options={"no_persist": True})` 用于评测和单测，不落盘，避免污染 `runtime/`。

前端读取顺序：

1. `GET /api/health` 显示版本/模式；
2. `GET /api/samples` 渲染资料清单；
3. `POST /api/analyze` 获取 payload；
4. 结果页渲染 KPI/风险/待办/证据/报告/轨迹；
5. 下载走 `/api/runs/{id}/report.md` 与 `todos.csv`。

## 9. 时间与规模

- 全量 10 份资料：约 40ms（本机 Python 3.15.2，规则模式）；
- 单用例评测：约 7–40ms；
- 主要成本是解析 XLSX/DOCX 与渲染报告，规则计算量很小；
- 单文件上限 8MB、最多 20 个文件、单文件最多解析 40 万字符；
- LLM 模式会增加一次网络调用（默认超时 25 秒），失败自动回退规则，不阻塞整体流程。
