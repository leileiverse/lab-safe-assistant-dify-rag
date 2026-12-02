# AGENTS.md — 基于 Dify 的实验室安全小助手

> **Version 1.2.0**（V1.0.0 正文保留；变更见文末第 7、8 节）  
> 面向 AI 代理与协作者  
> 2026-07-01 初版 · 2026-12-02 追加 V1.1 / V1.2

---

## 1. 项目定位

本项目是一个**大学生创新项目（大创）**原型，基于 **FastAPI + Dify + RAG** 构建的实验室安全问答系统。核心目标：可演示、可验收、可答辩。不是生产级 SaaS，不必过度工程化。

- **主链路**：用户提问 → 本地 KB 检索 / 安全规则匹配 → Dify 上游 SSE 调用 → 结构化回答
- **技术栈**：FastAPI 0.115、React SPA、Dify Docker（本地 8081）、CSV 知识库
- **关键指标**：3009 条结构化知识资产、有效回答率 >95%、响应 <3s、7×24 三个月试运行

---

## 2. 致命 Bug 检查清单（每次修改必查）

### 2.1 并发与异步

- **async 路由中禁止直接调用同步 IO**（`requests.post`, `requests.get` 等）。如果路由是 `async def`，必须用 `run_in_threadpool` 包装，或改用 `httpx.AsyncClient`。
- **FastAPI 的 `def` 路由会自动在线程池中执行**，这是安全的。`async def` 路由才会直接跑在事件循环上。

### 2.2 SSRF 与网络边界

- `resolve_dify_api_base()` 已启用 **host 白名单**（默认 `127.0.0.1`, `localhost`, `::1`）。如果部署环境需要其他 host，通过 `DIFY_ALLOWED_HOSTS` 环境变量显式配置。
- `build_dify_proxy_auth()` **禁止透传入站 `Authorization`**。只能使用服务器端配置的 `DIFY_APP_API_KEY`。
- 上游代理接口（`/v1/parameters`, `/v1/chat-messages`）不要把入站请求任意转发到未校验的 URL。

### 2.3 资源泄漏

- 每次 `requests.post(..., stream=True)` 或 `requests.get(...)` 后必须调用 `.close()`，或使用 `try/finally` 确保关闭。
- SSE 流式响应（StreamingResponse）的迭代器必须在 `finally` 中关闭上游连接。

### 2.4 Schema 一致性

- 知识库 CSV 表头修改必须同步到 `libs/kb_schema.py`。
- `KB_HEADERS`（29 列）是权威定义，`DIFY_IMPORT_FIELDS`（25 列）自动排除内部字段 `id/last_updated/reviewer/status`。
- `scripts/quality_gate.py` 会校验实际 CSV 表头与 `KB_HEADERS` 是否一致。

### 2.5 安全规则引擎

- `safety_rules.yaml` 中的 `rule.response` 只影响**结论段**。
- 应急类与重点专项的"立即处理/禁止事项/应急升级"结构在 `answer_service.py::_build_emergency_rule_answer` 与 `build_rule_answer` 头部特判中硬编码，覆盖 `R-008, R-011~R-022, R-026, R-027, R-028, R-029, R-030, R-031, R-032` 共 20 条（其中 R-027/R-028/R-029 为 `direct_safe_answer` 但有专用模板）。修改 yaml 不会自动改变这三段，需要同步修改代码或 yaml 的 `response`（结论段）。
- 新增应急规则时，如果 rule_id 不在上述 20 条范围内，会走通用兜底模板，不是硬编码的详细模板。
- `enforcement: always` 对两类 action 都生效：`refuse` 是"命中即拒绝"，`redirect_emergency` 是"命中即按应急处置"。后者只用于 patterns 本身就是事故陈述的规则（R-030 人员失去反应、R-031 低温容器超压、R-032 人员伤害兜底）——这类输入常写成陈述句（"同事昏迷不醒"），句中没有 `EMERGENCY_INTENT_MARKERS`，若不豁免会被判成非应急、进而落到超出服务范围的婉拒模板。给普通应急规则加 `always` 会让它在任何提到该关键词的知识性问题上也按事故作答，不要这么做。
- **人员伤亡一票否决**：`repositories.py::has_casualty_report` 判断问句是否在报告"已经有人受伤/失去反应"。命中时 `assess_out_of_scope` 与 `build_fallback_lab_answer` 一律不得返回"不在服务范围内"，`match_rule` 也把它当作应急意图。错误代价是不对称的——误答"怎么做番茄炒蛋"没有代价，误拒"同事昏迷不醒"是本系统能产生的最坏输出。
- `CASUALTY_INTENT_MARKERS`（`repositories.py`）与 `safety_rules.yaml` 的 R-032 `patterns` 必须逐字一致，由 `tests/test_emergency_rules.py::CasualtyFallbackTests` 断言。只收"已发生的人身伤害/失能状态"，不收裸的危害名词（"烫伤"、"中毒"），否则"烫伤怎么预防"会被按事故作答。
- R-032 `severity: low` 是刻意的：任何意图对齐的专项规则都会压过它，它只在没有专项规则、或专项规则与意图不匹配时兜底。
- **规则在 yaml 里的先后顺序有语义**：`match_rule` 的打分元组以 `-order` 收尾，同分时靠前者胜。R-030 被放在 R-013/R-026（火灾）之后、R-016（误食中毒）之前，就是为了让 critical 级规则按施救顺序排序；移动这些块会改变匹配结果。
- 改动上述任何一处后，跑 `python scripts/scan_casualty_refusals.py`（对抗性扫描，66 条合成伤亡问句，有任何一条被判超范围就退出码 1）并对全库问句重跑 `match_rule` 比较前后差异。

---

## 3. 仓库整理规范

### 3.1 文件层级

```
根目录只保留权威文件：
README.md, HANDOVER.md, knowledge_base_curated.csv, safety_rules.yaml,
eval_set_v2_50.csv, requirements.txt, AUDIT_GUIDE.md, DATA_COLLECTION_SPEC.md, DATA_RECOLLECTION_PLAN.md

其他产物按规则放：
- scripts/_archive/    — 一次性生成脚本（已归档，保留 git 历史）
- artifacts/          — 运行时产出、评测报告、导入报告
- release_exports/    — 当前版本保留，老版本 zip 到 _archive/
- docs/               — 所有文档、评测记录、申报书材料
```

### 3.2 文档约定

- `docs/README.md` 是 `docs/` 的**唯一导航入口**，也是唯一需要随仓库状态更新的索引。新增文档必须在那里登记；不要另起第二份索引，否则两份都会烂掉（2026-08-04 整理前它已停留在 2026-06-09，完全没提 `docs/conclusion_2026/`）。
- 带日期的文档是**当时的证据快照**：不回填、不改写、不删除。同一题材因此会有多份文件名相近的文档，这是规范要求的结果，不是重复文件。要表达"情况变了"，写一份新日期的，并在 `docs/README.md` 里把"当前有效"指过去。
- 因此**几乎没有文档可以删**：已提交的结项/申报材料按路径互相引用，删任何一份都会打断引用链。清理文档 = 更新索引，不是删文件。
- 当前口径（规则条数、KB 行数、性能数字）只在 `README.md` 第 0 节和 `docs/README.md` 第 3 节维护，其他文档里的历史数字保持原样。

### 3.3 禁止行为

- 禁止在根目录留下 `.tmp_*`, `*_report.md`, `*_list.csv`, `audit_sample.csv` 等一次性中间产物。
- 禁止把敏感信息（`.env.dify_rag` 含 App Key）提交到 git。已加入 `.gitignore`。
- 禁止追溯造假运行数据。`artifacts/runtime/` 的监控数据从真实日期开始累积，不倒填。

---

## 4. 提交规范

- 英文提交信息，格式：`type: concise description`
- 常见 type：`feat`, `fix`, `docs`, `chore`, `refactor`, `test`
- 大规模清理用 `chore:`，功能性修复用 `fix:`，新增文档用 `docs:`
- 如果一次修改涉及多个维度（如本次对抗式审查），允许使用多行提交信息，但第一行必须概括全貌。

---

## 5. 常见陷阱与认知纠偏

### 5.1 端口
- 代码默认端口是 **8081**（Dify API），不是 8080。`.env.dify_rag.example` 和 `repositories.py` 都已对齐。如果看到 8080，是漂移，必须改。

### 5.2 知识库口径
- 答辩口径：项目形成了 3009 条结构化知识片段，来源覆盖 717 个独立机构、1276 份权威文献与规范。
- v9 的 3164 条是“398 条切片”，不能作为新增独立来源口径。

### 5.3 验收指标
- “99% 准确率”必须分层举证：项目自评 100%（L1/L2/L3）+ 专家评审 ≥95%（L4）。不承诺整体 3009 条准确率 99%。
- 性能口径必须分链路：默认 `LABSAFE_RESPONSE_MODE=local_complete` 的 `/api/chat` 完整 HTTP 回答可按“完整回答 P95<3s”统计；2026-08-01 的 50 题部署服务实测为 P95=178.8ms。**Dify SSE 首字节 <3s**与 **Dify 完整流** 是另一组指标（2026-07-28：首事件 P95=2.136s、完整流 P95=6.506s），不得混用或写成“Dify 完整回答<3s”。
- “7×24 三个月”从 **2026-07-01** 起算，用 `record_runtime_snapshot.py` 累积真实运行数据，不倒填。

### 5.4 评审追问防御
- 评委问“随机抽 20 条给我看 source_url”—— 确保 `source_url` 字段非空且可访问。
- 评委问“规则怎么维护”—— 展示 `safety_rules.yaml` 单一文件 + `updated_at` 字段，说明 72h 同步机制。
- 评委问“Dify 挂了怎么办”—— 展示本地 KB 检索兜底 + 结构化 fallback 回答。

---

## 6. AI 代理协作备忘

- 每次修改后运行 `git status` 确认变更范围，避免误删 tracked 文件。
- 修改 `safety_rules.yaml` 时同步检查 `answer_service.py` 的硬编码模板是否需要调整。
- 修改 CSV 字段时同步更新 `libs/kb_schema.py`，并运行 `scripts/quality_gate.py` 验证。
- 涉及网络请求的修改，必须检查是否引入了新的同步 IO 阻塞或 SSRF 风险。
- 环境变量 `.env.dify_rag` 含敏感信息，**绝不**写入代码或提交到 git。

---

> 本文档基于 2026-07-01 对抗式审查（Claude 会话 d6f5e7ee）的结论整理。后续如需调整，追加版本号和新文件，不覆盖本版。

---

## 7. V1.1 变更（2026-12-02，T-5065 追加；上文 V1.0.0 正文保留作历史）

- **知识库口径**：3009 → **2918**（2026-11-28 删除 91 条空壳条目，清单 `artifacts/kb_audit/deleted_2026-11-28.txt`）。本文第 1、5.2 节的"3009 条 / 717 机构 / 1276 文献"是 V1.0 历史数字；当前口径以 `README.md` 第 0 节与 `docs/README.md` 第 3 节为准（2918 条、715 来源网址、1274 来源标题、218 机构）。答辩口径同步为 2918，解释话术："质检清理空壳条目，更精而非更少"。
- **默认检索器**：部署配置默认 `LABSAFE_RETRIEVER=hybrid`（2026-12-02 负责人拍板）；`web_demo/services/kb_service.py::current_retriever()` 的代码级 fallback 仍为 `legacy`，供无索引环境（部分测试、CI）回退。hybrid 分数是 bge-m3 余弦（0~1），超范围阈值 0.55、低置信度阈值 0.60 **仅 hybrid 生效**；legacy 的 8.0 / 3.5 不变。重标定必须走 T-5063 流程：可复跑脚本 `scripts/calibrate_thresholds.py` + 标定报告 + 负责人拍板。
- **已知瑕疵**：fast-path 车道从引用条目抽句的生成模板在个别题上偏题/断句（T-5064 并排对比 EV-012 液氮、EV-041 PPE），与检索器无关，未编号后续单待修；对外演示抽题时避开这两题或先修复。
- **测试注意**：pytest 默认走 legacy 路径；涉及 hybrid 的测试显式设 env。伤亡扫描在 hybrid 下复测用 `LABSAFE_RETRIEVER=hybrid py -3.14 -I scripts/scan_casualty_refusals.py`（需 `.cache/rag_index` 索引在位，manifest 记录 kb_sha256）。

---

## 8. V1.2 变更（2026-12-02，T-5069 追加）

- **fast-path 生成瑕疵已修**（撤销第 7 节"已知瑕疵"条中"未编号后续单待修"的状态；详情 `docs/eval/fast-path生成修复_T5069_20261202.md`）：`fast-path` 与 `kb-complete` 共用的 `build_fast_path_answer` 不再直接采信 top1 条目的 `steps`：
  - 液氮场景强制走经审阅的领域模板（结论/步骤/禁止事项）。起因是 hybrid 的 `KB-CORNELL-11029` 步骤整段是实验室退役清单，legacy 的 `KB-MSDS-2014` 步骤切题但缺杜瓦/泄压要求（EV-012 偏题）。
  - 模板受 `_is_liquid_nitrogen_question()` 闸门约束：`液氮低温` 域关键词含"低温/冷冻"，低温冰箱、冷库类问句不得套用液氮步骤。
  - `_match_domain` 只对**切片条目**（标题为"xxx（片段N）"、正文从句中开始，如 `WEB-007-013`）用 `answer+steps` 正文兜底判域，不再输出"具，…"断句（EV-041）。正文不参与其余条目的常规判域：实测那样会改动全库 34 条本可判出领域的问句（正文的"废液/手套/标签"等词让排在前面的域抢先命中）。
  - 摘要末尾标点判重，修掉"呼吸防护。。"双句号。
- **测试写法**：`tests/test_fast_path_relevance.py` 里针对特定条目的用例改用 `_citation_for(kb_id)` 直接按 KB 行构造引用。原因：`KB-CORNELL-11029`、`WEB-007-013` 只在 hybrid 下进 top1，依赖 `retrieve_citations` 会让断言在默认 legacy 下打空或被 `skipTest`。
- **影响面与复测**：全库 2921 条问句 + 50 题评测集的新旧 `_match_domain` 对比 **0 处变化**；端到端 50 题 `/api/chat` 两轮（legacy / hybrid）**50/50 成功**，决策分布 19/24/4/3 与 18/25/4/3 与 T-5064 那次逐项一致。`safety_rules.yaml` 与规则匹配未改，全库 `match_rule` 快照不变。复测前置：本机 HF 不可达，建索引与跑 hybrid 都要 `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`（复用本地 bge-m3 快照）。**评测不要复用 8088 的 uvicorn**：本机残留 python 子进程会让新旧 KB 混着应答（`Stop-Process py` 只杀启动器），最终数字改用进程内 `fastapi.testclient` + `ANSWER_CACHE_TTL_SECONDS=0`。
- **换题复测与补充修复（`371af6e` + 本轮）**：另造 27 题（`artifacts/eval/t5069_newset_20261202/`，不在评测集、也不是 KB 自带问句）确认液氮/PPE 的修复是通用行为；同轮修掉三处模板缺陷——`还能继续用吗` 不再无条件触发标签模板（须问句含"标签"）、液氮域"盖紧/盖子/密封/密闭"问句直接给"容器不能密闭"结论、废液类问句不再套用"甲醛使用"使用防护模板。**仍未修**：legacy 召回偏题 6 题 + 误拒 1 题（legacy 只作无索引兜底，不对外）、NEW-25 洗眼器条目 steps 偏通用（结论"每周"正确）。
- **KB 增补与片段修正（2026-12-02，负责人批准）**：新增 `KB-MANUAL-0001`（高压灭菌适用范围/禁忌）、`KB-MANUAL-0002`（甲醛废液收集与处置）、`KB-MANUAL-0003`（一次性手套检查/破损/更换），KB **2918 → 2921**（唯一来源网址/标题/机构 715/1275/218）；30 条"（片段N）"条目中 27 条 `answer` 从句子中间开始，已修到句界（只删开头的不完整半句）。改 KB 后必须重跑 `scripts/quality_gate.py`、重建 `.cache/rag_index`，并重跑 50 题 + 27 题两套评测。

