"""v0.3 Agent 记忆存储与规则管理的隔离测试。"""

from __future__ import annotations

import unittest
import sqlite3
from unittest import mock

from tests.helpers import DemoTestCase
from novel_studio.errors import ApiError
from novel_studio.v2 import agent_memory, store
from tests.helpers import prepare_memory


class AgentMemoryTests(DemoTestCase):
    def setUp(self):
        super().setUp()
        self.project_payload = self.project

    def published_log_note(self):
        session = agent_memory.MemorySession(self.service.db, self.pid, 'retention', 'bot')
        prepare_memory(session)
        note = session.execute('memory.write', {'title':'日志笔记', 'content':'钟楼有暗门。', 'request_id':'retention'})
        with self.service.db.tx() as conn:
            conn.execute("INSERT INTO v3_bot_tasks(id,project_id,instruction,mode,status,max_calls,created_at,updated_at) "
                         "VALUES('retention',?,'受控回归','demo','completed',4,'2020','2020')", (self.pid,))
            log = store.insert_log(conn, project_id=self.pid, run_id='retention', node_id='steward',
                                   output='合法交付', created_at='2020')
            agent_memory.bind_sessions(conn, [session], log, '合法交付')
        return log, note['id']

    def test_pruned_log_keeps_note_and_read_evidence_valid_but_invalidates_on_parent_change(self):
        log, mid = self.published_log_note()
        reader = agent_memory.MemorySession(self.service.db, self.pid, 'dependent', 'scene')
        reader.execute('memory.read', {'ids':[mid]})
        with self.service.db.tx() as conn:
            # 精确越过2000阈值：有笔记来源和普通旧日志都从滚动日志中清除。
            old = store.insert_log(conn, project_id=self.pid, output='无人引用', created_at='2021')
            for _ in range(1998):
                store.insert_log(conn, project_id=self.pid, created_at='2022')
            self.assertIsNotNone(conn.execute('SELECT id FROM v2_logs WHERE id=?',(log,)).fetchone())
            store.insert_log(conn, project_id=self.pid, created_at='2023')
            store.insert_log(conn, project_id=self.pid, created_at='2023')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v2_logs').fetchone()[0],2000)
            self.assertIsNone(conn.execute('SELECT id FROM v2_logs WHERE id=?',(log,)).fetchone())
            self.assertIsNone(conn.execute('SELECT id FROM v2_logs WHERE id=?',(old,)).fetchone())
            row=conn.execute('SELECT * FROM v3_agent_memory WHERE id=?',(mid,)).fetchone()
            self.assertTrue(agent_memory._valid(conn,row))
            self.assertTrue(agent_memory.records_current(conn,self.pid,reader.external_reads.values()))
            receipt=store.loads(conn.execute('SELECT evidence FROM v3_agent_memory_dependencies WHERE source_id=?',(log,)).fetchone()[0],{})
            self.assertNotIn('output',receipt['archived_log'])
        fresh=agent_memory.MemorySession(self.service.db,self.pid,'after-prune','scene')
        found=fresh.execute('memory.search',{'scope':'history','query':'钟楼有暗门'})
        self.assertIn(mid,[r['id'] for r in found['items']])
        with self.service.db.tx() as conn:
            conn.execute("UPDATE v3_bot_tasks SET status='cancelled' WHERE id='retention'")
            self.assertFalse(agent_memory._valid(conn,row))
            self.assertFalse(agent_memory.records_current(conn,self.pid,reader.external_reads.values()))

    def test_archived_log_does_not_bypass_hash_or_source_basis(self):
        log, mid = self.published_log_note()
        with self.service.db.tx() as conn:
            for _ in range(2000):
                store.insert_log(conn,project_id=self.pid,created_at='2024')
            row=dict(conn.execute('SELECT * FROM v3_agent_memory WHERE id=?',(mid,)).fetchone())
            self.assertTrue(agent_memory._valid(conn,row))
            self.assertFalse(agent_memory._valid(conn,row|{'source_hash':'wrong'}))
            conn.execute("UPDATE projects SET world=world||'新设定' WHERE id=?",(self.pid,))
            self.assertFalse(agent_memory._valid(conn,row))

    def test_running_log_capacity_is_bounded_and_completed_logs_make_room(self):
        with self.service.db.tx() as conn:
            logs=[store.insert_log(conn,project_id=self.pid,status='running') for _ in range(2000)]
            with self.assertRaises(ApiError) as error:
                store.insert_log(conn,project_id=self.pid,status='running')
            self.assertEqual(error.exception.code,'LOG_CAPACITY')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v2_logs').fetchone()[0],2000)
            store.update_log(conn,logs[0],status='completed')
            store.insert_log(conn,project_id=self.pid,status='running')
            self.assertIsNone(conn.execute('SELECT id FROM v2_logs WHERE id=?',(logs[0],)).fetchone())
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v2_logs').fetchone()[0],2000)

    def test_records_reused_after_audit_but_own_write_and_same_connection_change_invalidate(self):
        s=agent_memory.MemorySession(self.service.db,self.pid,'cache','scene')
        with mock.patch.object(s,'_load_records',wraps=s._load_records) as load:
            s.execute('memory.search',{'scope':'history','query':'第一章'})
            s.execute('memory.search',{'scope':'history','query':'第一章'})
            self.assertEqual(load.call_count,1)
            note=s.execute('memory.write',{'title':'缓存边界','content':'独特缓存内容','request_id':'cache'})
            found=s.execute('memory.search',{'scope':'history','query':'独特缓存内容'})
            self.assertIn(note['id'],[r['id'] for r in found['items']])
            self.assertEqual(load.call_count,2)
            with self.service.db.tx() as conn:
                conn.execute("UPDATE v3_agent_memory SET status='retired' WHERE id=?",(note['id'],))
            found=s.execute('memory.search',{'scope':'history','query':'独特缓存内容'})
            self.assertEqual(found['items'],[])
            self.assertEqual(load.call_count,3)

    def test_records_other_connection_commit_and_result_mutation_cannot_serve_stale_content(self):
        s=agent_memory.MemorySession(self.service.db,self.pid,'cache-foreign','scene')
        note=s.execute('memory.write',{'title':'外部','content':'原始内容','request_id':'cache-foreign'})
        with self.service.db.read() as conn:
            rows=s.records(conn)
            next(r for r in rows if r['id']==note['id'])['content']='污染缓存'
            self.assertEqual(next(r for r in s.records(conn) if r['id']==note['id'])['content'],'原始内容')
        with sqlite3.connect(self.service.db.path) as other:
            other.execute("UPDATE v3_agent_memory SET content='连接外修改',revision=revision+1 WHERE id=?",(note['id'],))
        result=s.execute('memory.search',{'scope':'history','query':'连接外修改'})
        self.assertEqual(result['items'][0]['id'],note['id'])
        with self.service.db.tx() as conn:
            conn.execute("UPDATE chapters SET needs_review=1 WHERE project_id=? AND committed_revision IS NOT NULL",(self.pid,))
            conn.execute("UPDATE projects SET world=world||'来源变化' WHERE id=?",(self.pid,))
        with self.assertRaises(ApiError) as error:
            s.execute('memory.search',{'scope':'history','query':'连接外修改'})
        self.assertEqual(error.exception.code,'MEMORY_CHANGED')

    def test_records_loaded_in_rolled_back_transaction_are_not_cached(self):
        s=agent_memory.MemorySession(self.service.db,self.pid,'cache-rollback','scene')
        note=s.execute('memory.write',{'title':'回滚','content':'已提交内容','request_id':'rollback'})
        with self.assertRaisesRegex(RuntimeError,'rollback'):
            with self.service.db.tx() as conn:
                conn.execute("UPDATE v3_agent_memory SET content='未提交内容' WHERE id=?",(note['id'],))
                self.assertIn('未提交内容',[r['content'] for r in s.records(conn)])
                raise RuntimeError('rollback')
        with self.service.db.read() as conn:
            self.assertEqual(next(r for r in s.records(conn) if r['id']==note['id'])['content'],'已提交内容')

    def test_schema_is_additive_and_state_starts_empty(self):
        state = self.service.v2.agent_memory(self.pid)
        self.assertTrue(state["enabled"])
        self.assertEqual(state["entries"], [])
        self.assertEqual(state["events"], [])
        with self.service.db.read() as conn:
            self.assertTrue(conn.execute("SELECT 1 FROM v3_agent_memory WHERE project_id=?", (self.pid,)).fetchone() is None)
            from novel_studio.v2.schema import SCHEMA_VERSION
            self.assertEqual(self.service.db.meta_get("v2_schema_version"), SCHEMA_VERSION)

    def test_rule_lifecycle_revision_and_authoring_conflict_guard(self):
        state = self.service.v2.save_memory_rule(self.pid, {"title": "灵脉", "content": "灵脉枯竭后不会自行恢复。", "triggers": ["灵脉"]})
        rule = state["entries"][0]
        self.assertEqual(rule["kind"], "rule")
        self.assertTrue(rule["valid"])
        updated = self.service.v2.save_memory_rule(self.pid, {"id": rule["id"], "expected_revision": 1, "title": "灵脉", "content": "耗尽后不可恢复。", "status": "retired"})
        self.assertEqual(updated["entries"][0]["revision"], 2)
        with self.assertRaises(ApiError) as error:
            self.service.v2.save_memory_rule(self.pid, {"id": rule["id"], "expected_revision": 1, "title": "灵脉", "content": "冲突写入"})
        self.assertEqual(error.exception.code, "STALE_MEMORY")

    def test_memory_search_requires_query_and_only_real_tool_execution_counts(self):
        session = agent_memory.MemorySession(self.service.db, self.pid, "task-a", "scene", task_text="古剑")
        empty = session.execute("memory.search", {"scope": "history", "query": "不存在的字词"})
        self.assertEqual(empty["coverage"], "insufficient")
        self.assertIn("history", session.missing())
        hit = session.execute("memory.search", {"scope": "history", "query": "第一章"})
        self.assertEqual(hit["coverage"], "insufficient")
        self.assertIn("history", session.missing())
        with self.service.db.read() as conn:
            event = conn.execute("SELECT tool,arguments,result FROM v3_agent_memory_events WHERE project_id=? AND task_id=?", (self.pid, "task-a")).fetchone()
        self.assertEqual(event["tool"], "memory.search")

    def test_rule_must_be_read_in_full_and_unknown_scope_rejected(self):
        self.service.v2.save_memory_rule(self.pid, {"title": "规则", "content": "绝不可复活。", "triggers": []})
        session = agent_memory.MemorySession(self.service.db, self.pid, "task-b", "scene")
        catalog = session.execute("memory.rules", {})
        self.assertEqual(catalog["coverage"], "catalog")
        self.assertIn("rules", session.missing())
        rule_id = catalog["required_ids"][0]
        session.execute("memory.read", {"ids": [rule_id], "limit": 100})
        self.assertNotIn("rules", session.missing())
        rejected=session.execute("memory.search", {"scope": "all", "query": ""})
        self.assertIn('error',rejected)
        self.assertNotIn('items',rejected)

    def character_project(self, count=7, description='只知道自己的暗号。'):
        return self.service.create_project({'title':'人物分页', 'premise':'雨夜借宿。', 'characters':[
            {'id':f'person-{i}','name':f'人物{i}','description':description} for i in range(count)]})['id']

    def test_character_pages_require_every_record_and_search_is_only_navigation(self):
        pid = self.character_project(description='知'*1800)
        s = agent_memory.MemorySession(self.service.db,pid,'pages','scene')
        s.execute('memory.search',{'scope':'characters','query':'人物'})
        self.assertIn('characters',s.missing())
        tail = s.execute('memory.character_state',{'offset':5})
        self.assertIsNone(tail['next_offset'])
        self.assertIn('characters',s.missing())
        s.execute('memory.character_state',{'holder':'person-0'})
        self.assertIn('characters',s.missing())
        s.execute('memory.character_state',{'offset':100})
        self.assertIn('characters',s.missing())
        first = s.execute('memory.character_state',{})
        self.assertEqual(first['next_offset'],6)
        self.assertNotIn('characters',s.missing())
        # 只读首页的独立会话不能借用前一会话回执。
        fresh = agent_memory.MemorySession(self.service.db,pid,'pages','scene')
        fresh.execute('memory.character_state',{})
        self.assertIn('characters',fresh.missing())
        fresh.execute('memory.character_state',{'offset':5})
        self.assertNotIn('characters',fresh.missing())

    def test_invalid_character_holder_returns_correction_without_read_coverage(self):
        pid = self.character_project(count=2)
        foreign = self.service.create_project({'title':'其他作品', 'characters':[
            {'id':'foreign-id','name':'外部角色','description':'不可泄露的外部设定'}]})['id']
        self.assertNotEqual(pid, foreign)
        for holder in ('人物0', 'character:person-0', 'foreign-id', 'missing', '', None, False, [], {}):
            with self.subTest(holder=holder):
                s = agent_memory.MemorySession(self.service.db,pid,'bad-holder','bot')
                result = s.execute('memory.character_state',{'holder':holder})
                self.assertEqual(result['error']['code'], 'MEMORY_HOLDER_NOT_FOUND')
                self.assertEqual(result['coverage'], 'insufficient')
                self.assertEqual(result['items'], [])
                self.assertIn('memory.character_state', result['next'])
                self.assertNotIn('不可泄露的外部设定', str(result))
                self.assertNotIn('characters', s.covered)
                self.assertNotIn('characters', s.empty_scopes)
                self.assertEqual(s.character_reads, set())
                self.assertEqual(s.read_progress, {})
                self.assertEqual(s.audit()['tool_events'], 0)
                self.assertEqual(s.audit()['tool_errors'], 1)
                self.assertEqual(s.audit()['tool_attempts'], 1)
                with self.service.db.read() as conn:
                    row = conn.execute('SELECT arguments,result FROM v3_agent_memory_events WHERE session_id=?',
                                       (s.sid,)).fetchone()
                self.assertEqual(store.loads(row['arguments'],{}), {'holder':holder})
                self.assertEqual(store.loads(row['result'],{}), result)
                corrected = s.execute('memory.character_state',{'holder':'person-0'})
                self.assertEqual({r['holder'] for r in corrected['items']}, {'person-0'})
                self.assertIn('characters', s.missing())
                s.execute('memory.character_state',{})
                self.assertNotIn('characters', s.missing())
                self.assertEqual(s.audit()['tool_events'], 2)
                self.assertEqual(s.audit()['tool_errors'], 1)

    def test_invalid_holder_does_not_fake_empty_dataset_or_expose_reader_catalog(self):
        pid = self.service.create_project({'title':'空人物'})['id']
        s = agent_memory.MemorySession(self.service.db,pid,'empty-holder','bot')
        result = s.execute('memory.character_state',{'holder':'invented'})
        self.assertEqual(result['coverage'], 'insufficient')
        self.assertIn('characters',s.missing())
        self.assertEqual(s.execute('memory.character_state',{})['coverage'], 'empty')
        self.assertNotIn('characters',s.missing())
        private_pid = self.character_project(count=1,description='作者后台秘密')
        reader = agent_memory.MemorySession(self.service.db,private_pid,'reader-holder','reader',
                                            public_records=[])
        self.assertNotIn('character_lookup',reader.catalog())
        error = reader.execute('memory.character_state',{'holder':'person-0'})
        self.assertEqual(error['items'], [])
        self.assertIn('error', error)
        self.assertNotIn('作者后台秘密',str(error))
        self.assertNotIn('人物0',str(error))

    def test_holder_error_keeps_authority_version_checks_and_argument_redaction(self):
        pid = self.character_project(count=1)
        s = agent_memory.MemorySession(self.service.db,pid,'holder-guards','bot',
                                        redact=lambda text:text.replace('fixture-secret','[REDACTED]'))
        s.execute('memory.character_state',{'holder':'fixture-secret'})
        with self.service.db.read() as conn:
            row = conn.execute('SELECT arguments,result FROM v3_agent_memory_events WHERE session_id=?',(s.sid,)).fetchone()
        self.assertNotIn('fixture-secret',str(tuple(row)))
        rejected=s.execute('memory.character_state',{'holder':'missing','project_id':self.pid})
        self.assertEqual(rejected['error']['code'],'MEMORY_TOOL_ARGUMENT_ERROR')
        self.assertNotIn('items',rejected)
        self.service.v2.save_memory_rule(pid,{'title':'新规则','content':'不得揭示后台秘密。'})
        with self.assertRaises(ApiError) as caught:
            s.execute('memory.character_state',{'holder':'missing'})
        self.assertEqual(caught.exception.code,'MEMORY_CHANGED')
        self.assertEqual(s.audit()['tool_attempts'],2)

    def test_truncated_character_requires_contiguous_full_read(self):
        pid = self.character_project(count=1,description='长资料。'*500)
        s = agent_memory.MemorySession(self.service.db,pid,'long-person','voice')
        item = s.execute('memory.character_state',{})['items'][0]
        self.assertTrue(item['truncated'])
        self.assertEqual(item['next_offset'],2000)
        self.assertIn('characters',s.missing())
        s.execute('memory.read',{'ids':[item['id']],'offset':2010,'limit':8000})
        self.assertIn('characters',s.missing())
        s.execute('memory.read',{'ids':[item['id']],'offset':item['next_offset'],'limit':8000})
        self.assertNotIn('characters',s.missing())

    def test_audit_counts_all_committed_tools_and_isolates_sessions(self):
        s = agent_memory.MemorySession(self.service.db,self.pid,'counts','scene')
        s.execute('memory.rules',{})
        s.execute('memory.search',{'scope':'history','query':'不存在的字词'})
        s.execute('memory.write',{'title':'札记','content':'门仍关着。','request_id':'one'})
        self.assertIn('error',s.execute('memory.search',{'scope':'history','query':'  '}))
        other = agent_memory.MemorySession(self.service.db,self.pid,'counts','scene')
        other.execute('memory.rules',{})
        self.assertEqual(s.audit()['tool_events'],3)
        self.assertEqual(s.audit()['tool_errors'],1)
        self.assertEqual(other.audit()['tool_events'],1)
        with self.service.db.read() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM v3_agent_memory_events WHERE session_id=?',(s.sid,)).fetchone()[0],4)

    def test_empty_dataset_is_distinct_from_keyword_miss(self):
        pid = self.service.create_project({'title':'空记忆'})['id']
        s = agent_memory.MemorySession(self.service.db,pid,'empty','scene')
        self.assertEqual(s.execute('memory.rules',{})['coverage'],'empty')
        self.assertEqual(s.execute('memory.search',{'scope':'history','query':'旧事'})['coverage'],'empty')
        self.assertEqual(s.execute('memory.character_state',{})['coverage'],'empty')
        self.assertEqual(s.missing(),[])
        self.assertEqual(s.audit()['empty_scopes'],['characters','history','rules'])
        populated = self.character_project(count=1)
        t = agent_memory.MemorySession(self.service.db,populated,'miss','scene')
        self.assertEqual(t.execute('memory.search',{'scope':'history','query':'无此字词'})['coverage'],'empty')
        self.assertNotIn('history',t.missing())
        t.execute('memory.write',{'title':'历史笔记','content':'有实际工作记录','request_id':'history'})
        t.covered.discard('history')
        self.assertEqual(t.execute('memory.search',{'scope':'history','query':'无此字词'})['coverage'],'insufficient')
        self.assertIn('history',t.missing())

    def test_events_and_work_memory_are_isolated_by_task_and_role(self):
        first = agent_memory.MemorySession(self.service.db, self.pid, "task-c", "scene")
        written = first.execute("memory.write", {"title": "观察", "content": "门闩仍在。", "request_id": "one"})
        self.assertEqual(written["status"], "staged")
        same_role = agent_memory.MemorySession(self.service.db, self.pid, "task-c", "scene")
        with self.service.db.read() as conn:
            self.assertIn(written["id"], [row["id"] for row in same_role.records(conn)])
        other_role = agent_memory.MemorySession(self.service.db, self.pid, "task-c", "voice")
        with self.service.db.read() as conn:
            self.assertNotIn(written["id"], [row["id"] for row in other_role.records(conn)])


if __name__ == "__main__":
    unittest.main()
