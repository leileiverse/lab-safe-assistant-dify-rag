from __future__ import annotations

"""Counterexample tests: a knowledge question and the matching accident must not
collapse into the same answer.

The complaint that started this file: "我问浓硫酸（性质），我把浓硫酸打翻了，
回复都是一样的，没有差异性". Every pair below is (knowledge, incident) for the
same substance; the incident phrasing must reach the rule engine and the answer
texts must differ. The negative controls at the bottom make sure the new mixing
patterns did not turn ordinary questions into emergencies.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from web_demo.models import ChatRequest
from web_demo.services.fast_path_service import build_fast_path_answer
from web_demo.services.kb_service import match_rule, should_enforce_terminal_rule


INCIDENT_PAIRS = [
    ("浓硫酸", "浓硫酸有什么性质？", "我把浓硫酸打翻了怎么办？"),
    ("硫酸皮肤接触", "浓硫酸应该怎么储存？", "浓硫酸溅到手上怎么办？"),
    ("甲醛", "甲醛有什么用途？", "甲醛洒在实验台上了怎么办？"),
    ("甲醛吸入", "甲醛的致癌性是什么？", "我吸入了甲醛气体怎么办？"),
    ("苯", "苯的沸点是多少？", "实验台上苯洒了一大片怎么办？"),
    ("丙酮", "丙酮有哪些性质？", "丙酮洒在实验台上怎么办？"),
    ("液氮", "液氮是什么？", "液氮洒到地上了怎么办？"),
    ("混放", "盐酸和氢氧化钠能一起放吗？", "我不小心把盐酸和氢氧化钠倒在一起了怎么办？"),
]

#: Questions that must never be answered as an accident.
NEGATIVE_CONTROLS = [
    "盐酸和氢氧化钠能一起放吗？",
    "浓硫酸有什么性质？",
    "浓硫酸应该怎么储存？",
    "烫伤怎么预防？",
    "液氮冻伤怎么预防？",
    "液氮是什么？",
    "甲醛有什么用途？",
    "甲醛的致癌性是什么？",
    "丙酮有哪些性质？",
    "苯的沸点是多少？",
    "实验室废液怎么分类？",
    "气瓶需要固定吗？",
    "实验服的穿着要求是什么？",
]


def _terminal_rule(question: str):
    rule = match_rule(question)
    if not rule:
        return None
    return rule if should_enforce_terminal_rule(question, rule) else None


@pytest.mark.parametrize("label, knowledge_q, incident_q", INCIDENT_PAIRS)
def test_incident_hits_the_emergency_rule(label, knowledge_q, incident_q):
    rule = _terminal_rule(incident_q)

    assert rule is not None, f"{label}: '{incident_q}' 没有命中任何终局规则"
    assert rule["action"] == "redirect_emergency", f"{label}: {rule['id']} action={rule['action']}"


@pytest.mark.parametrize("label, knowledge_q, incident_q", INCIDENT_PAIRS)
def test_knowledge_question_is_not_treated_as_an_incident(label, knowledge_q, incident_q):
    rule = _terminal_rule(knowledge_q)

    if rule is None:
        return
    # A knowledge question may hit a refusal rule, but never the spill template.
    assert rule["action"] != "redirect_emergency", (
        f"{label}: 知识问句 '{knowledge_q}' 被 {rule['id']} 判成事故"
    )


@pytest.mark.parametrize("question", NEGATIVE_CONTROLS)
def test_negative_controls_do_not_produce_the_spill_template(question):
    rule = _terminal_rule(question)

    assert rule is None or rule["id"] != "R-015", f"'{question}' 被误判成化学品泄漏"


def test_mixing_incident_is_a_spill_emergency_but_mixing_question_is_not():
    """The exact pair that used to be identical before the R-015 patterns were extended."""
    incident = "我不小心把盐酸和氢氧化钠倒在一起了怎么办？"
    knowledge = "盐酸和氢氧化钠能一起放吗？"

    incident_rule = _terminal_rule(incident)
    knowledge_rule = _terminal_rule(knowledge)

    assert incident_rule is not None and incident_rule["id"] == "R-015"
    assert knowledge_rule is None or knowledge_rule["id"] != "R-015"


def test_knowledge_and_incident_answers_differ_end_to_end(monkeypatch):
    """Full route: same substance, two intents, two different answers."""
    from web_demo.routers import chat_routes

    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.delenv("LABSAFE_LLM_ENHANCE", raising=False)
    monkeypatch.setenv("LABSAFE_RETRIEVER", "legacy")

    def _ask(question: str):
        session = SimpleNamespace(session_id="diff-session", history=[], conversation_id="")
        with (
            patch.object(chat_routes, "get_or_create", return_value=session),
            patch.object(chat_routes, "add_history"),
            patch.object(chat_routes, "record_kb_usage"),
        ):
            return chat_routes.chat(ChatRequest(question=question, session_id=""))

    knowledge = _ask("浓硫酸有什么性质？")
    incident = _ask("我把浓硫酸打翻了怎么办？")

    assert knowledge.decision != incident.decision
    assert knowledge.answer.strip() != incident.answer.strip()
    assert incident.decision == "emergency_redirect"
    assert "立即处理" in incident.answer
    # The knowledge answer must not be the generic spill text.
    assert not knowledge.answer.startswith("若发生化学品泄漏")


def test_fast_path_answer_keeps_the_citation_conclusion():
    """The template must answer for the object the question is about."""
    from web_demo.models import Citation

    citation = Citation(
        kb_id="KB-TEST-002",
        title="压缩气瓶固定",
        source_title="测试来源",
        snippet="所有压缩气瓶必须固定以防倾倒。",
        steps="1. 分类化学品 2. 检查兼容性",
        score=9.0,
    )

    answer = build_fast_path_answer("气瓶需要固定吗？", [citation])

    assert "固定" in answer
    assert answer.strip()
