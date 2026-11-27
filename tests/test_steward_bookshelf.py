"""岗位真实路由、候选确认/过期、写前装配与可恢复书架删除。"""
import json
import threading
import time
from unittest import mock

from tests.helpers import DemoTestCase, HttpTestCase, classified_entry
from novel_studio.errors import ApiError
from novel_studio.v2 import bookshelf, prompts, steward, workflows


class StewardTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.officer = self.service.v2.steward
        self.provider = self.service.v2.create_provider({"name": "岗位测试", "mode": "remote", "base_url": "http://127.0.0.1:1/v1", "api_key": "private-test-key", "protocol": "openai-chat"})["provider"]
        self.service.v2.put_routes({"routes": {"steward": {"provider_id": self.provider["id"], "model": "actual-upstream-id"}}})
        self.work = self.service.create_project({"title": "记忆测试", "world": "小镇禁止夜间出城。", "outline": "第三章主角将拜入宗门。", "characters": [{"id": "chen", "name": "陈照", "description": "陈照不知道山门的暗号。"}]})
        self.wid = self.work["id"]
        self.entry = {"kind": "fact", "holder": "author", "state": "known", "text": "小镇夜间禁行。", "source": "world", "evidence": "小镇禁止夜间出城。"}

    def wait(self, jid, pid):
        for _ in range(200):
            job = next(j for j in self.officer.state(pid)["jobs"] if j["id"] == jid)
            if job["status"] != "running":
                return job
            time.sleep(.01)
        self.fail("岗位任务未结束")

    def generate(self, kind="initial", pid=None, cid=None, result=None):
        pid = pid or self.wid
        value = result or {"summary": "有依据的初态", "entries": [self.entry]}
        if kind in {"initial","chapter"}:
            value = value | {"entries":[classified_entry(e,kind) if "semantics" not in e else e for e in value["entries"]]}
        output = json.dumps(value, ensure_ascii=False)
        with mock.patch("novel_studio.v2.upstream.chat_completion", return_value={"content": output, "usage": {"total_tokens": 5}}) as call:
            jid = self.officer.start({"kind": kind, "project_id": pid, "chapter_id": cid})["job"]["id"]
            job = self.wait(jid, pid)
        return job, call

    def adopt(self, job, entries=None):
        return self.officer.adopt(job["id"], {"confirm": True, "entries": entries if entries is not None else job["result"]["entries"]})

    def test_real_route_and_candidate_not_automatically_memory(self):
        job, call = self.generate()
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(call.call_args.kwargs["model"], "actual-upstream-id")
        self.assertNotIn("第三章主角将拜入宗门", call.call_args.kwargs["prompt"])
        self.assertEqual(self.officer.state(self.wid)["memories"], [])
        state = self.adopt(job)
        self.assertTrue(state["memories"][0]["valid"])
        logs = self.service.v2.logs(node_id="steward")["logs"]
        self.assertEqual(logs[0]["usage"], {"total_tokens": 5})

    def test_role_knowledge_and_writing_prompt(self):
        entry = {"kind": "knowledge", "holder": "chen", "state": "unknown", "text": "陈照不知道山门暗号。", "source": "characters", "evidence": "陈照不知道山门的暗号。"}
        job, _ = self.generate(result={"entries": [self.entry, entry]})
        self.adopt(job)
        chapter = self.service.create_chapter(self.wid, {"title": "夜行"})
        with self.service.db.read() as conn:
            _, prompt = prompts.build_prompt(conn, self.work, chapter, "voice", [
                {"id": "rhetoric-fixture", "node_id": "rhetoric", "revision": 1, "content": "陈照站在山门前，等人来问。"},
            ], {}, [])
        self.assertNotIn('"holder":"chen"', prompt)
        from novel_studio.v2.agent_memory import MemorySession
        session=MemorySession(self.service.db,self.wid,'voice-check','voice',chapter_number=1)
        session.prepare_progress()
        summary=json.dumps(session.catalog()['progress'],ensure_ascii=False)
        self.assertIn('陈照不知道山门暗号', summary); self.assertIn('unknown',summary)
        self.assertIn("author 条目仅代表作者事实", prompt)

    def test_initial_source_change_rejects_old_candidate(self):
        job, _ = self.generate()
        self.service.update_project(self.wid, {"world": "允许夜间出城。"})
        with self.assertRaises(ApiError) as err:
            self.adopt(job)
        self.assertEqual(err.exception.code, "STALE_MEMORY_SOURCE")

    def test_summary_reuse_raw_lookup_and_source_invalidation(self):
        from novel_studio.v2 import agent_memory,character_progress
        evidence='陈照不知道山门的暗号。'
        entries=[dict(kind='knowledge',holder='chen',state='unknown',text=f'细节{i}：'+evidence,source='characters',evidence=evidence) for i in range(24)]
        job,_=self.generate(result={'entries':entries});mid=self.adopt(job)['memories'][0]['id']
        session=agent_memory.MemorySession(self.service.db,self.wid,'summary-test','voice',chapter_number=1);session.prepare_progress()
        self.assertEqual(session.progress['items'][0]['omitted'][character_progress.MODULES[3]],12)
        with self.service.db.read() as c, mock.patch.object(character_progress,'derive',side_effect=AssertionError('recomputed')):
            self.assertEqual(character_progress.packet(c,self.wid,1)['version'],session.progress['version'])
        self.assertNotIn('细节0：',str(session.progress)); hit=session.execute('memory.read',{'ids':[f'baseline:{mid}:0']})
        self.assertIn('细节0：',str(hit)); self.assertTrue(session.audit()['summary_version'])
        self.service.update_project(self.wid,{'world':'城门拆除。'})
        with self.service.db.read() as c:self.assertEqual(character_progress.packet(c,self.wid,1)['status'],'refresh_required')

    def test_confirmed_memory_goes_stale_and_is_excluded(self):
        job, _ = self.generate()
        self.adopt(job)
        self.service.update_project(self.wid, {"world": "城门从不关闭。"})
        self.assertFalse(self.officer.state(self.wid)["memories"][0]["valid"])
        with self.service.db.read() as conn:
            self.assertNotIn("小镇夜间禁行", steward.memory_context(conn, self.wid, 1))

    def test_specialist_summary_is_scoped_versioned_and_reused(self):
        from novel_studio.v2 import character_progress as cp
        body = dict(kind=cp.SPECIALIST, project_id=self.wid, profile_id='chen', before=1, max_calls=1)
        modules = {key:[] for key in cp.MODULES}
        modules[cp.MODULES[0]] = [dict(text='开篇人物设定', refs=['character:foreign'])]
        def start():
            return self.wait(self.officer.start(body)['job']['id'],self.wid)
        def output(**kw):
            self.assertNotIn('小镇禁止夜间出城',kw['prompt'])
            return {'content':json.dumps({'modules':modules},ensure_ascii=False)}
        with mock.patch('novel_studio.v2.upstream.chat_completion', side_effect=output) as call:
            self.assertEqual(start()['status'],'failed')
            modules[cp.MODULES[0]][0]['refs']=['character:chen']
            job=start()
            self.assertEqual(job['status'],'completed',job)
            self.assertEqual(self.officer.start(body)['job']['id'],job['id'])
            self.assertEqual(call.call_count,2)
        with self.service.db.tx() as conn:
            item = cp.packet(conn,self.wid,1,save=True)['items'][0]
            self.assertEqual(item['analysis_job'],job['id'])
        self.service.update_project(self.wid,{'characters':[{'id':'chen','name':'陈','description':'变更的背景。'}]})
        with self.service.db.read() as conn:
            self.assertNotIn('analysis',cp.packet(conn,self.wid,1)['items'][0])
        def change_during_generation(**kw):
            self.service.update_project(self.wid,{'characters':[{'id':'chen','name':'陈','description':'再次变更。'}]})
            return output(**kw)
        with mock.patch('novel_studio.v2.upstream.chat_completion',side_effect=change_during_generation):
            self.assertEqual(start()['status'],'failed')
        with self.service.db.read() as conn:
            self.assertNotIn('analysis',cp.packet(conn,self.wid,1)['items'][0])

    def test_controlled_summary_input_comparison(self):
        from novel_studio.util import canonical_json
        from novel_studio.v2 import agent_memory,agent_runtime
        from tests.test_v3_memory_coverage import payload
        evidence = '陈照不知道山门的暗号。'
        repeated = dict(kind='knowledge',holder='chen',state='unknown',text=evidence,source='characters',evidence=evidence)
        # 对照使用不同来源 ID 的重复条目。正式入口按作者确认要求拒绝完全相同的选择。
        entries = [repeated | {'text':f'第{i}次问答仍未获知暗号。'} for i in range(78)]
        promise = classified_entry(dict(kind='promise',holder='author',state='known',text='已承诺归还钥匙。',
                                   source='world',evidence='陈照承诺归还钥匙。'),'initial')
        promise['semantics']['subjects']=['chen']
        self.service.update_project(self.wid,{'world':'陈照承诺归还钥匙。'})
        job,_=self.generate(result={'entries':[*entries,promise]})
        self.adopt(job)
        def measure(summary):
            memory=agent_memory.MemorySession(self.service.db,self.wid,'compare-'+str(summary),'voice',chapter_number=1)
            if summary: memory.prepare_progress()
            sizes=[]
            def send(**kw):
                sizes.append(len(canonical_json([kw['system_prompt'],kw['messages'],kw['tools']])))
                if len(sizes)==1:
                    calls=[('memory.rules',{}),('memory.search',{'scope':'history','query':'world'})]
                    if not summary: calls.append(('memory.character_state',{}))
                    return payload('openai-chat',calls=calls)
                if not summary:
                    page=json.loads(kw['messages'][-1]['content'])
                    if page.get('next_offset') is not None:
                        return payload('openai-chat',calls=[('memory.character_state',{'offset':page['next_offset']})])
                return payload('openai-chat','已完成核对。')
            with mock.patch.object(agent_runtime,'_send',side_effect=send):
                result=agent_runtime.complete(route={'protocol':'openai-chat','model':'controlled','timeout':5},
                    system_prompt='核对人物',prompt='核对章前记忆',memory=memory)
            with self.service.db.read() as conn: memory.validate(conn,result['content'])
            if summary:
                self.assertIn('已承诺归还钥匙',canonical_json(memory.progress))
                self.assertFalse(memory.character_reads)
            return dict(input_chars=sum(sizes),requests=len(sizes),operations=result['tool_operations'])
        old, new = measure(False), measure(True)
        print('R01 controlled character comparison:',old,new)
        self.assertLess(new['input_chars'],old['input_chars'])
        self.assertLess(new['operations'],old['operations'])

    def test_reviewed_correction_replaces_only_mapped_current_entry(self):
        old,_=self.generate()
        baseline=self.adopt(old)['memories'][0]['id']
        entry=old['result']['entries'][0] | {'text':'小镇禁止夜间出城。'}
        body=dict(kind='initial',project_id=self.wid,review_job_id=old['id'],review_entries=[entry])
        for ref,status in [('wrong:0','failed'),(baseline+':0','completed')]:
            answer=dict(entries=[entry],replacements={ref:0})
            with mock.patch('novel_studio.v2.upstream.chat_completion',return_value={'content':json.dumps(answer)}):
                job=self.wait(self.officer.start(body)['job']['id'],self.wid)
            self.assertEqual(job['status'],status,job)
        self.assertEqual(self.adopt(job)['memories'][0]['entries'][0]['text'],entry['text'])

    def test_signed_rewrite_requires_new_sources_before_next_character_summary(self):
        from novel_studio.v2.agent_memory import MemorySession, records_current
        def receive(role):
            session=MemorySession(self.service.db,self.wid,'chain-'+role,role,chapter_number=2)
            session.prepare_progress()
            return session
        def signed(text):
            rev=self.service.get_chapter(self.wid,cid)['chapter']['revision']
            current=self.service.save_chapter(self.wid,cid,dict(expected_revision=rev,content=text))
            checked=self.service.check_chapter(self.wid,cid,dict(expected_revision=current['revision']))
            self.service.commit_chapter(self.wid,cid,dict(expected_revision=current['revision'],check_id=checked['id'],
                  idempotency_key=f"chain-{current['revision']}",acknowledge_insufficient=True,acknowledgement_reason='隔离测试核对。'))
        profile=dict(kind='knowledge',holder='chen',state='unknown',text='开篇不知暗号。',source='characters',
                     evidence='陈照不知道山门的暗号。')
        opening,_=self.generate(result={'entries':[profile]})
        self.adopt(opening)
        self.assertIn('开篇不知暗号',str(receive('character_planner').progress))
        cid=self.service.create_chapter(self.wid,{'title':'来信'})['id']
        def consolidate(text):
            job,_=self.generate('chapter',cid=cid,result={'entries':[dict(profile,state='known',text=text,evidence=text,source='content')]})
            return self.adopt(job)
        signed('陈照读到了暗号甲。')
        consolidate('陈照读到了暗号甲。')
        writing=receive('scene')
        evidence=list(writing.external_reads.values())
        self.assertIn('读到了暗号甲',str(writing.progress))
        signed('陈照读到了暗号乙。')
        with self.assertRaises(ApiError): receive('scene')
        with self.service.db.read() as conn:self.assertFalse(records_current(conn,self.wid,evidence))
        state=consolidate('陈照读到了暗号乙。')
        current=receive('scene')
        self.assertNotIn('读到了暗号甲',str(current.progress))
        mid=next(m['id'] for m in state['memories'] if m['chapter_id']==cid)
        self.assertIn('读到了暗号乙',str(current.execute('memory.read',{'ids':[f'baseline:{mid}:0']})))

    def test_modal_speech_dream_promise_and_flashback(self):
        for source,claim in [('甲梦见自己得到了钥匙。','已得到钥匙。'),('乙谎称钥匙已归还。','钥匙已归还。'),
                             ('甲听说钥匙已归还。','钥匙已归还。'),('他发誓会去还钥匙。','已经还钥匙。')]:
            with self.subTest(source=source):
                entry=self.entry | dict(evidence=source,text=claim)
                self.assertTrue(steward.semantic_warning(entry,{'world':source}))
        quote='去年他听到钥匙已归还的说法，并不相信。'
        entry=dict(kind='knowledge',holder='chen',state='belief',text='他听到说法，但不信。',source='content',evidence=quote,
                   semantics=dict(nature='cognition',established='earlier_event',disclosed='source_chapter',
                                  acquired='prior_revealed_here',channel='口述',attitude='disbelieves',subjects=['chen']))
        value=steward.validate_result({'entries':[entry]},'chapter',self.work,{'content':quote})['entries'][0]
        self.assertEqual(value['semantics']['attitude'],'disbelieves')
        self.assertFalse(steward.semantic_warning(value,{'content':quote}))

    def test_confirmation_evidence_and_holder_validation(self):
        job, _ = self.generate()
        for entry in [self.entry | {"evidence": "不存在的原文"}, self.entry | {"holder": "某个不存在的角色"}, self.entry | {"state": "belief"}]:
            with self.assertRaises(ApiError):
                self.adopt(job, [entry])
        with self.assertRaises(ApiError):
            self.officer.adopt(job["id"], {"entries": [self.entry]})
        self.assertEqual(self.officer.state(self.wid)["memories"], [])

    def test_future_and_truncated_belief_do_not_retire_valid_baseline(self):
        self.service.update_project(self.wid,{'world':'开篇已行医十年。甲以为乙背叛了自己。将于第三十章学会御剑。'})
        background=self.entry | {'text':'开篇已行医十年。','evidence':'开篇已行医十年。'}
        job,_=self.generate(result={'entries':[background]}); baseline=self.adopt(job)['memories'][0]['id']
        for claim,quote in [('乙背叛了自己。','乙背叛了自己。'),('已学会御剑。','学会御剑。')]:
            job,_=self.generate(result={'entries':[background,self.entry | {'text':claim,'evidence':quote}]})
            self.assertTrue(job['result']['unresolved']); self.assertRaises(ApiError,self.adopt,job)
            self.assertEqual(self.officer.state(self.wid)['memories'][0]['id'],baseline)

    def test_thread_update_cannot_reference_foreign_or_future_memory(self):
        foreign, _ = self.generate(result={"entries": [self.entry | {"kind": "promise", "status": "open"}]})
        snapshot = self.adopt(foreign)["memories"][0]["id"]
        chapter = self.chapter(1)
        with self.service.db.read() as conn:
            _, values, _, _ = steward.source(conn, self.pid, "chapter", chapter["id"])
        entry = {"kind": "promise", "holder": "author", "state": "known", "text": "已兑现",
                 "source": "content", "evidence": values["content"][:20], "status": "resolved"}
        job, _ = self.generate(kind="chapter", pid=self.pid, cid=chapter["id"], result={"entries": [entry]})
        for ref in (f"{snapshot}:0", "future-snapshot:0"):
            with self.subTest(ref=ref), self.assertRaises(ApiError):
                self.adopt(job, [entry | {"thread_ref": ref}])
        self.assertEqual(self.officer.state(self.pid)["memories"], [])

    def test_invalid_model_output_is_failed_and_logged(self):
        job, _ = self.generate(result={"entries": [self.entry | {"evidence": "编造"}]})
        self.assertEqual(job["status"], "failed")
        self.assertEqual(self.service.v2.logs(node_id="steward")["logs"][0]["status"], "failed")

    def test_memory_source_names_are_explicit_in_prompt(self):
        job, call = self.generate()
        self.assertEqual(job["status"], "completed", job)
        prompt = call.call_args.kwargs["prompt"]
        self.assertIn('["premise","world","characters"]', prompt)
        self.assertIn("人物描述时 source 填 characters", prompt)
        self.assertIn("不是 source", prompt)
        chapter = self.chapter(1)
        with self.service.db.read() as conn:
            _, values, _, _ = steward.source(conn, self.pid, "chapter", chapter["id"])
        job, call = self.generate(kind="chapter", pid=self.pid, cid=chapter["id"],
            result={"entries": [self.entry | {"source": "content", "evidence": values["content"][:20]}]})
        self.assertEqual(job["status"], "completed", job)
        self.assertIn('只能逐字填写 ["content"]', call.call_args.kwargs["prompt"])

    def test_bad_source_is_distinct_from_missing_evidence(self):
        with self.service.db.read() as conn:
            p, values, _, _ = steward.source(conn, self.wid, "initial")
        for field in ("setting:world", "人物ID表.陈照.description", ["world"], "outline"):
            with self.subTest(field=field), self.assertRaises(ApiError) as error:
                steward.validate_result({"entries": [self.entry, self.entry | {"source": field}]},
                                        "initial", p, values)
            self.assertEqual(error.exception.details["reason"], "invalid_source")
            self.assertEqual(error.exception.details["entry_index"], 2)
            self.assertEqual(error.exception.details["allowed_sources"], list(values))
        # 文字即使在世界设定中存在，也不能冒充人物描述的证据。
        with self.assertRaises(ApiError) as error:
            steward.validate_result({"entries": [self.entry | {"source": "characters"}]},
                                    "initial", p, values)
        self.assertEqual(error.exception.details["reason"], "evidence_not_found")

    def test_wrong_source_fails_without_retry_or_adoption_then_corrected_candidate_succeeds(self):
        entries = [self.entry | {"source": "setting:world"},
            {"kind": "knowledge", "holder": "chen", "state": "unknown",
             "text": "陈照不知道山门暗号。", "source": "人物ID表.陈照.description",
             "evidence": "陈照不知道山门的暗号。"}]
        job, call = self.generate(result={"entries": entries})
        self.assertEqual(job["status"], "failed")
        self.assertIn("第 1 条记忆的来源字段无效", job["error"])
        self.assertEqual(call.call_count, 1)
        self.assertEqual(self.officer.state(self.wid)["memories"], [])
        corrected = [entries[0] | {"source": "world"}, entries[1] | {"source": "characters"}]
        job, _ = self.generate(result={"entries": corrected})
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(job["result"]["entries"], [classified_entry(e,"initial") for e in corrected])
        self.assertEqual(self.officer.state(self.wid)["memories"], [])
        self.assertTrue(self.adopt(job)["memories"][0]["valid"])

    def test_replacement_keeps_history_and_changes_fingerprint(self):
        chapter = self.service.create_chapter(self.wid, {})
        with self.service.db.read() as conn:
            before = workflows.input_fingerprint(conn, self.wid, chapter["id"])
        job, _ = self.generate()
        self.adopt(job)
        with self.service.db.read() as conn:
            after = workflows.input_fingerprint(conn, self.wid, chapter["id"])
        self.assertNotEqual(before, after)
        second, _ = self.generate()
        self.adopt(second)
        with self.service.db.read() as conn:
            counts = conn.execute("SELECT COUNT(*), SUM(active) FROM v2_memory_baselines WHERE project_id=?", (self.wid,)).fetchone()
        self.assertEqual(tuple(counts), (2, 1))
        with self.assertRaises(ApiError):
            self.adopt(job)

    def test_chapter_reads_committed_not_draft_and_no_future_leak(self):
        c = self.chapter(1)
        self.service.save_chapter(self.pid, c["id"], {"expected_revision": c["revision"], "title": c["title"], "plan": "", "content": "这是未签收的新草稿，不得提取。", "annotations": ""})
        with self.service.db.read() as conn:
            _, values, number, _ = steward.source(conn, self.pid, "chapter", c["id"])
        self.assertNotIn("未签收的新草稿", values["content"])
        entry = self.entry | {"source": "content", "evidence": values["content"][:30], "text": "从签收正文整理的测试记忆"}
        job, _ = self.generate(kind="chapter", pid=self.pid, cid=c["id"], result={"entries": [entry]})
        self.assertEqual(job["status"], "completed", job)
        self.adopt(job)
        with self.service.db.read() as conn:
            self.assertNotIn(entry["text"], steward.memory_context(conn, self.pid, number))
            self.assertIn(entry["text"], steward.memory_context(conn, self.pid, number+1))

    def test_uncommitted_chapter_cannot_extract(self):
        c = self.service.create_chapter(self.wid, {})
        with self.assertRaises(ApiError):
            self.officer.start({"kind": "chapter", "project_id": self.wid, "chapter_id": c["id"]})

    def test_interrupted_job_is_recovered_without_adoption(self):
        job, _ = self.generate()
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v2_steward_jobs SET status='running' WHERE id=?", (job["id"],))
        recovered = steward.Steward(self.service.db, self.service.v2.providers)
        self.assertEqual(recovered.state(self.wid)["jobs"][0]["status"], "failed")
        self.assertEqual(recovered.state(self.wid)["memories"], [])
        recovered.close()

    def test_topics_work_without_project_and_do_not_create_one(self):
        self.service.v2.update_provider(self.provider["id"], {"name": "本地演示", "mode": "demo", "protocol": "openai-chat", "base_url": ""})
        count = len(self.service.list_projects()["projects"])
        jid = self.officer.start({"kind": "topics", "instruction": "修仙长生"})["job"]["id"]
        job = self.wait(jid, None)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(len(job["result"].get("options", [])), 3, (job, self.service.v2.logs(run_id=jid)["logs"]))
        self.assertEqual(len(self.service.list_projects()["projects"]), count)

    def test_planning_candidate_uses_bot_route_without_saving_project(self):
        project_result = {
            "summary": "核心矛盾围绕寿命交易展开。",
            "settings": {
                "title": "余烬长生",
                "genre": "修仙长生",
                "premise": "凡人药师以记忆换寿命，逐步追查交易代价。",
                "world": "修行者可用记忆抵押换取寿元；遗忘不可逆。",
                "outline": "第一卷发现交易，第二卷追查契约来源，第三卷决定是否摧毁交易。",
                "characters": [
                    {"op": "update", "id": "chen", "description": "谨慎的药师，害怕忘记亡母。"},
                    {"op": "create", "key": "q", "name": "七娘", "description": "守契人，隐瞒交易的最初代价。"},
                ],
            },
        }
        job, call = self.generate(
            kind="planning",
            result=project_result,
        )
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(call.call_args.kwargs["model"], "actual-upstream-id")
        self.assertIn('"title":"记忆测试"', call.call_args.kwargs["prompt"])
        self.assertEqual(job["result"]["settings"]["title"], "余烬长生")
        self.assertEqual(len(job["result"]["settings"]["characters"]), 2)
        chars = job["result"]["settings"]["characters"]
        from novel_studio.v2.scene_memory import register_profiles
        with self.service.db.tx() as conn: original_link=register_profiles(conn,self.wid)[0]['entity_id']
        self.assertEqual(chars[0]["id"], "chen")
        self.assertTrue(chars[1]["id"].startswith("char_"))
        self.assertEqual(self.service.get_project(self.wid)["project"]["title"], "记忆测试")
        with self.assertRaises(ApiError):
            self.service.update_project(self.wid, {"planning_job_id":job["id"], "confirm_new_ids":None})
        edited = [chars[1], chars[0] | {"name":"陈新名"}]
        for _ in range(2):
            self.assertEqual(self.service.update_project(self.wid, {"planning_job_id": job["id"],"characters":edited})["characters"], edited)
        with self.assertRaises(ApiError):
            self.service.update_project(self.wid, {"planning_job_id":job["id"], "characters":chars})
        with self.service.db.tx() as conn:
            links={v['profile_id']:v['entity_id'] for v in register_profiles(conn,self.wid)}
            self.assertEqual(links['chen'],original_link);self.assertNotEqual(links[chars[1]['id']],original_link)

    def test_planning_collision_requires_explicit_stable_target(self):
        fields=dict(title='书',genre='幻想',premise='守诺',world='守约',outline='归还')
        profiles={'characters':[dict(id=i,name='无名',description='不同的往事'+i) for i in ('a','b')]}
        def candidate(ops):return steward.validate_result({'settings':dict(fields,characters=ops)},'planning',profiles,{})
        good=candidate([dict(op='create',key='c',name='无名',description='未见过两人。'),dict(op='update',id='b',description='守门人')])
        self.assertEqual(good['character_changes'][0]['similar'],['a','b']);self.assertEqual(good['settings']['characters'][0],profiles['characters'][0])
        for ops in ([dict(op='update',id='other')],[dict(name='无名')],[dict(op='update',id='b')]*2):
            with self.assertRaises(ApiError):candidate(ops)

    def test_bot_delegates_to_configured_agent_and_records_call(self):
        self.service.v2.put_routes({"routes": {
            "actor": {"provider_id": self.provider["id"], "model": "actor-model"},
        }})
        first = {
            "summary": "初步设定",
            "settings": {
                "title": "余烬长生", "genre": "修仙", "premise": "以记忆换寿命。",
                "world": "遗忘不可逆。", "outline": "追查交易并作出选择。",
                "characters": [{"op": "update", "id": "chen", "description": "谨慎药师。"}],
            },
            "agent_calls": [{"agent": "actor", "task": "检查主角动机是否足以支撑长期连载。"}],
        }
        final = first | {"summary": "演员指出的动机已补足。", "agent_calls": []}
        responses = [
            {"content": json.dumps(first, ensure_ascii=False), "usage": {"total_tokens": 3}},
            {"content": "陈照害怕遗忘亡母，可将药师职责与个人恐惧关联。", "usage": {"total_tokens": 2}},
            {"content": json.dumps(final, ensure_ascii=False), "usage": {"total_tokens": 4}},
        ]
        with mock.patch("novel_studio.v2.upstream.chat_completion", side_effect=responses) as call:
            jid = self.officer.start({"kind": "planning", "project_id": self.wid})["job"]["id"]
            job = self.wait(jid, self.wid)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list], [
            "actual-upstream-id", "actor-model", "actual-upstream-id",
        ])
        self.assertEqual(job["result"]["delegations"][0]["agent"], "actor")
        self.assertEqual(job["result"]["delegations"][0]["output"], responses[1]["content"])
        logs = self.service.v2.logs(run_id=jid)["logs"]
        self.assertEqual({entry["node_id"] for entry in logs}, {"steward", "actor"})
        self.assertTrue(any(entry["node_id"] == "actor" and entry["usage"] == {"total_tokens": 2} for entry in logs))
        self.assertEqual(self.service.get_project(self.wid)["project"]["title"], "记忆测试")

    def test_planning_rejects_missing_world_outline_or_character_descriptions(self):
        settings = {
            "title": "长生书", "genre": "修仙", "premise": "修瓦匠在暮年发现自己不老。",
            "world": "术法消耗灵砂。", "outline": "第一卷发现不老，后续追查代价。",
            "characters": [{"name": "陈照", "description": "谨慎的修瓦匠。"}],
        }
        cases = [settings | {field: value} for field in ("world", "outline") for value in ("", "  ", None)]
        cases += [settings | {"characters": chars} for chars in (
            [{"op":"update","id":"foreign"}], [{"name": "陈照"}], [{"op":"update","id":"chen","description": "  "}],
        )]
        before = self.service.get_project(self.wid)
        for candidate in cases:
            with self.subTest(settings=candidate):
                job, call = self.generate(kind="planning", result={"summary": "声称已补全不等于字段已补全。", "settings": candidate})
                self.assertEqual(job["status"], "failed", job)
                self.assertEqual(job["result"], {})
                self.assertEqual(call.call_count, 1, "Invalid output must not silently trigger another paid call")
        self.assertEqual(self.service.get_project(self.wid), before)

    def test_planning_delegation_and_synthesis_keep_unsaved_context_and_requirements(self):
        self.service.v2.put_routes({"routes": {"actor": {"provider_id": self.provider["id"], "model": "actor-model"}}})
        context = {
            "title": "未保存的书名", "genre": "市井修仙", "premise": "主角靠修瓦谋生。",
            "world": "无神祇，术法消耗灵砂。", "outline": "全书三卷，最后离镇。",
            "characters": [{"id":"chen","name": "陈照", "description": "不可改为医师。"}],
        }
        instruction = "补全三项设定，不改变修瓦职业。"
        first = {"summary": "请演员协助补足角色动机。", "agent_calls": [{"agent": "actor", "task": "补足角色动机。"}]}
        final = {"summary": "完整候选", "settings": context | {"characters":[]}}
        responses = [{"content": json.dumps(first, ensure_ascii=False)}, {"content": "保留修瓦职业，增加惜财与助人的冲突。"}, {"content": json.dumps(final, ensure_ascii=False)}]
        before = self.service.get_project(self.wid)
        with mock.patch("novel_studio.v2.upstream.chat_completion", side_effect=responses) as call:
            jid = self.officer.start({"kind": "planning", "project_id": self.wid, "context": context, "instruction": instruction})["job"]["id"]
            job = self.wait(jid, self.wid)
        self.assertEqual(job["status"], "completed", job)
        delegated = json.loads(call.call_args_list[1].kwargs["prompt"])
        self.assertEqual(delegated["原始作品资料"]["world"], context["world"])
        self.assertEqual(delegated["原始作品资料"]["characters"], context["characters"])
        self.assertIn(instruction, delegated["原始任务与作者要求"])
        final_prompt = call.call_args_list[2].kwargs["prompt"]
        for value in (instruction, context["world"], context["outline"], context["characters"][0]["description"], "settings.world"):
            self.assertIn(value, final_prompt)
        self.assertEqual(job["result"]["settings"]["world"], context["world"])
        self.assertEqual(job["result"]["settings"]["outline"], context["outline"])
        self.assertEqual(self.service.get_project(self.wid), before)
        self.service.update_project(self.wid, {"world":"作者的并发修订"})
        with self.assertRaisesRegex(ApiError, '变化'):
            self.service.update_project(self.wid, {"planning_job_id": jid})

    def test_running_cancel_delete_protection_and_secret_redaction(self):
        entered, release = threading.Event(), threading.Event()
        def response(**kwargs):
            entered.set()
            release.wait(5)
            return {"content": json.dumps({"summary": "private-test-key", "entries": [self.entry]}, ensure_ascii=False)}
        with mock.patch("novel_studio.v2.upstream.chat_completion", side_effect=response):
            jid = self.officer.start({"kind": "initial", "project_id": self.wid})["job"]["id"]
            self.assertTrue(entered.wait(3))
            try:
                with self.assertRaises(ApiError):
                    bookshelf.delete(self.service.db, self.wid, {"confirm": True, "title": self.work["title"]})
                with self.assertRaises(ApiError):
                    self.service.v2.delete_provider(self.provider["id"], {"confirm": True})
                self.officer.cancel(jid)
            finally:
                release.set()
            job = self.wait(jid, self.wid)
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(self.officer.state(self.wid)["memories"], [])
        self.assertNotIn("private-test-key", json.dumps(self.service.v2.logs(node_id="steward")))


class BookshelfHttpTests(HttpTestCase):
    def test_delete_restore_preserves_everything_and_hides_from_old_api(self):
        before = self.service.get_project(self.pid)
        cid = before["chapters"][0]["id"]
        status, _, _ = self.json_request("DELETE", f"/api/v2/projects/{self.pid}", {"confirm": True, "title": before["project"]["title"]})
        self.assertEqual(status, 200)
        self.assertNotIn(self.pid, [p["id"] for p in self.service.bootstrap()["projects"]])
        self.assertEqual(self.json_request("GET", f"/api/projects/{self.pid}")[0], 404)
        self.assertEqual(self.json_request("GET", f"/api/projects/{self.pid}/chapters/{cid}")[0], 404)
        self.assertEqual(self.json_request("GET", f"/api/v2/projects/{self.pid}/chapters/{cid}/workflow")[0], 404)
        self.assertEqual(len(self.json_request("GET", "/api/v2/bookshelf/trash")[2]["projects"]), 1)
        self.assertEqual(self.json_request("POST", f"/api/v2/projects/{self.pid}/restore", {})[0], 200)
        self.assertEqual(self.service.get_project(self.pid), before)

    def test_delete_requires_confirmation_and_current_title(self):
        path = f"/api/v2/projects/{self.pid}"
        self.assertEqual(self.json_request("DELETE", path, {})[0], 422)
        self.assertEqual(self.json_request("DELETE", path, {"confirm": True, "title": "旧名称"})[0], 409)
        self.assertTrue(self.service.get_project(self.pid))

    def test_steward_endpoints_and_log_filter(self):
        provider = self.service.v2.create_provider({"name": "demo", "mode": "demo"})["provider"]
        self.service.v2.put_routes({"routes": {"steward": {"provider_id": provider["id"], "model": "demo-local"}}})
        status, _, data = self.json_request("POST", "/api/v2/steward/jobs", {"kind": "topics"})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.json_request("GET", "/api/v2/steward")[0], 200)
        self.assertEqual(self.json_request("GET", "/api/v2/logs?node_id=steward")[0], 200)
