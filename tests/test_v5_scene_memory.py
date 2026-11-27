"""T2a 合成夹具；只在 helpers 创建的隔离目录打开 SQLite。"""
import sqlite3
import unittest
from unittest.mock import patch

from novel_studio.db import Database
from novel_studio.util import canonical_json, sha256_text
from novel_studio.v2 import schema, scene_memory as sm
from tests.helpers import make_temp_dir, remove_tree


class SceneMemoryTests(unittest.TestCase):
    def setUp(self):
        directory = make_temp_dir()
        self.addCleanup(remove_tree, directory)
        self.db = Database(directory / 'isolated.db')
        self.addCleanup(self.db.close)

    def project(self, c, pid='p'):
        profiles = [{'id': i, 'name': '同名', 'description': '合成资料'} for i in ('a','b')]
        c.execute('INSERT INTO projects(id,title,created_at,updated_at,characters) VALUES(?,?,\'t\',\'t\',?)',
                  (pid,pid,canonical_json(profiles)))

    def chapter(self, c, text, cid='c', number=1):
        c.execute("""INSERT INTO chapters(id,project_id,number,content,revision,draft_hash,committed_revision,updated_at)
                  VALUES(?,'p',?,'未签草稿',4,'draft',1,'t')""", (cid,number))
        c.execute("""INSERT INTO chapter_versions(id,project_id,chapter_id,number,revision,title,plan,content,
                  annotations,content_hash,extraction,world_revision,commit_id,created_at)
                  VALUES(?,'p',?,?,1,'','',?,'',?,'complete',0,'commit','t')""", (cid+'v',cid,number,text,sha256_text(text)))

    def setup18(self):
        schema.ensure_schema(self.db)
        with self.db.tx() as c:
            self.project(c)

    def create17(self):
        # 在第一次 18 DDL 前停下；先由真实的历史迁移生成旧结构。
        with patch.object(sm,'migrate_schema18'):
            schema.ensure_schema(self.db)
        self.db.meta_set('v2_schema_version','17')
        with self.db.tx() as c:
            self.project(c)
            self.chapter(c,'合成证据')
            for i in range(55):
                c.execute("""INSERT INTO v4_memory_records(id,project_id,branch,kind,source_kind,source_fingerprint,
                    narrative_chapter,confirmation_status,extraction_version,payload,legacy_baseline_id,legacy_entry_index,created_at)
                    VALUES(?,'p','formal','event','legacy','fp',1,'confirmed','legacy','{}','baseline',?,'t')""",(str(i),i))
                c.execute("INSERT INTO v4_memory_legacy_map VALUES('baseline',?,'p',?,NULL,'{}','fp')",(i,str(i)))

    def snapshot(self):
        with self.db.read() as c:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {t: sorted(map(tuple,c.execute(f'SELECT * FROM "{t}"')),key=repr) for t in tables}

    def test_empty_and_additive_idempotent_upgrade(self):
        self.create17()
        before = self.snapshot()
        self.assertEqual(len(before['v4_memory_records']),55)
        self.assertEqual(len(before['v4_memory_legacy_map']),55)
        schema.ensure_schema(self.db)
        after = self.snapshot()
        before['meta'] = sorted(dict(before['meta'],v2_schema_version='18').items(),key=repr)
        self.assertEqual({k:after[k] for k in before},before)
        self.assertEqual({k:after[k] for k in after.keys()-before.keys()},
                         {k:[] for k in ('v4_profile_links','v4_scene_cards','v4_scene_presence','v4_plan_views',
                                         'v4_perception_spans','v4_plan_epochs','v4_presence_decisions','v4_propositions',
                                         'v4_truth_history','v4_extract_grants','v4_extract_reservations',
                                         'v4_extract_dispatch','v4_extract_attempts','v4_change_items','v4_card_decisions')})
        schema.ensure_schema(self.db)
        with self.db.tx() as c:
            sm.migrate_schema18(c)
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(),[])
        self.assertEqual(self.snapshot(),after)

    def test_empty_database(self):
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'18')
        self.assertEqual(self.snapshot()['v4_scene_cards'],[])

    def test_partial_ddl_rolls_back(self):
        self.create17()
        before = self.snapshot()
        with self.db.read() as c:
            catalog = list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name')))
        with patch.object(sm,'DDL',(*sm.DDL[:4],'INVALID DDL',*sm.DDL[4:])), self.assertRaises(sqlite3.OperationalError):
            schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'17')
        self.assertEqual(self.snapshot(),before)
        with self.db.read() as c:
            self.assertEqual(list(map(tuple,c.execute('SELECT * FROM sqlite_master ORDER BY name'))),catalog)
        schema.ensure_schema(self.db)
        self.assertEqual(self.db.meta_get('v2_schema_version'),'18')

    def test_scene_ranges_and_no_model_part_boundaries(self):
        self.setup18()
        text = '第一场\n甲𠮷。\n\n乙。\n***\n中。\n# 三\n末。'
        with self.db.tx() as c:
            for n,(body,basis,bounds) in enumerate([
                    (text,'显式场标',[0,text.index('中'),text.index('#'),len(text)]),
                    ('段。\n\n'+'长。'*4200,'边界待核',[0,8404]), ('# 一\n独。','显式场标',[0,6])],1):
                cid = str(n)
                self.chapter(c,body,cid,n)
                cards = sm.build_scene_cards(c,'p',cid)
                self.assertEqual(cards,sm.build_scene_cards(c,'p',cid))
                self.assertEqual([(r['scene_no'],r['start'],r['end']) for r in cards],
                                 [(i+1,a,b) for i,(a,b) in enumerate(zip(bounds,bounds[1:]))])
                self.assertTrue(all((r['boundary_basis'],r['source_revision'],r['content_hash']) ==
                                    (basis,1,sha256_text(body)) for r in cards))

    def test_identity_by_profile_id_and_revision(self):
        self.setup18()
        with self.db.tx() as c:
            links = sm.register_profiles(c,'p')
            self.assertEqual(links,sm.register_profiles(c,'p'))
            self.assertNotEqual(links[0]['entity_id'],links[1]['entity_id'])
            c.execute("UPDATE projects SET characters=json_set(characters,'$[0].description','修订') WHERE id='p'")
            updated = sm.register_profiles(c,'p')
            self.assertEqual(updated[1],links[1])
            self.assertEqual((updated[0]['entity_id'],updated[0]['revision']), (links[0]['entity_id'],2))
            self.assertNotEqual(updated[0]['profile_fingerprint'],links[0]['profile_fingerprint'])
            self.assertEqual(c.execute('SELECT count(*) FROM v4_memory_entities').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT count(*) FROM v4_memory_records').fetchone()[0],0)

    def test_presence_validation_and_reentry(self):
        self.setup18()
        with self.db.tx() as c:
            self.chapter(c,'甲来。离。甲返。\n---\n信。')
            self.project(c,'q')
            eid = sm.register_profiles(c,'p')[0]['entity_id']
            foreign = sm.register_profiles(c,'q')[0]['entity_id']
            scene = sm.build_scene_cards(c,'p','c')[0]['scene_id']
            args = dict(from_char=0,to_char=2,evidence='甲来',mode='onsite',channels=['visible'],entity_id=eid)
            for change in [dict(to_char=14),dict(entity_id=foreign),dict(evidence=''),dict(evidence='甲'),
                           dict(evidence='离'),dict(mode='overheard'),dict(candidate_ref='待定')]:
                with self.subTest(change=change),self.assertRaises(ValueError):
                    sm.write_presence(c,'p',scene,**(args|change))
            sm.write_presence(c,'p',scene,**args)
            sm.write_presence(c,'p',scene,**(args|dict(from_char=5,to_char=7,evidence='甲返')))
            sm.write_presence(c,'p',scene,**(args|dict(from_char=3,to_char=4,evidence='离',entity_id=None,candidate_ref='待定')))
            rows = sm.read_presence(c,'p',scene)
            self.assertEqual([(r['entity_id'],r['anchor_start'],r['anchor_end']) for r in rows],[(eid,0,2),(None,3,4),(eid,5,7)])
            self.assertEqual((rows[1]['candidate_ref'],rows[1]['certainty']),('待定','candidate'))
            self.assertEqual(sm.read_presence(c,'q',scene),[])

    def test_read_validates_prefix_revision_and_content(self):
        self.setup18()
        with self.db.tx() as c:
            self.chapter(c,'前。','first')
            self.chapter(c,'后。','c',2)
            sid = sm.build_scene_cards(c,'p','c')[0]['scene_id']
            sm.write_presence(c,'p',sid,from_char=0,to_char=2,mode='remote',channels=['remote'],evidence='后。',candidate_ref='谁')
            for sql in ["UPDATE chapters SET needs_review=1 WHERE id='first'", "UPDATE chapters SET needs_review=1 WHERE id='c'",
                        "UPDATE chapter_versions SET content='不同' WHERE chapter_id='c'",
                        "UPDATE chapters SET committed_revision=2 WHERE id='c'"]:
                c.execute('SAVEPOINT change_source')
                c.execute(sql)
                self.assertEqual(sm.read_scene_cards(c,'p','c'),[])
                self.assertEqual(sm.read_presence(c,'p',sid),[])
                c.execute('ROLLBACK TO change_source')
                c.execute('RELEASE change_source')
                self.assertEqual(len(sm.read_presence(c,'p',sid)),1)
            c.execute("UPDATE chapters SET committed_revision=2 WHERE id='c'")
            c.execute("""INSERT INTO chapter_versions(id,project_id,chapter_id,number,revision,title,plan,content,
                      annotations,content_hash,extraction,world_revision,commit_id,created_at)
                      SELECT 'v2',project_id,chapter_id,number,2,title,plan,content,
                      annotations,content_hash,extraction,world_revision,commit_id,created_at FROM chapter_versions WHERE chapter_id='c'""")
            self.assertEqual(sm.read_scene_cards(c,'p','c'),[])
            self.assertNotEqual(sm.build_scene_cards(c,'p','c')[0]['scene_id'],sid)
            self.assertEqual(sm.read_presence(c,'p',sid),[])

    def test_plan_resolution_and_conflicts(self):
        self.setup18()
        with self.db.tx() as c:
            self.chapter(c,'章。')
            a,b = [r['entity_id'] for r in sm.register_profiles(c,'p')]
            resolve = lambda n: sm.resolve_plan_view(c,'p','c',4,n)
            write = lambda n,h,cast: sm.write_plan_view(c,'p','c',4,n,h,cast)
            self.assertEqual(resolve(1)['status'],'author')
            for plan in ['记忆视角ID：','记忆视角ID：不存在',f'记忆视角ID：{a}\n记忆视角ID:{a}',f'记忆视角ID：{a}\n记忆视角ID:{b}']:
                c.execute('UPDATE chapters SET plan=?',(plan,))
                self.assertEqual(resolve(1)['status'],'conflict')
            c.execute('UPDATE chapters SET plan=?',(f'记忆视角ID：{a}',))
            self.assertEqual((resolve(1)['source'],resolve(1)['holder_id']),('legacy',a))
            self.assertEqual(write(0,b,[a,b])['status'],'ok')
            self.assertEqual(write(1,a,[a])['status'],'ok')
            self.assertEqual(write(1,b,[])['reason'],'same_layer')
            self.assertEqual(write(2,'无效',[])['status'],'conflict')
            self.assertEqual(write(2,b,['无效'])['status'],'conflict')
            self.assertEqual((resolve(1)['source'],resolve(1)['holder_id']),('scene',a))
            self.assertEqual((resolve(2)['source'],resolve(2)['cast_ids']),('chapter',[a,b]))
            c.execute("UPDATE v4_plan_views SET cast_ids='[\"无效\"]' WHERE scene_no=1")
            self.assertEqual(resolve(1)['status'],'conflict')
            c.execute("UPDATE chapters SET plan='',revision=5")
            self.assertEqual(resolve(1)['reason'],'plan_revision')
            self.assertEqual(sm.resolve_plan_view(c,'p','c',5,1)['reason'],'lost_binding')
