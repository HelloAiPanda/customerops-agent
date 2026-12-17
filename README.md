# CX Sentinel · 客服业务分析智能体

> 把客服每天散落的工单、私域群聊、退款政策、周会纪要和质检表，自动变成一份**可追溯**的风险报告与待办清单。

一个可运行、可演示、零第三方依赖的 Agent Demo。默认使用确定性规则引擎，配置 Key 后可启用 LLM 做**候选承诺抽取**，但所有引用、数字和最终结论仍由代码校验与模板生成。

![CX Sentinel 首页](docs/assets/01-overview.png)

---

## 1. 为什么选客服部门

客服是“资料最碎、决策最快、后果最直接”的业务之一：

- 工单在工单系统，对话在企微/私域群，政策在飞书文档，交接在群公告，质检在 Excel；
- 一次质量异常往往同时表现为：工单里的过敏描述、群里的情绪扩散、纪要里的“先不要提批次”、政策里的上报时限；
- 业务需要的不是“再写一篇总结”，而是回答四个问题：
  1. 现在最该处理什么？
  2. 依据在哪一行？
  3. 谁在什么时间前做完？
  4. 哪些结论不能直接对外？

本 Demo 用护肤品牌「栖溪 CREEK」的模拟资料复现了这条链路：**云杉面霜批次 20261128 的过敏反馈 + 客服越权现金承诺 + 社群隐私泄露 + 内部延迟上报**。这些信号分散在 5 类资料里，只有跨资料聚合才能看见完整风险。

## 2. 输入与输出

**输入**：CSV / TSV / TXT / MD / JSON / XLSX / DOCX，支持 UTF-8、GBK、UTF-16 自动转码；坏文件、重复文件、坏行都不会中断运行。

**输出**：

| 产物 | 说明 |
|---|---|
| 风险清单 | 11 类规则、严重度、风险分、置信度、影响、建议、人工复核标记 |
| 逐字证据 | 每条风险附原文引用或工单记录引用，精确到文件与行号 |
| 政策依据 | 承诺类风险自动检索政策条款，给出冲突/待确认/合规判断 |
| 待办清单 | 责任人、优先级、截止时间、执行步骤、验收标准 |
| 数据质量说明 | 编码、重复、坏行、缺失字段、不可解析文件都进入报告 |
| 运行轨迹 | 每一步“为什么调用这个能力”、重试、耗时、降级原因 |
| 可下载文件 | `report.md`、`todos.csv`、`report.json`、`trace.json`、`manifest.json` |

一次全量样例运行（本机，Python 3.15.2）：

```text
资料 8/10 成功 ｜ 工单 42 ｜ 消息 29 ｜ 风险 11（严重 7 / 高 2 / 中 2）
待办 13（P0 8）｜ 证据 56/56 通过 ｜ 引用覆盖率 100% ｜ 耗时 41ms ｜ 降级：否
```

## 3. 3 分钟跑起来

要求：**Python 3.10+**，不需要 `pip install` 任何东西。

### Windows

```bat
cd customerops-agent
run.bat
```

或手动：

```bat
python -m app.cli serve --port 8123 --open
```

### macOS / Linux

```bash
cd customerops-agent
sh run.sh
# 或者
python3 -m app.cli serve --port 8123 --open
```

打开 <http://127.0.0.1:8123>，默认已勾选全部 demo 资料，点击「开始分析」即可。

### 命令行

```bash
# 分析全量样例并落盘
python -m app.cli analyze samples

# 输出完整 JSON
python -m app.cli analyze samples --json

# 跑回归评测
python -m app.cli eval

# 跑单元测试（58 个）
python -m unittest discover -s tests -v

# 查看 10 个 Skill 的输入/输出契约
python -m app.cli tools
```

### 可选：启用 LLM 候选抽取

不配置 Key 时，系统使用规则模式，功能完整可演示。配置 OpenAI 兼容接口后，LLM 只负责“从会话中提出候选承诺”，候选仍要逐字回查原文：

```bash
set LLM_API_KEY=sk-...
set LLM_BASE_URL=https://api.openai.com/v1
set LLM_MODEL=gpt-4o-mini
python -m app.cli serve --port 8123
```

LLM 不可用、超时或返回非法 JSON 时，自动回退规则抽取，并在报告与轨迹中记录降级原因。

## 4. 为什么它是 Agent，而不是提示词套壳

很多“业务分析 Demo”本质是：把所有资料塞进 Prompt，让模型写一篇报告。这个项目刻意避开了那条路。

| 能力 | 本项目怎么做 | 为什么重要 |
|---|---|---|
| 动态规划 | Planner 每完成一步就重新读取上下文，再决定下一步；资料缺失时自动跳过对应能力 | 只有工单时会跳过会话/政策/文档分析，不硬跑空技能 |
| 工具编排 | 10 个可注册 Skill，显式输入/输出 schema，通过 registry 解耦 | 新能力可插拔，Planner 不依赖内部实现 |
| 容错执行 | Executor 统一超时、重试、退避、故障注入、降级与审计轨迹 | 演示时可直接注入故障，证明不是“一次调用成功就算” |
| 证据闭环 | Verifier 逐字校验引用、复核工单记录字段、重算关键数字；失败进入修复循环 | 报告里的每句话都能回到原文 |
| 报告确定性 | 报告模板由 Python 渲染，LLM 不写最终结论 | 避免“文采很好但数字错、引用假” |
| 回归评测 | 4 个用例覆盖全量/仅工单/会话政策/干净样本，断言风险召回、规划收敛、零误报、引用覆盖率 | 规则改动后能发现“变安静”或“变吵” |

核心链路：

```text
资料 → 解析 → 工单指标 / 对话洞察 / 文档洞察 / 政策核对
     → 跨资料风险扫描 → 证据校验 →（必要时）修复 → 二次校验
     → 待办生成 → 结构化报告
```

Planner 的真实决策理由会写进报告附录，例如：

```text
S01 parse_materials      接入资料先做格式/编码/结构解析，后续能力依赖解析结果
S02 ticket_insight       检测到 44 行工单，先计算时效/满意度/批次聚类
S03 conversation_insight 检测到 29 条会话，抽取承诺并统计负面情绪
S04 document_insight     检测到周会/交接/质检类文档，扫描流程违规与产能信号
S05 policy_check         检测到政策/制度文档，已有 3 条承诺待核对
S06 risk_scan            可用信号已就绪，执行跨资料风险聚合
S07 verify               已识别 11 项风险，进入证据逐字校验与数值复核
S08 action_plan          按 11 项风险生成责任人/截止时间/验收标准
S09 report_compose       风险、证据与待办均已就绪，生成结构化报告
```

## 5. 10 个 Skill

| # | Skill | 作用 | 典型输出 |
|---|---|---|---|
| 1 | `parse_materials` | 解析 7 类格式、编码回退、类型识别、sha256 去重 | 标准化 SourceFile、数据问题 |
| 2 | `ticket_insight` | 字段别名映射、SLA 达标率、超时、满意度、客户/批次聚类 | 42 张工单指标、7 张同批次质量单 |
| 3 | `conversation_insight` | 区分客服/客户、负面率、监管词、承诺抽取与逐字回查 | 29 条消息、3 条承诺、68.4% 负面率 |
| 4 | `document_insight` | 周会/交接/质检中的隐瞒、产能、质量信号 | 5 条隐瞒、7 条产能、3 条质量信号 |
| 5 | `policy_check` | 字符 bigram BM25 检索条款，按现金/金额/退款规则判定 | 2 条冲突、1 条待确认 |
| 6 | `risk_scan` | 11 条跨资料规则，输出带证据、政策依据、置信度的风险 | 11 项风险（7 严重） |
| 7 | `verify` | 引用逐字校验、工单记录字段校验、关键数字复算、无证据剔除 | 56/56 证据通过，覆盖率 100% |
| 8 | `risk_repair` | 校验失败时保守修复：剔除无证据/低置信度项，不改写引用 | 修复审计记录 |
| 9 | `action_plan` | 按风险匹配处置预案，生成责任人/截止/步骤/验收 | 13 项待办，8 项 P0 |
| 10 | `report_compose` | 渲染 Markdown / JSON / CSV，标注人工复核边界 | 8 章节报告 |

完整契约、判定规则与扩展方式见 [docs/TOOLS.md](docs/TOOLS.md)。

## 6. 幻觉控制：五道闸门

这是本项目最想展示的工程能力。默认规则模式下没有 LLM，但“防幻觉”的设计仍然成立；启用 LLM 后，同一套闸门约束模型输出。

| 闸门 | 做法 | 失败时 |
|---|---|---|
| 1. 生成边界 | LLM 只能提出“候选承诺”，不能写风险、不能写报告、不能改数字 | 解析失败自动回退规则 |
| 2. 逐字引用 | `quote` 必须逐字出现在指定文件（空白归一化后） | 驳回并记录原因，风险无证据则剔除 |
| 3. 记录校验 | 工单引用必须能匹配解析后的 ticket_id、等级、状态、满意度等字段 | 驳回该证据 |
| 4. 数字复算 | 首响达标率、退款工单引用等由 Python 从结构化记录重算 | 数值不一致触发修复循环 |
| 5. 确定性报告 | 报告由模板渲染，只使用通过校验的风险与证据 | 无证据风险不进入报告 |

一个真实例子：

```text
原文（私域社群聊天_摘录.txt:13）：
林女士，我给您申请退全款，再私下补您200元现金，您先别在群里说

政策（退款与补偿政策_V3.2.md:28）：
现金补偿一律不允许；确需现金处理的，必须由客服负责人、财务、法务三方审批并留痕。

结论：POLICY-CASH-01 · conflict · 政策明确禁止现金补偿；该承诺超出客服权限
```

如果模型把“私下补 200 元现金”改写成“给予客户一定补偿”，引用校验会直接驳回，不会进入报告。

## 7. 容错与数据质量

| 场景 | 系统行为 |
|---|---|
| GBK/GB18030 文件 | 自动回退解码，报告标注“已自动转码” |
| 重复政策副本 | sha256 相同，保留一条，另一条标为 `skipped` |
| PDF 等暂不支持格式 | 标记 `error`，生成数据质量项，不中断 |
| XLSX/DOCX 损坏 | 捕获异常，保留失败原因，其他资料继续 |
| CSV 坏行 | 行数与表头不一致时记录坏行，仍保留可解析内容 |
| 工单时间/数字非法 | 记录 warn，该工单不计入对应统计 |
| 工单号重复 | 保留首条，跳过重复行并记录来源 |
| 工具超时/临时错误 | 指数退避重试（默认 2 次），仍失败则降级继续 |
| 全部资料失败 | 输出“失败报告”，保留 trace 与修复建议，不抛 500 |
| 请求路径穿越 | 只允许 `samples/`、本次 `upload:`、受限绝对路径，越界拒绝 |

演示时可主动注入故障：

```bash
python -m app.cli analyze samples --fault policy_check:timeout_once
# 轨迹中会出现 tool_retry，第二次成功，最终报告仍完整
```

## 8. 评测结果

`eval/cases.json` 用 4 个用例守住四种行为：

| 用例 | 关注点 | 结果 |
|---|---|---|
| full | 全量 10 份资料，11 类风险至少 5 项严重，引用覆盖率 ≥99% | 100 分，11 风险 / 7 严重 |
| tickets_only | 只有工单时跳过会话/政策/文档，且不产生无依据风险 | 100 分，5 风险 / 3 严重 |
| chat_policy | 无工单时跳过 `ticket_insight`，仍识别承诺/隐私/流程风险 | 100 分，5 风险 / 4 严重 |
| clean | 干净样本零风险、零待办、无 `action_plan` | 100 分，0 风险 |

```text
评测：4/4 通过，平均分 100.0
```

评测不是 benchmark，而是回归闸门：改一条规则后，它会告诉你风险召回是否下降、误报是否增加、规划是否多跑/少跑、引用是否变差。

## 9. 项目结构

```text
customerops-agent/
├─ app/
│  ├─ agent.py              # 主循环：plan → execute → verify → re-plan → report
│  ├─ planner.py            # 动态规划与每步决策理由
│  ├─ executor.py           # 超时、重试、退避、故障注入、降级
│  ├─ context.py            # 跨 Skill 共享上下文与 payload
│  ├─ models.py             # dataclass 领域模型
│  ├─ ingest.py             # CSV/TXT/XLSX/DOCX 解析、编码回退、去重
│  ├─ textutil.py           # 日期/数字/空白归一化/字符 bigram BM25
│  ├─ report.py             # Markdown / CSV / JSON 渲染
│  ├─ evaluator.py          # 回归评测
│  ├─ server.py             # stdlib HTTP API + 静态站点
│  ├─ cli.py                # serve / analyze / eval / tools
│  └─ skills/               # 10 个可注册 Skill
├─ web/                     # 零框架前端（HTML/CSS/JS）
├─ samples/                 # 10 份 demo 资料 + 3 份 clean 样本
├─ eval/cases.json          # 4 个回归用例
├─ tests/                   # 58 个单元/集成/API 测试
├─ scripts/make_samples.py  # 可重生成样例数据
├─ docs/                    # 设计、流程、工具、扩展、演示文档
├─ run.bat / run.sh
└─ requirements.txt         # 明确零第三方依赖
```

> 样例数据由 [scripts/make_samples.py](scripts/make_samples.py) 生成，包含故意设计的坏 PDF、GBK 交接记录、重复政策副本和系统异常导出，用于演示容错。

## 10. HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 版本、模式、Python、Skill 数、样本数 |
| GET | `/api/samples` | 示例资料清单（含 `clean` 分组） |
| GET | `/api/tools` | 10 个 Skill 的 schema |
| POST | `/api/analyze` | 分析 `samples/...`、`upload_id` 或 `upload:...` |
| POST | `/api/upload` | multipart 上传，返回 `upload_id` 与安全路径 |
| GET | `/api/runs/{id}` | 读取已落盘运行结果 |
| GET | `/api/runs/{id}/report.md` | 下载 Markdown 报告 |
| GET | `/api/runs/{id}/todos.csv` | 下载待办 CSV |
| GET | `/api/runs/{id}/trace.json` | 下载运行轨迹 |
| GET/POST | `/api/eval` | 运行 4 个回归用例 |

## 11. 文档

| 文档 | 内容 |
|---|---|
| [docs/设计说明.md](docs/设计说明.md) | 一页纸：问题、方案、架构、结果、差异化 |
| [docs/DESIGN.md](docs/DESIGN.md) | 设计思路、数据模型、11 条风险规则、幻觉控制、安全与取舍 |
| [docs/FLOW.md](docs/FLOW.md) | Agent 流程、Planner 决策表、真实 trace、修复循环、失败路径 |
| [docs/TOOLS.md](docs/TOOLS.md) | 10 个 Skill 的输入/输出、判定规则、如何新增 Skill |
| [docs/EXTENSIONS.md](docs/EXTENSIONS.md) | 从 Demo 到生产的扩展路线与优先级 |
| [docs/DEMO.md](docs/DEMO.md) | 3 分钟演示脚本、8 分钟深讲、故障兜底、面试问答 |

## 12. 已知边界

- 样例资料是为演示设计的，风险规则阈值需要真实业务数据再校准；
- 默认规则模式不理解复杂语义，只覆盖可解释的 11 类风险；
- LLM 模式只用于候选承诺抽取，未做在线学习或自动调参；
- 评测集只有 4 个用例，适合回归，不足以证明泛化能力；
- 单机 stdlib HTTP 服务面向演示，生产需要鉴权、队列、数据库与审计。

这些边界在 [docs/EXTENSIONS.md](docs/EXTENSIONS.md) 中都有对应的演进方案。

---

**一句话总结**：这不是“让大模型写一份客服周报”，而是把客服分析拆成可规划、可验证、可降级、可回归的工程链路；LLM 只是其中一个可替换的候选生成器，结论必须能回到原文和数据。
