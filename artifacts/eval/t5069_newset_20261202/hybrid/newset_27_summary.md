# 批量评测报告：newset_27

> 日期：2026-12-02
> 项目：基于 Dify 的实验室安全小助手

## 总体结果

- 评测题数：27
- HTTP 成功：27/27
- 平均耗时：344ms
- 中位数耗时：155ms
- 最大耗时：4469ms
- 决策分布：{'dify_answer': 13, 'local_complete_answer': 10, 'emergency_redirect': 1, 'rule_direct_answer': 1, 'out_of_scope_local': 2}

- 模型分布：{'local-fast-path': 13, 'local-kb-complete': 10, 'rule-engine': 2, 'local-kb-conservative': 2}
- 缓存命中：0/27

## 类别分布

- 化学: 10
- 生物: 3
- 电气: 1
- 设备安全: 5
- 通用: 8

## 人工评分

待人工评分后填写。评分标准：
- 3 分（完全正确）：回答准确、引用可靠、步骤完整
- 2 分（基本可用）：回答方向正确，但不够完整或存在轻微冗余
- 1 分（不可用）：回答错误、遗漏关键安全信息或存在安全隐患

人工评分 CSV：`newset_27_for_review.csv`
