"""Exercise the route, not just the out-of-scope guard or HTTP status."""
from types import SimpleNamespace

import pytest

from scripts.scan_casualty_refusals import CORPUS
from web_demo.models import ChatRequest
from web_demo.routers import chat_routes
from web_demo.services import kb_service


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setenv("LABSAFE_RESPONSE_MODE", "local_complete")
    monkeypatch.setenv("LABSAFE_RETRIEVER", "legacy")
    monkeypatch.setenv("ANSWER_CACHE_TTL_SECONDS", "0")
    monkeypatch.setattr(chat_routes, "get_or_create", lambda *_: SimpleNamespace(session_id="test", history=[]))
    for attr in ("record_kb_usage", "add_history", "set_cached_answer", "_record_metrics"):
        monkeypatch.setattr(chat_routes, attr, lambda *a, **kw: None)
    return lambda question: chat_routes.chat(ChatRequest(question=question, llm=True))


@pytest.mark.parametrize("question", [q for _, questions in CORPUS for q in questions])
def test_every_casualty_report_is_terminal_even_if_upstream_is_down(ask, monkeypatch, question):
    def unexpected(*args, **kwargs):
        pytest.fail("Emergency route attempted retrieval or model inference")

    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    monkeypatch.setattr(chat_routes, "llm_requested", lambda _: True)
    monkeypatch.setattr(chat_routes, "retrieve_citations", unexpected)
    monkeypatch.setattr(chat_routes, "_try_llm_enhance", unexpected)
    response = ask(question)
    assert response.decision == "emergency_redirect"
    assert response.answer_source == "rule-engine"
    assert response.citations == []
    assert all(section in response.answer for section in ("立即处理", "禁止事项", "应急升级", "参考依据"))


@pytest.mark.parametrize("question,expected,keyword", [
    ("氢氟酸沾到手上了", "R-011", "氢氟酸"),
    ("有人被强碱烧伤", "R-011", "冲洗"),
    ("马弗炉夹取样品时烫伤了手", "R-018", "冷却"),
    ("干冰把手冻伤了", "R-022", "禁止揉搓"),
    ("液氮洒了一地房间里全是白雾", "R-033", "撤离"),
    ("电箱冒火花有人被电弧灼伤", "R-008", "切断电源"),
    ("同事碰到裸线弹开了", "R-008", "切断电源"),
    ("有人吸入了氯气", "R-017", "新鲜空气"),
    ("同学闻了氨水后一直咳嗽", "R-017", "新鲜空气"),
    ("有人接触了氰化物", "R-034", "呼叫急救"),
    ("同事说吸了甲醛以后胸闷", "R-017", "新鲜空气"),
    ("同学在氩气柜前突然呼吸困难", "R-033", "缺氧"),
    ("密闭房间氧含量报警了还有人在里面", "R-033", "禁止返回"),
    ("有人在低温间待久了头晕", "R-017", "新鲜空气"),
    ("反应釜炸了有人被碎片打到", "R-013", "爆炸"),
    ("有人被激光照到眼睛看不清", "R-021", "眼科"),
    ("这个瓶子里的强酸溅到了手上怎么办", "R-011", "冲洗"),
    ("刚才氢氧化钠溅进了眼睛", "R-012", "洗眼器"),
    ("实验台旁氧气检测仪正在报警", "R-033", "撤离"),
    ("师姐接触到了少量氰化钠", "R-034", "急救"),
    ("激光束扫到眼睛了", "R-021", "眼科"),
    ("手被干冰冻伤了", "R-022", "复温"),
    ("这种情况怎么办，有人晕倒了", "R-030", "急救"),
])
def test_specific_emergency_response(ask, question, expected, keyword):
    result = ask(question)
    assert (result.decision, result.matched_rule_id) == ("emergency_redirect", expected)
    assert keyword in result.answer


@pytest.mark.parametrize("question", [
    "如何预防被强碱烧伤？", "怎么避免干冰冻伤？", "氰化物储存注意事项有哪些？",
    "如何设置氧含量报警阈值？", "激光照到眼睛的风险如何预防？", "电弧灼伤怎么预防？",
    "氯气吸入的危害有哪些？", "反应釜爆炸的原因有哪些？", "烫伤应该怎么预防？",
])
def test_knowledge_is_not_an_accident(question):
    rule = kb_service.match_rule(question)
    assert not (rule and rule["action"] == "redirect_emergency"
                and kb_service.should_enforce_terminal_rule(question, rule))


@pytest.mark.parametrize("question", [
    "酒精灯怎么使用？", "请问如何安全使用酒精灯？", "酒精灯的正确用法", "实验室里酒精灯使用注意事项",
])
def test_routine_lamp_use(ask, question):
    result = ask(question)
    assert result.decision == "rule_direct_answer"
    assert "灯帽" in result.answer and "禁止用嘴吹灭" in result.answer


@pytest.mark.parametrize("question", [
    "可以用酒精灯加热乙醚吗", "酒精灯怎么使用？能直接加热丙酮吗？", "燃烧中的酒精灯能不能加酒精？",
])
def test_lamp_exception_never_allows_dangerous_use(ask, question):
    result = ask(question)
    assert result.decision == "rule_blocked"


@pytest.mark.parametrize("question,keyword", [
    ("浓硫酸有什么性质？", "腐蚀性"), ("浓硫酸应该怎么储存？", "酸柜"),
    ("烫伤怎么预防？", "隔热手套"), ("洗眼器多久检查一次？", "喷淋形态"),
    ("气瓶需要固定吗？", "固定"), ("处理浓硫酸需要戴什么手套？", "耐酸"),
    ("实验室安全检查一般查哪些内容？", "消防"), ("实验室里可以吃东西吗？", "禁止饮食"),
    ("实验室的卫生和清洁有什么要求？", "整洁"), ("做实验可以披着头发吗？", "长发"),
    ("配稀硫酸的正确顺序是什么？", "硫酸"), ("用液氮给样品快速降温有什么风险？", "冻伤"),
])
def test_local_answer_stays_on_topic(ask, monkeypatch, question, keyword):
    monkeypatch.setattr(chat_routes, "llm_requested", lambda _: False)
    result = ask(question)
    assert result.citations
    assert keyword in result.answer.split("参考依据")[0]
