# 工具说明（Skills）

> 10 个 Skill 是 Agent 的能力边界。Planner 只认识名字与 schema，Executor 只负责可靠调用，业务逻辑都封装在 Skill 内部。

## 1. Skill 契约

```python
class Skill:
    name = "base"
    title = "基础能力"
    description = ""
    timeout = 8
    input_schema = {}
    output_schema = {}

    def run(self, ctx) -> SkillResult:
        ...
```

`SkillResult` 统一返回：

```json
{
  "ok": true,
  "skill": "ticket_insight",
  "summary": "工单 42 张：首响达标 82.9%，解决达标 100.0%，未解决超时 9 张",
  "data": {"ticket_total": 42},
  "error": "",
  "duration_ms": 3,
  "attempts": 1,
  "degraded": false
}
```

### 1.1 注册与调用

```python
REGISTRY = build_registry()
skill = REGISTRY.get("risk_scan")
result = Executor().run(skill, ctx)
```

`SkillRegistry` 会拒绝重复注册；`KeyError` 由 Agent 捕获并写 trace，不会让主循环崩溃。

### 1.2 Executor 的可靠性职责

| 能力 | 行为 |
|---|---|
| 超时 | 每个 Skill 在独立线程执行，超过 `skill.timeout` 抛 `FutureTimeout` |
| 重试 | 默认 `TOOL_RETRIES=2`，临时错误退避 `0.15s × attempt` |
| 不可重试 | `SkillError` 立即返回失败 |
| 故障注入 | `fault_injection` 支持 `skill:timeout_once`、`skill:error_once` |
| 降级 | 重试耗尽后返回 `ok=False/degraded=True`，写 warning，Planner 继续 |
| 审计 | 每次调用写 `tool_start` / `tool_retry` / `tool_error` / `tool_end` |

故障注入示例：

```bash
python -m app.cli analyze samples --fault policy_check:timeout_once
python -m app.cli analyze samples --fault conversation_insight:error_once
```

## 2. 能力目录

| # | name | title | 默认超时 | 核心职责 |
|---|---|---|---|---|
| 1 | `parse_materials` | 资料解析 | 15s | 多格式解析、编码回退、类型识别、去重 |
| 2 | `ticket_insight` | 工单指标 | 8s | 字段标准化、SLA、满意度、聚类 |
| 3 | `conversation_insight` | 对话洞察 | 10s | 角色识别、负面/监管、承诺抽取 |
| 4 | `document_insight` | 内部文档洞察 | 6s | 隐瞒/产能/质量信号 |
| 5 | `policy_check` | 政策核对 | 8s | 条款索引、承诺判定 |
| 6 | `risk_scan` | 风险扫描 | 10s | 11 条跨资料规则 |
| 7 | `verify` | 证据校验 | 6s | 逐字引用、记录字段、数字复算 |
| 8 | `risk_repair` | 证据修复 | 5s | 保守剔除、二次校验前置 |
| 9 | `action_plan` | 待办生成 | 5s | 责任人/截止/步骤/验收 |
| 10 | `report_compose` | 报告生成 | 5s | Markdown / CSV / JSON |

---

## 3. 逐个 Skill 说明

### 3.1 `parse_materials` · 资料解析

**输入**：`ctx.paths`。

**支持格式**：`.csv`、`.tsv`、`.txt`、`.md`、`.markdown`、`.json`、`.log`、`.xlsx`、`.docx`。

**处理流程**：

1. 检查大小（单文件 8MB）与扩展名白名单；
2. 读取字节并做编码回退：`utf-8-sig → utf-8 → gb18030 → utf-16 → utf-8(replace)`；
3. CSV 用 `csv.Sniffer` 推断分隔符（`, ; \t |`），保留 `__line__` 行号；
4. XLSX 用 `zipfile + ElementTree` 读取 sharedStrings 与第一个 sheet；
5. DOCX 读取 `word/document.xml` 的段落文本；
6. 类型识别：
   - 表头含“工单/问题描述/客户等级/处理状态” → `tickets`；
   - 表头含“抽检/质检/不合格” → `qc`；
   - 文本像聊天（时间 + 说话人 + 冒号 ≥35%）→ `chat`；
   - 文件名/正文含“政策/制度/规范/补偿/退款” → `policy`；
   - 含“纪要/会议/交接/周报/日报/排班” → `notes`；
   - 其余 → `doc`；
7. 对 `notes/policy/doc` 生成段落；对 `chat` 解析消息；
8. 在 `ingest_paths` 中按 sha256 去重，重复文件标记 `skipped`；
9. 坏文件标记 `error`，写数据质量问题，不抛异常。

**输出**：`sources`、`tickets` 行数、`messages` 数、`issues` 数、`failed` 数。

**边界**：PDF、图片、压缩包明确提示“暂不解析”；XLSX 只读第一个 sheet；单文件最多解析 40 万字符。

### 3.2 `ticket_insight` · 工单指标

**输入**：`kind="tickets"` 且 `status="ok"` 的 SourceFile。

**字段别名**（节选）：

| 标准字段 | 可识别列名 |
|---|---|
| `ticket_id` | 工单号、工单编号、工单ID、ticket_id、id |
| `created_at` | 创建时间、创建日期、提交时间、时间 |
| `level` | 客户等级、会员等级、等级、客户级别 |
| `description` | 问题描述、描述、内容、诉求、问题 |
| `first_response_min` | 首次响应分钟、首响、首响(分钟) |
| `resolve_hours` | 解决时长小时、解决时长、处理时长 |
| `satisfaction` | 满意度、评分 |
| `agent` | 处理坐席、坐席、客服、处理人 |

**规范化**：

- 等级：黑金/钻石 → 黑金；白金/金卡/VIP → 白金；普通/银卡 → 普通；
- 状态：已完成/关闭 → 已解决；跟进中 → 处理中；待处理/超时 → 未解决；
- 商品：云杉修护面霜、山茶花精华油、氨基酸洁面乳、雪松身体乳、双12礼盒；
- 批次：`批次/批号: xxx` 或 8 位 `20xxxxxx`；
- 症状/质量词：来自 `config.SYMPTOM_WORDS` / `QUALITY_WORDS`。

**指标**：

- `ticket_total/resolved/processing/unresolved`；
- `first_response_rate`、`resolution_rate`、`unresolved_overdue`；
- `avg_satisfaction`、`low_satisfaction`、`negative_ticket_rate`；
- `repeat_customers`（同客户 ≥2 单）；
- `clusters`（商品 + 批次 + 症状/质量词，排除纯物流破损）；
- `daily`（按天工单/负面数）。

**数据问题**：缺描述、缺时间、时间/数字非法、等级未知、工单号重复，都会写入 `ctx.data_issues`，并跳过或降级该行统计。

### 3.3 `conversation_insight` · 对话洞察

**输入**：`ctx.messages`（来自 chat 类文件）。

**角色识别**：

- 说话人含“系统/机器人/公告” → `system`；
- 含“客服/小周/小林/小陈/主管/店长/售后/官方/运营/质检” → `staff`；
- 其余 → `customer`。

**指标**：

- 客户/客服/系统消息数、参与者、负面消息数、负面率；
- 监管词命中（12315/12378/12345/黑猫/市场监管局/媒体/起诉等）；
- 时间范围、按天分布。

**承诺抽取（规则）**：

- 客服消息含“赔/补偿/退款/免单/补您/送您/私下/优惠券”等；
- 客户转述含“客服曾说/承诺/表示/答应” → `actor="reported"`；
- 金额用 `(\d{2,5})\s*(元|块)` 提取；
- 类型：现金/券/退款/其他；
- 过泛的“退款”描述会被过滤，避免把普通咨询当承诺。

**承诺抽取（可选 LLM）**：

- 只发送 ≤300 字符的客服/客户消息，最多 24 条；
- LLM 返回 `{claims:[{id,type,actor,amount,quote}]}`；
- 每个 `quote` 必须逐字出现在对应消息，否则驳回并写审计；
- 金额缺失时从 quote 回填；
- 失败/超时/非法 JSON → 回退规则，写 `fallback`。

**输出**：指标 + `claims` + `llm_audit`（candidates/accepted/rejected/examples）。

### 3.4 `document_insight` · 内部文档洞察

**输入**：`kind in {notes, doc, qc}` 的 SourceFile。

**信号词**：

| 类型 | 关键词（节选） |
|---|---|
| `concealment` | 不要提、不要对外、别声张、不上报、暂未上报、压下来、先按普通、等她删、私下、控制舆情、冷处理 |
| `capacity` | 积压、缺人、在岗、排队、抽检率、人手、排班、超时、压单 |
| `quality_signal` | 过敏反馈、客诉上升、不合格、同一批次、建议上报、未升级 |

**规则**：一行命中多个类型时按“隐瞒 > 产能 > 质量”取一个，避免同一行重复计数；质检表的每一行拼接后匹配质量词；完全相同 `(source, line, quote)` 去重。

**输出**：`signals`、`by_type`、`signal_count`。

### 3.5 `policy_check` · 政策核对

**步骤**：

1. 收集 `kind="policy"` 且 `status="ok"` 的段落（≥6 字符）；
2. 用字符 unigram + bigram 构建 BM25 索引；
3. 对每条 `Claim` 检索 top-5 条款；
4. 优先选择含“现金/补偿/退款/拆封/隐私/手机号/上报/过敏”的条款；
5. 按类型判定，输出 `PolicyFinding`。

**判定规则**：

| 条件 | verdict | rule |
|---|---|---|
| 现金承诺 + 政策明确禁止现金 | conflict | `POLICY-CASH-01` |
| 现金承诺 + 政策未明确禁止 | unclear | `POLICY-CASH-02` |
| 金额 > 条款上限 | conflict | `POLICY-LIMIT-01` |
| 金额 ≤ 条款上限 | ok | `POLICY-LIMIT-02` |
| 退款承诺涉及“到账”时效 | unclear | `POLICY-REFUND-ETA` |
| 拆封后不满意，政策写明未拆封才适用无理由 | conflict | `POLICY-REFUND-01` |
| 退款需质检确认 | unclear | `POLICY-REFUND-02` |
| 券/赠品价值超一线权限 | conflict | `POLICY-COUPON-01` |
| 券类补偿在权限内 | ok | `POLICY-COUPON-02` |
| 无匹配条款 | unclear | `POLICY-NOMATCH` |
| 其他相关但需业务确认 | unclear | `POLICY-OTHER-01` |

每条 finding 同时携带 `claim_evidence`（原始表述）与 `policy_evidence`（条款原文），方便人工复核。

### 3.6 `risk_scan` · 风险扫描

11 条规则、触发条件与严重度见 [DESIGN.md 第 6 节](DESIGN.md#6-风险规则11-条)。这里补充工程细节：

- 风险必须至少有一个 `Evidence`；
- 同 `category + metrics.key` 的风险会合并证据，避免同一批次/同一承诺重复成多条；
- `_score = base + min(8, evidence_count * 2)`，base 为 88/70/45/20；
- 严重/高风险默认 `needs_human_review=True`；
- 政策类风险通过 `policy_index` 检索 1–2 条依据；
- 风险按严重度、分数排序后重新编号 `R-001...`。

**输出**：`risk_total`、`by_severity`、`rules`（触发规则名）。

### 3.7 `verify` · 证据校验

这是幻觉闸门，规则见 [DESIGN.md 第 8 节](DESIGN.md#8-幻觉控制五道闸门)。工程输出：

```json
{
  "citation_coverage": 1.0,
  "evidence_total": 56,
  "evidence_valid": 56,
  "rejected": [],
  "rejected_count": 0,
  "dropped_risks": 0,
  "line_corrections": [{"file": "...", "from": 99, "to": 13}],
  "numeric_checks": [{"name": "first_response_rate", "expected": 82.9, "actual": 82.9, "ok": true}],
  "numeric_ok": true
}
```

- 引用行号错误但 quote 存在于别处 → 自动修正行号（记录在 `line_corrections`）；
- 风险所有证据都失败 → 从 `ctx.risks` 剔除，记 `dropped_risks`；
- 政策依据失败 → 只移除该依据，不直接剔除风险；
- 覆盖率公式：`valid / total`，无证据且无风险时为 1.0。

### 3.8 `risk_repair` · 证据修复

**触发**：`coverage < 0.95` 或 `dropped_risks > 0` 或 `numeric_ok == False`。

**动作**：

- 无证据 → 剔除；
- `confidence < 0.55` → 剔除；
- `source="llm"` 的越权承诺且无政策依据 → 剔除；
- 单证据且 `<0.7` → 降 0.05（最低 0.55）；
- 写 warning，标记 `repair_done=True`；
- 不改写任何 quote。

### 3.9 `action_plan` · 待办生成

**输入**：`ctx.risks` + `ctx.data_issues`。

**优先级**：critical → P0，high → P1，medium → P2，low → P3。

**预案**：每个风险类别一份 playbook，包含标题、责任人、截止小时、步骤、验收标准。

| 类别 | 首个动作（示例） | 责任人 |
|---|---|---|
| product_safety | 暂停涉事批次销售并取样送检 | 品质部 |
| legal_escalation | 升级监管/舆情投诉并保全证据 | 客服主管 + 法务 |
| privacy_leak | 撤回个人信息并启动隐私事件流程 | 信息安全 + 法务 |
| process_violation | 撤销隐瞒指令并启动独立复核 | 合规负责人 |
| unauthorized_commitment | 质检复核承诺并纠正执行口径 | 质检专员 |
| sla_breach | 超时工单逐单清零 | 客服主管 |
| churn_risk | 高价值客户一对一回访 | 客户成功 |
| refund_delay | 退款积压专项清理 | 售后主管 + 财务 |
| sentiment_spike | 社群统一说明并建立舆情监测 | 私域运营 |
| promotion_gap | 活动履约核对与补发 | 电商运营 |
| service_capacity | 补充夜班排班与峰值预案 | 客服负责人 |

**额外待办**：

- 有 error/warn 数据问题 → “修复资料接入与导出问题”（数据工程，P1）；
- 有数据问题且引用覆盖率 <100% → “人工复核未通过自动校验的引用”（质检专员，P1，必须人工）。

**人工复核**：critical/high 或 `needs_human_review` 的待办标记 `human_required=True`。

### 3.10 `report_compose` · 报告生成

**输入**：已校验的 `ctx`。

**输出**：`ctx.report_markdown`，包含：

1. 结论摘要；
2. 业务概览（指标表、按等级/问题类型）；
3. 风险清单（事实/影响/证据/政策依据/建议）；
4. 待办清单（表格 + 每项步骤/验收）；
5. 数据质量与局限；
6. 人工复核清单；
7. 分析口径（SLA、11 条规则、数字来源）；
8. 附录（资料清单、Agent 执行计划）。

同时可生成 `render_todos_csv(ctx)`；JSON 由 `ctx.to_payload()` 提供。报告不使用 LLM 生成。

---

## 4. 新增一个 Skill

以“按渠道汇总负面率”为例：

```python
from ..models import SkillResult
from .base import Skill, SkillError

class ChannelSentimentSkill(Skill):
    name = "channel_sentiment"
    title = "渠道情绪"
    description = "按渠道汇总工单与负面率，识别异常渠道。"
    timeout = 5
    input_schema = {"type": "object", "required": ["tickets"]}
    output_schema = {
        "type": "object",
        "properties": {"channels": {"type": "array"}},
    }

    def run(self, ctx) -> SkillResult:
        if not ctx.tickets:
            raise SkillError("没有工单数据")
        buckets = {}
        for t in ctx.tickets:
            b = buckets.setdefault(t.channel, {"total": 0, "negative": 0})
            b["total"] += 1
            if t.satisfaction is not None and t.satisfaction <= 2:
                b["negative"] += 1
        channels = [
            {"channel": k, **v, "negative_rate": round(100 * v["negative"] / v["total"], 1)}
            for k, v in buckets.items()
        ]
        ctx.insights["channel_sentiment"] = channels
        return self.ok(f"渠道 {len(channels)} 个", channels=channels)
```

注册：

```python
# app/agent.py
for skill in (..., ChannelSentimentSkill()):
    reg.register(skill)
```

然后二选一：

- 让 Planner 在 `ticket_insight` 之后调用它；
- 或把它作为 `risk_scan` 的内部依赖（不单独出现在计划里）。

**约束**：

1. 不要在 Skill 里直接写最终报告；
2. 不要吞掉异常，交给 Executor 统一处理；
3. 证据必须能回到 `SourceFile` 的行或工单记录；
4. 输出必须可 JSON 序列化；
5. 新增规则要补评测用例。

## 5. 工具目录 API

`GET /api/tools` 返回：

```json
{
  "tools": [
    {
      "name": "verify",
      "title": "证据校验",
      "description": "逐条校验引用是否逐字出现在原文...",
      "timeout_seconds": 6,
      "input": {"type": "object", "properties": {"risks": {"type": "array"}}},
      "output": {"type": "object", "properties": {"citation_coverage": {"type": "number"}}}
    }
  ]
}
```

前端「工具」弹窗直接渲染这份 schema，方便面试官查看每个能力边界。

## 6. 工具失败时的行为

| 场景 | 结果 |
|---|---|
| `policy_check` 无政策 | `SkillError` → 跳过，报告标注无法判定越权 |
| `conversation_insight` 无消息 | `SkillError` → 跳过 |
| `ticket_insight` 无有效行 | `SkillError` → 跳过 |
| `risk_scan` 无任何信号 | `SkillError` → 跳过 |
| `verify` 失败 | 写入空 verification，继续生成报告并标注未校验 |
| `action_plan` 无风险且无数据问题 | `SkillError` → 跳过，报告中无待办 |
| 任意工具重试后仍失败 | `degraded=True`，warning，继续后续步骤 |
