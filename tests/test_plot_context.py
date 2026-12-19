import json
import unittest
from unittest.mock import patch
from novel_studio.v2 import plot_context as ctx
from novel_studio.v2.host_projection import ProjectionDenied, tool_read, history_references


class PlotContext(unittest.TestCase):
    def setUp(self):
        self.scene = dict(id='s1', order=1, story_time=10, goal='确认封条仍在', steps=['抬头看封条'],
                          chapter_id='c1', candidate='A', artifacts={})
        self.state = dict(pid='p', id='r', source='v', interval='I', permit='G', candidate='A',
                          phase='writing', cast=[], start='起点', outline='隐藏大结局', history=['历史暗号'],
                          target=dict(constraints='不可开箱', disclosures=[
                              dict(scene=1, time=10, audience='reader', text='只露一角'),
                              dict(scene=2, time=20, audience='reader', text='箱子是空的')]),
                          scenes=[self.scene], drafts=[dict(candidate='A', content='甲线稿'),
                                                       dict(candidate='B',content='乙线稿')])

    def test_outbound(self):
        p, system, prompt = ctx.writer(self.state, self.scene, 'skeleton')
        with patch.object(ctx.upstream, 'chat_completion') as call:
            ctx.send(dict(model='m', api_key='', temperature=0, protocol='openai-chat',timeout=1,base_url=''),
                     system, prompt, lambda: False)
        raw = call.call_args.kwargs
        self.assertNotIn('tools', raw)
        self.assertIn('只露一角', raw['prompt'])
        for word in ('隐藏大结局','历史暗号','箱子是空的','乙线稿'):
            self.assertNotIn(word, raw['prompt'] + raw['system_prompt'] + json.dumps(ctx.summary(self.state),ensure_ascii=False))
        self.assertRaises(ProjectionDenied, tool_read, p, 'outline')
        self.assertEqual([], history_references(p, self.state.get('notes', [{'text':'历史暗号'}])))
        self.scene['artifacts']['skeleton'] = {'scope':p.receipt}
        self.state['permit']='changed'
        self.assertRaises(ProjectionDenied, ctx.writer, self.state, self.scene, 'action')

    def test_reader(self):
        self.assertRaises(ProjectionDenied, ctx.reader, self.state, ['已签'],candidate='B')
        self.assertIn('甲线稿',str(ctx.reader(self.state,['已签'],candidate='A')))
        self.assertNotIn('乙线稿',str(ctx.reader(self.state,['已签'],candidate='A')))
        self.assertNotIn('甲线稿',str(ctx.reader(self.state,['已签'])))
