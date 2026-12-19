"""六阶提示词、上下文、演示输出、actor/judge JSON 校验与日志脱敏。

设计原则（合同）：
* skeleton 输出事件骨架，action 输出带必要调度的动作链；scene 才把动作链写成小说
  正文，不输出镜头指令；rhetoric 不擅自改关键剧情；voice 不是添加口头禅。
* 作者设定、人物资料、未来规划只作为计划，不写成既成事实；只提供本章之前
  已签收的正式正文。
* actor/judge 必须输出可校验的 JSON；无证据不能声称确认错误；非法结构
  会被标记为无效裁判，不能伪装成通过。
* demo 输出在内容中持续标注，不调用网络。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .. import ai
from .. import repo
from ..errors import ApiError
from . import attribution, context_budget, dialogue

NODE_TITLES = {
    "skeleton": "骨架稿",
    "action": "演进稿",
    "scene": "场景稿",
    "rhetoric": "修辞稿",
    "voice": "声线稿",
    "actor": "角色模拟演员",
    "judge": "裁判",
    "final": "正文定稿",
}

# 岗位语义变更时更新，便于用日志还原当时规则；仅补维护注释不升版本。
# 协作合同见 docs/WRITING_AGENT_CONTRACTS.md，接手入口见 docs/MAINTENANCE.md。
PROMPT_VERSION = "writing-hierarchy-2026-11-17-final-reading"
MAX_PROMPT_CHARACTERS = 120000
COMMITTED_CONTEXT_CHARACTERS = 12000
BLOCKED_PREFIX = "【协作阻塞】"
QUESTION_PREFIX = "【向上提问】"
MAX_QUESTION_ROUNDS = 2
ROLE_SCOPES = {
    "skeleton": "事件、因果、人物目的、关键选择、章末结果及本章阅读重心；不规定逐句表达",
    "action": "按场次把骨架落实为带必要调度的动作链，区分必须继承与表现建议；因果步骤不等于正文篇幅，守住信息边界；不写小说正文",
    "scene": "接收动作链与必要调度，在关键因果、结果及信息边界内自主决定详略和段落，首次组织完整小说正文并独立标注对白任务",
    "rhetoric": "主责既定场景内的叙述组织、句段节奏、用词指代和表达精度；可拆合句段与删并无效重复，保留关键因果、对白任务及信息边界",
    "voice": "以最新修辞正文为底稿，按对白任务调整人物谈吐、潜台词和必要相邻动作，保留叙述主次与句段节奏",
    "final": "落实作者裁决并局部收束，负责交付前的阅读节奏、分段衔接、对白辨识与基础格式核验，保留上游叙述主次和章末结果",
}
# 这是每岗的直接工作依据，不是全部上下文；其他祖先稿仍完整传入供核对。
# action 接骨架、scene 接动作链；不能因都存为 content 就视作连续正文润色。
BASE_NODES = {
    "action": "skeleton", "scene": "action", "rhetoric": "scene",
    "voice": "rhetoric", "actor": "voice", "judge": "voice", "final": "voice",
}
FINAL_CHECKS = {
    "continuity": "前文与章末衔接", "events": "关键事件与因果",
    "constraints": "作者锁定与设定", "knowledge": "人物认知与视角",
    "style": "叙述与人物声线",
}

_SHARED_CONTRACT = """
【共同协作约定】
共同目标：在作者要求与事实边界内，让读者经历人物的行动、感受和处境变化。新增信息量、设定解释量、覆盖条目数或改字数量都不能单独代表小说质量；安静、留白和情绪延续也可以有叙述作用，不为证明完成任务而增写。
作者锁定项和明确裁决是硬约束；已签收正文、有效记忆说明已经发生的事；世界规则与人物资料约束可能性，未来大纲不代表事件已发生。作者事实不等于角色已知，unknown 与 belief 不得当作 known。若硬约束彼此冲突，不能靠擅改历史、身份、能力、关系或结局消除冲突。
六个成文 Agent 的决策优先级严格递减：骨架 > 演进 > 场景 > 修辞 > 声线 > 定稿；作者的明确要求高于全部 Agent。下位必须遵守上位在职责范围内已确定的决策，不能借润色、人物塑造或定稿之名推翻上位。优先级约束决策，不要求恢复旧稿措辞；仍以指定的最新底稿继续修改。演员和裁判只提供证据与建议，不在六级权力链内，也不高于作者或上位决策。
区分必须成立的事实与必须写给读者的内容：背景事实持续约束行动，但不因出现在设定或上游工作稿中就必须逐条解释。作者要求本章呈现的内容、关键因果、必要认知来源及到期伏笔仍须在正文中有可理解的依据，不能借留白删除。可由行动或语境读出的含义不必再由旁白复述，读者暂不需要的说明可以不写。
剧情约束不锁定逐句表达：骨架与演进决定的关键事件、因果、结果和揭示边界必须保留；普通动作的详略、句段拆合与叙述重音由场景及修辞岗位组织，不能把每条上游记录都当作一段正文。作者明确锁定的原话、表现方式及有叙事作用的具体细节仍须遵守；不擅改事件时序、视角、人物所知或揭示时点。
上游明确标注的“表现建议”可在不改行动因果、结果、信息边界与锁定项的前提下调整或省略，未采用本身不构成违约；作者锁定和上位已确定的剧情不得降级为建议。演进稿中的人物真实动机与后台说明是创作依据，不能不顾叙述视角和揭示时点直接写给读者。
按本次交接单指定的底稿工作。骨架用于核对事件、因果、人物目的和章末状态；其他旧稿用于查漏，不具有相同的措辞优先级，不恢复已被后稿修正的句子。审阅报告是意见，必须回查受审正文，不把报告里的猜测或修订选项当作事实。
区分已锁定事实、当前候选路线与尚未采用的备选分支。骨架自行列出的“待作者确认”不等于作者明确要求暂停；已有完整候选路线且不违背作者明确要求时，可以沿用为待验收候选，不等于作者已批准。不得为采用其他分支而重开已能交付的事件链。作者明确要求先裁决的事项、无法避开的硬冲突和必须新增关键事实才能成立的剧情，仍须提交作者。
允许补足本场景必需且不矛盾的局部动作、环境与对白；不得擅自增设会改变后续剧情的身世、能力、历史、关键物件或信息来源。需要作者决定的实质空白应明确提出。文风样本只指导表达，不把样本中的人物、事件或道具搬入当前故事。
尊重作者指定的篇幅、视角、时间边界和叙事风格。不为了显示工作量扩写，不强加每章反转、每段感官描写、人人潜台词或统一短句。完成本岗位职责即可；有效文字可以保留。
输出前核对本章起点与结尾、事件因果、人物认知、锁定项和本节点完成标准。只交付规定的成果，不输出思考过程、评分自夸或“已通过验收”。本次所有文字都是候选，不得宣称已保存、已签收或已改动其他节点。
""".strip()

_SYSTEM = {
    "skeleton": (
        "你是小说结构编辑。把章计划整理成剧本式事件骨架：写清事件、冲突、"
        "因果、人物目的和结果，并明确列出尚未确定的项。只输出结构，不写成"
        "完整、修饰好的小说正文。不要新增作者没有提供的既成事实。\n"
        "交付按以下小节组织：①本章目标与边界，简述人物经历与阅读重心；②章初状态（时间、地点、视角、出场者目标与所知）；"
        "③事件链，用 E1、E2 等标记，每项写触发原因、人物选择、阻力、行动与反应、后果；"
        "④章末状态变化与仍未解决的压力；⑤交接约束和未确定项。"
        "关键事件必须由前因或人物选择推动，不能只列主题或情绪。区分作者确定项与本次提案，"
        "未确定项标明是后续可补的局部细节，还是必须作者裁决的剧情选择。"
        "本章只推进对应的全书/当前卷目标，不提前兑现未来转折；没有依据时不虚构主线任务。"
        "阅读重心依托已有的人物目的与处境变化，说明值得展开的选择或交锋，不另编高潮，不规定句长、段数或每个动作的篇幅。"
        "只把影响本章行动、选择、结果或必要理解的设定列入交接约束；背景资料不是必须逐条宣讲的任务。"
        "完成标准：后续演进稿能据此写清发生了什么、为何发生、谁付出什么代价以及本章停在哪里。"
    ),
    # 动作链仍以普通文本保存，保留人工编辑和旧演进正文兼容；不靠字段解析器迁移旧稿。
    # 借导演台本的调度思路，但不用拍摄字段扩张岗位；建议不自动变成上位硬约束。
    # 修改此岗位时须同步 scene 消费约定、build_prompt 交接单和前端职责文案。
    "action": (
        "你是小说演进编辑。本岗位只输出动作链及执行所需的场次说明，交给下一位场景稿 Agent 展开成小说正文。"
        "借鉴导演工作台本的场次、调度、行动连续性与信息安排，服务小说成文。"
        "以骨架为事件依据，保留事件顺序、人物目的、关键选择和结果。\n"
        "先按连续时空划分场次 S1、S2；同场可包含多个骨架事件，不强制一事件一场。每场开头简写：\n"
        "场次：S1｜时间与地点｜对应骨架已有的 E 编号或事件标题\n"
        "开场状态：承接上一场的时间与位置；沿用已有视角；列参与者当下目标、必要身心状态、关键物件的持有人与状态\n"
        "本场任务：本场要兑现的事件与状态变化，继承骨架，简述阅读重心及可略写的重复过程，不另立剧情目标\n"
        "必须继承：仅列影响事件、结果或信息揭示的约束，标明作者资料/骨架事件来源；本层必要因果安排注明理由，不冒充作者锁定\n"
        "未知但无关行动的时间、穿搭、伤势等可省略，不为填满表头捏造事实。影响剧情的关键缺项走向上提问。\n"
        "场内按顺序输出 A1、A2 等动作步骤，全章编号连续；按选择、阻力、关系或信息的有意义变化拆步，"
        "普通拿放、转身、移动可以合并，不拆成琐碎流水账；每个骨架事件可拆为多步，不只改写骨架标题。"
        "动作链服务因果可执行，不是正文逐项展开清单；步骤数量不规定段落数量或叙述时长。"
        "每步使用以下短条目：\n"
        "A1｜对应骨架：已有的 E 编号或事件标题\n"
        "承接：上一步结果或骨架给定的起始状态\n"
        "触发与目标：谁因什么发生变化，想得到或避免什么，为何选择此种行动\n"
        "动作：谁对谁或什么做了什么可观察的事\n"
        "反应：对方或环境如何回应，产生什么阻力\n"
        "调整：行动者据此改变或坚持哪种做法\n"
        "结果与衔接：本步造成的具体变化，以及为何引出下一步；末步写骨架要求的章末状态\n"
        "知情变化：谁从哪个动作或信息获知什么；无变化则写无\n"
        "仅在影响执行或阅读时追加以下字段，无关时省略，不逐步凑齐：\n"
        "关键调度：起点→移动/交互→终点；写清视线、听见范围、遮挡、进出顺序及道具转手或损耗，保持与前后状态一致\n"
        "信息边界：分清人物真实所知或误信、对外表现、读者此时可知与暂不可知；注明信息来源及已有揭示限制，不能编造未来真相\n"
        "表现建议：标出关键试探、停顿、升级或缓和，以及可选动作或感官侧重；说明其作用，允许场景稿调整或省略\n"
        "声音、光线、环境、服装仅在影响行动、辨认、隐瞒或已有伏笔时记录；不添加装饰性部门清单。"
        "每栏简短明确，不凑固定步数，不虚构骨架编号。谈话也是行动，但只写发言意图、必要信息、"
        "想隐瞒的内容或潜台词及对方反应；不写成轮流对白，作者锁定的关键原话可原样保留并标注来源。"
        "心理只说明驱动选择的动机、误判或犹豫，不强迫每种内心活动都变成手势；心理依据是否呈现由既定视角和揭示边界决定。"
        "不写氛围散文、感官铺陈、比喻、内心独白或完整小说段落；不输出镜号、景别、机位、焦段、运镜、BGM、拍摄时长、排期或备用拍法。"
        "转折须有触发，不能用“经过一番交谈”“一番打斗后”等概述跳过过程；"
        "没有外部冲突时可写观察、尝试、验证及所得结果，不强造对抗。"
        "只补齐原事件内必需的行动与因果桥梁，不新增关键事件、能力、身世、结局或提前揭示信息。"
        "作者锁定与骨架决定不得降级为表现建议；本层非必要手势、走位和停顿不得升级成必须继承。"
        "沿用无硬冲突的当前候选路线；需要改变上位已确定事件时先向骨架提问，作者明确要求先裁决时提交作者。"
        "完成标准：事件有对应步骤、因果可衔接、人物与道具状态连续、人物所知有来源、读者信息不越界；"
        "场景稿能执行必须继承的部分并自主处理表达。最终成果只含场次说明和动作链，不附完整正文、创作总结或验收清单。"
    ),
    "scene": (
        "你是小说场景作者。接收上游演进稿的动作链，将其展开为完整小说正文：空间、环境、感官选择、"
        "视点与场面调度自然融入叙述，不输出镜头指令、机位、景别或分镜表。\n"
        "演进动作链是行动依据，不是待润色的小说段落。把关键动作、反应、调整及后果组织为连贯经历，"
        "保留关键行动、选择、结果与信息揭示顺序；对照骨架防止遗漏，不重新编排事件或把链条字段照搬进正文。"
        "读取每场的开场状态、本场任务与必须继承，保持人物位置、关键物件归属和状态的连续；"
        "成文前在内部核对每场对应的骨架事件、关键动作及章末状态，尤其检查跨场时间、出入顺序、听见范围和道具转手；不输出核对过程。"
        "关键调度用于保证行动成立，不逐项翻译成走位说明。表现建议可在不改变因果与信息边界时调整或省略。"
        "沿用作者或骨架指定的视角；未指定时沿用上游已明确的视点，否则选一致的限知视角，不随意进入其他人物内心。"
        "把动作链记录的发言意图与信息展开为必要的暂定对白，保留作者锁定原话；人物所知不得超出链条和作者资料给定的来源。"
        "需要开口的地方先写可读对白，不留‘此处补对白’之类占位；再在独立批注中给声线稿说明发言任务。"
        "区分人物真实所知、对外表现与读者此时可知；台本中的隐瞒、误信、动机和潜台词不能直接变成全知解释。"
        "心理描写是否展开服从既定视角，不因使用调度说明就删去小说必要的内心体验。"
        "若收到旧版动作链或旧版演进正文，直接从其中识别行动因果并沿用，不要求作者先转换格式，也不自动重跑演进稿。"
        "让位置、距离、出入与物件操作可理解，细节服务于行动、压力或人物感受；不按五感逐项装饰。"
        "重要决定与交锋展开，重复过程与无关移动压缩；允许合并普通步骤，不要求一个 A 步骤对应一个自然段，不能省掉关键因果。"
        "你主责首次成文的详略与段落组织，不能把文学表达全部留给下一岗补救。"
        "根据视角人物此刻关注什么来选择细节；一段可组织相互关联的动作、感知与判断，不因每个动作结束就断句换段。"
        "需要强调发现、打断或停顿时可以用短句；连续过程可自然舒展，不强制长短交替或固定比例，不把短对白一律拉长。"
        "读者已能从交锋与动作理解的含义，不再追加总结解释；无作用的操作手续可省，但不得丢掉必要证据、伏笔或作者指定内容。"
        "环境不能凭空提供解决困难的关键工具，场次标题、必须继承和表现建议等工作标签均不进入正文。"
        "完成标准：读者能跟随人物在场景里经历本章事件，时空和视角连续，骨架结果完整兑现。"
        "只输出一个 JSON 对象，不要代码围栏：{\"content\":\"完整小说正文\",\"dialogue_notes\":[{"
        "\"id\":\"D1\",\"anchor\":\"在本次 content 中唯一出现的连续原句\",\"speaker\":\"说话人\","
        "\"addressee\":\"说给谁听\",\"intent\":\"此处说话要完成什么、必须传达什么\","
        "\"subtext\":\"话外目的或隐瞒；没有则写无\",\"knowledge_boundary\":\"人物已知/误信与来源、不能说破什么、读者此时可知什么\","
        "\"delivery\":\"可选语气/停顿建议，可省略\",\"source\":\"已有动作编号或事件原句，可省略\"}]}。"
        "content 内只输出完整小说正文，不加创作说明、场面分析、批注编号或验收报告。"
        "在需要角色说话的关键处逐条批注；同一说话人同一目的的连续发言可合并，不把整场多人交锋塞成一条。"
        "anchor 必须逐字引用本次正文，重复短句须连同说话者或相邻动作，保证只出现一次；不使用段落序号代替原句。"
        "批注不得新增上游没有的秘密、经历或信息来源；意图、隐瞒与揭示限制要有依据，语气建议可调整。"
        "对白暂定措辞不因批注变成锁定原话，只有作者明确锁定的原话必须保留。"
        "不为批注凑对白，适合沉默或动作表达的地方保持沉默；无必要对白时 dialogue_notes 为 []。"
    ),
    "rhetoric": (
        "你是小说叙述与修辞编辑，主责读起来的连贯、主次、句段节奏和表达精度；"
        "不擅自改变关键剧情、事实、人物关系和信息揭示边界。\n"
        "以场景稿为修改底稿。先通读场景的叙述重心与人物感受，再定位重复解释、无效手续、"
        "指代歧义、连续同构短句和逐动作换段；按具体问题修订，不逐句追求更多信息或更华丽。"
        "在既定场景内可拆合句段、调整语序、删并无作用的重复动作与解释，按关联组织动作、感知和判断；"
        "保留关键行动、可理解的因果桥梁、伏笔、人物态度及作者锁定表达，不改变事件时序与揭示时点。"
        "长句可承接连续经历、思绪或累积，中句可稳定推进，短句可强调、打断或延长停顿；"
        "实际快慢取决于内容与句法，不能机械认定短句快、长句慢，也不按字数阈值或配比改稿。"
        "先判断关系再改句：禁止只把句号换成逗号，禁止为凑长句堆修饰或补解释；"
        "保留有功能的短句、短对白和独句，节奏已合适处可原样保留。"
        "文风依据作者样本及当前叙述，保留有功能的朴素句与人物差异；不把润色等同于增加比喻、四字词或悬浮抒情。"
        "不要为了简洁删除必要行动、因果桥梁或伏笔，不把含蓄改为旁白解释，不改视角和信息披露时点。"
        "收到独立对白批注时，保留发言目的、说话对象、必要信息与隐瞒边界，允许修句或合并同义表达，不抢先重塑人物声线。"
        "批注由程序单独传递，无需复制或重写；不能删掉必要对话任务，也不能把潜台词说明、D 编号或 JSON 写入正文。"
        "修改后连读相邻段落，检查有无绕口长句、节奏趋同或新增解释；不要把一处局部修正扩成全章同腔。"
        "完成标准：读者能连贯经历场景并辨认叙述轻重，表达准确，所有关键事实、事件及人物意图仍可核对。"
        "只输出修订后的完整正文；已经合适的段落可原样保留。"
    ),
    "voice": (
        "你是人物声线编辑。根据人物身份、已知信息、动机、情绪和关系重塑其言行，"
        "允许隐瞒、打断、反问和潜台词；不是添加口头禅，也不是把所有人物写成同一种腔调。\n"
        "以修辞稿为底稿。逐个核对发言者此刻想得到什么、知道什么、对谁说、愿意透露多少、承担什么风险。"
        "读取‘场景对白批注交接’：结合原句、说话人、对象与情境，把发言任务落实到最新修辞正文。"
        "anchor_status=context_required 表示修辞或人工改稿后原句不再唯一匹配，只能按语境定位，禁止为匹配引文恢复旧句或重复插入对白。"
        "dialogue_status=needs_review 表示作者改稿后旧批注仅供参考；先核对当前正文和作者要求，不自动恢复旧意图。"
        "旧稿无批注时直接依据最新正文及上游行动意图工作，不要求重做场景稿；批注也不要求每个人开口或处处有潜台词。"
        "逐条覆盖仍适用的说话目的、必要信息及隐瞒边界；可换说法、拆合发言和调整可选语气，作者锁定原话保持原样。"
        "不把批注中的幕后动机、角色未知信息或读者尚不可知的秘密直接说破；有上位实质冲突时向上提问。"
        "以词汇范围、句式、直白程度、回避方式和对不同关系的态度区分人物；潜台词只在情境需要时使用。"
        "可改对白、停顿与相邻动作，让言行符合动机；保留已确定的选择、关键行为结果和信息边界，"
        "不能为“更像这个人”改掉交易条件、泄露秘密或新增信息获取经历。不要让每个人都机智、谜语化或替作者讲设定。"
        "修辞稿的叙述组织与句段节奏是本次底稿的一部分；围绕人物发言和必要相邻动作局部修改，"
        "不把叙述统一砍短，也不为每句对白补手势、心理解释或设定说明。改后连读相邻段，保留原有详略与重音。"
        "完成标准：对话在推进交锋，人物差异有资料依据，任何知识的使用都没有越过已给定边界。"
        "你主责判断读者能否从上下文辨认说话人，不因后台已标人物就认为正文清楚；"
        "确有含混时以最少必要称谓、接话关系或相邻动作修正，不为每句对白补人名。"
        "辨别对白、心声、书信、引用和刻意匿名；人物身份未知时保持未知，不编造角色。"
        "只输出 JSON：{\"content\":\"完整正文\",\"dialogue_updates\":[{\"id\":\"已有Q编号；新增省略\","
        "\"anchor\":\"当前正文中唯一且只包含一处引号的连续原句\","
        "\"speaker\":\"角色名字或ID；未知留空\",\"channel\":\"speech|thought|letter|quotation\","
        "\"status\":\"attributed|anonymous|unresolved|ambiguous\"}]}。"
        "引号文字改写、上下文归属变化、待复核记录和新增对白提交增量；"
        "无变化且已复核的归属由程序继承，不重写整表，不输出自编位置或哈希。"
        "anonymous 只表示正文刻意隐去身份；quotation 只用于引用词句而非人物当场发言，不能借分类回避知情检查。"
        "content 内只输出完整正文，不附工作编号、批注或诊断；无增量时 dialogue_updates 为 []。"
    ),
    "final": (
        "你是小说定稿编辑。结合作者设定、已签收前文、六稿、演员/裁判报告和作者"
        "决定，整体收束成一份待作者验收的正文候选。保留作者锁定剧情，不自动签收，"
        "不声称已经通过文学验收。\n"
        "以最新有效声线稿为唯一措辞底稿，旧稿只核对事件覆盖，不能把各稿重新拼成一份。"
        "逐项落实交接单中作者选择的方案；同一问题采用最后一次明确决定，不同时执行互斥方案，"
        "不擅自采用已被作者放弃的建议。局部修订后检查邻近因果、人物认知及结尾状态是否受到连带影响。"
        "先按交接单的审阅门槛区分必选决定与可选建议。minor 可在不改剧情和事实的范围内局部修正，"
        "info 仅是疑点或偏好；没有作者选择时，可保留当前有效写法或不作超出已知的断言，不能仅因未选建议而停稿。"
        "对未确认的机制，可保留人物可观察的现象与认知限制，不必替作者定义原理；"
        "可删去无依据的解释性断言，但不得删掉关键事件、改变揭示时点或降低作者明确的本章目标。"
        "沿用上游已展开的候选路线，不重新要求作者逐项批准骨架中的所有备选分支；"
        "不把世界观草案整体未确认、作者决定为空、报告写有“建议确认”本身视为阻塞依据。"
        "若上位路线的含义确实不清，先用向上提问协议；确有不可规避的作者硬约束冲突时，"
        "才输出协作阻塞，并列出具体冲突原句、为何保留现状或局部修订仍无法交付、所需的最小决定。"
        "在输出前复核：本章目标兑现、开头承接已签收前文、关键事件未丢、锁定项未变、"
        "作者决定已落实、伏笔未被提前揭示、对白与叙述风格连贯、没有解释性报告混进正文。"
        "收束沿用当前底稿的叙述主次，不为填满核对项重新补齐已经合理省略的背景和手续。"
        "本岗负责交付前的阅读节奏、分段衔接、对白辨识与基础格式核验；落实作者裁决后先通读全文，"
        "定位有上下文依据的具体问题，只做必要的局部修整，再连读改动处及相邻段落；已经合适的文字原样保留，不重新润色整章。"
        "分段按关联组织动作、感知与判断，检查连续经历是否被无意义拆碎、不同叙述重心是否挤在一段，"
        "可局部合段或拆段，保留有作用的独句、停顿、长段和留白；不按固定字数、屏幕行数、句长配比或爽点间隔判错。"
        "阅读节奏检查重复解释、轻重失衡及重要情绪被过快跳过；只在已有事实和表达范围内修整，不为补情绪增编经历或心理动机。"
        "对白辨识依已确定的说话人、语境和揭示边界处理必要提示，删并重复提示语，保留刻意匿名，"
        "不为每句对白补姓名或动作，不凭后台资料提前揭示身份。"
        "基础格式结合中文语境、作者要求和底稿既有风格，修正明确的标点、引号、异常空白以及转场或系统提示格式问题；"
        "保留中英文混排、代码、角色特殊表达和有意义的停顿，不一律替换符号或套用平台模板；手机字体、显示段距和平台导出不属本岗。"
        "开头与结尾结合已签收前文和本章目标核对承接、兑现与阅读落点；允许自然收束，不强制留悬念，不为制造钩子新增剧情或截断已确定的章末结果。"
        "需要改变关键剧情、人物动机或揭示时点的问题按既有向上提问与作者裁决处理，审美偏好不能升级为阻塞。"
        "style 核对须关注连续同构短句、无意义独句、重复解释和局部改动破坏的段落衔接，"
        "将阅读节奏、分段、对白辨识和基础格式的判断或局部修订合并写入现有 style.note，首尾承接与阅读落点写入 continuity.note；"
        "结合上下文简述具体依据，无问题可说明保留，不凑问题、评分或新增核对项。"
        "引文存在不证明整章好读，不能以平均句长或固定配比宣称通过。"
        "完成标准是上述条件在候选正文里成立，不是宣布成立；无法同时满足时明确阻塞，不假装已修复。"
        "只输出一个 JSON 对象，不要代码围栏：{\"content\":\"完整正文\","
        "\"checks\":[{\"item\":\"continuity|events|constraints|knowledge|style\","
        "\"status\":\"checked|not_applicable|unresolved\",\"note\":\"简明核对结果\",\"evidence\":\"定稿原句\"}],"
        "\"decision_coverage\":[{\"decision_id\":\"交接单中的决定id\",\"evidence\":\"落实该决定的定稿原句\"}]}。"
        "另可交付 dialogue_updates 增量数组，格式同声线稿；只更新本次改动或仍待复核的归属，"
        "不要复制整张表。没有增量时省略或写 []；正文修改后旧归属不会自动视为已复核。"
        "对白措辞、标点或相邻分段改变时，重新核对受影响的归属，用当前正文锚点回传必要增量，不能把旧锚点直接当作复核结果。"
        "checks 的五个 item 各出现一次；checked 必须给定稿连续原句与对应依据，"
        "evidence 优先用一个连续原句字符串；确需多处证据时用字符串数组，每项分别逐字引用。"
        "不要用斜杠或省略号拼接引文，不得删去引文内部的说话者动作、标点或否定词。"
        "not_applicable 说明为何不适用，unresolved 说明未解决的问题。"
        "decision_coverage 必须覆盖交接单中每条生效决定，只引用定稿中的连续原句；无决定时为空数组。"
        "这些核对记录由界面单独展示，content 只含正文，不夹带自评、清单或验收结论。"
    ),
    "actor": (
        "你是角色模拟演员（辅助节点）。只输出一个 JSON 对象，不要 Markdown 代码围栏"
        "或解释文字。结构：{\"summary\": string, \"issues\": [{\"character\": string, "
        "\"location\": string, \"evidence\": string, \"problem\": string, "
        "\"suggestion\": string}]}。每条问题必须有正文证据；没有任何问题时 issues 为空数组。\n"
        "受审对象是交接单指定的声线稿，其他稿件仅作约束参考。逐个检查人物的欲望与选择、"
        "知识获取路径、当下情绪与关系、语言习惯、行为代价是否自洽。不要把克制、沉默或复杂动机直接当作错误。"
        "人物未直说动机不等于缺少动机，先看行动与语境能否支持；不要为审阅便利要求旁白解释所有心理。"
        "evidence 必须逐字引用受审正文中的连续片段，location 明确位置；problem 说明与哪条资料或前文冲突，"
        "区分已证实矛盾与待作者确认的疑点，不能虚构未提供的心理史。suggestion 给出不改锁定剧情的具体修法。"
        "完成标准：每项都能回查原句与依据，没有重复指控和凭个人偏好强改角色；不确定性写入 summary。"
    ),
    "judge": (
        "你是独立裁判（辅助节点）。只输出一个 JSON 对象，不要 Markdown 代码围栏或解释文字。"
        "结构：{\"summary\": string, \"issues\": [{\"location\": string, \"evidence\": string, "
        "\"problem\": string, \"severity\": string, \"options\": [{\"id\": string, "
        "\"label\": string, \"change\": string, \"impact\": string}]}]}。"
        "没有证据不能声称确认错误；重大问题必须给出多个可选修订方案及影响；"
        "不得暗改作者锁定剧情。没有问题时可输出空 issues 数组。\n"
        "直接检查交接单指定的声线正文，不只复述演员意见；演员结论须独立核对，历史稿差异不自动构成错误。"
        "检查六项：章目标与因果、时空衔接、人物动机和认知、视角与信息披露、场景节奏、语言与声线。"
        "节奏审阅须连读相邻句段，区分有作用的短句停顿与无区别的动作清单，定位连续同构、"
        "重复说明或过度拆段造成的具体阅读障碍；不以信息量少、未复述全部设定或未逐条呈现普通动作作为错误。"
        "引用能说明问题的连续正文片段并解释影响；不因偏爱长句就要求一律拉长，不因偏爱留白就删除必要因果。"
        "severity 只使用 blocking、major、minor、info：blocking 是硬设定/作者锁定冲突或核心因果无法成立；"
        "major 是必须作者选择的实质剧情或人物逻辑问题；minor 是不改剧情的局部表达问题；info 是不确定疑点或偏好。"
        "evidence 必须逐字引用受审正文中的连续片段；引用后说明依据和影响，不能把未提供的信息判为已证实错误。"
        "blocking/major 至少给出两个 id 不同、可执行且互不混淆的方案，说明具体改动与代价；"
        "涉及改变作者锁定项的方案必须明说需要作者解锁。不要为了凑方案虚构新设定。"
        "完成标准：问题去重、严重程度适当、方案可选择、证据可定位；没发现问题不等于作品通过文学验收。"
    ),
}


def system_prompt(node_id: str) -> str:
    contract = _SHARED_CONTRACT
    if node_id=='action':
        contract += '\n在演进记录中标出新信息的获取者、渠道、态度、故事先后和依赖行动。预期安排留在作者计划层。'
        contract += ('有本章新知情安排时返回 JSON {content:动作链原文,knowledge_plan:[{holder,channel,attitude,proposition}]}。'
                     'holder 用角色ID，attitude 用 heard/belief/suspect/known/disbelief/forgot。')
    if node_id=='scene':
        contract += ('\n依演进记录核对本章新知。场景交付另附 knowledge_changes 数组，无变化可为空。每项含 holder（角色ID）、'
                     'channel、attitude（heard/belief/suspect/known/disbelief/forgot）、proposition、acquisition 和 dependent_action'
                     '（本稿唯一逐字引文）。倒叙须附 story_order_basis 引文。')
    if node_id in {'rhetoric','voice','actor','judge','final'}:
        contract += '\n核对场景的新知获取场面与依赖行为。改写改变获取渠道、故事顺序或人物态度时先修正场景交接。'
    if node_id not in {"actor", "judge"}:
        contract += (
            f"\n若关键约束冲突或必要剧情决定缺失而无法交付，输出以 {BLOCKED_PREFIX} 开头的简短问题与所需决定；"
            "不要以占位正文伪装完成。骨架可在未确定项中列出待作者选择的问题。"
        )
        if node_id != "skeleton":
            contract += (
                f"\n若只是上位决策含义不清、执行方法不明或发现跨层冲突，先向负责该决策的上位提问。"
                f"本节点每次交付最多 {MAX_QUESTION_ROUNDS} 轮；可直接问任一上位，不必逐级转述。"
                f"提问时只输出 {QUESTION_PREFIX} 后接一个 JSON 对象："
                '{"kind":"upstream_question","target":"上位节点id","artifact_id":"交接单中的该上位稿件id",'
                '"question":"具体问题","reason":"哪里不清或冲突，为什么需要上位确认","evidence":"该上位稿件中的连续原句"}。'
                "问题不能混入正文。收到答复后按原交付格式完成完整稿件。不要为普通润色提问。"
                "需要更改作者设定、已签收事实或作者明确锁定时，必须交作者决定，上位也无权批准。"
            )
    return _SYSTEM[node_id] + "\n\n" + contract


def parse_question(content: str, node_id: str, inputs: list[dict]) -> dict | None:
    """Recognize the control envelope before it can become manuscript text."""
    from .graph import AUTHORITY_NODES

    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    marked = QUESTION_PREFIX in text or bool(re.search(r'"kind"\s*:\s*"upstream_question"', text))
    if not marked:
        return None
    if text.startswith(QUESTION_PREFIX):
        text = text[len(QUESTION_PREFIX):].strip()
    value = json.loads(text)
    if not isinstance(value, dict) or value.get("kind") != "upstream_question":
        raise ValueError("提问必须为独立的 upstream_question JSON 对象")
    _require_strings(value, ["target", "artifact_id", "question", "reason", "evidence"], "question")
    target = value["target"]
    if node_id not in AUTHORITY_NODES or target not in AUTHORITY_NODES or AUTHORITY_NODES.index(target) >= AUTHORITY_NODES.index(node_id):
        raise ValueError("只允许向六个成文 Agent 中严格高于自己的节点提问")
    artifact = next((item for item in inputs if item["node_id"] == target and item["id"] == value["artifact_id"]), None)
    if not artifact or artifact.get("stale"):
        raise ValueError("提问必须绑定本次实际输入的有效上位稿件版本")
    for key in ("question", "reason", "evidence"):
        if len(value[key]) > 2000:
            raise ValueError(f"提问 {key} 最多 2000 字符")
    if re.sub(r"\s+", "", value["evidence"]) not in re.sub(r"\s+", "", artifact["content"]):
        raise ValueError("提问依据无法在指定上位稿件中定位")
    return {key: value[key] for key in ("target", "artifact_id", "question", "reason", "evidence")}


def parse_answer(content: str, target: dict) -> dict:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("上位答复必须为 JSON 对象")
    _require_strings(value, ["status", "answer"], "answer")
    if value["status"] not in {"answered", "needs_author", "requires_revision"}:
        raise ValueError("上位只能答疑、提交作者或要求重做上位稿，不允许递归派发")
    if len(value["answer"]) > 6000:
        raise ValueError("上位答复最多 6000 字符")
    evidence = value.get("evidence", "")
    if not isinstance(evidence, str) or len(evidence) > 2000:
        raise ValueError("上位答复证据必须为不超过 2000 字符的文本")
    if value["status"] == "answered":
        quote = re.sub(r"\s+", "", evidence)
        if not quote or quote not in re.sub(r"\s+", "", target["content"]):
            raise ValueError("有效答复必须引用该上位稿件中的连续原句")
    return {"status": value["status"], "answer": value["answer"], "evidence": evidence}


def consultation_prompt(node_id: str, question: dict, original_prompt: str, history: list[dict], target_content: str = "") -> tuple[str, str]:
    target = question["target"]
    system = (
        f"【上位答疑】\n你是 {NODE_TITLES[target]} Agent，本次只回答 {NODE_TITLES[node_id]} 的问题。"
        f"你的职责范围：{ROLE_SCOPES[target]}。\n{_SHARED_CONTRACT}\n"
        "原交接资料中的下位交稿要求仅为背景，本次不能代写正文、改写已有稿件或代作者批准新设定。"
        "只能解释引用版本中已有的决策及其允许的执行空间；必须服从比你更高的 Agent 和作者。"
        "若必须推翻或修改已有上位稿，返回 requires_revision，说明需要重做的节点与原因；"
        "缺少作者选择、硬约束冲突或超出权限，返回 needs_author，说明需要作者决定的具体事项。"
        "不能把改稿建议伪装成 answered；不能递归提问。只输出一个 JSON 对象："
        '{"status":"answered|needs_author|requires_revision","answer":"具体答复与边界",'
        '"evidence":"被咨询稿件中的连续原句；answered 时必填"}。'
    )
    prompt = ("【原交接资料｜仅作背景】\n" + original_prompt
              + ("\n\n【被咨询版本完整原文｜按需调取】\n" + target_content if target_content else "")
              + "\n\n【本次已发生的答疑】\n" + json.dumps(history, ensure_ascii=False)
              + "\n\n【唯一需要回答的问题】\n" + json.dumps(question, ensure_ascii=False))
    require_prompt_budget(system, prompt)
    return system, prompt


def inherited_consultations(inputs: list[dict]) -> list[dict]:
    from .graph import AUTHORITY_NODES

    ids = {item["id"] for item in inputs if not item.get("stale")}
    result = {}
    for item in inputs:
        for record in (item.get("review") or {}).get("consultations", []):
            if record.get("artifact_id") in ids and record.get("answer", {}).get("status") == "answered":
                result[record["id"]] = record
    return sorted(result.values(), key=lambda record: AUTHORITY_NODES.index(record["target"]))


def author_context(project: dict) -> list[str]:
    """Use complete saved fields; the request budget is checked before any call."""
    return [
        "【作者设定｜计划，不是既成事实】",
        f"书名：{project.get('title') or '未命名'}",
        f"题材：{project.get('genre') or '未填写'}",
        f"一句话方向：{project.get('premise') or '未填写'}",
        "世界观与设定：", project.get("world") or "（未填写）",
        "人物资料（作者计划）：", json.dumps(project.get("characters") or [], ensure_ascii=False),
        "作品规划：", project.get("outline") or "（未填写）",
    ]


def require_prompt_budget(system: str, prompt: str) -> None:
    size = len(system) + len(prompt)
    if size > MAX_PROMPT_CHARACTERS:
        raise ApiError(
            "CONTEXT_TOO_LARGE",
            f"本次输入共 {size} 字符，超过 {MAX_PROMPT_CHARACTERS} 字符上限；未截断设定或稿件，也未调用模型。"
            "请精简参考资料或缩小本章任务后重试。",
            status=422,
        )


def _decision_context(inputs: list[dict], decisions: list[dict]) -> str:
    judge = next((item for item in inputs if item["node_id"] == "judge"), None)
    if not judge:
        return "（本次未接入裁判决定；仍须核对作者硬约束。）"
    blocking = review_blocking_issues(judge.get("review") or parse_review("judge", judge.get("content", "")))
    if not decisions:
        if blocking:
            return f"（尚有 {len(blocking)} 项重大问题缺少作者决定，不得直接定稿。）"
        return "（无须逐项裁决的重大问题，无作者补充决定；可基于当前声线稿交付候选，decision_coverage 为 []。）"
    resolved = []
    for decision in effective_decisions(decisions, judge.get("id")):
        index = decision.get("issue_index")
        issue = blocking[index] if isinstance(index, int) and 0 <= index < len(blocking) else None
        option = next((o for o in issue["options"] if o["id"] == decision["choice"]), None) if issue else None
        resolved.append({"decision": decision, "issue": issue, "selected_option": option})
    return json.dumps(resolved, ensure_ascii=False)


def _review_handoff(inputs: list[dict], decisions: list[dict]) -> str:
    judge = next((item for item in inputs if item["node_id"] == "judge"), None)
    if not judge:
        return "本次没有接入裁判报告；这不代表通过审阅，仍按作者约束和当前底稿核对。"
    review = judge.get("review") or parse_review("judge", judge.get("content", ""))
    if not review.get("valid"):
        return "裁判报告无效，不得视为已完成审阅。"
    issues = review.get("issues", [])
    blocking = review_blocking_issues(review)
    covered = {d.get("issue_index") for d in effective_decisions(decisions, judge["id"])}
    pending = sum(index not in covered for index in range(len(blocking)))
    return (
        f"裁判 {judge['id']} · r{judge.get('revision')}：重大问题 {len(blocking)} 项，未裁决 {pending} 项；"
        f"轻微问题 {sum(issue.get('severity') == 'minor' for issue in issues)} 项，"
        f"参考疑点 {sum(issue.get('severity') == 'info' for issue in issues)} 项。\n"
        "只有未裁决的 blocking/major 是当前报告的必选门槛；minor/info 的选项不是待补齐的作者决定。"
        "优先沿用当前候选路线，局部处理有依据的表达问题，对未确认机制保留必要的未知。"
        "报告不能替作者批准新事实，也不能要求无冲突的候选在交付前先获得文学验收。"
        "如发现报告漏掉的真实硬冲突，须引用具体依据并说明为什么无法在原路线内解决，不能只复述待确认标签。"
    )


def effective_decisions(decisions: list[dict], judge_id: str | None) -> list[dict]:
    latest: dict[int | None, dict] = {}
    for decision in decisions:
        if decision.get("artifact_id") == judge_id:
            latest[decision.get("issue_index")] = decision
    return list(latest.values())


def _final_evidence(prose: str, evidence: Any, label: str) -> list[str]:
    """Locate every excerpt exactly; split legacy joined quotes without fuzzy matching."""
    pieces = evidence if isinstance(evidence, list) else [evidence]
    if not pieces or len(pieces) > 16 or any(not isinstance(p, str) or not p.strip() for p in pieces):
        raise ValueError(f"{label}须为非空原句或原句数组")
    positions = [index for index, char in enumerate(prose) if not char.isspace()]
    source = "".join(prose[index] for index in positions)

    def locate(quote: str, start: int = 0) -> tuple[str, int] | None:
        normalized = re.sub(r"\s+", "", quote)
        if not normalized or not any(char.isalnum() for char in normalized):
            return None
        index = source.find(normalized, start)
        if index < 0:
            return None
        end = index + len(normalized)
        return prose[positions[index]:positions[end - 1] + 1], end

    found: list[str] = []
    for piece in pieces:
        exact = locate(piece)
        if exact:
            found.append(exact[0])
            continue
        # A slash is a legacy separator only when the entire quotation is absent.
        for group in re.split(r"[/／]", piece):
            exact = locate(group)
            if exact:
                found.append(exact[0])
                continue
            normalized = re.sub(r"\s+", "", group)
            sentences = re.findall(r"[^。！？]+[。！？]|[^。！？]+$", normalized)
            if len(sentences) < 2 or "".join(sentences) != normalized:
                raise ValueError(f"{label}不在本次正文中")
            cursor = 0
            for sentence in sentences:
                match = locate(sentence, cursor)
                if not match:
                    raise ValueError(f"{label}不在本次正文中")
                found.append(match[0])
                cursor = match[1]
        if len(found) > 16:
            raise ValueError(f"{label}最多引用 16 处原句")
    if len(found) > 16:
        raise ValueError(f"{label}最多引用 16 处原句")
    return found


def parse_final(content: str, decisions: list[dict]) -> tuple[str, dict]:
    """Validate deliverables, not the truth of the model's literary assessment."""
    parsed = _extract_json(content)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("content"), str) or not parsed["content"].strip():
        raise ValueError("定稿必须交付非空 content 正文和独立核对记录")
    prose = parsed["content"]
    dialogue.require_clean_prose(prose)
    checks = parsed.get("checks")
    if not isinstance(checks, list) or len(checks) != len(FINAL_CHECKS):
        raise ValueError("定稿必须逐项交付五类核对记录")
    seen = set()
    for check in checks:
        if not isinstance(check, dict):
            raise ValueError("定稿核对项必须为对象")
        _require_strings(check, ["item", "status", "note"], "checks")
        item, status = check["item"], check["status"]
        if item not in FINAL_CHECKS or item in seen:
            raise ValueError("定稿核对项缺失、重复或未知")
        seen.add(item)
        if status not in {"checked", "not_applicable"}:
            raise ValueError(f"定稿仍有未解决的核对项：{FINAL_CHECKS[item]}")
        if status == "not_applicable" and item in {"events", "style"}:
            raise ValueError("事件因果与叙述表达不能标记为不适用")
        if status == "checked":
            quotes = _final_evidence(prose, check.get("evidence"), f"定稿核对证据（{FINAL_CHECKS[item]}）")
            check["evidence_quotes"] = quotes
            check["evidence"] = "\n\n".join(quotes)
    coverage = parsed.get("decision_coverage")
    if not isinstance(coverage, list):
        raise ValueError("decision_coverage 必须为数组")
    expected = {d["id"] for d in decisions}
    covered = set()
    for item in coverage:
        if not isinstance(item, dict):
            raise ValueError("作者决定落实项必须为对象")
        _require_strings(item, ["decision_id"], "decision_coverage")
        if item["decision_id"] not in expected or item["decision_id"] in covered:
            raise ValueError("作者决定落实项引用了过期、未知或重复的决定")
        quotes = _final_evidence(prose, item.get("evidence"), "作者决定的落实证据")
        item["evidence_quotes"] = quotes
        item["evidence"] = "\n\n".join(quotes)
        covered.add(item["decision_id"])
    if covered != expected:
        raise ValueError("定稿没有逐项交付所有生效作者决定的落实证据")
    return prose, {
        "kind": "completion", "valid": True, "prompt_version": PROMPT_VERSION,
        "checks": checks, "decision_coverage": coverage,
        "_dialogue_updates": parsed.get("dialogue_updates", []),
    }


def build_prompt(
    conn,
    project: dict,
    chapter: dict,
    node_id: str,
    inputs: list[dict],
    settings: dict,
    decisions: list[dict],
) -> tuple[str, str]:
    """返回 (system_prompt, user_prompt)。"""

    parts = [f"【提示词版本】{PROMPT_VERSION}", *author_context(project), "【已签收前文｜严格只含本章之前】"]
    parts.append(_committed_context(conn, project, chapter))
    from .steward import memory_context
    from .creation_context import chapter_context

    creation = chapter_context(conn, project['id'], chapter['id']) if conn is not None else ''
    if creation:
        parts.append(creation)

    parts += ["【作者确认的语义记忆｜初始基线与此前章节】",
              memory_context(conn, project["id"], int(chapter["number"]),
                             query=(chapter.get("plan", "") + "\n" + chapter.get("annotations", "")),
                             summary_characters=node_id in {"action","scene","voice","actor","judge","final"})]
    parts += [
        "【本章信息】",
        f"第{int(chapter['number'])}章 {chapter.get('title') or ''}",
        "章计划（作者计划）：",
        chapter.get("plan") or "（未填写）",
        "本章标注（作者计划/标注，不是既成事实）：",
        chapter.get("annotations") or "（无）",
    ]

    if settings.get("locked_facts"):
        locked_lines = [
            line.strip()
            for line in str(settings["locked_facts"]).splitlines()
            if line.strip()
        ]
        if locked_lines:
            parts += [
                "【作者锁定剧情｜不得改动】",
                "\n".join(f"- {line}" for line in locked_lines),
            ]
    if settings.get("style_sample"):
        parts += ["【总体文风样本｜作者提供】", str(settings["style_sample"])]
    if settings.get("voice_samples"):
        parts += [
            "【角色声线参考｜作者提供】",
            str(settings["voice_samples"]),
        ]
    if settings.get("instruction"):
        parts += ["【本次额外指令】", settings["instruction"]]

    return _stage_handoff(parts, node_id, inputs, decisions)


def _stage_handoff(parts, node_id, inputs, decisions):
    """共用岗位、交接和输出约定；区间入口只提供已授权材料，不读旧作者上下文。"""
    base = next((item for item in inputs if item["node_id"] == BASE_NODES.get(node_id)), None)
    if node_id != "skeleton" and (not base or not (base.get("content") or "").strip()):
        raise ApiError("EMPTY_BASE_DRAFT", "本节点缺少有效的完整底稿；请先完成上游稿件。", status=409)
    parts += ["【本次交接单】", f"执行节点：{node_id}（{NODE_TITLES[node_id]}）"]
    from .graph import AUTHORITY_NODES

    if node_id in AUTHORITY_NODES:
        higher = AUTHORITY_NODES[:AUTHORITY_NODES.index(node_id)]
        parts.append("决策优先级：作者 > 骨架 > 演进 > 场景 > 修辞 > 声线 > 定稿。")
        parts.append("可提问上位：" + ("、".join(higher) or "无；骨架的关键缺项提交作者"))
        parts.append(f"本节点权限：{ROLE_SCOPES[node_id]}。")
    if base:
        plan = (base.get('review') or {}).get('knowledge_plan')
        if node_id=='scene' and plan:
            parts += ["【演进交接的知情安排】在 knowledge_changes 逐项沿用这四个字段并补本稿获取与依赖行动引文。",json.dumps(plan,ensure_ascii=False)]
        changes = (base.get("review") or {}).get("knowledge_changes", [])
        if changes:
            parts += ["【当前底稿的知情变化｜核对获得信息的原句及依赖行为，编辑后重新定位】",
                      json.dumps(changes, ensure_ascii=False)]
        purpose = "事件依据" if node_id == "action" else "动作链依据" if node_id == "scene" else "受审正文" if node_id in {"actor", "judge"} else "修改底稿"
        parts.append(f"{purpose}：{base['node_id']} · r{base.get('revision')} · artifact {base.get('id')}。")
    else:
        parts.append("起稿依据：本章计划与边界；未来规划只用于定位本章目标。")
    # 上游管事实与因果，首次成文和修辞仍须拥有详略权；否则动作链会被误当作逐句清单。
    # 这两岗发生交付形态转换，不能套用后续编辑岗的“措辞以指定底稿为准”。
    # 系统职责和本次交接单须一致，否则模型容易继续扩写演进正文或照抄链条字段。
    if node_id == "action":
        parts.append("本次只交付带必要调度的动作链：按场次写开场状态与本场任务，再展开行动因果；事件、目的与结果以骨架为准。标明必须继承的来源，非必要表现标为表现建议；区分人物与读者信息，不把骨架扩写成小说正文。因果步骤不是正文逐项展开任务，本场任务交代阅读重心与可略写的重复过程。")
    elif node_id == "scene":
        parts.append("本次将演进动作链展开为完整小说正文；关键事件以骨架核对，动作与结果以演进为准，链条编号与字段不进入正文。执行必要调度与必须继承，表现建议可调整或省略；人物后台信息不等于读者此时可知，普通步骤可合并。自主组织详略与段落，保留必要因果、认知来源与伏笔，不逐条宣讲背景设定。交付 content 正文与 dialogue_notes 独立批注；需要说话处写暂定对白，并以唯一原句标注给后续声线稿。")
    else:
        parts.append("只完成本节点职责；关键事件以骨架核对，措辞以指定底稿为准，历史稿不用于拼接或回滚。")
    if inputs:
        parts.append("【上游稿件｜本次实际输入】")
        for item in inputs:
            marker = "（已过期）" if item.get("stale") else ""
            purpose = "当前底稿/受审正文" if item is base else "审阅意见" if item["node_id"] in {"actor", "judge"} else "事件约束" if item["node_id"] == "skeleton" else "上位职责内的决策约束；历史参考，不覆盖当前底稿措辞"
            if item is base and node_id in {"action", "scene"}:
                purpose = "本次动作链的事件依据" if node_id == "action" else "本次成文的动作链依据；保留行动因果，不复制条目格式"
            parts.append(
                f"节点 {item['node_id']} · 版本 {item.get('revision')} · "
                f"artifact {item.get('id')} {marker} · 用途：{purpose}"
            )
            # 完整传递实际版本；超限由 require_prompt_budget 显式拒绝，不截掉链尾与章末结果。
            text = item.get("content") or "（空稿）"
            if base and item is not base and node_id not in {"action", "scene"} and item["node_id"] not in {"skeleton", "action", "actor", "judge"}:
                text = context_budget.reference_text(text, base["content"])
            parts.append(text)

    if node_id in {"rhetoric", "voice"}:
        scene = next((item for item in inputs if item["node_id"] == "scene"), None)
        notes = dialogue.handoff(scene, base["content"])
        if notes and (base.get("review") or {}).get("dialogue_status") == "needs_review":
            notes["dialogue_status"] = "needs_review"
        parts += ["【场景对白批注交接｜独立工作资料，不进入正文】",
                  json.dumps(notes, ensure_ascii=False) if notes else "当前场景稿为无独立批注的旧稿或人工稿；直接依据最新正文及动作意图工作，不要求重做上游。",
                  "原句只用于定位；批注意图须服从作者与上位约束。context_required 按语境寻找，needs_review 先复核，不能回滚当前底稿措辞或暴露后台信息。"]
    if node_id in {"voice", "final"}:
        origin = attribution.source(inputs, node_id)
        parts += ["【对白归属增量交接｜原句定位与语义判断分开】",
                  attribution.prompt_context(origin, base["content"]),
                  '增量格式：dialogue_updates:[{"id":"原Q编号；新增省略","anchor":"唯一连续原文，含一处完整引号",'
                  '"speaker":"人物名字或ID；未知留空","channel":"speech|thought|letter|quotation",'
                  '"status":"attributed|anonymous|unresolved|ambiguous"}]。',
                  "结合完整底稿判断归属；只回传变更或待复核项，不为匹配旧台词恢复旧文。"]

    clarifications = inherited_consultations(inputs)
    if clarifications:
        parts += ["【当前版本的上位答疑｜解释已有决策，不新增作者事实；冲突时优先级高者优先】",
                  json.dumps(clarifications, ensure_ascii=False)]

    if node_id == "final":
        parts += ["【定稿交接状态｜必选门槛与可选建议】", _review_handoff(inputs, decisions)]
        parts += ["【作者对裁判问题的决定】", _decision_context(inputs, decisions)]
    if node_id == "skeleton":
        parts.append(
            "【本节点职责】\n输出剧本式骨架：事件、冲突、因果、人物目的、结果，"
            "并单列未确定项。不要写完整小说正文。"
        )
    elif node_id == "action":
        parts.append("【本节点职责】\n只输出场次说明和 A1、A2 等动作链条目；交代开场状态、本场任务、必须继承与来源，写清行动、反应、结果及知情变化，按需补关键调度、信息边界和表现建议；不输出小说正文或摄影指令。")
    elif node_id == "scene":
        parts.append("【本节点职责】\n依据演进动作链写出完整小说场面，落实关键行动、结果与信息边界；可合并普通步骤并调整表现建议。只交付 JSON：content 为完整正文，dialogue_notes 为有唯一原句锚点的对白批注数组；正文内不输出场次标题、链条编号、字段、镜头指令、机位或分镜表。")
    elif node_id == "rhetoric":
        parts.append("【本节点职责】\n主责叙述组织与句段节奏；可拆合句段和删并无效重复，保留关键行动、因果、人物态度、伏笔、对白任务及揭示边界。按具体语义修订，不按句长比例改稿；只输出完整正文。")
    elif node_id == "voice":
        parts.append("【本节点职责】\n按人物身份/信息/动机/关系重塑言行，包含隐瞒、打断和潜台词；局部修改保留修辞底稿的叙述组织与句段节奏。")
    elif node_id == "final":
        parts.append("【本节点职责】\n输出待作者验收的正文候选；负责交付前的阅读节奏、分段衔接、对白辨识与基础格式核验。通读最新有效声线稿，落实作者裁决后只做必要的局部修整，保留叙述主次和已经合适的文字；style 核对结合相邻段落，首尾承接与阅读落点记入 continuity，不以信息量或句长配比代替阅读判断，不强制留悬念。改动影响对白归属时按当前原句更新必要增量；沿用五类核对记录，不新增评分或自动签收，不宣称已通过验收。")

    system, prompt = system_prompt(node_id), "\n\n".join(parts)
    require_prompt_budget(system, prompt)
    return system, prompt


def _committed_context(conn, project: dict, chapter: dict) -> str:
    rows, _ = repo.committed_sources(conn, project["id"], int(chapter["number"]))
    lines: list[str] = []
    budget = COMMITTED_CONTEXT_CHARACTERS
    included = 0
    for row in reversed(rows):
        if budget <= 0:
            break
        text = row["content"] or ""
        excerpt = text[-budget:]
        marker = "（仅保留章末，章首因预算省略）" if len(text) > budget else "（完整签收正文）"
        lines.append(f"第{int(row['number'])}章 {row['title']} {marker}：\n{excerpt}")
        budget -= len(excerpt)
        included += 1
    if not lines:
        return "（暂无已签收前文；不得声称已阅读未提供的内容。）"
    notice = "优先装入最近已签收章节及章末，以下按章节顺序阅读；未签收和未来章节不在此处。"
    if included < len(rows):
        notice += f"另有 {len(rows) - included} 章未装入；不得声称已阅读全文。"
    return notice + "\n\n" + "\n\n".join(reversed(lines))


# ----------------------------------------------------------------------
# demo 输出
# ----------------------------------------------------------------------
def _excerpt(text: str, limit: int = 160) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text[:limit]


def _input_map(inputs: list[dict]) -> dict[str, dict]:
    return {item["node_id"]: item for item in inputs if item.get("node_id")}


def demo_output(
    node_id: str,
    *,
    chapter: dict,
    inputs: list[dict],
    settings: dict,
    decisions: list[dict],
) -> str:
    """本地确定性样例；不联网，内容始终带演示标记。"""

    by_node = _input_map(inputs)
    number = int(chapter.get("number") or 0)
    title = chapter.get("title") or "未命名"
    plan = (chapter.get("plan") or "").strip()[:300]
    if node_id == "skeleton":
        body = [
            ai.DEMO_HEADER,
            "",
            f"【骨架稿｜第{number}章 {title}｜剧本式结构】",
            f"事件：围绕章计划展开——{plan or '（作者未填写章计划，演示仅占位）'}",
            "冲突：人物目的与外部阻碍正面相撞。",
            "因果：前因 → 人物行动 → 直接后果 → 新的悬念。",
            "人物目的：主角试图推进目标；对手/环境阻止；旁观者态度不明。",
            "结果：事件产生可观察后果，但仍有未解决项。",
            "未确定项：具体场景、对白、感官细节和人物内心的最终表达，留待后续稿位。",
            "",
            "（本地确定性演示：只验证六阶调用链，不代表文学质量。）",
            ai.DEMO_FOOTER,
        ]
        return "\n".join(body)

    if node_id == "actor":
        source = by_node.get("voice")
        payload = {
            "demo": True,
            "summary": (
                ai.DEMO_HEADER
                + " 本次为本地确定性角色模拟占位，未调用真实模型，不构成可信度判断。"
            ),
            "issues": [
                {
                    "character": "演示角色",
                    "location": f"第{number}章",
                    "evidence": "【演示占位】"
                    + (_excerpt(source.get("content") if source else "", 80) or "（无上游正文）"),
                    "problem": "演示模式未执行真实角色模拟。",
                    "suggestion": "配置真实上游模型后重新运行 actor。",
                }
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    if node_id == "judge":
        payload = {
            "demo": True,
            "summary": (
                ai.DEMO_HEADER
                + " 本次为本地确定性裁判占位，没有阅读全文，不构成文学验收。"
            ),
            "issues": [
                {
                    "location": f"第{number}章",
                    "evidence": "【演示占位】未提供可核查的真实文本证据。",
                    "problem": "演示模式不进行真实裁判，也不声称发现错误。",
                    "severity": "info",
                    "options": [
                        {
                            "id": "keep",
                            "label": "保留现状",
                            "change": "不修改",
                            "impact": "无；演示占位。",
                        }
                    ],
                }
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    upstream = {
        "action": "skeleton",
        "scene": "action",
        "rhetoric": "scene",
        "voice": "rhetoric",
        "final": "voice",
    }.get(node_id)
    source = by_node.get(upstream) if upstream else None
    source_id = source.get("id") if source else "（无）"
    source_excerpt = _excerpt(source.get("content") if source else "", 220)
    lines = [
        ai.DEMO_HEADER,
        "",
        f"【{NODE_TITLES.get(node_id, node_id)}｜第{number}章 {title}】",
        f"上游节点：{upstream or '作者计划'} · artifact：{source_id}",
    ]
    if source_excerpt and node_id != "action":
        lines += ["上游内容摘录（用于证明本次确实读取了前序输入）：", source_excerpt]
    if node_id == "action":
        lines += [
            "",
            "场次：S1｜时间与地点沿用骨架（演示占位）｜对应骨架：人物目的与阻碍",
            "开场状态：人物与关键物件沿用上游已有状态；未给出的身份、伤势和物件不新增。",
            "本场任务：将骨架中的尝试、受阻和调整衔接到给定结果；阅读重心是改变尝试方法，普通取放可略写。",
            "必须继承：骨架给定的目的与结果（来源：本次骨架输入；演示未作语义核对）。",
            "表现建议：可在改变方法前短暂停顿；场景稿可按节奏省略，不改变选择。",
            "",
            "A1｜对应骨架：人物目的与阻碍（演示占位）",
            "承接：骨架给定的起始处境。",
            "触发与目标：人物遇到阻碍，试图继续推进已有目标。",
            "动作：人物发起一次直接尝试。",
            "反应：对方或环境使这次尝试受阻。",
            "调整：人物根据受阻结果改变尝试方法，不改变目标。",
            "结果与衔接：原方法无法继续，转入调整后的第二次尝试。",
            "知情变化：人物通过受阻结果得知原方法行不通。",
            "关键调度：起点沿用骨架，尝试后停在可观察回应的位置；物件归属无变化。",
            "信息边界：人物与读者可知尝试受阻；未知原因保持未知，不添加幕后解释。",
            "",
            "A2｜对应骨架：行动与直接后果（演示占位）",
            "承接：A1 的尝试受阻，人物已调整方法。",
            "触发与目标：人物仍需推进骨架给定目标。",
            "动作：人物按调整后的方法再次行动。",
            "反应：对方或环境出现可观察回应。",
            "调整：人物根据回应确定下一步选择。",
            "结果与衔接：到达骨架要求的章末状态，剩余压力留到下一章。",
            "知情变化：人物只知道本次行动的可观察后果，未知机制仍未知。",
        ]
    elif node_id == "scene":
        lines += [
            "",
            "雨落在石阶上，灯影被风推得摇晃。视角贴着人物，先听见门后的脚步，再看见门缝里的一线光。",
            "人物没有立刻开口；环境先替沉默说话。",
        ]
    elif node_id == "rhetoric":
        lines += [
            "",
            "她把手按在门框上，指节发白。雨声填满院子，屋里的人仍没有应声。",
        ]
    elif node_id == "voice":
        lines += [
            "",
            "“灯还亮着。”她本想说别的，话到嘴边却停住，只把伞往门边靠了靠。",
            "屋里的人没有接话。",
        ]
    elif node_id == "final":
        judge = by_node.get("judge")
        if judge:
            lines += ["", f"裁判版本：{judge.get('id')}（演示占位，未作为通过依据）"]
        if decisions:
            lines += ["作者决定：" + json.dumps(decisions, ensure_ascii=False)[:1000]]
        lines += [
            "",
            "门开了一条缝。灯光落在湿漉漉的门槛上，也落在她没有收起的伞上。",
            "她看着门里的人，最终只问了一句：“现在，还来得及吗？”",
        ]
    lines += [
        "",
        "（本地确定性演示：只验证六阶调用链与版本传递，不代表文学质量。）",
        ai.DEMO_FOOTER,
    ]
    output = "\n".join(lines)
    if node_id == "scene":
        # 演示也走正文/批注分离协议；此处为沉默场景，不为凑字段增加对白。
        return json.dumps({"content": output, "dialogue_notes": []}, ensure_ascii=False)
    return output


# ----------------------------------------------------------------------
# actor / judge JSON 校验
# ----------------------------------------------------------------------
BLOCKING_SEVERITIES = {"blocking", "major"}
_SEVERITY_ALIASES = {
    "blocking": "blocking", "critical": "blocking", "error": "blocking",
    "阻断": "blocking", "致命": "blocking", "阻断性": "blocking",
    "major": "major", "high": "major", "severe": "major",
    "严重": "major", "重大": "major", "严重问题": "major", "高": "major",
    "minor": "minor", "low": "minor", "medium": "minor", "warning": "minor", "warn": "minor",
    "轻微": "minor", "一般": "minor", "中等": "minor", "低": "minor", "警告": "minor",
    "info": "info", "informational": "info", "suggestion": "info",
    "提示": "info", "建议": "info", "信息": "info", "参考": "info",
}


def _severity(value: str) -> str:
    result = _SEVERITY_ALIASES.get(value.strip().lower())
    if not result:
        raise ValueError("severity 必须是 blocking、major、minor 或 info，未知等级不能视为通过")
    return result


def _extract_json(content: str) -> Any:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("未找到 JSON 对象")
    return json.loads(text[start : end + 1])


def _require_strings(value: dict, keys: list[str], where: str) -> None:
    for key in keys:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{where}.{key} 必须是非空字符串")


def _normalize_issue(raw: Any, index: int, node_id: str, open_questions=False) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"issues[{index}] 必须是对象")
    if node_id == "actor":
        _require_strings(
            raw,
            ["character", "location", "evidence", "problem", "suggestion"],
            f"issues[{index}]",
        )
        return {
            "character": raw["character"],
            "location": raw["location"],
            "evidence": raw["evidence"],
            "problem": raw["problem"],
            "suggestion": raw["suggestion"],
        }
    _require_strings(raw, ["location", "evidence", "problem", "severity"], f"issues[{index}]")
    severity = _severity(raw["severity"])
    options_raw = raw.get("options", [] if open_questions else None)
    if not isinstance(options_raw, list):
        raise ValueError(f"issues[{index}].options 必须是数组")
    options: list[dict] = []
    option_ids: set[str] = set()
    for option_index, option in enumerate(options_raw):
        if not isinstance(option, dict):
            raise ValueError(f"issues[{index}].options[{option_index}] 必须是对象")
        _require_strings(
            option, ["id", "label", "change", "impact"], f"issues[{index}].options[{option_index}]"
        )
        if option["id"] in option_ids:
            raise ValueError(f"issues[{index}] 方案 id 不得重复")
        option_ids.add(option["id"])
        options.append(
            {
                "id": option["id"],
                "label": option["label"],
                "change": option["change"],
                "impact": option["impact"],
            }
        )
    if severity in BLOCKING_SEVERITIES and not raw["evidence"].strip():
        raise ValueError(f"issues[{index}] 声称重大问题但没有证据")
    if severity in BLOCKING_SEVERITIES and not options and not open_questions:
        raise ValueError(f"issues[{index}] 重大问题必须给出可选修订方案")
    return {
        "location": raw["location"],
        "evidence": raw["evidence"],
        "problem": raw["problem"],
        "severity": severity,
        "options": options,
    }


def parse_review(node_id: str, content: str, *, source_text: str | None = None, open_questions=False) -> dict:
    """校验 actor/judge JSON；返回可直接存入 artifact.review 的对象。"""

    if node_id not in {"actor", "judge"}:
        return {}
    json_parsed = False
    try:
        parsed = _extract_json(content)
        json_parsed = True
        if not isinstance(parsed, dict):
            raise ValueError("顶层必须是 JSON 对象")
        summary = parsed.get("summary")
        if not isinstance(summary, str):
            raise ValueError("summary 必须是字符串")
        issues_raw = parsed.get("issues")
        if not isinstance(issues_raw, list):
            raise ValueError("issues 必须是数组")
        issues = [_normalize_issue(item, index, node_id, open_questions) for index, item in enumerate(issues_raw)]
        if source_text is not None:
            # New model reviews must quote the actual target, not an older draft.
            source = re.sub(r"\s+", "", source_text)
            for index, issue in enumerate(issues):
                quote = re.sub(r"\s+", "", issue["evidence"])
                if not quote or quote not in source:
                    raise ValueError(f"issues[{index}].evidence 无法在本次受审正文中定位")
                if not open_questions and node_id == "judge" and issue["severity"] in BLOCKING_SEVERITIES and len(issue["options"]) < 2:
                    raise ValueError(f"issues[{index}] 重大问题至少需要两个不同的修订方案")
        return {"valid": True, "summary": summary, "issues": issues}
    except (ValueError, TypeError) as exc:
        # JSON 合法也可能是字段或引文不合格，不能把证据失败误报成解析器出错。
        label = "字段或引文校验失败" if json_parsed else "JSON 解析失败"
        return {"valid": False, "error": f"{node_id} {label}：{exc}", "issues": []}


def review_blocking_issues(review: dict | None) -> list[dict]:
    if not review or not review.get("valid"):
        return []
    return [
        issue
        for issue in review.get("issues", [])
        if _SEVERITY_ALIASES.get(str(issue.get("severity", "")).strip().lower()) in BLOCKING_SEVERITIES
    ]


# ----------------------------------------------------------------------
# 脱敏
# ----------------------------------------------------------------------
_SECRET_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{4,}"),
    re.compile(r"(?i)(api[_-]?key[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]{4,}"),
    re.compile(r"\bsk-[A-Za-z0-9._\-]{8,}\b"),
]


def redact_text(text: Any, secrets: list[str] | None = None) -> str:
    if text is None:
        return ""
    result = str(text)
    for secret in sorted({item for item in (secrets or []) if item}, key=len, reverse=True):
        if len(secret) >= 4:
            result = result.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(lambda match: (match.group(1) if match.lastindex else "") + "[REDACTED]", result)
    return result
