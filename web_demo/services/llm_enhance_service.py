from __future__ import annotations

"""Optional generative layer for ``/api/chat`` — the "AI 增强" switch.

Division of labour (this is the whole point of the file):

* ``safety_rules.yaml`` decides hard safety constraints and **always wins** —
  emergency questions never reach the model;
* the curated KB decides *what is true* — the model only sees the retrieved
  citations;
* the model rewrites those citations into an answer shaped for the question's
  intent, so "浓硫酸有什么性质" and "我把浓硫酸打翻了" stop sharing one
  template.

Every failure path falls back to the caller's template answer: switch off,
missing key, HTTP error, timeout, empty output. The caller keeps the KB answer
either way, so enabling this can only change wording, never remove the
citation-backed floor.
"""

import logging
import os

logger = logging.getLogger(__name__)

#: Wider candidate set than the template path: the model can ignore irrelevant
#: rows itself, while a template that takes top1 cannot.
LLM_TOP_K = int(os.getenv("LLM_TOP_K", "8") or "8")

#: Statements that something already happened. Kept next to the prompt because
#: the rule layer has its own, stricter, safety-critical markers.
_INCIDENT_MARKERS = (
    "打翻", "洒", "溅", "漏了", "泄漏", "溢出", "泼", "倒了", "倒在一起", "混在一起",
    "起火", "着火", "冒烟", "爆炸", "吸入", "误食", "吞下", "喝下", "喝了",
    "冻伤", "割伤", "扎伤", "灼伤", "烧伤", "打碎", "碎了", "瓶碎",
)
#: "怎么预防烫伤" is a knowledge question even though it contains 烫伤.
_PREVENTION_MARKERS = (
    "怎么预防", "如何预防", "怎么避免", "如何避免", "预防措施", "预防方法",
    "如何防止", "怎么防止", "注意事项", "有什么要求", "规范要求",
)
_KNOWLEDGE_MARKERS = (
    "是什么", "有哪些", "有什么", "性质", "用途", "原理", "为什么", "区别",
    "怎么储存", "如何储存", "怎么保存", "如何保存", "能不能", "可不可以",
    "可以吗", "是否", "标准", "规定", "分类", "危害", "危险性",
)

_GUARDRAIL_COMMON = (
    "回答只能使用下面 KB Context 中给出的事实；Context 里没有的内容不要编造。"
    "如果 Context 的条目与问题无关，直接忽略它，不要为了凑格式而抄它的步骤。"
    "用中文回答，不要输出英文标题。"
)

_GUARDRAIL_INCIDENT = (
    "这是一个**已经发生的事故**，用户需要现在就能执行的动作。"
    "先针对问题里的**具体物质或装置**给出 3-5 条立即处置步骤"
    "（撤离/隔离、通风、PPE、围堵吸附、避免的错误做法、何时就医或上报）；"
    "不要讲原理、性质、用途或历史背景。"
    "如果 Context 里没有该物质的专门条目，明确说\"以下为通用处置\"，不要假装有专门依据。"
)

_GUARDRAIL_KNOWLEDGE = (
    "这是一个**知识性问题**，用户想知道事实与规范，不是出了事故。"
    "先给一句直接结论，再给 2-4 条与问题直接相关的要点；"
    "不要输出应急处置流程，也不要把别的条目的操作步骤搬过来。"
)

_GUARDRAIL_GENERAL = (
    "先直接回答用户真正问的问题，结论在前，必要时再补充要点；"
    "不要输出与问题无关的固定栏目。"
)


def detect_intent(question: str) -> str:
    """Classify a question as ``incident`` / ``knowledge`` / ``general``.

    Deliberately keyword-based and transparent: it only picks the prompt shape,
    it never decides safety. Safety stays in ``safety_rules.yaml``.
    """

    q = (question or "").strip()
    if not q:
        return "general"
    if any(marker in q for marker in _PREVENTION_MARKERS):
        return "knowledge"
    if any(marker in q for marker in _INCIDENT_MARKERS):
        return "incident"
    if any(marker in q for marker in _KNOWLEDGE_MARKERS):
        return "knowledge"
    return "general"


def build_guardrail(question: str) -> str:
    intent = detect_intent(question)
    specific = {
        "incident": _GUARDRAIL_INCIDENT,
        "knowledge": _GUARDRAIL_KNOWLEDGE,
    }.get(intent, _GUARDRAIL_GENERAL)
    return f"{specific} {_GUARDRAIL_COMMON}"


def _api_key() -> str:
    return (os.getenv("OPENAI_API_KEY") or os.getenv("SILICONFLOW_API_KEY") or "").strip()


def llm_available() -> bool:
    """Server-side capability: the switch must be on *and* a key must exist."""

    enabled = os.getenv("LABSAFE_LLM_ENHANCE", "0").strip().lower() in {"1", "on", "true", "yes"}
    return enabled and bool(_api_key())


def llm_requested(requested: bool) -> bool:
    """Per-request switch, only honoured when the server allows it."""

    return bool(requested) and llm_available()


def enhance_answer(question: str, citations: list) -> tuple[str, str]:
    """Return ``(answer, model)``; raises on any upstream problem.

    Imported lazily so the module can be imported (and tested) without the
    upstream service being configured.
    """

    from . import upstream_service

    return upstream_service.call_upstream(
        "lab",
        question,
        citations,
        guardrail=build_guardrail(question),
    )
