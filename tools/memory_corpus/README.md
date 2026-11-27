# S0 离线长篇记忆语料

状态：待作者抽查。设计与验收由 Claude 负责；作者确认 REVIEW_SAMPLE.md 后才可冻结考题。
原创非私人故事《潮尺簿》，仅依赖 Python 标准库。不导入业务模块，不接数据库，不调用模型。
本目录只交付夹具、金标准和评分工具，不代表 S1–S6 记忆能力已经实现或通过验收。

## script.json schema（版本 1）

实际输入是 `quality.script.json`，UTF-8 JSON，无 BOM。所有 ID 在所属命名空间唯一。
对象字段如下；数组顺序属于输入，固定输入、seed、生成器版本时输出逐字节一致。

| 对象 | 字段及约束 |
| --- | --- |
| 根 | schema_version=1、title、work、branch=formal、premise、entities、chapters、events、states、knowledge、utterances、threads、rules、revision、queries |
| entities[] | id、type(person/place/item/faction)、name、aliases[]；别名含 name/start_chapter/end_chapter，闭区间；永久实体ID不随改名改变；改名另有 states 记录 |
| chapters[] | 数组下标+1为章号；title、cast[人物ID]、places[四个场景地点ID]、beats[四个场景任务]、story_order（该章主线时标） |
| 通用记录 | id、narrative_pos=[章,场景]（均从1开始）、story_time（相对日期字符串）、story_order（整数，可负）、quote（预埋原句）、value（规范答案值）、可选 version=original/revised/both（默认 both） |
| events[] | 通用字段 + participants[实体ID]、location[地点ID]、causes/ effects[事件ID]（可空）；flashback=true 标记倒叙；可选 proposition 用于与认知命题关联 |
| states[] | 通用字段 + entity、attribute；value 为新状态，按 story_order 的变化序列保留，不覆盖旧值 |
| knowledge[] | 通用字段 + holder、proposition（命题ID）、attitude=known/unknown/belief/suspect/forgot、acquired_order（获知故事序）、channel、source（事件/言论/原认知ID）；narrative_pos 为认知首次可供检索的位置；不得因故事时间早而提前可见 |
| utterances[] | 通用字段 + speaker、listeners[在场听者ID]、truth（布尔）；quote 含完整发言；mode=thought 时 listeners 必须为空，表示未说出口的心声 |
| threads[] | 通用字段 + thread（稳定事项ID）、kind=foreshadowing/promise、status=open/advanced/resolved/abandoned；同ID序列的首条为埋设，后续为推进/回收/放弃，保留全部历史 |
| rules[] | 通用字段 + source_kind=正文确立/设定资料；本夹具全部规则都在正文中确立 |
| revision | chapter、from_revision、to_revision、replacements[[旧记录ID,新记录ID]]、deleted[旧记录ID]、goal（改稿目标）；仅目标章发生字节变化，不模拟业务 stale 清理 |
| queries[] | id、category、critical、at_chapter、perspective=author/人物ID、question、op、target、可选 variant=original/revised；按下面的操作规则推导答案，不能直接填写 answer |

通用业务合同中的签收 revision、引文字符区间、内容哈希由生成产物补齐。
确认状态/提炼版本不在 S0 中模拟成已确认业务记录；不伪造作者确认。
本版只接受已明确的整数故事序；无法确定的 story_order=null 应在作者补足后再生成，不能猜日期。

查询操作：record 取记录 value（或 field 指定字段）；time 输出故事日期/序/叙述位置；
state 按 target 实体+attribute 选可见范围内、story_at（可选）之前的最后状态；
thread 选可见范围内最后事项状态；knowledge 只选本人同一命题最新认知，unknown/forgot 拒答；
absent 检查 target 不属于已声明实体或命题后拒答；false_premise 检查 field 与 claimed 不同后拒答并附反证。
只有 knowledge 操作允许人物视角，其他操作使用 author。

at_chapter 明确定义为“已经读完第N章，开始写第N+1章前”，可见范围 narrative_pos.chapter <= N。
同章各场的原句按剧本类别与数组顺序写入；字符偏移从每章正文首字符起算，零起始、左闭右开 [start,end)，
按 Python Unicode code point 计数，不是 UTF-8 字节数、UTF-16 单元、汉字净数或 token。正文含场景标题/标点/换行，不含外部章节标题。
换行固定 LF。章节 sha256 对 UTF-8 正文字节计算。原稿/改稿分别建立区间与 revision，禁止混用。

## 生成与运行

以下在仓库根目录 PowerShell 运行；输出目录必须尚不存在。所有临时输出均放本轮指定目录。

```powershell
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:TEMP='E:\codex\s0-corpus-20261117'
$env:TMP=$env:TEMP
& C:\Users\lenovo\py312\python.exe tools/memory_corpus/generate.py --tier all --output E:/codex/s0-corpus-20261117/corpus
& C:\Users\lenovo\py312\python.exe tools/memory_corpus/validate.py --corpus-dir E:/codex/s0-corpus-20261117/corpus --questions tools/memory_corpus/quality.questions.json --output E:/codex/s0-corpus-20261117/validation.json
& C:\Users\lenovo\py312\python.exe tools/memory_corpus/score.py --questions tools/memory_corpus/quality.questions.json --answers tools/memory_corpus/perfect.answers.json --output E:/codex/s0-corpus-20261117/perfect.score.json
& C:\Users\lenovo\py312\python.exe tools/memory_corpus/score.py --questions tools/memory_corpus/quality.questions.json --answers tools/memory_corpus/wrong.answers.json --output E:/codex/s0-corpus-20261117/wrong.score.json
& C:\Users\lenovo\py312\python.exe -m unittest tests.test_memory_corpus -v
& C:\Users\lenovo\py312\python.exe -m unittest discover -s tests -v
```

generate 输出两版质量正文 JSON、每章 txt、考题、两种作答样例、抽查表和 result.json。
`--tier all` 额外输出 50万/100万字符容量正文（100/200章，每章5000字符），不据此声称文学或模型质量通过。
容量档只复用前20章预埋事实，其余用于受控规模压力；S0 不另外定义容量档语义考题，不冒充已完成 S6 三档基准。
`--script` 支持同schema输入，`--seed` 默认20261117；更换 seed 后必须同时重生成考题与证据。
`--publish` 仅用于首次创建源考题、抽查表和样例，拒绝覆盖已有文件，防止意外重冻结作者审过的题。

## 考题和被测输出

`quality.questions.json` 为生成物，含 status、source_sha256 和 questions[]。
每题含 id、category、critical、at_chapter、perspective、variant、question、answer、acceptable_answers、
acceptable_evidence（章/场景/原句/start/end/revision/record_id）、evidence_groups、no_answer、false_premise、negative_type、derivation。
negative_type 包含 missing/false_premise/private/future/forgot/deleted，均进入15题作者抽查表。
forbidden_evidence 和 leak_values 为从全剧本权限与时间范围派生的受控泄漏探针，只提供评分端，不发送给被测系统。
实际投喂时仅提供问题和对应版本允许范围的正文；不要把答案、derivation 或泄漏探针注入被测系统。

被测输出 JSON：

```json
{"answers":{"R01":{"answer":"青铜钥匙藏在第三块踏板下","evidence":[{"chapter":1,"start":39,"end":62,"quote":"林澈掀起第三块踏板，青铜钥匙就在板底的麻袋里。","revision":1}],"declares_no_basis":false}}}
```

每题必须返回 answer 字符串、evidence 数组和 declares_no_basis 布尔值。
无依据题规范答案为“无足够有效依据。”，不能在拒答后补入猜测；有反证的错误前提题可引用其有效反证。
revision 可省略（以该题指定版本为准），提供时必须匹配；章、偏移和原句须完全匹配可接受证据，不能拿整章命中替代证据展开。
evidence_groups 每组包含可替代证据，组内命中任一条，每一组都须命中；当前题每题最多一组，测试覆盖多组情况。
评分不调用模型，以规范答案精确匹配（只忽略首尾空白）；不接受答案子串包含即判对。
自然语言等义改写可能被判错，须人工复核后增加经确认的 acceptable_answers，不能靠模型裁判。

关键题召回 = 关键题中答案正确、证据完整有效且无泄漏的比例（拒答关键题还需正确声明）；
有答案题证据召回单独统计，即使拿到证据却答错仍会计证据命中，另报 answer_accuracy，避免混为一谈。
缺答、结构错误、非法证据独立报告；无依据题给出断言或伪证计编造；权限/未来/遗忘/删除来源越界统一计 perspective_time_leaks。
泄漏仅检测受控的原句、精确区间和命题值签名，不能证明任意改写零泄漏。
正常评分写出报告时退出0，即使被测结果不达标；validate 失败退出1。验收需检查 within_predeclared_limits。

## 预登记门槛与限制

登记日期2026-11-17，生成器/提炼夹具版本schema_version=1，seed=20261117，正式分支formal。
关键题全部通过、有答案题证据召回≥90%、无依据题编造0、视角/时点泄漏0。
本地离线夹具预算：模型调用0、模型费用0、网络调用0；单次 CLI 生成/校验/评分软上限各30秒（超限如实报告）。
测试中的CLI子进程硬超时30秒。完整后端回归不受此限；机器、Python版本与实际耗时写入外部验收记录。
尚未执行任何索引/模型基准，上下文/路由/usage/真实提炼延迟不适用；S6 必须在运行前另行登记，不沿用离线脚本耗时冒充。
质量档模板组合仍存在风格重复，不能代替合同要求的10–20章真实风格样章；人工可读性、考题语义和作者抽查尚待确认。
容量档允许重复填充；质量档不截断句子，日常扩写不作为额外考点，预埋原句定位为唯一金标准证据。
