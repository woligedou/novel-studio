from unittest.mock import patch

from novel_studio.errors import ApiError
from novel_studio.v2 import creation_context, story_sandbox as sandbox
from tests.helpers import DemoTestCase


class SandboxTests(DemoTestCase):
    seed_demo = False

    def setUp(self):
        super().setUp()
        self.pid = self.service.create_project({'title':'渡口验收','world':'不应送给人物的作者秘密',
            'characters':[{'id':'a','name':'甲','description':'旅人'},{'id':'b','name':'乙','description':'守门人'}]})['id']
        self.cid = self.service.create_chapter(self.pid, {'title':'渡口'})['id']
        p = self.service.v2.create_provider({'name':'试演','mode':'remote','base_url':'http://127.0.0.1:1','api_key':'fixture'})['provider']
        self.service.v2.put_routes({'routes':{'actor':{'provider_id':p['id'],'model':'fixture'}}})

    def test_scoped_branch_replay_fork_and_explicit_adoption(self):
        db = self.service.db
        with db.tx() as c:
            b = sandbox.create(c,self.pid,{'title':'渡口相遇','chapter_id':self.cid,'cast':['a','b']})
            formal = c.execute('SELECT COUNT(*) FROM v4_memory_records').fetchone()[0]
        def change(branch, **kw):
            return sandbox.change(self.service.v2,self.pid,branch['id'],{'expected_revision':branch['revision'], **kw})
        first = change(b,action='inject',request_id='one',actor='a',text='旅人放下铜铃。')
        with patch('novel_studio.v2.upstream.chat_completion',return_value={'content':'乙走近铜铃。','usage':{'total_tokens':5}}) as model:
            second = change(first,action='simulate',request_id='two',actor='b')
            self.assertEqual(second, change(first,action='simulate',request_id='two',actor='b'))
            self.assertEqual(model.call_count,1)
            self.assertNotIn('作者秘密',model.call_args.kwargs['prompt'])
            self.assertIn('旅人放下铜铃',model.call_args.kwargs['prompt'])
        with db.tx() as c:
            fork = sandbox.create(c,self.pid,{'title':'另一个渡口','parent_id':b['id'],'fork_at':1})
            self.assertEqual(len(fork['events']),1)
            self.assertFalse(sandbox.adopted(c,self.pid))
        with self.assertRaises(ApiError): change(first,action='adopt',request_id='stale')
        final = change(second,action='adopt',request_id='adopt')
        self.assertTrue(final['adopted'])
        with db.read() as c:
            context = creation_context.planning_context(c,self.pid,{'plans':[]})
            self.assertEqual(context['author_adopted_scenario_proposals'][0]['proposed_events'],['旅人放下铜铃。','乙走近铜铃。'])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM v4_memory_records').fetchone()[0],formal)
            self.assertFalse(sandbox.get(c,self.pid,fork['id'])['adopted'])
