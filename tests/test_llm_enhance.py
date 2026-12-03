from __future__ import annotations

"""Tests for the "AI 增强" switch.

Two invariants matter more than the wiring itself:

* a switch that is off, keyless, or broken must return the KB template — the
  citation-backed answer is the floor, the model only improves wording;
* an emergency that matched ``safety_rules.yaml`` must never reach the model.
"""

from types import SimpleNamespace

import pytest

from web_demo.models import ChatRequest, Citation
from web_demo.services import llm_enhance_service as llm
from web_demo.services import upstream_service

from unittest.mock import patch


def _citation() -> Citation:
    return Citation(
        kb_id="KB-TEST-001",
        title="浓硫酸使用安全",
        source_title="测试来源",
        source_org="测试机构",
        source_url="https://example.test/h2so4",
        risk_level="high",
        snippet="浓硫酸具有强腐蚀性和强氧化性，稀释时把酸缓慢加入水中。",
        score=9.0,
    )


def _session() -> SimpleNamespace:
    return SimpleNamespace(session_id="test-session", history=[], conversation_id="")


def _chat(monkeypatch, *, env_on: bool, request_llm: bool, question: str = "浓硫酸有什么性质？"):
    from web_demo.routers import chat_routes

    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")

    if env_on:
        monkeypatch.setenv("LABSAFE_LLM_ENHANCE", "1")
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    else:
        monkeypatch.delenv("LABSAFE_LLM_ENHANCE", raising=False)

    with (
        patch.object(chat_routes, "retrieve_citations", return_value=[_citation()]),
        patch.object(chat_routes, "match_rule", return_value=None),
        patch.object(chat_routes, "get_or_create", return_value=_session()),
        patch.object(chat_routes, "select_fast_path_citations", return_value=[]),
        patch.object(chat_routes, "add_history"),
        patch.object(chat_routes, "record_kb_usage"),
    ):
        return chat_routes.chat(ChatRequest(question=question, llm=request_llm))


def test_switch_off_never_calls_the_model(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")

    def _boom(*args, **kwargs):
        raise AssertionError("model must not be called when the switch is off")

    monkeypatch.setattr(upstream_service, "call_upstream", _boom)
    response = _chat(monkeypatch, env_on=False, request_llm=False)

    assert response.answer_source == "template"
    assert "结论:" in response.answer


def test_request_flag_is_ignored_when_server_switch_is_off(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")

    def _boom(*args, **kwargs):
        raise AssertionError("server switch off must win over the request flag")

    monkeypatch.setattr(upstream_service, "call_upstream", _boom)
    response = _chat(monkeypatch, env_on=False, request_llm=True)

    assert response.answer_source == "template"
    assert response.model == "local-kb-complete"


def test_switch_on_returns_the_model_answer_with_citations(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.setattr(
        upstream_service,
        "call_upstream",
        lambda *a, **k: ("浓硫酸是强腐蚀性强氧化性酸，稀释须将酸缓慢加入水中。", "deepseek-ai/DeepSeek-V4.1-Flash"),
    )

    response = _chat(monkeypatch, env_on=True, request_llm=True)

    assert response.answer == "浓硫酸是强腐蚀性强氧化性酸，稀释须将酸缓慢加入水中。"
    assert response.answer_source == "llm"
    assert response.decision == "llm_answer"
    assert response.model == "deepseek-ai/DeepSeek-V4.1-Flash"
    # Citations must survive: the UI still has to be able to show the evidence.
    assert [c.kb_id for c in response.citations] == ["KB-TEST-001"]


def test_upstream_failure_falls_back_to_the_template(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")

    def _fail(*args, **kwargs):
        raise RuntimeError("HTTP 402: balance insufficient")

    monkeypatch.setattr(upstream_service, "call_upstream", _fail)
    response = _chat(monkeypatch, env_on=True, request_llm=True)

    assert response.answer_source == "template"
    assert response.decision == "local_complete_answer"
    assert "结论:" in response.answer


def test_empty_model_output_falls_back_to_the_template(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.setattr(upstream_service, "call_upstream", lambda *a, **k: ("   ", "some-model"))

    response = _chat(monkeypatch, env_on=True, request_llm=True)

    assert response.answer_source == "template"
    assert "结论:" in response.answer


def test_emergency_rule_short_circuits_before_the_model(monkeypatch):
    """A matched emergency rule must be answered by the rule engine, not the model."""
    from web_demo.routers import chat_routes

    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.setenv("LABSAFE_LLM_ENHANCE", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    def _boom(*args, **kwargs):
        raise AssertionError("emergency answers must never reach the model")

    monkeypatch.setattr(upstream_service, "call_upstream", _boom)

    rule = {
        "id": "R-015",
        "action": "redirect_emergency",
        "severity": "high",
        "response": "若发生化学品泄漏：隔离现场并报告。",
    }
    with (
        patch.object(chat_routes, "retrieve_citations", return_value=[_citation()]),
        patch.object(chat_routes, "match_rule", return_value=rule),
        patch.object(chat_routes, "should_enforce_terminal_rule", return_value=True),
        patch.object(chat_routes, "get_or_create", return_value=_session()),
        patch.object(chat_routes, "add_history"),
        patch.object(chat_routes, "record_kb_usage"),
    ):
        response = chat_routes.chat(ChatRequest(question="我把浓硫酸打翻了怎么办？", llm=True))

    assert response.decision == "emergency_redirect"
    assert response.model == "rule-engine"
    assert response.answer_source == "rule-engine"


def test_out_of_scope_refusal_is_not_rewritten_by_the_model(monkeypatch):
    """Refusals stay refusals even with the switch on."""
    from web_demo.routers import chat_routes

    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.delenv("LABSAFE_LLM_ENHANCE", raising=False)

    with (
        patch.object(chat_routes, "retrieve_citations", return_value=[_citation()]),
        patch.object(chat_routes, "match_rule", return_value=None),
        patch.object(chat_routes, "get_or_create", return_value=_session()),
        patch.object(chat_routes, "select_fast_path_citations", return_value=[]),
        patch.object(chat_routes, "assess_out_of_scope", return_value=(True, "low_score")),
        patch.object(chat_routes, "add_history"),
        patch.object(chat_routes, "record_kb_usage"),
    ):
        response = chat_routes.chat(ChatRequest(question="今天天气怎么样？", llm=True))

    assert response.decision == "out_of_scope_local"
    assert response.answer_source == "template"


@pytest.mark.parametrize(
    "question, expected",
    [
        ("浓硫酸有什么性质？", "knowledge"),
        ("浓硫酸应该怎么储存？", "knowledge"),
        ("我不小心把盐酸和氢氧化钠倒在一起了怎么办？", "incident"),
        ("我把浓硫酸打翻了怎么办？", "incident"),
        ("甲醛洒在实验台上了怎么办？", "incident"),
        # A prevention question contains a hazard word but is still knowledge.
        ("烫伤怎么预防？", "knowledge"),
        ("液氮冻伤怎么预防？", "knowledge"),
        ("气瓶需要固定吗？", "general"),
    ],
)
def test_detect_intent(question, expected):
    assert llm.detect_intent(question) == expected


def test_guardrail_tells_the_model_which_shape_to_use():
    incident = llm.build_guardrail("我把浓硫酸打翻了怎么办？")
    knowledge = llm.build_guardrail("浓硫酸有什么性质？")

    assert "已经发生的事故" in incident
    assert "知识性问题" in knowledge
    assert "不要编造" in incident and "不要编造" in knowledge
    assert incident != knowledge
