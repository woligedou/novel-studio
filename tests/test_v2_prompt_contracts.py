"""Writing contracts and context boundaries, without remote model calls."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import prompts
from novel_studio.v2.samples import _sample_prompt


class PromptContractTests(unittest.TestCase):
    def test_review_reports_json_syntax_separately_from_missing_quote(self):
        broken = prompts.parse_review('actor', '{"summary":')
        self.assertFalse(broken['valid'])
        self.assertIn('JSON 解析失败', broken['error'])
        value = {'summary': '审阅', 'issues': [{'character': '人物', 'location': '对白处',
            'evidence': '并不存在的原句', 'problem': '需要核对', 'suggestion': '保持原意'}]}
        review = prompts.parse_review('actor', json.dumps(value, ensure_ascii=False), source_text='本次真正的原句。')
        self.assertFalse(review['valid'])
        self.assertIn('字段或引文校验失败', review['error'])
        self.assertIn('evidence', review['error'])
        self.assertNotIn('JSON 解析失败', review['error'])

    def setUp(self):
        self.project = {"id": "project", "title": "审查用小说", "genre": "修仙", "premise": "借宿",
                        "world": "修行不等于读心。", "outline": "本卷只到入城。",
                        "characters": [{"id": "c", "name": "陈照", "description": "不知道暗号。"}]}
        self.chapter = {"id": "chapter", "number": 3, "title": "门前", "plan": "借住一夜，不交钥匙。", "annotations": ""}
        # 用内存库走当前签收来源查询，避免模拟旧接口漏掉前文的时点过滤。
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE chapters (
                id TEXT PRIMARY KEY, project_id TEXT, number INTEGER,
                committed_revision INTEGER, needs_review INTEGER DEFAULT 0
            );
            CREATE TABLE chapter_versions (
                chapter_id TEXT, revision INTEGER, number INTEGER, title TEXT, content TEXT
            );
        """)
        self.enterContext(patch("novel_studio.v2.steward.memory_context", return_value="没有额外记忆。"))
        self.enterContext(patch("novel_studio.v2.creation_context.chapter_context", return_value=""))

    def build(self, node="skeleton", inputs=None, settings=None, decisions=None):
        return prompts.build_prompt(self.conn, self.project, self.chapter, node, inputs or [], settings or {}, decisions or [])

    def chapter_row(self, number, text, committed=1):
        cid = str(number)
        self.conn.execute("INSERT INTO chapters(id,project_id,number,committed_revision) VALUES(?,?,?,?)",
                          (cid, self.project["id"], number, committed))
        self.conn.execute("INSERT INTO chapter_versions VALUES(?,?,?,?,?)",
                          (cid, committed or 1, number, cid, text))

    def test_complete_author_fields_character_json_and_samples_are_retained(self):
        self.project["world"] = "世界规则。" * 1000 + "世界末尾关键限制。"
        self.project["outline"] = "规划说明。" * 1000 + "全书末尾约束。"
        self.project["characters"] = [{"id": str(i), "name": f"人物{i}", "description": "角色资料。" * 120} for i in range(9)]
        self.chapter["plan"] = "章内事件。" * 500 + "章计划末尾约束。"
        self.chapter["annotations"] = "标注。" * 800 + "标注末尾约束。"
        settings = {"style_sample": "参考句。" * 2200 + "样本末尾", "voice_samples": "口吻。" * 2800 + "声线末尾"}
        _, prompt = self.build(settings=settings)
        for text in [self.project["world"], self.project["outline"], self.chapter["plan"], self.chapter["annotations"], *settings.values()]:
            self.assertIn(text, prompt)
        self.assertIn(json.dumps(self.project["characters"], ensure_ascii=False), prompt)
        _, sample = _sample_prompt(self.conn, self.project, self.chapter, "voice", "借宿", "人物8", 0)
        self.assertIn(json.dumps(self.project["characters"], ensure_ascii=False), sample)
        self.assertIn("全书末尾约束。", sample)

    def test_recent_committed_tail_wins_over_early_long_chapter(self):
        self.chapter_row(1, "EARLY_OPENING" + "甲" * 20000 + "EARLY_END")
        self.chapter_row(2, "PREVIOUS_OPENING" + "乙" * 14000 + "PREVIOUS_END")
        text = prompts._committed_context(self.conn, self.project, self.chapter)
        self.assertIn("PREVIOUS_END", text)
        self.assertNotIn("PREVIOUS_OPENING", text)
        self.assertNotIn("EARLY_OPENING", text)
        self.assertIn("仅保留章末", text)
        self.assertIn("另有 1 章未装入", text)
        self.assertLess(len(text), prompts.COMMITTED_CONTEXT_CHARACTERS + 250)

    def test_recent_context_preserves_order_and_excludes_current_future_and_drafts(self):
        self.chapter["number"] = 4
        self.chapter_row(1, "FIRST_COMMITTED")
        self.chapter_row(2, "UNCOMMITTED", committed=None)
        self.chapter_row(3, "PREVIOUS_COMMITTED")
        self.chapter_row(4, "CURRENT_COMMITTED")
        self.chapter_row(5, "FUTURE_COMMITTED")
        text = prompts._committed_context(self.conn, self.project, self.chapter)
        self.assertLess(text.index("FIRST_COMMITTED"), text.index("PREVIOUS_COMMITTED"))
        for omitted in ("UNCOMMITTED", "CURRENT_COMMITTED", "FUTURE_COMMITTED"):
            self.assertNotIn(omitted, text)

    def test_every_node_has_explicit_base_and_complete_input_not_20000_prefix(self):
        inputs = [{"id": node + "-version", "node_id": node, "revision": 2, "content": node + "正文"}
                  for node in ("skeleton", "action", "scene", "rhetoric", "voice", "actor", "judge")]
        inputs[4]["content"] = "声线正文。" * 4500 + "VOICE_END"
        for node, base in prompts.BASE_NODES.items():
            with self.subTest(node=node):
                system, prompt = self.build(node, inputs)
                self.assertIn(f"{base} · r2 · artifact {base}-version", prompt)
                self.assertIn("完成标准", system)
                self.assertIn("VOICE_END", prompt)
                self.assertIn("历史参考，不覆盖当前底稿", prompt)
                self.assertIn(prompts.PROMPT_VERSION, prompt)

    def test_missing_or_empty_base_fails_before_call(self):
        for inputs in ([], [{"id": "s", "node_id": "skeleton", "content": "  ", "revision": 1}]):
            with self.assertRaises(ApiError) as error:
                self.build("action", inputs)
            self.assertEqual(error.exception.code, "EMPTY_BASE_DRAFT")

    def test_action_delivers_only_a_chain_and_keeps_upward_questions(self):
        skeleton = {"id": "skeleton-r2", "node_id": "skeleton", "revision": 2,
                    "content": "E1：补瓦换借宿。E2：只住一夜，不交钥匙。"}
        system, prompt = self.build("action", [skeleton])
        for term in ("只输出动作链", "A1", "承接", "触发与目标", "动作", "反应", "调整", "结果与衔接", "知情变化"):
            self.assertIn(term, system)
        self.assertIn("只写发言意图", system)
        self.assertIn("作者锁定的关键原话", system)
        self.assertIn("不新增关键事件", system)
        self.assertIn(prompts.QUESTION_PREFIX, system)
        self.assertNotIn("只输出完整连续的演进正文", system)
        self.assertIn("事件依据：skeleton · r2 · artifact skeleton-r2", prompt)
        self.assertIn(skeleton["content"], prompt)
        self.assertIn("只输出场次说明和 A1、A2 等动作链条目", prompt)
        self.assertNotIn("措辞以指定底稿为准", prompt)

    def test_action_director_notes_preserve_sources_and_only_necessary_blocking(self):
        system, prompt = self.build("action", [{"id": "s", "node_id": "skeleton", "revision": 1,
                                               "content": "E1：只借一夜，不交钥匙。"}])
        for term in ("场次：S1", "开场状态", "本场任务", "必须继承", "关键调度", "信息边界", "表现建议",
                     "人物真实所知或误信", "读者此时可知与暂不可知", "道具转手或损耗"):
            self.assertIn(term, system)
        self.assertIn("仅在影响执行或阅读时追加", system)
        self.assertIn("未知但无关行动", system)
        self.assertIn("不冒充作者锁定", system)
        self.assertIn("本层非必要手势、走位和停顿不得升级成必须继承", system)
        self.assertIn("不输出镜号、景别、机位、焦段、运镜、BGM、拍摄时长、排期或备用拍法", system)
        self.assertIn("不强迫每种内心活动都变成手势", system)
        self.assertIn("标明必须继承的来源", prompt)

    def test_scene_can_shape_prose_without_leaking_director_background_notes(self):
        chain = "场次：S1\n必须继承：不交钥匙（骨架 E1）。\nA1：七娘先观察。\n表现建议：停顿可省。\n信息边界：不解释七娘未透露的动机。"
        system, prompt = self.build("scene", [{"id": "a", "node_id": "action", "revision": 1, "content": chain}])
        self.assertIn(chain, prompt)
        for term in ("开场状态、本场任务与必须继承", "关键物件归属和状态", "表现建议可在不改变因果与信息边界时调整或省略",
                     "不能直接变成全知解释", "不要求一个 A 步骤对应一个自然段", "工作标签均不进入正文"):
            self.assertIn(term, system)
        self.assertIn("人物后台信息不等于读者此时可知", prompt)

    def test_optional_performance_notes_remain_optional_for_later_agents(self):
        # 下游审阅也必须理解建议的性质，避免把未采用一个手势误判成违背上位。
        for node in ("scene", "rhetoric", "voice", "actor", "judge", "final"):
            with self.subTest(node=node):
                system = prompts.system_prompt(node)
                self.assertIn("未采用本身不构成违约", system)
                self.assertIn("作者锁定和上位已确定的剧情不得降级为建议", system)
                self.assertIn("不能不顾叙述视角和揭示时点直接写给读者", system)

    def test_narrative_selection_does_not_relax_story_or_author_constraints(self):
        # 写作与审阅两端都要收到相同边界，防止省略权被误解为删剧情或被审阅重新收回。
        for node in (*prompts.ROLE_SCOPES, "actor", "judge"):
            with self.subTest(node=node):
                system = prompts.system_prompt(node)
                self.assertIn("必须成立的事实与必须写给读者的内容", system)
                self.assertIn("作者要求本章呈现的内容、关键因果、必要认知来源及到期伏笔", system)
                self.assertIn("作者明确锁定的原话、表现方式及有叙事作用的具体细节仍须遵守", system)
                self.assertIn("不擅改事件时序、视角、人物所知或揭示时点", system)
                self.assertIn("不能单独代表小说质量", system)

    def test_rhetoric_can_organize_paragraphs_and_later_editors_keep_that_baseline(self):
        inputs = [{"id": node, "node_id": node, "revision": 1, "content": node + "：只住一夜，不交钥匙。"}
                  for node in ("skeleton", "action", "scene", "rhetoric", "voice")]
        original = json.dumps(inputs, ensure_ascii=False)
        system, prompt = self.build("rhetoric", inputs)
        for text in ("可拆合句段", "禁止只把句号换成逗号", "短对白和独句", "不按字数阈值或配比改稿",
                     "修改后连读相邻段落"):
            self.assertIn(text, system)
        self.assertIn("主责叙述组织与句段节奏", prompt)
        _, voice = self.build("voice", inputs)
        self.assertIn("修改底稿：rhetoric · r1 · artifact rhetoric", voice)
        self.assertIn("局部修改保留修辞底稿的叙述组织与句段节奏", voice)
        self.assertIn("不为每句对白补手势", prompts.system_prompt("voice"))
        _, final = self.build("final", inputs)
        self.assertIn("修改底稿：voice · r1 · artifact voice", final)
        self.assertIn("style 核对结合相邻段落", final)
        self.assertIn("引文存在不证明整章好读", prompts.system_prompt("final"))
        self.assertEqual(json.dumps(inputs, ensure_ascii=False), original)

    def test_narrative_review_keeps_evidence_and_does_not_treat_all_omissions_as_errors(self):
        system = prompts.system_prompt("judge")
        self.assertIn("连读相邻句段", system)
        self.assertIn("未逐条呈现普通动作作为错误", system)
        self.assertIn("evidence 必须逐字引用受审正文中的连续片段", system)
        self.assertIn("blocking/major 至少给出两个", system)
        self.assertIn("人物未直说动机不等于缺少动机", prompts.system_prompt("actor"))

    def test_final_owns_reading_and_format_check_in_existing_handoff(self):
        inputs = [{"id": "voice-r2", "node_id": "voice", "revision": 2,
                   "content": "陈照站在门外。\n“只住一夜。”\n门内的人点了点头。"}]
        original = json.dumps(inputs, ensure_ascii=False)
        system, prompt = self.build("final", inputs)
        for text in ("阅读节奏", "分段衔接", "对白辨识", "基础格式核验"):
            with self.subTest(responsibility=text):
                self.assertIn(text, prompts.ROLE_SCOPES["final"])
                self.assertIn(text, system)
                self.assertIn(text, prompt)
        self.assertIn("修改底稿：voice · r2 · artifact voice-r2", prompt)
        self.assertIn(inputs[0]["content"], prompt)
        for text in ("先通读全文", "再连读改动处及相邻段落", "现有 style.note", "continuity.note",
                     "不凑问题、评分或新增核对项", "用当前正文锚点回传必要增量"):
            self.assertIn(text, system)
        self.assertEqual(set(prompts.FINAL_CHECKS),
                         {"continuity", "events", "constraints", "knowledge", "style"})
        self.assertEqual(json.dumps(inputs, ensure_ascii=False), original)

    def test_final_reading_check_keeps_style_choices_and_author_boundaries(self):
        system, prompt = self.build("final", [{"id": "voice", "node_id": "voice", "revision": 1,
                                             "content": "他留在门外，等雨停。"}],
                                    settings={"instruction": "保持安静收尾，保留英文短信。"})
        self.assertIn("保持安静收尾，保留英文短信。", prompt)
        for text in ("已经合适的文字原样保留", "不重新润色整章",
                     "不按固定字数、屏幕行数、句长配比或爽点间隔判错",
                     "不为补情绪增编经历或心理动机", "保留刻意匿名",
                     "不凭后台资料提前揭示身份", "保留中英文混排、代码、角色特殊表达",
                     "手机字体、显示段距和平台导出不属本岗", "允许自然收束，不强制留悬念",
                     "按既有向上提问与作者裁决处理", "审美偏好不能升级为阻塞",
                     "不自动签收", "content 只含正文"):
            with self.subTest(boundary=text):
                self.assertIn(text, system)
        self.assertIn(prompts.QUESTION_PREFIX, system)

    def test_scene_consumes_complete_chain_and_outputs_prose_not_chain_fields(self):
        chain = "A1｜对应骨架：E1\n动作：陈照修瓦。\n结果与衔接：漏处封好，询问借宿。\n" * 1200 + "CHAIN_END：只住一夜，不交钥匙。\n信息边界：读者不得提前知道未揭示的顾虑。\n表现建议：停顿可省。"
        inputs = [{"id": "s", "node_id": "skeleton", "revision": 1, "content": "E1：修瓦换借宿。"},
                  {"id": "a", "node_id": "action", "revision": 4, "content": chain}]
        system, prompt = self.build("scene", inputs)
        self.assertIn("动作链依据：action · r4 · artifact a", prompt)
        self.assertIn(chain, prompt)
        self.assertIn("链条编号与字段不进入正文", prompt)
        self.assertIn("只输出完整小说正文", system)
        self.assertIn("把关键动作、反应、调整及后果组织为连贯经历", system)
        self.assertIn("你主责首次成文的详略与段落组织", system)
        self.assertIn("自主组织详略与段落", prompt)
        self.assertIn("不要求作者先转换格式", system)
        self.assertNotIn("以演进稿为修改底稿", system)
        self.assertNotIn("措辞以指定底稿为准", prompt)

    def test_action_demo_uses_numbered_chain_without_copying_skeleton_as_prose(self):
        output = prompts.demo_output("action", chapter=self.chapter,
            inputs=[{"id": "source", "node_id": "skeleton", "content": "上游完整正文不应复制到动作链样例。"}], settings={}, decisions=[])
        self.assertIn("A1｜对应骨架", output)
        self.assertIn("A2｜对应骨架", output)
        self.assertIn("结果与衔接", output)
        self.assertIn("知情变化", output)
        for term in ("场次：S1", "开场状态", "本场任务", "必须继承", "关键调度", "信息边界", "表现建议"):
            self.assertIn(term, output)
        self.assertNotIn("上游完整正文不应复制", output)
        self.assertIn("演示", output)

    def test_scene_dialogue_contract_separates_prose_and_annotated_speech_tasks(self):
        system, prompt = self.build("scene", [{"id": "a", "node_id": "action", "revision": 1, "content": "A1：借宿。"}])
        for term in ("dialogue_notes", "anchor", "speaker", "addressee", "intent", "subtext", "knowledge_boundary",
                     "需要开口的地方先写可读对白", "不为批注凑对白", "原话必须保留", "只出现一次"):
            self.assertIn(term, system)
        self.assertIn("content 正文与 dialogue_notes 独立批注", prompt)
        self.assertIn("只交付 JSON", prompt)

    def test_dialogue_notes_reach_editors_but_not_final_as_new_prose(self):
        from tests.test_v2_dialogue import PROSE, NOTE, scene_response
        from novel_studio.v2 import dialogue
        _, review = dialogue.parse_scene(scene_response(), prompts.PROMPT_VERSION)
        inputs = [{"id": "scene-2", "node_id": "scene", "revision": 2, "content": PROSE, "review": review},
                  {"id": "rhetoric-3", "node_id": "rhetoric", "revision": 3, "content": "修辞已经改句。"},
                  {"id": "voice-1", "node_id": "voice", "revision": 1, "content": "声线正文。"}]
        for node in ("rhetoric", "voice"):
            system, prompt = self.build(node, inputs)
            self.assertIn(NOTE["knowledge_boundary"], prompt)
            self.assertIn("场景对白批注交接", prompt)
        _, prompt = self.build("voice", inputs)
        self.assertIn('"anchor_status": "context_required"', prompt)
        _, final = self.build("final", inputs)
        self.assertNotIn(NOTE["knowledge_boundary"], final)
        self.assertNotIn("场景对白批注交接", final)
        inputs[0]["review"]["dialogue_notes"][0]["intent"] = "甲" * prompts.MAX_PROMPT_CHARACTERS
        with self.assertRaises(ApiError) as error:
            self.build("voice", inputs)
        self.assertEqual(error.exception.code, "CONTEXT_TOO_LARGE")

    def test_oversized_context_is_rejected_without_silent_clipping(self):
        self.project["world"] = "甲" * prompts.MAX_PROMPT_CHARACTERS
        with self.assertRaises(ApiError) as error:
            self.build()
        self.assertEqual(error.exception.code, "CONTEXT_TOO_LARGE")

    def test_latest_decision_is_resolved_to_exact_issue_and_option(self):
        review = {"valid": True, "issues": [{"problem": "借宿条件", "severity": "major", "options": [
            {"id": "one", "change": "只借一夜"}, {"id": "two", "change": "拒绝借宿"}]}]}
        inputs = [{"id": "voice", "node_id": "voice", "revision": 1, "content": "暂不答应。"},
                  {"id": "judge", "node_id": "judge", "revision": 1, "content": "审阅", "review": review}]
        decisions = [{"artifact_id": "judge", "issue_index": 0, "choice": "two", "reason": "OLD_DECISION"},
                     {"artifact_id": "judge", "issue_index": 0, "choice": "one", "reason": "NEW_DECISION"},
                     {"artifact_id": "older-judge", "issue_index": 0, "choice": "two", "reason": "WRONG_VERSION"}]
        _, prompt = self.build("final", inputs, decisions=decisions)
        decision_part = prompt.split("【作者对裁判问题的决定】")[1]
        self.assertIn('"selected_option": {"id": "one", "change": "只借一夜"}', decision_part)
        self.assertIn("NEW_DECISION", decision_part)
        self.assertNotIn("OLD_DECISION", decision_part)
        self.assertNotIn("WRONG_VERSION", decision_part)

    def test_final_handoff_distinguishes_optional_advice_from_required_decisions(self):
        review = {"valid": True, "issues": [{"severity": "minor"}, {"severity": "info"}]}
        inputs = [{"id": "voice", "node_id": "voice", "revision": 2, "content": "她让他留宿一夜。"},
                  {"id": "judge", "node_id": "judge", "revision": 1, "content": "审阅", "review": review},
                  {"id": "skeleton", "node_id": "skeleton", "revision": 1,
                   "content": "当前提案A为留宿一夜；分支B改为拒绝，待作者确认。"}]
        system, prompt = self.build("final", inputs)
        self.assertIn("重大问题 0 项，未裁决 0 项", prompt)
        self.assertIn("轻微问题 1 项，参考疑点 1 项", prompt)
        self.assertIn("decision_coverage 为 []", prompt)
        self.assertIn(inputs[2]["content"], prompt)
        self.assertIn("已有完整候选路线且不违背作者明确要求", system)
        self.assertIn("作者明确要求先裁决的事项", system)
        self.assertIn("不得删掉关键事件", system)

    def test_final_handoff_keeps_unresolved_major_gate_and_author_decision(self):
        issue = {"severity": "major", "options": [{"id": "keep", "change": "保留"}]}
        inputs = [{"id": "voice", "node_id": "voice", "revision": 1, "content": "正文。"},
                  {"id": "judge", "node_id": "judge", "revision": 1, "content": "审阅", "review": {"valid": True, "issues": [issue]}}]
        _, prompt = self.build("final", inputs)
        self.assertIn("重大问题 1 项，未裁决 1 项", prompt)
        self.assertIn("不得直接定稿", prompt)
        decision = {"id": "d", "artifact_id": "judge", "issue_index": 0, "choice": "keep", "reason": "明确保留"}
        _, prompt = self.build("final", inputs, decisions=[decision])
        self.assertIn("重大问题 1 项，未裁决 0 项", prompt)
        self.assertIn('"selected_option": {"id": "keep", "change": "保留"}', prompt)


class ReviewContractTests(unittest.TestCase):
    def report(self, severity="major", evidence="他没有交出钥匙。", options=2):
        return {"summary": "须确认钥匙处理。", "issues": [{"location": "门口", "evidence": evidence,
            "problem": "与作者要求核对。", "severity": severity,
            "options": [{"id": str(i), "label": f"方案{i}", "change": "具体修改", "impact": "叙事影响"} for i in range(options)]}]}

    def parse(self, report, **kwargs):
        return prompts.parse_review("judge", json.dumps(report, ensure_ascii=False), **kwargs)

    def test_chinese_and_legacy_severity_are_normalized_and_unknown_rejected(self):
        for severity in ("严重", "重大", "HIGH", "critical", "blocking"):
            with self.subTest(severity=severity):
                review = self.parse(self.report(severity))
                self.assertTrue(review["valid"])
                self.assertEqual(len(prompts.review_blocking_issues(review)), 1)
        for severity in ("轻微", "info", "warning"):
            self.assertFalse(prompts.review_blocking_issues(self.parse(self.report(severity))))
        self.assertFalse(self.parse(self.report("unknown_level"))["valid"])

    def test_model_evidence_must_quote_current_source(self):
        source = "雨停了。他没有交出钥匙。"
        self.assertTrue(self.parse(self.report(), source_text=source)["valid"])
        self.assertFalse(self.parse(self.report(evidence="他交出了钥匙。"), source_text=source)["valid"])
        actor = {"summary": "演员检查", "issues": [{"character": "陈照", "location": "门口", "evidence": "旧稿句子",
                                                       "problem": "知识越界", "suggestion": "改问句"}]}
        self.assertFalse(prompts.parse_review("actor", json.dumps(actor, ensure_ascii=False), source_text=source)["valid"])

    def test_new_major_reviews_need_two_options_legacy_one_still_readable(self):
        report = self.report(options=1)
        self.assertTrue(self.parse(report)["valid"])
        self.assertFalse(self.parse(report, source_text="他没有交出钥匙。")["valid"])
        duplicated = self.report()
        duplicated["issues"][0]["options"][1]["id"] = "0"
        self.assertFalse(self.parse(duplicated)["valid"])

    def test_empty_fields_do_not_count_as_review_evidence(self):
        for field in ("evidence", "problem", "location"):
            report = self.report()
            report["issues"][0][field] = " "
            self.assertFalse(self.parse(report)["valid"])


class FinalContractTests(unittest.TestCase):
    def response(self):
        return {"content": "他还了梯子。她收回钥匙，只允一夜。",
                "checks": [{"item": item, "status": "checked", "note": "与章计划核对。", "evidence": "她收回钥匙"} for item in prompts.FINAL_CHECKS],
                "decision_coverage": [{"decision_id": "decision-a", "evidence": "她收回钥匙"}]}

    def test_complete_final_separates_prose_and_check_records(self):
        prose, review = prompts.parse_final(json.dumps(self.response(), ensure_ascii=False), [{"id": "decision-a"}])
        self.assertEqual(prose, self.response()["content"])
        self.assertEqual(review["kind"], "completion")
        self.assertNotIn("checks", prose)

    def test_multiple_evidence_strings_and_legacy_slashes_locate_every_quote(self):
        for evidence in (["他还了梯子。", "只允一夜。"], "他还了梯子。/只允一夜。", "他还了梯子。／只允一夜。"):
            with self.subTest(evidence=evidence):
                payload = self.response()
                payload["checks"][0]["evidence"] = evidence
                payload["decision_coverage"][0]["evidence"] = evidence
                prose, review = prompts.parse_final(json.dumps(payload, ensure_ascii=False), [{"id": "decision-a"}])
                self.assertEqual(prose, payload["content"])
                self.assertEqual(review["checks"][0]["evidence_quotes"], ["他还了梯子。", "只允一夜。"])
                self.assertEqual(review["decision_coverage"][0]["evidence_quotes"], ["他还了梯子。", "只允一夜。"])

    def test_omitted_dialogue_attribution_is_stored_as_separate_exact_quotes(self):
        payload = self.response()
        payload["content"] = '“他们不会觉得我命硬。”他说，“他们会觉得我身上有东西。”她收回钥匙。'
        payload["checks"][0]["evidence"] = "他们不会觉得我命硬。他们会觉得我身上有东西。"
        prose, review = prompts.parse_final(json.dumps(payload, ensure_ascii=False), [{"id": "decision-a"}])
        self.assertEqual(review["checks"][0]["evidence_quotes"], ["他们不会觉得我命硬。", "他们会觉得我身上有东西。"])
        self.assertEqual(prose, payload["content"])
        self.assertTrue(all(q in prose for q in review["checks"][0]["evidence_quotes"]))

    def test_whitespace_is_normalized_but_source_spelling_and_punctuation_are_preserved(self):
        payload = self.response()
        payload["content"] = "他还了\n梯子。她收回钥匙，只允一夜。口令是甲/乙。"
        payload["checks"][0]["evidence"] = "他还了梯子。"
        payload["checks"][1]["evidence"] = "口令是甲/乙。"
        _, review = prompts.parse_final(json.dumps(payload, ensure_ascii=False), [{"id": "decision-a"}])
        self.assertEqual(review["checks"][0]["evidence_quotes"], ["他还了\n梯子。"])
        self.assertEqual(review["checks"][1]["evidence_quotes"], ["口令是甲/乙。"])

    def test_composite_quotes_cannot_drop_fabricated_fragments_or_change_negation(self):
        for evidence in ("他还了梯子。/他拿走钥匙。", "她没有收回钥匙", "他还了梯子。/", "/她收回钥匙",
                         ["她收回钥匙", "编造的原句"], ["她收回钥匙", ""], "她收回钥匙。只允一夜。",
                         "只允一夜。他还了梯子。", "他还了……只允一夜。", [], None, {"quote": "她收回钥匙"}):
            with self.subTest(evidence=evidence):
                payload = self.response()
                payload["checks"][0]["evidence"] = evidence
                with self.assertRaises(ValueError):
                    prompts.parse_final(json.dumps(payload, ensure_ascii=False), [{"id": "decision-a"}])

    def test_missing_decisions_and_unresolved_checks_are_not_completed(self):
        for defect in ("missing_decision", "wrong_evidence", "unknown_decision", "duplicate_check", "unresolved", "missing_checks"):
            with self.subTest(defect=defect):
                result = self.response()
                if defect == "missing_decision": result["decision_coverage"] = []
                elif defect == "wrong_evidence": result["decision_coverage"][0]["evidence"] = "未曾出现的句子"
                elif defect == "unknown_decision": result["decision_coverage"][0]["decision_id"] = "old-decision"
                elif defect == "duplicate_check": result["checks"][1]["item"] = "continuity"
                elif defect == "unresolved": result["checks"][0]["status"] = "unresolved"
                else: del result["checks"]
                with self.assertRaises(ValueError):
                    prompts.parse_final(json.dumps(result, ensure_ascii=False), [{"id": "decision-a"}])


if __name__ == "__main__":
    unittest.main()
