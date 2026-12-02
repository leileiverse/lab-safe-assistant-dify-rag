from __future__ import annotations

import unittest
from unittest.mock import patch

from web_demo.services.fast_path_service import build_fast_path_answer, select_fast_path_citations
from web_demo.services import kb_service
from web_demo.services.kb_service import retrieve_citations
from web_demo.models import Citation
from web_demo.repositories import get_kb_entries


def _citation_for(kb_id: str) -> Citation:
    """按 KB 行直接构造引用。

    这两个回归用例的目标条目在 legacy / hybrid 下的排名不同（EV-012 的 top1
    在 legacy 是 KB-MSDS-2014、hybrid 是 KB-CORNELL-11029；EV-041 的 WEB-007-013
    只在 hybrid 进 top1）。依赖 retrieve_citations 会让断言随检索器漂移或整条被
    skip，所以这里直接按行构造引用。
    """
    for row in get_kb_entries():
        if row.get("id", "").strip() == kb_id:
            return Citation(
                kb_id=kb_id,
                title=row.get("title", "").strip(),
                source_title=row.get("source_title", "").strip(),
                source_org=row.get("source_org", "").strip(),
                source_url=row.get("source_url", "").strip(),
                risk_level=row.get("risk_level", "").strip(),
            )
    raise AssertionError(f"{kb_id} missing from knowledge base")


class FastPathRelevanceTests(unittest.TestCase):
    def test_hybrid_anchor_mode_can_disable_specific_narrowing(self) -> None:
        rows = [
            {"id": "incident", "title": "高压电源泄漏事故处置", "question": "高压电源泄漏事故", "tags": "高压电源 泄漏"},
            {"id": "general", "title": "通用泄漏处置", "question": "泄漏怎么办", "tags": "泄漏"},
        ]
        question = "高压电源泄漏后怎么办？"
        with self.subTest(mode="narrow"):
            with patch.dict(kb_service.os.environ, {"RAG_ANCHOR_MODE": "narrow"}, clear=False):
                self.assertEqual([r["id"] for r in kb_service._filter_hybrid_entries_by_query_anchor(question, rows)], ["incident"])
        with self.subTest(mode="legacy"):
            with patch.dict(kb_service.os.environ, {"RAG_ANCHOR_MODE": "legacy"}, clear=False):
                self.assertEqual([r["id"] for r in kb_service._filter_hybrid_entries_by_query_anchor(question, rows)], ["incident", "general"])
        with self.subTest(mode="none"):
            with patch.dict(kb_service.os.environ, {"RAG_ANCHOR_MODE": "none"}, clear=False):
                self.assertEqual([r["id"] for r in kb_service._filter_hybrid_entries_by_query_anchor(question, rows)], ["incident", "general"])
    def _select(self, question: str):
        retrieved = retrieve_citations(question, top_k=4)
        selected = select_fast_path_citations(
            question=question,
            citations=retrieved,
            low_confidence=False,
            rule=None,
            session_has_history=False,
        )
        return retrieved, selected

    def test_biological_waste_does_not_turn_into_incubator_answer(self) -> None:
        retrieved, selected = self._select("生物实验废弃物应如何分类处置？")

        self.assertTrue(selected)
        self.assertIn(selected[0].kb_id, {item.kb_id for item in retrieved})
        self.assertIn("生物废弃物", selected[0].title)
        self.assertNotIn("培养箱", selected[0].title)

    def test_high_voltage_precheck_keeps_high_voltage_context(self) -> None:
        retrieved, selected = self._select("高压电源使用前要检查什么？")

        self.assertTrue(selected)
        self.assertIn(selected[0].kb_id, {item.kb_id for item in retrieved})
        self.assertIn("高压电源", selected[0].title)
        self.assertNotIn("延长线", selected[0].title)

    def test_hplc_question_keeps_liquid_chromatography_context(self) -> None:
        retrieved, selected = self._select("使用高效液相色谱仪(HPLC)有哪些安全注意事项？")

        self.assertIn("hplc", retrieved[0].title.lower())
        self.assertTrue(selected)
        self.assertIn("hplc", selected[0].title.lower())
        self.assertNotIn("gc-ms", selected[0].title.lower())

    def test_biosafety_cabinet_question_keeps_cabinet_operation_context(self) -> None:
        retrieved, selected = self._select("使用生物安全柜时需要注意哪些操作规范？")

        self.assertIn("生物安全柜", retrieved[0].title)
        self.assertTrue(selected)
        self.assertIn("生物安全柜", selected[0].title)
        self.assertNotIn("手持uv灯", selected[0].title.lower())

    def test_muffle_furnace_question_retrieves_muffle_furnace(self) -> None:
        retrieved, selected = self._select("使用马弗炉时需要注意哪些安全事项？")

        self.assertIn("马弗炉", retrieved[0].title)
        self.assertTrue(selected)
        self.assertIn("马弗炉", selected[0].title)

    def test_power_outage_question_retrieves_outage_procedure(self) -> None:
        retrieved, selected = self._select("实验室突然停电应该怎么处理？")

        self.assertIn("停电", retrieved[0].title)
        self.assertTrue(selected)
        self.assertIn("停电", selected[0].title)

    def test_ether_spill_does_not_retrieve_needlestick_exposure(self) -> None:
        retrieved = retrieve_citations("乙醚洒在实验台上并有人感到头晕，应该怎么办？", top_k=4)

        self.assertTrue(retrieved)
        top_text = " ".join(
            [
                retrieved[0].title,
                retrieved[0].snippet,
                retrieved[0].source_title,
            ]
        )
        self.assertTrue("乙醚" in top_text or "泄漏" in top_text or "有机溶剂" in top_text)
        self.assertTrue("泄漏" in top_text or "洒漏" in top_text)
        self.assertTrue("泄漏" in retrieved[0].title or "洒漏" in retrieved[0].title)
        self.assertNotIn("针刺", top_text)
        self.assertNotIn("血液", top_text)

    def test_cryogenic_pressure_question_does_not_cite_gas_chromatography_sources(self) -> None:
        """低温容器超压不得引用"同样含压力/气瓶"的无关仪器条目。

        没有 cryogenic_liquid anchor 组时，"液氮罐压力异常升高"的 top1 是
        GC-MS 氢气载气条目，DSC 高压坩埚和 ICP-MS 钢瓶紧随其后——回答正文是
        低温处置，"参考依据"却指向色谱和量热仪，属于错误归因。
        """
        retrieved = retrieve_citations("液氮罐压力异常升高", top_k=4)

        self.assertTrue(retrieved)
        # 只断言前 3 条：format_citation_lines 默认也只展示 3 条“参考依据”。
        for item in retrieved[:3]:
            with self.subTest(kb_id=item.kb_id):
                text = f"{item.title} {item.source_title}"
                self.assertTrue(
                    any(term in text for term in ["液氮", "液氦", "杜瓦", "低温", "Cryogen", "cryogen"]),
                    f"non-cryogenic citation: {item.kb_id} / {item.title}",
                )
        all_text = " ".join(f"{item.title} {item.source_title}" for item in retrieved)
        for unrelated in ["GC-MS", "ICP-MS", "载气", "坩埚"]:
            self.assertNotIn(unrelated, all_text)

    def test_cryogenic_anchor_does_not_break_frostbite_retrieval(self) -> None:
        retrieved = retrieve_citations("液氮溅到手上造成冻伤怎么办", top_k=4)

        self.assertTrue(retrieved)
        self.assertTrue(
            any(term in retrieved[0].title for term in ["液氮", "低温", "杜瓦"]),
            retrieved[0].title,
        )


class FastPathAnswerQualityTests(unittest.TestCase):
    """T-5069：fast-path / kb-complete 共用 build_fast_path_answer，两条车道的
    回答质量缺陷都在这里锁行为。"""

    def test_liquid_nitrogen_retirement_steps_are_dropped(self) -> None:
        """KB-CORNELL-11029 的 steps 字段混入了实验室退役清单（联系EHS/退役
        计划/分类处置），与"使用液氮注意什么"答非所问。步骤段必须走领域兜底。"""
        question = "使用液氮时需要注意什么安全事项？"
        retrieved = retrieve_citations(question, top_k=4)
        self.assertTrue(retrieved)
        answer = build_fast_path_answer(question, retrieved)
        steps_section = answer.split("步骤:")[1].split("禁止事项")[0]
        self.assertNotIn("退役", answer)
        self.assertNotIn("EHS最终审核", answer)
        self.assertIn("液氮", steps_section)
        self.assertIn("杜瓦", steps_section)

    def test_retirement_checklist_row_cannot_leak_into_answer(self) -> None:
        """直接以 KB-CORNELL-11029（hybrid 下 EV-012 的 top1）为引用，锁定
        退役清单不会随检索器变化漏回回答；legacy 下该条目不进 top1，上面的
        retrieve_citations 用例覆盖不到它。"""
        question = "使用液氮时需要注意什么安全事项？"
        answer = build_fast_path_answer(question, [_citation_for("KB-CORNELL-11029")])
        self.assertNotIn("退役", answer)
        self.assertNotIn("EHS最终审核", answer)
        self.assertIn("杜瓦", answer)

    def test_generic_can_i_still_use_question_does_not_trigger_label_template(self) -> None:
        """NEW-24："手套破了还能继续用吗" 曾无条件命中标签模板，结论变成
        "标签模糊的化学品…"。通用问法不得单独触发标签模板。"""
        question = "手套破了还能继续用吗？"
        answer = build_fast_path_answer(question, [_citation_for("KB-BLK-9633010095")])
        self.assertNotIn("标签模糊", answer)

    def test_label_question_still_gets_label_template(self) -> None:
        question = "标签模糊的化学品还能继续用吗？"
        answer = build_fast_path_answer(question, [_citation_for("KB-BLK-9633010095")])
        self.assertIn("标签模糊", answer)

    def test_dewar_lid_question_answers_cannot_seal(self) -> None:
        """NEW-04："杜瓦瓶用完可以盖紧盖子吗" 原结论讲高真空坍塌，没有正面回答
        能不能盖紧；液氮域遇到"盖紧/密闭"类问句应直接给出不可密闭的结论。"""
        question = "杜瓦瓶用完可以盖紧盖子吗？"
        answer = build_fast_path_answer(question, [_citation_for("KB-EQUIP-10422")])
        self.assertIn("不能密闭", answer.split("步骤:")[0])
        self.assertIn("泄压", answer)

    def test_formaldehyde_waste_question_keeps_waste_disposal_answer(self) -> None:
        """NEW-20："甲醛废液怎么倒" 曾命中"甲醛使用"使用防护模板（孕期/通风柜），
        盖掉条目里的废液处置要求；废液类问句不应套用使用防护模板。"""
        question = "甲醛废液怎么倒？"
        answer = build_fast_path_answer(question, [_citation_for("KB-MANUAL-0002")])
        conclusion = answer.split("步骤:")[0]
        self.assertIn("单独收集", conclusion)
        self.assertNotIn("孕期", conclusion)

    def test_autoclave_scope_entry_answers_with_its_own_content(self) -> None:
        """NEW-15：新增的 KB-MANUAL-0001 命中后，结论应来自该条目（可灭菌范围），
        不能被其它域的模板覆盖。"""
        question = "高压灭菌锅可以灭菌哪些废物？"
        answer = build_fast_path_answer(question, [_citation_for("KB-MANUAL-0001")])
        conclusion = answer.split("步骤:")[0]
        self.assertIn("感染性生物废物", conclusion)
        self.assertIn("121", conclusion)

    def test_body_fallback_does_not_shadow_non_fragment_domains(self) -> None:
        """KB-BLK-9037 的正文里有"甲醛"。若正文参与常规判域，它会被排在前面的
        "甲醛使用"抢走（摘要被换成甲醛模板）；正文兜底只允许切片条目使用。"""
        question = "II级A2型BSC可以操作福尔马林或氯仿吗？"
        answer = build_fast_path_answer(question, [_citation_for("KB-BLK-9037")])
        self.assertNotIn("致癌风险化学品", answer)
        self.assertIn("风险评估", answer)

    def test_fragment_entry_ppe_question_gets_domain_template(self) -> None:
        """WEB-007-013 是切片条目（"片段13"），answer 从句中开始且 title/tags
        不含领域词。问题强命中"个人防护"域时，正文应参与域判定，摘要走 PPE
        兜底模板而不是输出断句。"""
        question = "进入化学实验室必须佩戴哪些个人防护装备？"
        answer = build_fast_path_answer(question, [_citation_for("WEB-007-013")])
        conclusion = answer.split("步骤:")[0]
        self.assertIn("PPE", conclusion)
        self.assertFalse(conclusion.strip().startswith("结论:\n具，"), "summary starts mid-word")
        # 兜底模板自带句号，模板不得再加一个（双句号回归）。
        self.assertNotIn("。。", answer)


if __name__ == "__main__":
    unittest.main()
