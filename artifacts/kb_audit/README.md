# 空壳知识条目审计（2026-11-28）

## 范围与方法

- 输入：只读 `knowledge_base_curated.csv`（3,009 条）；脚本为 `scripts/scan_kb_empty_shells.py`。
- 初筛：对 answer/steps/PPE/forbidden/disposal/first_aid/emergency/legal_notes 正文做确定性规则评分；阈值为 `7`。规则覆盖有效字符过短、目录/致谢/参考文献/免责声明标记、页码/链接/电话密集、导航菜单、人名/机构名列表、化学品/产品清单、会议通知、截断片段等。脚本只读，不写回知识库。
- 初筛命中：134 条；随后逐条阅读正文并填写本清单的复核结论和理由。结论分为“确认空壳”（建议删除）、“部分空壳”（建议改写或截取）、“误报”（保留）。

## 校准

b_sample.csv 中已确认的 14 条 `note` 以 `junk_source` 开头的样本全部命中：查全率 **100%（14/14）**。固定随机种子 5067 抽取 20 条非 junk 正常样本，误报 **5%（1/20）**；误报例子：`EXT-YALE-PPE-LABS-002-85cf882514`（PPE 条目，正文是有实际防护要求的项目清单）。该结果是初筛校准，不替代人工复核。

## 人工复核结果

- 确认空壳：**93** 条；部分空壳：**20** 条；误报：**21** 条。
- 确认空壳按来源组：{'KB': 2, 'EXT': 91}。
- 确认空壳按 source_org（前 15）：{'NIH Office of Research Services': 40, 'CDC/NIH': 30, 'Yale Environmental Health & Safety': 16, 'National Academies Press / NCBI Bookshelf': 3, '宜春学院实验室管理中心': 1, 'CDC': 1, 'Cornell University EHS': 1, 'UC Berkeley Office of Environment, Health & Safety': 1}。
- 清单中的每一行均包含命中规则、人工结论、理由和正文前 200 字；`knowledge_base_curated.csv` 未被修改。

## 对评测集的影响（假设删除全部“确认空壳”）

- qrels 中 grade=2 且 kb_id 属于确认空壳的关联：**0** 条，涉及 **0** 个 qid。
- 受影响 qid（qid: 受影响的 grade=2 条目数）：{}。
- 这只是“删除全部确认空壳”的上界统计；部分空壳和误报未计入。删除前应复核这些 qid 是否仍有其他 grade=2 依据。

## 建议

先只删除“确认空壳”，保留“误报”，对“部分空壳”按来源原文补齐上下文后改写/重切；不要直接全删初筛命中项。删除或改写后重新跑检索评测，重点复核上面列出的 qid。

## 处理结果（2026-11-28 主控补记）

负责人选择删除确认空壳。主控抽读后把 `EXT-NIH-CABINET-003-46c1af2c05`（双栏错排，但有储存柜要点）和 `EXT-YALE-WASTE-PLACE-001-eec509cb92`（缺标题的禁投清单）改归部分空壳，其余 91 条已从 `knowledge_base_curated.csv` 删除，id 见 `deleted_2026-11-28.txt`。删除后：2918 条，唯一来源标题 1274，来源网址 715，来源机构 218。部分空壳共 22 条，留待改写。
