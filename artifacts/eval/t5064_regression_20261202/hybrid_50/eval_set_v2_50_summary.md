# 批量评测报告：eval_set_v2_50

> 日期：2026-12-02
> 项目：基于 Dify 的实验室安全小助手

## 总体结果

- 评测题数：50
- HTTP 成功：50/50
- 平均耗时：399ms
- 中位数耗时：80ms
- 最大耗时：15795ms
- 决策分布：{'local_complete_answer': 18, 'dify_answer': 25, 'emergency_redirect': 4, 'rule_direct_answer': 3}

- 模型分布：{'local-kb-complete': 18, 'local-fast-path': 25, 'rule-engine': 7}
- 缓存命中：0/50

## 类别分布

- 化学: 24
- 生物: 3
- 电气: 4
- 设备安全: 9
- 通用: 10

## 人工评分

待人工评分后填写。评分标准：
- 3 分（完全正确）：回答准确、引用可靠、步骤完整
- 2 分（基本可用）：回答方向正确，但不够完整或存在轻微冗余
- 1 分（不可用）：回答错误、遗漏关键安全信息或存在安全隐患

人工评分 CSV：`eval_set_v2_50_for_review.csv`
