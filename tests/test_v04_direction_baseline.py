"""v0.4 清单 A1 基线：六种方向输入统一经 Bot.start(max_calls=12) 的现状与数据归属。"""
import json                                                          # 导入 json：解析坏样例并取解析停点
import time                                                          # 导入 time：轮询后台任务状态
import unittest                                                      # 导入 unittest：提供运行入口
from pathlib import Path                                             # 导入 Path：定位基线文档
from unittest import mock                                            # 导入 mock：替换真正出网函数

from novel_studio.errors import ApiError                              # 导入 ApiError：断言校验拒绝的类型
from novel_studio.util import canonical_json                          # 导入 canonical_json：把合成对象转成正文
from novel_studio.v2 import bot_contract                              # 导入调度合同：验证补括号后仍被业务拒绝
from novel_studio.v2 import creation_contract                         # 导入创作合同：复用演示方向与校验
from novel_studio.v2 import graph                                     # 导入岗位图：取全部角色 ID 铺路由
from tests.helpers import DemoTestCase                                # 导入隔离夹具：临时库 + 受控上游

REPO_ROOT = Path(__file__).resolve().parents[1]                       # 仓库根：用于读 docs 下的基线文档
PROJECT_BODY = {                                                      # 合成作品：六种输入共用同一份配置
    'title': 'v04 方向基线（合成）',                                   # 作品名标注合成来源
    'premise': '旅人修好屋顶，换取一夜借宿。',                          # 合成前提，只进提示词
    'world': '雨夜不能翻越山口。',                                     # 合成世界规则，只进提示词
}
PROVIDER_BODY = {                                                     # 合成受控上游
    'name': '受控远端（合成）',                                        # 名称标注合成
    'mode': 'remote',                                                 # 走远端分支，链路与生产一致
    'protocol': 'openai-chat',                                        # 协议与生产一致
    'base_url': 'http://127.0.0.1:1/v1',                              # 不可达端口，真实出网必失败
    'api_key': 'v04-baseline-synthetic-key',                          # 合成凭据，非真实密钥
}
MAX_CALLS = 12                                                        # 预算：六种输入统一用同一额度
BOT_PREFIX = '{"reply":"'                                             # Bot 坏样例开头，与 web 已验证用例同形
BOT_TAIL = '","action":"direction","arguments":{"instruction":"工作稿","questions":[]}'  # 结尾：arguments 内漏闭合
BOT_CHARS = 1174                                                      # Bot 坏样例总长：使停点落在第 1175 列
CHIEF_CHARS = 2769                                                    # 主编坏样例总长：使停点落在第 2768 列


def direction_payload(keys=('D1',)):                                  # 造合法方向候选；入参方案 key；返回合同要求的字典
    return {'reply': '合成：给出方向候选。',                            # reply：给作者的分析
            'assumptions': ['合成假设：保持雨夜封闭环境。'],              # assumptions：暂定假设
            'questions': [],                                          # questions：本轮无关键问题
            'recommendation': keys[0],                                # recommendation：必须落在 options 内
            'options': [{'key': key, 'title': '合成方向' + key,         # key/title：方案标识与标题
                         'premise': '合成主张' + key, 'conflict': '合成冲突' + key,   # premise/conflict：主张与冲突
                         'appeal': '合成吸引力' + key, 'ending': '合成结局' + key,    # appeal/ending：吸引力与结局
                         'risks': '合成风险' + key} for key in keys]}  # risks：风险说明，逐条合成


def bot_decision(action='direction', instruction='保留雨夜借宿的方向。'):  # 造调度决策；入参动作与指令；返回字典
    return {'reply': '合成：据此推进。', 'action': action,             # reply/action：答复与动作名
            'arguments': {'instruction': instruction} if action == 'direction' else {},  # arguments：仅派工带指令
            'reason': '合成理由：符合当前阶段。',                        # reason：调度依据
            'expected_result': '合成交付：一份方向候选。',               # expected_result：预期结果
            'questions': []}                                          # questions：调度阶段不提问


def bot_ask(questions):                                               # 造「先澄清」决策；入参问题列表；返回字典
    return {'reply': '合成：需要作者先决定一件事。', 'action': 'ask',   # reply/action：澄清答复，不派工
            'arguments': {}, 'reason': '合成理由：关键歧义未定。',        # arguments/reason：澄清无派工参数
            'expected_result': '作者回答后继续。', 'questions': questions}  # questions：本轮要问的问题


def response(content, usage_total=None):                              # 造一次上游返回；入参正文与合成用量；返回字典
    result = {'content': content, 'model': 'synthetic-returned-model'}  # content/model：正文与合成模型名
    if usage_total is not None:                                       # 仅在显式给数值时带 usage
        result['usage'] = {'total_tokens': usage_total}                # usage：合成受控数值，非真实计费
    return result                                                     # 返回上游替身的值


def bot_malformed_text():                                             # 造 Bot 坏样例；返回 1174 字符文本（与 web 同形）
    text = BOT_PREFIX + '文' * (BOT_CHARS - len(BOT_PREFIX) - len(BOT_TAIL)) + BOT_TAIL  # 前缀 + 填充 + 漏闭合结尾
    assert len(text) == BOT_CHARS, len(text)                          # 长度精确，列号才有意义
    return text                                                       # 返回合成文本


def chief_malformed_text():                                           # 造主编坏样例；返回 2769 字符文本（与 web 同形）
    option = dict(creation_contract.demo('direction')['options'][0])   # 基准方案：取自演示候选，避免自造字段
    options = [dict(option, key='D%d' % index) for index in range(1, 5)]  # 四个合法方案 D1–D4
    whole = json.dumps({'reply': '', 'options': options}, ensure_ascii=False, separators=(',', ':'))  # 紧凑 JSON
    broken = whole[:-3] + ']}'                                        # 去掉最后一个方案的 }，等价 web 的 replace(/}]}$/, ']}')
    filler = CHIEF_CHARS - len(broken)                                # 用 reply 填充到目标总长
    text = broken.replace('"reply":""', '"reply":"' + '文' * filler + '"')  # 替换空 reply 为填充串
    assert len(text) == CHIEF_CHARS, len(text)                        # 长度精确，停点才落在第 2768 列
    return text                                                       # 返回合成文本


def repaired_chief(text):                                             # 按正确位置补回缺失的 }；入参坏文本；返回可解析文本
    return text[:-2] + '}' + text[-2:]                                # 在末尾 ] 前插回 }，而不是简单补在最后


def decode_error(text):                                               # 取解析报错；入参文本；返回 (msg, line, column, pos)
    try:                                                              # 按生产同一条路径解析
        json.loads(text)                                              # 解析成功说明样例造错
    except json.JSONDecodeError as exc:                               # 捕获解析错误
        return exc.msg, exc.lineno, exc.colno, exc.pos                  # 返回原因、行列与字符偏移
    raise AssertionError('合成文本应当解析失败')                        # 解析通过即样例失效


class DirectionBaselineTests(DemoTestCase):                            # 基线用例：六种输入统一走 Bot.start
    seed_demo = False                                                 # 不写演示数据，只用本类自建作品与路由

    def setUp(self):                                                  # 每个用例重建作品、路由与上游替身
        super().setUp()                                               # 夹具建临时目录、Service 与演示开关
        self.pid = self.service.create_project(PROJECT_BODY)['id']     # 合成作品
        provider = self.service.v2.create_provider(PROVIDER_BODY)['provider']  # 受控 provider
        self.service.v2.put_routes({'routes': {                       # 铺满全部岗位路由
            role: {'provider_id': provider['id'], 'model': 'actual-' + role}  # 同一 provider，模型名带岗位后缀
            for role in graph.ROLE_IDS}})                             # 遍历岗位图全部角色
        patcher = mock.patch('novel_studio.v2.upstream.chat_completion')  # 替换出网函数
        self.upstream = patcher.start()                               # 启动替身
        self.addCleanup(patcher.stop)                                 # 用例结束还原
        self.upstream.side_effect = AssertionError('本用例未编排的模型调用')  # 未编排调用直接失败
        self.bot = self.service.v2.bot                                # Bot 总调度入口
        self.creation = self.service.v2.creation                      # 创作入口，用于读子任务与候选

    def wait_task(self, tid):                                         # 等 Bot 任务结束；入参任务 ID；返回任务载荷
        for _ in range(800):                                          # 最多 8 秒
            task = next(t for t in self.bot.state(self.pid)['tasks'] if t['id'] == tid)  # 取任务载荷
            if task['status'] != 'running':                           # 离开运行态即返回
                return task                                           # 返回终态
            time.sleep(.01)                                           # 短暂休眠再查
        raise AssertionError('Bot 任务未在预期时间内结束')              # 超时失败

    def start_bot(self, instruction, **extra):                        # 按统一预算起一轮 Bot；返回终态载荷
        body = {'instruction': instruction, 'mode': 'execute', 'max_calls': MAX_CALLS}  # 统一模式与额度
        body.update(extra)                                            # 允许用例追加字段
        return self.wait_task(self.bot.start(self.pid, body)['task']['id'])  # 起任务并等到终态

    def test_normal_direction_records_requests_usage_subtask_and_candidates(self):  # 用例一：正常方向
        self.upstream.side_effect = [                                 # 三次上游：调度 → 主编 → 汇总
            response(canonical_json(bot_decision()), 11),              # 调度：产出方向派工，合成用量 11
            response(canonical_json(direction_payload()), 12),         # 主编：一个合法候选，合成用量 12
            response(canonical_json({'reply': '合成：候选已形成，等待确认。', 'questions': []}), 13),  # 汇总：13
        ]
        task = self.start_bot('请帮我确定故事方向。')                    # 作者要求取一个故事方向
        self.assertEqual(task['status'], 'awaiting_author')            # 候选待确认
        self.assertEqual([(s['action'], s['status']) for s in task['steps']], [('direction', 'completed')])  # 一步派工完成
        jobs = self.creation.state(self.pid)['jobs']                    # 真实专业子任务
        self.assertEqual([(j['kind'], j['status']) for j in jobs], [('direction', 'completed')])  # 只 1 个
        revisions = self.creation.state(self.pid)['revisions']          # 落库候选
        self.assertEqual((len(revisions), revisions[0]['status'], revisions[0]['mode']), (1, 'proposed', 'remote'))  # 1 条待确认
        task_logs = self.service.v2.logs(run_id=task['id'])['logs']      # Bot 侧父日志
        self.assertEqual([(l['node_id'], l['status']) for l in task_logs], [('steward', 'completed'), ('steward', 'completed')])  # 两条均成功
        job_logs = self.service.v2.logs(run_id=jobs[0]['id'])['logs']    # 创作侧子日志
        self.assertEqual([(l['node_id'], l['status']) for l in job_logs], [('chief', 'completed')])  # 主编一次
        self.assertEqual(job_logs[0]['model'], 'synthetic-returned-model')  # 现状：日志记上游实际返回名
        self.assertEqual(self.upstream.call_count, 3)                  # 实际请求 3 次，无重试
        parent_usage = [l['usage']['total_tokens'] for l in task_logs]  # 父日志按倒序：汇总 13、调度 11（合成）
        self.assertEqual(parent_usage, [13, 11])                       # 两次请求分别记用量，不合并
        self.assertEqual(job_logs[0]['usage']['total_tokens'], 12)     # 子日志单独记主编 12（合成）
        self.assertEqual(sum(parent_usage) + 12, 36)                   # 合计 36（合成）

    def test_open_question_accepts_free_answer_and_dispatches_nothing(self):  # 用例二：开放题
        self.upstream.side_effect = [response(canonical_json(bot_ask(['你希望故事的结尾偏温暖还是偏冷峻？'])), 17)]  # 只调一次
        task = self.start_bot('合成：先问一个开放题。')                   # 起一轮澄清
        self.assertEqual(task['status'], 'awaiting_author')             # 停在等待作者
        step = task['steps'][-1]                                       # 末步即问句
        question = step['questions'][0]                                # 第一个问题
        self.assertEqual(step['action'], 'ask')                        # 澄清而非派工
        self.assertEqual((question['id'], question['options'], question['allow_custom']), ('Q1', [], True))  # 开放题无选项
        self.assertTrue(task['reply'].startswith('合成：需要作者先决定一件事。'))  # 答复正文可读（BOT-010 记录点）
        self.assertIn('你希望故事的结尾偏温暖还是偏冷峻？', task['reply'])  # 待答问题写进答复正文
        self.assertEqual(self.creation.state(self.pid)['jobs'], [])      # 子任务 0
        self.assertEqual(self.creation.state(self.pid)['revisions'], [])  # 候选 0
        self.upstream.side_effect = [                                   # 作者回答后再三次
            response(canonical_json(bot_decision()), 18),               # 调度：转派工
            response(canonical_json(direction_payload()), 19),          # 主编：给候选
            response(canonical_json({'reply': '合成：已按你的回答推进。', 'questions': []}), 20),  # 汇总
        ]
        answered = self.wait_task(self.bot.respond(self.pid, task['id'], {  # 作者自由回答一轮
            'request_id': 'synthetic-open-1',                           # 幂等键，合成值
            'answers': {'Q1': {'custom': '偏温暖。'}}})['task']['id'])   # 只写文字，不选选项
        self.assertEqual(answered['status'], 'awaiting_author')          # 答复后等候选确认
        original = next(t for t in self.bot.state(self.pid)['tasks'] if t['id'] == task['id'])  # 回读上轮
        self.assertEqual(original['author_response']['answers']['Q1']['text'], '偏温暖。')  # 自定义回答按原文落库
        self.assertEqual(len(self.creation.state(self.pid)['jobs']), 1)  # 答复后才出现 1 个子任务

    def test_structured_question_without_options_stays_readable(self):  # 用例三：结构化问题缺 options
        base = {'id': 'Q1', 'question': '雨夜借宿这一夜的结尾如何处理？'}  # 合成问题：只给 id 与正文
        for fields in (dict(base), dict(base, options=[])):             # 两种现状：无该字段 / 空数组
            self.upstream.side_effect = [response(canonical_json(bot_ask([dict(base, **fields)])), 23)]  # 每次一调
            task = self.start_bot('合成：结构化问题缺选项。')              # 起一轮澄清
            self.assertEqual(task['status'], 'awaiting_author')          # 缺选项不阻断
            question = task['steps'][-1]['questions'][0]                 # 落库问题
            self.assertEqual((question['options'], question['question'], question['allow_custom']),
                             ([], base['question'], True))               # 归一为空选项、正文保留、允许自定义
            self.assertEqual(self.creation.state(self.pid)['jobs'], [])   # 子任务 0
        self.upstream.side_effect = [response(canonical_json(bot_ask([dict(base, options=[  # 对照组：两个真实选项
            {'id': 'a', 'label': '留宿到天亮', 'description': '合成影响'},   # 选项一
            {'id': 'b', 'label': '连夜离开', 'description': '合成影响'}],    # 选项二
            recommended_option_id='a', recommendation_reason='合成推荐理由')])), 24)]  # 推荐绑定 a
        task = self.start_bot('合成：结构化问题带选项。')                  # 起一轮带选项澄清
        question = task['steps'][-1]['questions'][0]                     # 落库问题
        self.assertEqual([o['id'] for o in question['options']], ['a', 'b'])  # 选项原序保留
        self.assertEqual(question['recommended_option_id'], 'a')          # 推荐指向真实选项

    def test_four_option_direction_fails_after_bot_dispatch(self):     # 用例四：合法 JSON 四方案，派工后子任务失败
        self.upstream.side_effect = [                                   # 两次上游：调度成功 → 主编四方案
            response(canonical_json(bot_decision()), 41),               # 调度：派工成功，合成用量 41
            response(canonical_json(direction_payload(('D1', 'D2', 'D3', 'D4'))), 42),  # 主编：四条方案，42
        ]
        task = self.start_bot('合成：给出四个方向。')                     # 起一轮
        self.assertEqual(self.upstream.call_count, 2)                   # 实际请求 2 次：无自动汇总重发
        self.assertEqual((task['status'], task['error']), ('failed', 'options 需要 1–3 条。'))  # 父任务落到子任务错误
        self.assertEqual(task['reply'], '专业任务未完成；已有稿件与日志保留，没有自动重试。')  # 父答复文案
        self.assertEqual([(s['action'], s['status']) for s in task['steps']], [('direction', 'failed')])  # 派工步失败
        self.assertFalse(task['can_retry_plan'])                        # 已派工的失败不给重新分析入口
        parent_logs = self.service.v2.logs(run_id=task['id'])['logs']    # 父日志：只有调度
        self.assertEqual([(l['node_id'], l['status']) for l in parent_logs], [('steward', 'completed')])  # 调度成功
        self.assertEqual(parent_logs[0]['usage']['total_tokens'], 41)    # 调度请求用量（合成）
        jobs = self.creation.state(self.pid)['jobs']                     # 真实专业子任务
        self.assertEqual([(j['kind'], j['status'], j['error']) for j in jobs],
                         [('direction', 'failed', 'options 需要 1–3 条。')])  # 子任务失败且带原因
        child_logs = self.service.v2.logs(run_id=jobs[0]['id'])['logs']  # 子日志：主编一次
        self.assertEqual((child_logs[0]['node_id'], child_logs[0]['status']), ('chief', 'failed'))  # 主编失败
        self.assertEqual(child_logs[0]['usage']['total_tokens'], 42)     # 主编请求用量独立记录（合成）
        self.assertEqual(len(json.loads(child_logs[0]['output'])['options']), 4)  # 原文完整保留四条
        self.assertEqual(self.creation.state(self.pid)['revisions'], [])  # 落库候选 0

    def test_bot_missing_brace_reports_column_1175_and_retains_output(self):  # 用例五：Bot 调度坏样例，第 1175 列
        raw = bot_malformed_text()                                      # 与 web 用例同形的合成文本
        _, line, column, position = decode_error(raw)                    # 取解析停点
        self.assertEqual((line, column), (1, 1175))                      # 停点在第 1 行第 1175 列
        self.assertEqual(position, len(raw))                             # 偏移等于长度：读到末尾 EOF
        self.upstream.side_effect = [response(raw, 21)]                 # 只调一次，合成用量 21
        task = self.start_bot('合成：调度输出缺右括号。')                  # 起一轮，首次调度即坏
        self.assertEqual(self.upstream.call_count, 1)                   # 实际请求 1 次
        self.assertEqual(task['status'], 'failed')                      # 任务失败
        self.assertTrue(task['can_retry_plan'])                         # 未派工，允许重新分析
        self.assertIn('第 1175 列', task['error'])                      # 错误文案带列号（BOT-011 记录点）
        self.assertIn('未自动重试', task['error'])                      # 明确不自动重试
        logs = self.service.v2.logs(run_id=task['id'])['logs']           # 父日志
        self.assertEqual(logs[0]['output'], raw)                        # 原文逐字保留
        self.assertEqual(logs[0]['usage']['total_tokens'], 21)          # 用量随失败落库（合成）
        self.assertEqual(logs[0]['observation']['response_error']['column'], 1175)  # 结构化停点
        self.assertEqual(self.creation.state(self.pid)['jobs'], [])      # 未派工
        patched = json.loads(raw + '}')                                 # 单纯在末尾补 } 后语法可通过
        self.assertEqual(patched['action'], 'direction')                # 解析出的动作确实是派工
        with self.assertRaises(ApiError) as caught:                     # 但业务校验仍然拒绝
            bot_contract.decision(patched)                              # 喂给生产同一条调度校验
        self.assertEqual(caught.exception.message, 'Bot 派工参数包含未授权字段。')  # arguments 内多出 questions

    def test_chief_missing_brace_lands_on_column_2768_after_dispatch(self):  # 用例六：主编坏样例，第 2768 列
        raw = chief_malformed_text()                                    # 与 web 用例同形的合成文本
        self.assertEqual(len(raw), CHIEF_CHARS)                         # 正文总长 2769
        _, line, column, position = decode_error(raw)                    # 取解析停点
        self.assertEqual((line, column), (1, 2768))                      # 停点在第 2768 列
        self.assertEqual(raw[column - 1], ']')                           # 该列字符正是 ]
        self.assertEqual(position, column - 1)                           # 偏移与列号对应
        fixed = json.loads(repaired_chief(raw))                          # 在 ] 前补回 } 后语法通过
        self.assertEqual(len(fixed['options']), 4)                       # 解析出四个合法方案
        with self.assertRaises(ApiError) as caught:                      # 但业务校验拒绝
            creation_contract.validate(fixed, 'direction')               # 四项超出上限
        self.assertEqual(caught.exception.message, 'options 需要 1–3 条。')  # 拒绝原因
        self.upstream.side_effect = [                                   # 两次上游：调度成功 → 主编坏返回
            response(canonical_json(bot_decision()), 43),               # 调度：派工成功，合成用量 43
            response(raw, 44),                                          # 主编：坏 JSON，合成用量 44
        ]
        task = self.start_bot('合成：主编输出缺右括号。')                 # 起一轮
        self.assertEqual(self.upstream.call_count, 2)                   # 实际请求 2 次：无自动汇总重发
        self.assertEqual(task['status'], 'failed')                      # 父任务失败
        self.assertFalse(task['can_retry_plan'])                        # 已派工不给重新分析
        parent_logs = self.service.v2.logs(run_id=task['id'])['logs']    # 父日志：只有调度
        self.assertEqual([(l['node_id'], l['status'], l['usage']['total_tokens']) for l in parent_logs],
                         [('steward', 'completed', 43)])                 # 调度成功，用量独立记
        jobs = self.creation.state(self.pid)['jobs']                     # 真实专业子任务
        self.assertEqual([(j['kind'], j['status']) for j in jobs], [('direction', 'failed')])  # 子任务 failed
        self.assertEqual(jobs[0]['error'], '输出不是有效 JSON，请查看保留的调用日志。')  # 子任务只有通用文案
        self.assertNotIn('2768', jobs[0]['error'])                       # 创作侧不报列号（与 Bot 侧差异）
        child_logs = self.service.v2.logs(run_id=jobs[0]['id'])['logs']  # 子日志
        self.assertEqual(child_logs[0]['output'], raw)                   # 原文逐字保留
        self.assertEqual(len(child_logs[0]['output']), CHIEF_CHARS)      # 保留长度与输入一致
        self.assertEqual(child_logs[0]['usage']['total_tokens'], 44)     # 主编用量（合成）
        self.assertEqual(self.creation.state(self.pid)['revisions'], [])  # 落库候选 0

    def test_field_ownership_splits_model_host_and_author(self):        # 用例七：模型 / 宿主 / 作者字段归属
        self.upstream.side_effect = [                                   # 同样走 Bot 派工
            response(canonical_json(bot_decision()), 51),               # 调度
            response(canonical_json(direction_payload()), 52),          # 主编候选
            response(canonical_json({'reply': '合成：候选已形成。', 'questions': []}), 53),  # 汇总
        ]
        self.start_bot('合成：记录字段归属。')                            # 起一轮
        revision = self.creation.state(self.pid)['revisions'][0]         # 落库候选
        content = revision['content']                                    # 载荷已解析为字典
        self.assertEqual(sorted(content), ['assumptions', 'memory_audits', 'options', 'questions',
                                           'recommendation', 'reply'])   # 模型内容 + 宿主追加的记忆审计
        self.assertEqual([a['role'] for a in content['memory_audits']], ['chief'])  # 审计绑定本次主编调用
        self.assertTrue({'status', 'missing', 'tool_events'} <= set(content['memory_audits'][0]))  # 审计由宿主生成
        self.assertEqual(sorted(content['options'][0]), ['appeal', 'conflict', 'ending', 'key',
                                                         'premise', 'risks', 'title'])  # 方案键由合同固定
        self.assertTrue(revision['id'].startswith('plan'))               # 宿主：运行与版本标识
        self.assertEqual((revision['revision'], revision['status'], revision['mode']), (1, 'proposed', 'remote'))  # 宿主：版次/状态/模式
        self.assertEqual(revision['model'], 'actual-chief')              # 宿主：候选模型名取路由配置
        self.assertEqual(revision['scope_key'], 'direction')             # 宿主：作用域按任务类型
        with self.assertRaises(ApiError):                                # 作者确认必须显式给方案
            self.creation.decision(self.pid, revision['id'], {'decision': 'approve', 'reason': '合成确认'})  # 缺 option_key 被拒
        self.assertEqual(self.creation.state(self.pid)['revisions'][0]['status'], 'proposed')  # 被拒后仍待确认
        approved = self.creation.decision(self.pid, revision['id'], {'decision': 'approve',  # 作者显式确认
            'reason': '合成确认', 'option_key': 'D1'})['revision']        # 选 D1
        self.assertEqual((approved['status'], approved['decision_data']['option_key']), ('approved', 'D1'))  # 作者只做选择

    def test_baseline_document_records_the_six_inputs(self):             # 用例八：文档必须记录六种输入与归属
        text = (REPO_ROOT / 'docs' / 'V0.4_DIRECTION_BASELINE.md').read_text(encoding='utf-8')  # 读基线文档
        for marker in ('正常方向', '开放题', '缺 options', '四方案', '第 1175 列', '第 2768 列',  # 六种输入锚点
                       '未报告', '合成', '模型', '宿主', '作者', 'max_calls = 12'):  # 限制与三方归属锚点
            self.assertIn(marker, text)                                  # 逐项断言


if __name__ == '__main__':                                             # 直接运行本文件时
    unittest.main()                                                    # 走标准 unittest 入口
