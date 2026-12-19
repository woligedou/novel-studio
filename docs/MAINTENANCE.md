# 维护接手说明

旧作接入：`v2/plot_store.py` 的 `snapshot` 区分首版签收 r0 与从未签收。用隔离环境 `python -m unittest tests.test_plot_service.LegacyPlotLockTests` 验证已签、空章、签后修改和待复核。

两章验收：主编拟稿以外的材料仅保留在本地草案，失败仍可手填。`confirm_speaker` 限待签清单，按当前版本、清单摘要、稿件 ID、引文 ID 及匹配人物编号重新计算检查。只用隔离候选 `web` 运行 `node tests/plot.test.mjs`；环境开关 `PLOT_INTERRUPT_CHIEF=1`、`PLOT_RECHECK=1`、`PLOT_SPEAKER=1` 可同时验证断连恢复、核对重验与对白复核。浏览器使用本机受控上游。

区间核对恢复：`recheck` 是对原核对单的本地校验，`retry` 是新的出站请求。失败用量保留；无效锚点、缺失身份及结果未知不自动绕过。`tests/test_plot_service.py` 覆盖两路答案、重验、知情交接和人物提示。前端构建后，在候选 `web` 目录用 `PLOT_RECHECK=1` 运行 `node tests/plot.test.mjs` 可检查未匹配人物、无费重验、显式重试和送签字数，使用临时库与受控上游。

**剧情生成流程**：Bot `/api/v2/projects/{pid}/bot/plot` 的 GET 仅读取；POST 用 `action`、`version` 和专用确认字段。`plot_service` 持有任务，`plot_store` 增量建表，`plot_plan` 校验作者规划，`plot_flow` 解析交付，`plot_context` 唯一出站，`plot_batch` 做前缀重放与整批签收。旧模式无需转换。启动后发送中任务进入结果未知，严禁自动重发。未签区间不能通过旧正文入口保存或签收。签后索引、提炼可恢复，核对签后待办不会重签。具体测试和限制见 [区间合同](PLOT_INTEGRATION.md)。

2026-11-25 剧情设计记录更新：[剧情生成与多主体沙盘设计进度](PLOT_DESIGN_PROGRESS_2026-11-24.md)。最新规则为情感按需启用、生成主体真实复合情感；事件归档提取整段经历印象最深的第一情感。用户未提供的创作内容可自主设计，每步可见可交互，普通选择自主推进，疑问及时提出，难以取舍时列候选；修改用户要求、选定/更换全书主线、改变核心转折或结局方向由用户决定。本轮仅更新文档，未改业务、提示词、数据库或服务。

2026-11-24 剧情生成新设计已归档：[剧情生成与多主体沙盘设计进度](PLOT_DESIGN_PROGRESS_2026-11-24.md)。当时记录导演感觉/爽点优先、先承转后起合、沿主线设计关键节点，以及人物、城市、国家和文明演员。早期“八情感参与全部剧情设计”的强制调用表述已由 2026-11-25 的按需规则替代。具体协议与软件接线仍待设计。

2026-11-20 22:12（北京时间）制作进度页已发布到正式 8765：顶部“进度”汇总全书准备、纲节、章稿、签收与记忆状态。`v2/production_progress.py` 提供只读 `GET /api/v2/projects/{pid}/progress`；生成未确认、有效完成、来源失效分别显示，不写工作流或审批数据。“下一步”沿实际依赖顺序选择，旧手写/导入正文不强制补跑六阶。现场后台签名已与当前源码及隔离验证副本一致，本次只发布前端、未重启后台。SQLite 一致备份及独立恢复核对通过，67 张表、5 个持久记忆数据库内容保持一致；3 部未删除作品进度接口及正式浏览器只读验收通过，无模型调用。旧哈希资源保留。备份、恢复验证和发布证据在 `E:/codex/production-progress-20261120/release-20261120-frontend-r2/`，含私有数据，勿外传。入口与状态口径见 [制作进度](PRODUCTION_PROGRESS.md)。

2026-11-20 风险整改（源码，不是部署声明）：`v2/character_progress.py` 是作者层派生投影，SQL 查找指针随来源写入在同事务删除。旧版本为历史回执，禁止用最新章总结替代历史节点或限知视图。`v2/extract_v2.py` 当前使用块内引用合同；同文重放须校验切分、层级、前段索引并重新绑定版本，不能仅按 E1 或人物名字匹配。旧候选不得靠补造 ID 或时间批量采用。无需为这些改动跑正式作品迁移。

2026-11-19 v0.4.0 已在本机正式入口上线，7 部作品启用七个动作。后续维护以本轮构建、实测停点和步骤为准。[发布验收与回退](V0.4_RELEASE_ACCEPTANCE.md)

2026-11-19 故事方向工具已完成源码与隔离验收。按作品试用配置、实际网关用量、重复派工与中断验证见[方向路由记录](V0.4_DIRECTION_ROUTE.md)。正式发布待办。

T3b（2026-11-18，源码与暂存构建，未部署）：Bot → 记忆资料 → 作者视角的 `web/src/v2/ChapterMemoryPanel.tsx` 挂载 `ChangeCardPanel.tsx`。`changeMemory.ts` 对应五个作者接口及等候原因；默认看本章决定，旧逐条工具在「全部条目（进阶）」。签收页只展示调度回执，不再次派工。浏览器专项从 web 目录运行 `node tests/change-card.test.mjs`，只接受隔离端口与暂存构建。部署与回退见 `E:/codex/proj-t2-20261118/VERIFICATION-T3b.md`。

2026-11-18 T3a（后端源码，未部署，schema 仍为 18）：签收之后 `Service._extract_after_commit` 调用 `v2/extract_v2.py`。`v2/extract_schedule.py` 管任务幂等、按段预留、发送/撤回/重启记账；`v2/change_card.py` 管作者侧分组、待决门槛和决定差异。先查 [共享 API 的 T3a 小节](API_CONTRACT.md#t3a-作者提炼授权与关键变化卡2026-11-18)、第三阶段合同的 T3a 实际接口与 `tests/test_v5_t3a.py`。后台重启不会重扫签收或重发中断段。无授权不自动发送；不得用改数据库、重提炼版本号或循环重启代替作者增额/显式恢复。正式切换与回退说明在 `E:/codex/proj-t2-20261118/VERIFICATION-T3a.md`。

2026-11-18 T2b-2（源码，未部署）：沿用 schema18 单事务补装，不回填旧行。`v2/presence_rules.py` 管双锚点推定、候选转场和手工离场；`v2/propositions.py` 管精确命题、独立判据与时点追加，`v2/extract_grants.py` 仅管授权与额度事务，无调度。旧查询投影仍冻结。提炼版为 `extract-v2-2026-11-18.3`，原任务版本不符不发请求。接口、五张表及 T3 边界见 [T2b-2 实际接口](V0.4_MEMORY_PHASE3_CONTRACT.md#t2b-2-实际接口2026-11-18源码未部署)，回归入口 `tests/test_v5_phase3.py`，完整验证/回退说明在 `E:/codex/proj-t2-20261118/VERIFICATION-T2b2.md`。

2026-11-18 T2b-1（源码，未部署，schema 仍为 18）：`v2/protection.py` 负责纯宿主引语/心声边界与事件 assertion，`v2/perception.py` 管 18 的幂等补装、有效侧车、场内片段和规则在场重建；`v2/scene_memory.py` 修复正文保存导致视角丢失及资料人物名称登记。`extract_v2` 的 validate/merge/materialize/decide 共用证据判定。先查[第三阶段合同 T2b-1 实际接口](V0.4_MEMORY_PHASE3_CONTRACT.md#t2b-1-实际接口2026-11-18源码未部署)、`tests/test_v5_perception.py` 及 `E:/codex/proj-t2-20261118/VERIFICATION-T2b1.md`。新源码重启会为 17/前半片 18 自动建相应空表和触发器，不补旧数据；实际切换前另备与源码对应的一致库，勿仅看数字 18 判断能否回退。

2026-11-18 T2a（源码，未部署）：`v2/scene_memory.py` 管理 schema18 前半的四张空表、显式人物资料绑定、签收场景/在场区间、章计划视角解析；`extract_v2.explicit_scene_starts` 与原切场入口共享判定。接口、有效签收前缀及 T2b 增量边界见 [第三阶段合同第三节](V0.4_MEMORY_PHASE3_CONTRACT.md#三数据模型)，专项 `tests/test_v5_scene_memory.py`。下次用新源码经启动器重启会自动从 17 升 18，除版本标记外无旧行变化；本片不自动提炼、授权或接入写作。发布前停写并另备最新一致快照，回退须恢复配套 17 源码和数据库；本次隔离验证及备份说明在 `E:/codex/proj-t2-20261118/VERIFICATION-T2a.md`。

2026-11-18 正式发布：本机 `127.0.0.1:8765` 已上线长篇记忆章节提炼、作者确认、岗位读取和分层导航。生产库由 schema14 迁至 17；迁移前桌面后台未运行、无活动任务。已用一致备份恢复演练，原 39 张表除 schema 版本标记外逐表一致，旧作品记忆文件一致。正式浏览器只读验证两个入口、导航接口与 14 个发布文件；提炼/修改/改签等写入验收使用同一构建和隔离夹具。没有对正式作品发起提炼或付费请求。带凭据的本机私有备份、演练与回滚说明在 `E:/codex/memory-release-20261118/`，勿外传。已上线不等于通过 10 万字真实模型中文叙事质量验收；下列“未部署”为历史状态。

2026-11-18 S6 本地容量子项完成（无产品代码改动、未部署）：新增 `tools/benchmark_navigation.py`。从隔离源码目录执行 `python -X utf8 tools/benchmark_navigation.py --output <全新目录>`，两档串行，拒绝复用目录；运行前指标见 [容量预登记](S6_CAPACITY.md)。50 万/100 万字符的两条定位路径各 60/60 命中；百万字导航初建 5.73 秒、改签末章后重建 5.99 秒。新进程续建与旧来源拒读通过。本轮原始样本、日志与限制见 `E:/codex/s6-capacity-20261118/VERIFICATION.md`。这不是 S6 全部完成；下一步请作者抽查 S0 的 `tools/memory_corpus/REVIEW_SAMPLE.md`，确认质量题后再安排 10 万字问答、实际质量及费用验收，真实模型需单独授权。

2026-11-18 S5（源码、未部署）：`v2/navigation.py` 管理签收来源的分层目录、不可变派生块与分批重建；`schema.py` 升至 17，包含旧候选/正式记忆的失效补扫。重建只在作者显式操作时推进，409 后重新读取状态，不盲目重发。定位与权限见 [第二阶段合同](V0.4_MEMORY_PHASE2_CONTRACT.md) 顶部；专项 `tests/test_v4_navigation.py`、`web/tests/chapter-memory.test.mjs`，验证与原文件备份在 `E:/codex/s5-navigation-20261118/`。发布须另行安排停写、取得一致 SQLite 备份并验证可恢复；回退需恢复配套数据库、源码和前端构建，不手改版本号或复活失效记录。下一步 S6 隔离容量基准，不据本记录重启正式服务。

2026-11-18 S4（源码、未部署）：`v2/task_memory.py` 从 S3 权限视图装配首轮材料，六阶 `engine._invoke` 与规划/复查 `creation._invoke → MemoryCall` 接入；`agent_runtime.request_context` 让首轮计量与实际工具目录一致。排查时先看首轮日志 user prompt 的 `task_memory` 或“章前记忆导航”、`omitted` 与 `context_budget`，再看真实工具事件；收到材料不能替代必查。蓝图的正常实施例外只用于保存后重核，独立读者不接 S4。范围和预算见第二阶段合同顶部；专项 `tests/test_v4_task_memory.py`、验证及备份 `E:/codex/s4-task-context-20261118/`。下一片 S5，勿据源码完成状态重启正式服务。

2026-11-18 S3（源码、隔离验证，未部署）：`v2/structured_memory.py` 提供正式记忆按叙述/故事时点、实体关系及事项查询，`agent_memory.py`/`agent_runtime.py` 接三协议工具和可重放读取回执。`engine.py` 在章计划显式声明 `记忆视角ID：<稳定人物实体ID>` 时绑定限知查询，不能从工具参数改成作者。普通章、旧检索、独立读者保持原路径。schema16 仅附加可重建的派生索引，不写历史行。专项 `tests/test_v4_structured_memory.py`，合同详见 `V0.4_MEMORY_PHASE2_CONTRACT.md` 顶部；本轮备份/隔离回归在 `E:/codex/s3-structured-memory-20261118/`。S4 主动装配未做；不将本片的工具限知解释为全部写作输入均已隔离。

2026-11-18 S2 章节确认清单前端（源码、隔离验证，未部署）：接手 `E:/codex/s2-extract-v2-20261117/CLAUDE_ACCEPTANCE.md` 后补齐 `web/src/v2/ChapterMemoryPanel.tsx`，入口为 Bot/主编记忆资料 → 作者视角 → “章节提炼与确认清单”。只在显式点击时调用提炼/恢复；可选签收章、累计预算、查看分段进度/原始响应/丢弃、取消/恢复、批量确认/驳回、按字段修改后确认、撤销及失效历史，每页20条。先单独确认新实体；依赖项自动发布仍标 unconfirmed。候选/任务写操作均带服务端 revision，保留来源失效；编辑通过既有导航事件守卫覆盖切章、切作品、关闭和切角色视角。`v2/api.ts` 为新旧任务提供分离入口，旧候选页不再误用新任务的采用/取消协议。没有后端/schema/提示词/Agent 工具合同改动，S3 尚未实现；S2 新记录不因界面完成就接入旧索引或 Agent。新回归 `web/tests/chapter-memory.test.mjs` / `npm run test:chapter-memory`；实际验证、源码备份与不含正式作品/密钥的预览位于 `E:/codex/s2-checklist-ui-20261118/`，详见其 `VERIFICATION.md`。正式 data/ 与 web/dist 未改，原启动器下次运行仍可能因先前 S1/S2 源码变化而迁到16，正式发布前须一致性备份。

2026-11-18 v0.4 长篇记忆第二阶段 S2（源码、未部署，schema16）：新增 `v2/extract_v2.py`，以 `extract_v2` Steward 任务提供显式按章提炼、8000字符分段、日志/预算/取消/仅失败段恢复；七类清点、唯一引文定位、丢弃清单、自动 unconfirmed 与候选确认分离。`schema.py` 增量创建候选/决策表及改签直接 stale 触发器，与版本标记同事务；正式记录复用 schema15。`steward.py` 保留旧确认入口并同事务增量补映射；API/服务接线见第二阶段合同“S2 提炼与确认”。专项 `tests/test_v4_extract_v2.py` 使用隔离库、脚本上游及 S0 前三章金标准；本轮最终定向108项及一次完整后端回归597项全部通过（164.491秒）。备份、计划和实际命令/日志位于 `E:/codex/s2-extract-v2-20261117/`。不修改 S0、岗位提示词/工具合同、前端，不打开正式库、不重启8765。S3 须按确认状态/有效来源/叙述时点/角色权限过滤，S1 原始读取不能直接接 Agent；完整传播仍留 S5。

2026-11-17 v0.4 长篇记忆第二阶段 S1（源码、未部署，schema15）：`v2/schema.py` 增量事务迁移 14→15，`v2/memory_v2.py` 提供七类记录、实体/别名注册、稳定事项历史、依赖指纹和旧确认条目映射/未映射清单；旧表和第一阶段派生索引保持可读。结构、缺项与备份恢复策略见第二阶段合同“S1 数据模型”，隔离回归入口 `tests/test_v4_memory_schema15.py`。修改前备份、路径清单和本轮验证日志位于 `E:/codex/s1-schema15-20261117/`；未打开正式库、未重启8765、未改前端或模型提示词，S0语料不变。

2026-11-17 Bot记忆纠错与起点指引（源码、待验收部署）：仅有设置的新书可把history记为empty并返回匹配设置；设置/确认规划/工作记录按空白分词任一词匹配。人物改为每页累计12000正文字符、单条前2000字符，catalog列准确页数、必读版本与续读数；全部版本真实完整返回的覆盖含义不变。参数/越权工具错误脱敏留事件、返回error/next供模型纠正，不产生覆盖；来源变化仍直接拒绝。Bot及其派发子任务的审查不完整/工具上限停点转awaiting_author，由宿主按实际作品状态给出推荐入口及作者选择，复用Bot问题卡。“仍然继续”只由作者respond接口记录本次任务树授权，审计author_override而非ready；普通续聊不继承，独立读者不可越过，非Bot六阶/自动流程门槛不变。产物、任务与日志保留授权标记；来源、预算、取消、格式、批准和签收校验不变。没有schema或岗位提示词变化，工具合同版本memory-guidance-2026-11-17。入口：agent_memory.py、bot_context.memory_guidance、bot_supervisor.py、activity.py；回归tests/test_bot_guidance.py及`npm run test:bot-guidance`。正式库仅经只读SQLite backup API生成隔离诊断副本；完整报告/备份/串行验证位于E:/codex/bot-guidance-20261117/，不重启8765、不发布项目dist。下文同日较早版本为历史记录。

2026-11-17 v0.4 Agent索引接入（源码、未部署）：history/all中的签收正文与确认baseline按章前N-1和当前来源指纹走v4分块检索；未索引有效来源子串降级，lmem_可用memory.read展开，chapter_record_id仍读整章。coverage字符串保留，同级index给出indexed/fallback来源统计；人物、规则、工作记录与独立读者合同保留。签收/采用提交后独立事务尽力增量同步，失败warnings+服务日志、不回滚作者决定，手动更新权限不变。岗位PROMPT_VERSION不变，工具合同版本见agent_runtime.TOOL_CONTRACT_VERSION；详见 [Agent接入](V0.4_MEMORY_CONTRACT.md#agent-接入)。专项tests/test_v4_agent_index.py；扩展tools/benchmark_long_memory.py给出三档Agent新旧top5证据对照。备份、隔离副本与逐条D/A实施验证报告位于E:/codex/v04-index-agent-20261117/，测试串行且检查子进程退出，不发布到项目dist、不重启8765。下文“未接Agent”为当时阶段记录。

2026-11-17 第三轮维护（源码、未部署）：旧样本生成现在与六阶/Bot一样，在每次调用前用 `store.insert_log` 预建running日志，调用结束用 `update_log` 收口同一条；2000条全running时，样本任务记失败、calls保持0，不发起上游请求。取消前尚未调用不占日志，已返回输出在取消/失败日志保留；中断恢复优先更新已有running日志，旧运行补诊断也受同一容量限制。回归入口为 `tests/test_v2_samples.py`。Agent首次性能采用三档各10次新进程首次查询、100次同会话重复查询，另与fix-p2/source-before冻结版同口径比较；冷启动指新解释器/Service/MemorySession，不清操作系统文件缓存，计时分离旧认知重放、records、来源/epoch和事务。测量与最终验证命令、p50/p95及限制见 [第三轮修复记录](REVIEW_20261117.md#第三轮修复记录2026-11-17)；所有备份、临时数据和串行验证副本在 `E:/codex/fix-p3-20261117/`。

2026-11-17 第二轮维护修复（源码、未部署）：Windows 启动锁改为无缓冲打开、先独占锁定再初始化，避免并发 flush 写入已锁字节；进程归属、更新确认和端口保护逻辑不变。日志最多2000条，裁剪前把已绑定来源的最小日志凭证保存在既有 `v3_agent_memory_dependencies.evidence.archived_log`，仍校验父任务、输出哈希、规则/来源和读取依赖；不复制完整输出或提示词、不改schema。运行中日志不裁剪，全部2000条都运行中时拒绝新增日志（`LOG_CAPACITY`），结束后可继续；六阶/Bot/规划等调用在发送前受保护，样本入口在第三轮补齐同样的预留。日志页及导出明确当前筛选最近最多500条和记录时间。

长篇作者检索在单请求内复用目录/索引状态；Agent records仅在本MemorySession内复用，以连接 `total_changes` 和 `PRAGMA data_version` 失效，纯审计提交成功后可沿用，未提交目录不缓存，来源检查仍逐次执行。前端公共传输层 `web/src/lib/transport.ts` 统一网络/HTTP/无效JSON错误，旧API继续导出同一个ApiError；两套数据归一化合同保留。三处候选编辑页本轮未抽共享hook，生命周期差异与验证详见 [第二轮修复记录](REVIEW_20261117.md#第二轮修复记录2026-11-17)。本轮所有临时材料、测量与验证副本位于 `E:/codex/fix-p2-20261117/`，不发布到项目web/dist。

2026-11-17 16:43 人物工具故障修复已上线：16:32/16:33 两次 Bot 在人物记忆查询时因 holder 不匹配而失败；角色配置仍完整。旧事件表仅记录成功操作，未保留失败 holder，不能把姓名误传的复现结果当成原请求参数。`agent_memory.py` 现为无效 holder 返回可纠正错误回执，参数/结果脱敏留痕且不计已读；`agent_runtime.py` 明确精确ID与省略字段分页语义，三协议在原有预算内续接。检索算法、正文定稿职责和数据库结构不变。7项新增回归包含在本轮123项相关、505项完整后端测试中，均通过；真实本地HTTP三协议工具往返也通过。上线前无活动任务，经SQLite backup核对后使用原启动器重启，39张表全内容及schema不变，后端新身份/签名与服务首页核对通过，前端未改。未重跑真实付费任务。回归入口为 `tests/test_v3_agent_memory.py`、`test_v3_agent_runtime.py`、`test_v3_memory_coverage.py`；备份和本轮证据见 `E:/codex/bot-character-tool-fix-20261117/VERIFICATION.md` 及其 `release/verification.json`。

2026-11-17 15:34（北京时间）联合发布：等待 Claude 指挥的 P1 修复及其独立源码验收完成后，按用户授权将 P1 修复与正文定稿终检一同切入正式8765。发布前已核实正式库 `v2_schema_version=14`，本次没有新增 schema 迁移；SQLite 一致性备份、重启前后39张表全部内容、后端签名/进程身份及14个实际提供的前端文件均核对通过。正式页面已显示“收束与终检”，浏览器只读检查零写请求、零外部请求。证据及备份在 `E:/codex/final-reading-upgrade-20261117/release/`；15:45 Claude 发布后独立验收结论为PASS，报告在 `E:/codex/final-reading-upgrade-20261117/CLAUDE_ACCEPTANCE.md`。下方“未部署/schema13”等措辞若注明开发阶段或旧日期，均为当时记录，不作为当前运行状态。

2026-11-17 P1 修复：历史有效来源统一由 `repo.committed_sources` 选择签收前缀，首个 `needs_review` 及其后续签收章排除；Agent 历史工具、旧规则认知重放、v0.4 索引、Steward 来源与最近前文上下文共用。修改草稿仍读取签收快照，不能用当前草稿或历史归档绕过复核。正文只是证据，确认语义条目仍须作者采用，人物认知仍按 holder/旧规则库解释。回归入口 `tests/test_memory_lifecycle.py`。浏览器受控上游共用 `web/tests/memory-tools-fixture.mjs`，三协议真实工具回合由 `npm run test:memory-tools` 验证；每轮实际请求计预算和日志，勿按业务节点数断言调用数。Bot 续接日志沿用入口路由岗位，记忆身份仍为 bot。修复范围与本轮实测结果见 [Review 末尾修复记录](REVIEW_20261117.md#p1-修复记录2026-11-17)。修复阶段未部署；随后联合发布见上方记录。

2026-11-17 正文定稿终检职责：六阶提示词更新为 `writing-hierarchy-2026-11-17-final-reading`。定稿负责交付前阅读节奏、分段衔接、对白辨识和基础格式的最终核验，只做有依据的局部修整；复用 `style` / `continuity` 核对记录与对白归属增量，不新增岗位、调用步骤或数据库字段。详见协作合同“正文定稿的阅读与格式终检”。初次开发阶段未重启正式服务或覆盖其前端构建；随后发布前直接只读核验正式库已为schema14，没有仅凭旧维护记录推断迁移状态。修改前五个文件备份在 `E:/codex/final-reading-upgrade-20261117/source-before/`。

本项开发验证：158 项相关后端测试、TypeScript 类型检查和隔离目录前端构建通过；测试夹具已从旧来源接口模拟改为内存 SQLite，实际覆盖当前 `committed_sources` 的章节边界。命令、首轮失败原因和后续联合发布记录见 `E:/codex/final-reading-upgrade-20261117/VERIFICATION.md`。没有真实模型调用或文学效果验收，旧稿不重跑；当前运行状态以上方发布记录为准。

2026-11-17 v0.4 第一阶段：新增 `v2/long_memory.py`（有效来源增量FTS5索引、分页检索、原文展开），前端 `v2/LongMemoryPanel.tsx` 挂在记忆资料，复用 Steward 候选生成/确认/取消。开发源码schema14仅新增派生索引表，不改成文提示词或产品版本；正式服务不因源码修改自动等于部署。接口、来源、角色筛选与权限边界见 [长篇记忆合同](V0.4_MEMORY_CONTRACT.md)；专项 `tests/test_v4_long_memory.py`、`web/tests/long-memory.test.mjs`，容量冒烟 `tools/benchmark_long_memory.py`。证据目录 `E:/codex/v04-memory-phase1-20261117/`。尚未实现分块模型提炼、层级摘要、新索引Agent工具接线及人物沙盘，后续从这些缺口继续，不重复实现索引。

本轮仅启动隔离开发预览 `http://127.0.0.1:63800`，数据目录为上述证据目录下 `preview-data`，不含正式作品或模型密钥。正式8765实例本轮未重启、仍schema13；源码现已是开发schema14，下一次运行原启动器会检测源码变化并可能重启迁移，不能把本轮未部署理解成后续启动也不会迁移。发布前须备份并逐表对比；不要为验证开发代码而用 `Service(data)` 打开正式数据库。最终测试记录见 `docs/V0.4_PHASE1_REPORT.md`。

2026-11-17 角色筛选补漏：作品资料中的角色可能尚无旧规则库 `character_profile`，此前选择该角色会报 `MEMORY_HOLDER_NOT_FOUND`。`service.memory_view` 现将本作品配置角色传给只读视图；精确ID存在于作品资料但缺旧档案时返回空记录及 `empty_reason=no_character_records`，前端解释语义记忆仍可查看，不代表角色明确不知。任意未知ID仍404，非法章节时点仍422，不按名字合并、不退回全知、不补写旧库。新增两项后端回归及实际签收无标注正文的浏览器筛选用例。证据目录 `E:/codex/memory-holder-fix-20261117/`，部署以该目录核对文件为准。

2026-11-17 v0.3 记忆全流程修复：查阅 `tests/test_memory_lifecycle.py`、`web/tests/memory-lifecycle.test.mjs` 与协作合同“验证”开头。修复同文复签未清待复核、待复核语义记忆仍有效、旧规则认知未接 Agent 工具、方向未选项混入已批准工具正文、输出触发规则目录不一致，以及 Bot 内嵌记忆页未加载/刷新不全/旧响应回填。旧认知桥接入口为 `v2/legacy_memory.py`，仅临时重放有效签收前缀，不调用 recall、不改 vendor。完整后端 481 项通过；TypeScript/暂存构建、记忆专项/设定记忆书架/Bot 全程三套受控浏览器流程通过。证据目录 `E:/codex/memory-audit-20261117/`，正式部署以该目录 `deployment-verification.json` 为准；v0.3 封存不改，产品0.3.0/schema13不变。

2026-11-17 版本交接及目标修订：v0.3 已封存于 `E:/codex/novel-studio-v0.3-snapshot-20261117-verified/`，之后的记忆修复不在原封存包内。v0.4 以长篇记忆闭环为P0基础，SuperAgent人物交互与剧情沙盘为其上的P1应用。先读 [v0.4 开发计划](V0.4_DEVELOPMENT.md)，从记忆分类、来源/确认/检索合同及10万/50万/100万中文字符基准开始，再做分支与人物隔离。当前仍运行0.3.0，新目标尚未实现；本次仅改文档，无版本/schema/提示词/部署变化。首次失败快照目录不可用于恢复，详见计划。

2026-11-17 启动入口备注：当前桌面“小说工作台”使用原 CMD。签名 EXE 继承低完整性标记，暂不作为桌面入口；重建保留可用入口须加 -UseScriptShortcut。18 项启动器测试及实际桌面 LNK 加载验证通过，后台未重启。原因、限制与证据见 LOCAL_PUBLISHER.md 顶部当前说明，不能把 EXE 无浏览器模式成功当作前端打开验证。

本文件记录接手入口与设计原因，详细规则只维护在 [稿件协作合同](WRITING_AGENT_CONTRACTS.md)，避免多份规则各自变化。最近核对：2026-11-17；本次源码审查、已知缺口与实际验证见 [Review](REVIEW_20261117.md)，历史通过记录不能代替本次结果。

## 接手顺序

先确认本次用户要改什么，阅读根目录 [AGENTS.md](../AGENTS.md)，按下表定位代码与测试。涉及稿位职责时，再读协作合同对应部分。修改前核对现有文件，不能只靠聊天摘要推断；历史验证记录不是当前服务状态。

v0.3 已封存，v0.4 长篇记忆第一阶段开发中；目录沿用 `novel-studio-v0.1`，当前六阶功能仍在 `v2`。旧版接口仍保留，修改六阶流程通常从 `novel_studio/v2/` 与 `web/src/v2/` 开始。版本边界见 [v0.3 开发记录](V0.3_DEVELOPMENT.md) 和 [v0.4 开发计划](V0.4_DEVELOPMENT.md)。

## 代码入口

| 问题 | 入口与职责 |
| --- | --- |
| 岗位做什么、读哪些资料、交什么成果 | `novel_studio/v2/prompts.py`：`ROLE_SCOPES`、`BASE_NODES`、`_SYSTEM`、`build_prompt` |
| 信息交代过量、连续短句与下游破坏节奏 | `prompts.py` 的共同目标、事实/呈现边界及场景/修辞/声线/定稿职责；章策划使用 `creation_contract.py` 既有 `progression`；详见稿件协作合同“叙述目标、取舍权与节奏保护” |
| 场景对白批注与修辞/声线交接 | `novel_studio/v2/dialogue.py`：`parse_scene`、`handoff`、`manual_review`；展示在 `web/src/v2/DialogueNotes.tsx` |
| 归属增量、改稿复核和签收持久化 | `v2/attribution.py`：`seed/carry/update/bind/binding/memory_records`；宿主 `service.py` 在采用、检查和签收重放接线；旧库 `extract.py` 按精确偏移消费 |
| 重复上下文、token 预算与实际用量 | `v2/context_budget.py`；`prompts.py` 完整当前底稿与上位差异，`engine._invoke` 调用前预算检查；`store.run_payload` 汇总实际 usage |
| 远章伏笔与已确认语义记忆排序 | `v2/steward.py` 的 `memory_context/validate_result/adopt`；有效时点、触发词、到期事项及 thread_ref，导航不当作事实证据 |
| v0.4 第二阶段 S1 数据与旧条目映射 | `v2/memory_v2.py`：`migrate_schema15`、实体/别名和七类仓储 API；`v2/schema.py` 事务增量入口；确认/失效/Agent 接入留给后续分片 |
| 权限顺序、可用连线、运行顺序 | `novel_studio/v2/graph.py`：`AUTHORITY_NODES`、`ALLOWED_PAIRS`、`plan_nodes` |
| 本次输入与版本来源 | `novel_studio/v2/store.py`：`latest_artifacts_for`、`input_handoff`；`parent_ids` 记录历史来源 |
| 全自动从哪里接续、旧稿何时失效 | `novel_studio/v2/workflows.py`：`automatic_start`、`input_fingerprint`、`refresh_workflow_fingerprint` |
| 模型调用、向上问答、预算、暂停与保存 | `novel_studio/v2/engine.py`：`start`、`_run_node`、`_invoke`、`_validate_commit` |
| 模型思考窗口、流式接收与独立推理日志 | `streaming.py` / `upstream.py` 解析三协议；`observation.py` 防跨分片凭据泄漏；`web/src/v2/ModelObservation.tsx` 展示；`observationText.ts` 仅做分隔符排版 |
| 定稿格式、证据与恢复 | `prompts.py` 的 `parse_final` / `_final_evidence`；`novel_studio/v2/recovery.py` 的 `recover_final` |
| 请求从前端到后端 | `web/src/v2/api.ts` → `novel_studio/v2/api.py` → `novel_studio/v2/service.py` → 引擎/工作流 |
| 画布、输入稿、交接按钮 | `web/src/v2/CreativeCanvas.tsx`；职责文案在 `web/src/v2/api.ts` 的 `STAGES` |
| 世界/角色/全书规划补全 | `novel_studio/v2/steward.py`；相关界面与候选采用说明见 `V0.2_STEWARD_BOOKSHELF.md` |
| v0.3 主编、全书/纲/节/章、确认和交接 | `creation_contract.py` / `creation_context.py` / `creation.py`；前端 `CreationDesk.tsx`；见 [创作工作区合同](V0.3_CREATION_WORKSPACE.md) |
| Bot 总调度、真实派工与作品租约 | `bot_supervisor.py` / `bot_contract.py` / `bot_context.py` / `activity.py`；前端 `BotSupervisor.tsx`；见 [Bot 总调度合同](BOT_SUPERVISOR.md) |
| 六阶交付给 Bot 的正文、审阅版本与路由预检 | `bot_handoff.py`：只取本次 run 的产物，区分 ready/partial/missing/stale；`test_bot_supervisor.py` 验证接续、暂停和汇总期间改稿 |
| Bot 内的推荐选择、自定义输入、确认与签收 | `BotQuestions.tsx` / `BotCreationDecision.tsx` / `BotManuscript.tsx` / `BotJudgeDecision.tsx` / `BotMemoryDecision.tsx`；作者回答走 `bot/tasks/{tid}/respond`，专业确认仍复用原服务 |
| Bot 内专业工作面板与输入保护 | `BotWorkbench.tsx`、`workspace.tsx` 的 `WorkspaceViewScope`；`bot-panel` 事件只切本地面板，不能误清空对话或绕过子面板守卫 |
| v0.3 Agent 外部记忆 | `agent_memory.py`、`agent_runtime.py`、`agent_calls.py`；六阶、Bot 总调度、Creation 专业规划与复查、Steward 及委派/汇总共用三协议工具运行时；`activity.py` 统一父预算。独立于旧 `vendor/memory_vault`；文风/声线样本生成与供应商连接测试仍走独立入口 |
| 主导航、二级资料入口与旧稿归档 | `Header.tsx` / `App.tsx` / `PlanView.tsx` / `LegacyDraftArchive.tsx`；见下文“保留的兼容与入口约定” |
| 本地启动与版本检测 | `launch_studio.py`；正式前端由后端提供 `web/dist`，不是直接读取 TSX 源码。当前用户签名 EXE 包装与桌面入口见 `tools/windows/` 和 [本机发行商说明](LOCAL_PUBLISHER.md) |
| 产品版本与兼容接口 | 产品 `novel_studio.VERSION` / `pyproject.toml` / `web/package.json`；前端文案共用 `web/src/lib/version.ts`；旧 `/api/health` 使用 `API_VERSION` 保持 0.1.0 |

## 保留的兼容与入口约定

以下合并自 v0.1/v0.2 交付报告、模型中心修复与入口清理说明；它们保留仍有效的设计决策，不承接旧测试数量、PID、未部署状态或已退役 UI 的验收结论。接口细目仍须对照 `API_CONTRACT.md`、`V0.2_BUILD_CONTRACT.md` 及当前实现，不能把历史报告当成新的 API 权威。

- 主导航为书架、Bot、进度、主编、六阶画布、正文，默认 Bot。作品资料归主编，记忆资料归 Bot；模型和日志为工具入口。旧 `?view=plan/memory/models/logs` 和新增 `?view=progress` 深链接及未保存输入守卫保留。Bot 内面板切换与跨作品导航不同，须保留 `WorkspaceViewScope` 边界。
- `LegacyDraftArchive.tsx` 只读当前作品/章节的旧候选及调用资料，有记录才显示；允许查看和导出，不调用生成、采用、丢弃。旧四层与旧单模型设置的 UI 已退役，后端兼容 API、候选历史、正文版本、快照不随前端清理删除。
- 旧 `POST /api/projects/:pid/activate` 维护 `active_project_id`；候选列表支持状态筛选，采用绑定 `expected_revision`，丢弃幂等。过期、非待处理、已采用及不存在的候选不能被悄悄改成成功采用。兼容错误边界以 `service.py` 的候选方法和旧接口测试为准。
- 旧合同之外的加法字段须保留：作品 `is_demo`，章节 `extraction/extraction_confirmed/committed_at`，检查 `coverage.extraction/verdict`，候选 `stale/demo/task/status/base_revision/world_revision`，生成 `task/demo`，签收 `verdict/acknowledged_insufficient/noop/affected_chapter_details`，记忆视图 `empty/extra`。检查实际使用 `clean/issues_found/insufficient`；UI 的旧 `pass/warn` 兼容值不代表后端当前取值，规则结构检查也不证明文学质量。
- 工作流设置的 `voice_samples/locked_facts` 使用字符串；旧数组输入仍归一化兼容，更新校验 `expected_revision`。裁判逐项决策为 `issue_choices[{issue_index,choice,reason}]`，索引对应筛出的阻塞问题序列，不能只处理一部分就放行；旧单 `choice` 请求兼容保留。
- 文风/声线样本支持导入、异步生成、取消、选择；文风使用 rhetoric 路由，声线使用 voice 路由。选择绑定版本且与活动任务互斥，一份文风、每角色一份声线；更新工作流并让相关旧稿失效，不直接写正文。六阶不可变稿件、调用预算、取消及重启标记见协作合同。
- 模型中心保留 OpenAI Chat / Anthropic Messages / Gemini 三协议；不按模型名猜协议。模型列表按接入缓存，挂载页面不自动访问上游；失败保留缓存，成功空列表显示空态，连接信息改变后旧缓存失效。`GET /providers` 附 `model_catalogs:{provider_id:{models:[{id}],fetched_at}}`。未保存连接输入时禁止发现/测试，原生选择框使用真实列表，已不可用模型不静默换成首项。路由 `replace:true` 原子整体替换与旧增量保存语义都须保留；旧设置完整时的首次 `prv_legacy` 克隆不清原设置、不重复克隆，密钥边界见 `V0.2_CREDENTIAL_PRIVACY.md`。
- URL、代理、同源与错误脱敏边界由 `v2/upstream.py`、`http_api.py`、`credentials.py` 及对应测试共同维护。日志只计实际上游 usage，不把估算当账单；六阶日志列表默认返回最近 500 条，写日志时全局超过 2000 条会清理最旧非运行记录，不能据此承诺永久无限历史检索。
- 当前活动浏览器脚本支持 `WEB_DIST`，使用隔离数据和受控上游。发布前端时先发布新哈希资源，最后替换 index，保留旧哈希资源供已打开页面加载；测试构建不应覆盖正在服务的 `web/dist`。旧 `ui.test.mjs`、`integration.test.mjs`、`model-discovery.test.mjs`、`writing-layers.test.mjs` 留作历史案例，部分冲突/导出断言尚未迁移，不作为当前界面通过证据。活动脚本以 `web/package.json` 为准。

本次移除的历史报告可从 `E:/codex/review-cleanup-20261117/source-before/` 追溯；更早 v0.2 验收证据位于 `E:/codex/novel-v02-acceptance-20261112/`，旧截图位于 `web/artifacts/`。备份可能含作者内容或配置，不用于公开材料。

## 必须理解的交接边界

当前流程：骨架给事件和结果 → 演进给动作链 → 场景首次展开为完整正文 → 修辞调整表达 → 声线调整人物言行 → 定稿落实裁决并核对。作者要求最高，六稿决策优先级依次递减；演员和裁判是辅助审阅。

当前六阶提示词为 `writing-hierarchy-2026-11-17-final-reading`，创作侧为 `creation-2026-11-15-v2-narrative`。事实必须成立不等于逐项讲给读者；场景负责首次成文的详略，修辞主责句段组织，声线局部修改保护既有节奏，定稿负责阅读与格式终检及必要的局部收束。不要用固定句长比例代替阅读判断。历史日志与旧稿保留，不因提示词升级自动重跑；以下旧日期的版本说明仅作历史记录。

演进稿按 S1/S2 场次交代开场状态、本场任务和必须继承的来源，再写 A1/A2 动作条目；必要时加关键调度、信息边界和可调整的表现建议。这是小说用的导演台本思路，不增加摄影、排期等字段。场景岗允许合并普通动作，不能把人物后台说明直接泄露给读者，也不能把可选建议当作硬约束。详细字段及边界以协作合同为准。

演进说明与动作链仍保存为普通 `artifact.content`，引擎原样传给场景岗，不新增稿位或动作链解析器。旧版纯动作链及旧演进正文继续兼容，不能因提示词升级强制转换或重写已有稿件。更改动作链时要同步 `_SYSTEM`、`ROLE_SCOPES`、`build_prompt`、演示输出、场景消费规则和前端文案；可选建议的含义也须传到后续审阅岗位。

新场景交付 `content` 与 `dialogue_notes` JSON；程序把正文和批注分开保存，批注复用 `review` 列，无数据库迁移。修辞只返回正文，程序传递批注及来源版本；声线以最新修辞为底稿按批注任务修对白。原句不再唯一匹配时标记 `context_required`，不自动恢复旧句。人工改稿绑定所选 `source_artifact_id`，保留的旧批注标记 `needs_review`；过期来源不移接。没有批注的旧稿照常运行。完整字段与失败处理见协作合同的“场景成文与对白批注交接”。

随后归属升级让声线返回 `content/dialogue_updates`，定稿可附同格式增量；旧纯正文声线兼容但不自动视为已复核。归属侧车绑定正文哈希和相邻非空段落，采用时写独立 `v3_dialogue_bindings`。原场景批注本身仍复用 review，不迁表；本轮新增的是宿主正文版本归属绑定表。schema 源码为 13：此前未部署外部记忆数据层为 12，再增加归属表为 13。迁移不改旧稿、不自动补归属、不增加角色知情。

费用按实际接口 usage，保守输入估算不能写成实际 token；缓存/推理明细只展示不再次累加。未知模型窗口为 0，配置窗口后超限在调用前拒绝，不截断完整底稿。现在没有自动超长章节切分/断点续写。六阶远端调用已接外部工作记忆工具会话，但关键词查询与有界记忆排序不等于完整语义召回。

`input_handoffs` 是本次运行要用的最新输入；`parent_ids` 是某个历史稿件实际用过的输入。前端与引擎共用 `store.input_handoff`，所以即使下游还没有任何输出，也能展示并使用上游稿。最新版本为空或过期时，应报未就绪，不能退回较旧版本冒充当前输入。

全自动沿依赖顺序检查各节点最高 revision 的连续有效链，从第一个缺失/失效处运行；不能按最后修改时间或页面当前选中的历史版本决定。启动时后端在锁内重算。全自动跳过本次骨架暂停，但保留调用预算、作者裁决、取消与失败处理。

向上提问是独立答疑调用，使用上位自己的模型路由；不增加反向画布边，不重跑上位稿，不递归派发。问答与续写计入实际调用预算。问答记录留在元数据和日志，不能混进正文。

六阶远端调用现在请求流式响应。引擎开始调用时写一条 running 日志，接收中更新同一条，结束后改为最终状态；推理与正文分列，不参与稿件上下文。窗口只展示上游显式返回的 `reasoning_content` / `reasoning`、`thinking`、`thought` 文本；不解析签名/密文，不额外调用模型编造思考。未返回推理的接口和旧记录显示为空。上游忽略 stream 返回普通 JSON 时整包兼容；若拒绝流式请求则记录错误，不自动补发付费请求。

`v2_logs` 在 schema 9 追加 `reasoning` 和 `observation` 两列，既有正文/日志不重写。`observation` 记录调用 ID、发起稿位、生成/提问/答复/续写类型和传输类型。窗口以作品+章节+运行过滤，并用 `observation_only=1` 不重复传输长提示词。样本/Bot 仍走既有非流式流程，本轮窗口覆盖六阶及其辅助节点、上位答疑；不启用新模型思考参数、不修改稿位提示词版本。

观察窗口默认“分块阅读”：空行分段、独立分隔线分区、标题/列表/引用分层，代码围栏保持文字。`observationText.ts` 只排版已脱敏的日志文本；原始视图与导出保持原始字段，不解码稿件 JSON 或字面 `\n`。流式未结束的尾行立即以原文显示，收到换行或调用结束后才判定语法；不要按 SSE 分片切段或对未完整的分隔符提前解释。区块 key 用原文字偏移，后续追加保持既有区块；关闭跟随后不主动滚动。

定稿的模型响应含 `content` 与核对记录，编辑器只接收正文。证据必须在正文精确定位；仅格式校验失败且原输入仍有效时，才可本地重新校验保留响应。恢复必须保持正文、旧运行与旧日志，不能跳过证据校验或自动签收。

## 排查顺序

- 输入没有接上：先看 `input_handoffs` 的缺失/过期/空稿标记，再看最新 revision 与实际日志的输入版本；不要只看所选历史稿的 `parent_ids`。
- 动作链变成正文：看该次日志中的 system/user prompt 和提示词版本；确认 `_SYSTEM` 与 `build_prompt` 没有相互矛盾，模型实际收到的是新规则。
- 场景批注没有传到声线：看场景 `review.kind=dialogue` 和 `dialogue_notes`，再查声线日志的“场景对白批注交接”；不要只看 `artifact.content`。`INCOMPLETE_SCENE` 需检查日志原始 JSON 和锚点，不能将失败响应直接当正文保存。
- 原句定位失效：修辞改写导致 `context_required` 属正常提示，声线按语境定位；人工改稿的 `needs_review` 表示旧意图待复核，不应清掉状态冒充核对通过。
- C1e 与正文含混混淆：先看 `coverage.dialogue_attribution` 及侧车条目的复核状态。缺归属仅说明规则检查覆盖不足；`DIALOGUE_AMBIGUOUS` 是模型警告。对白归属不产生 acquisition，历史无侧车仍用旧抽取逻辑。
- token 超限：先看 `CONTEXT_TOKEN_BUDGET` 的估算、预留及配置窗口，核实当前路由模型容量；不擅自削掉设定/底稿或自动追加付费调用。账单缺失必须显示未知。
- 正文定稿失败：先看运行错误码和保留的原始输出，区分网络失败、协作阻塞、待作者裁决和 `INCOMPLETE_FINAL`。不要用删掉校验或清空历史来掩盖失败。
- 页面与源码不一致：核对 `web/dist` 是否已构建，以及 `data/launcher-state.json` 的签名是否与当前后端源码一致；不要直接篡改状态文件假装已加载新版。
- 思考窗口为空：核对当前调用的 `observation.transport` 与 `reasoning_source`，确认上游是否实际提供可显示文本。窗口不会打开模型未启用的思考模式，也不能从正文或加密签名反推思考。旧日志留空是正常兼容。
- 流式接收失败：看原调用日志中保留的正文/推理片段及错误。缺结束标记、截断、过滤、事件错误不能当成功；取消为合作式，等待网络返回/超时后停止，不承诺上游立刻停止计费。
- SSE 大量细分事件触发响应过大：封装传输上限为64MiB，单事件上限8MiB，解码后的正文+上游推理文本仍为8MiB；不能把重复事件头的体积等同于正文体积。六阶日志 observation 的 `wire_bytes/text_bytes` 区分二者，结束标记、超时、取消和不完整输出的拒绝规则保持不变。
- Bot 汇报与实际稿件不符：看步骤 result 的 `run_id`、`handoff.status`、`source_artifacts`、`content` 和 `review_reports`。partial/missing/stale 不等于定稿完成；路由缺失应在派工前提示，不能从旧任务取定稿兜底。
- 正常刷新导致 Bot 报输入冲突：检查 `bot_context._workflow_state` 的语义归一化。默认工作流创建和派生 stale 缓存刷新不得改变等价快照；真正的章稿、作者决定、资料和记忆变化仍必须失效。
- Bot 选择后没有继续：区分澄清回答与专业确认；回答必须对应本轮问题，确认绑定具体版本。查看 `author_response.next_task_id` 和 `author_context`，不要以“继续”文字猜测批准。
- Bot 报 JSON 错误：先查父任务日志的 `observation.response_error`、原始 `output` 与实际 usage；`response_complete` 只说明传输完整。多余括号和“派工同时夹带问题”是不同故障，不能删括号或丢问题来强行执行。最新一轮尚未派工的格式失败可由作者明确点击“重新分析（新调用）”，沿用目标与回答，原失败不改写；不会本地恢复或自动重试。
- 预建空章签收后全书蓝图误过期：`creation_context.valid` 只把有完整已批准后代规划谱系的新增签收及其新增章节记忆视为蓝图实施进度；未关联正文、新增初始记忆、原已用前文改写及原记忆失效仍严格拒绝。章纲/复查和正在生成的任务不使用这一例外，不能直接刷新数据库依赖来消除过期。
- 签收自己或未来章节使已完稿误过期：旧记忆库的 `world_revision` 是全局发布计数，每次签收都会增长。六阶指纹只依据完整设定字段、本章作者输入、实际前文版本和时点记忆；不把纯计数当创作改变。旧格式缓存只在当前全部语义字段匹配时迁移，既有 stale 标记不自动复活，真实设定改写仍失效。

## 复验命令

在项目根目录使用 Python 3.11+；本机解释器路径为 `C:\Users\lenovo\py312\python.exe`。按改动风险选择已有用例，无须为纯注释修改新增重复测试。

```powershell
# 岗位约定与长输入完整性
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_prompt_contracts

# 场景批注分离、改稿定位、跨稿与历史版本隔离
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_dialogue

# 对白归属采用/签收/重启、邻段失效、远章事项与用量边界
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v3_attribution_context tests.test_v2_final_recovery tests.test_v2_protocols tests.test_steward_bookshelf

# 三协议流式、实时日志、跨分片脱敏、取消/中断与旧日志兼容
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_observation tests.test_v2_protocols

# 样本预留日志、满额零调用、失败/取消收口和中断恢复
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_samples

# 动作链保存后原样交给场景稿
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_engine.EngineTestCase.test_action_chain_is_saved_and_handed_to_scene_verbatim_in_sequence

# 输入选择、自动接续、向上提问与定稿恢复，按改动选择
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest tests.test_v2_workflow tests.test_v2_automatic tests.test_v2_hierarchy tests.test_v2_final_recovery

# 完整后端回归；测试数量随代码变化，以本次输出为准
& 'C:\Users\lenovo\py312\python.exe' -X utf8 -m unittest discover -s tests -t .
```

在 `web` 目录执行前端检查。以下浏览器测试使用隔离数据库和本地受控模型，验证流程与版本关系，不证明真实模型的文学质量。

```powershell
npm run build
npm run test:memory-tools
npm run test:transport
npm run test:bot-guidance
node tests/observation-text.test.mjs
node tests/v2-integration.test.mjs
node tests/v2-automatic.test.mjs
node tests/v2-observation.test.mjs
```

涉及设定回填时，另跑 `node tests/steward-bookshelf.test.mjs`。截图和验收记录在 `web/artifacts/`，仅把实际检查过的结果写入交付说明。

Bot记忆纠错复验：`python -m unittest tests.test_bot_guidance tests.test_v3_agent_memory tests.test_v3_memory_coverage tests.test_v3_agent_runtime tests.test_v4_agent_index tests.test_memory_lifecycle`。覆盖真实32个人物/knowledge版本规模、完成流中的非法工具JSON纠正、工具/预算停点的作者指引、单任务授权、来源变化拒绝和子任务标记；普通网络故障保持原失败。完整回归应运行package.json全部test:*，另串行运行v2-automatic、v2-observation、bot-workbench、long-memory、steward-bookshelf、memory-lifecycle、observation-text脚本。当前任务验证目录与命令/结果为 `E:/codex/bot-guidance-20261117/REPORT.md`，构建、截图和临时库只在该目录下的隔离副本生成。

需要保证项目内零测试临时目录或保护正在服务的 `web/dist` 时，在项目外复制排除 data/node_modules/__pycache__/web/dist/.nstest-* 的验证副本，仅链接本机 node_modules，先在副本 `web/` 构建，再跑完整后端（启动器测试依赖 dist）和前端脚本。副本作为 cwd，使 `.nstest-*`、构建、截图均留在隔离目录；不把副本 data/ 用于正式服务。内存紧张时所有检查串行，每个浏览器脚本结束确认其创建的浏览器和隔离后端退出，再运行下一项，不按进程名全局清理。当前第三轮目录为 `E:/codex/fix-p3-20261117/`；第二轮与P1记录分别保留在 `E:/codex/fix-p2-20261117/`、`E:/codex/fix-p1-20261117/`。命令、退出码和限制以 Review 对应修复记录为准。

## 数据与部署

运行数据在 `data/`，主库为 `data/novel_studio.db`。正式库不是测试夹具。需要部署业务修改时，先确认 `v2_runs`、`v2_sample_runs`、`v2_steward_jobs`、`v3_creation_jobs`、`v3_bot_tasks`（迁移前不存在则跳过）无活动任务，再用 SQLite backup API 做一致性备份；直接复制运行中的 `.db` 可能漏掉 WAL 中的数据。

启动命令为 `python launch_studio.py --no-browser --restart`，使用前需选定正确解释器和项目目录。重启后检查健康接口、前端构建与后端签名；不要把“命令成功退出”当成完整部署验证。纯注释和文档改动无需立即重启；注释也参与源码签名，之后启动器提示源码更新是正常的。

备份与历史记录的存在不表示当前稿件有效。若用户改变作者输入，旧稿可以保持内容不变而被正确标为 `stale`，不可为了恢复旧显示状态直接改数据库。

## 后续如何留备注

代码旁只解释容易误改的原因和边界；跨模块规则更新协作合同；入口与排查步骤更新本文件；改动后用相关测试确认。涉及提示词语义的改动再更新 `PROMPT_VERSION`，纯注释改动不更改它。

2026-11-14 已完成动作链职责与交接升级，相关验证记录见协作合同。真实模型在具体长篇中的动作链质量仍需通过作者实际生成与审阅评价，不能由受控测试代替。接手时如有新的用户任务或未完成改动，先核对当前源码与日志，再决定下一步。

同日维护备注补充的验证：23 项提示词与动作链交接测试通过，TypeScript 类型检查通过；与修改前备份比较，三个 Python 文件的 AST 和画布去注释后的编译输出一致。本轮仅补注释与文档，没有修改模型提示词或业务行为，没有重启服务或发起模型生成。

随后完成导演台本思维升级：提示词版本为 `writing-hierarchy-2026-11-14-director-action`，275 项后端回归、生产构建和两套浏览器流程通过，服务已更新且部署前后业务数据一致。当前仍未增加自动回改上游或动作链语义校验器；真实模型文学效果待实际生成评价。详细范围与备份位置见协作合同对应记录。

同日继续完成场景接收与对白批注交接：当前提示词版本为 `writing-hierarchy-2026-11-14-scene-dialogue`。290 项完整后端测试、生产构建与两套浏览器流程通过；批注桌面/手机截图已检查。服务已更新，健康、源码签名、前端构建及 21 张业务表保留均已核对。本轮无真实作品生成，既有章节未重跑；完整边界、验证与备份位置见协作合同“场景成文与对白批注交接”。

同日增加“模型思考”窗口：302 项完整后端回归、生产构建、观察窗口/六阶交接/全自动三套浏览器流程通过；随后补全过滤与工具暂停结束原因，69 项相关后端复验通过。桌面/手机窗口截图已检查。日志 schema 从 8 升至 9，仅追加 `reasoning`、`observation`，21 张表的全部既有字段数据核对一致（仅 schema 版本记录按预期更新）。服务健康、前后端签名和构建已核对；未调用真实模型。备份与部署检查位于 `E:/codex/model-observation-upgrade-20261114-231119/`。此轮未改变成文提示词版本。

同日优化观察窗口分隔符阅读：TypeScript/生产构建、`observation-text.test.mjs`、`v2-observation.test.mjs` 与 `v2-integration.test.mjs` 通过；桌面/手机截图已检查。新增覆盖分隔符跨快照、围栏内字面文本、原文/导出一致、HTML 只作文本、已完成区块 DOM 保留与暂停跟随位置。已核对运行服务健康及实际提供的 9 个前端文件 SHA-256 与构建一致，原后端进程继续运行。本轮仅改前端排版，无后端、提示词或数据库迁移，未发起真实模型生成。修改前文件和前端构建备份：`E:/codex/observation-readability-20261114-234249/`。

2026-11-15 封存 v0.2 并初始化 v0.3 开发版：快照在 `E:/codex/novel-studio-v0.2-snapshot-20261115-000500/`，233 个文件、21 张表已完成备份完整性及独立解包验证。34 项接口/启动器测试、构建、六阶浏览器验收和分隔符单测通过，桌面/手机画布已检查。服务已切到产品 0.3.0，旧健康接口保留 0.1.0；重启前后 21 张表内容一致，9 个前端文件与源码签名一致，重复启动复用。无真实模型调用、schema 或提示词变化。具体升级边界见 `V0.3_DEVELOPMENT.md`，尚未增加新的 v0.3 创作功能。

2026-11-15 随后部署主编第一阶段：全书/纲节/当前节章纲、作者确认、交接到六阶、反馈诊断和独立定稿复查已接通。最终 320 项后端回归、生产构建、五套相关浏览器流程和分隔符单测通过；主编桌面/手机页面已检查。正式服务等待活动任务结束、重新备份最新路由后更新；24 张表既有数据、12 个前端文件和后端签名已核对。详细合同、限制及证据见 `V0.3_CREATION_WORKSPACE.md` 和 `V0.3_DEVELOPMENT.md`。目前仍是人工确认模式，未实现全书自动连写或自动局部返工。

同日按作者要求部署 Bot 总调度：默认 Bot 页接收自然语言目标，真实委派专业任务，主编转为专业设计与成果工作区；旧 Bot 功能保留在“设定与记忆”。346 项后端测试、构建和五套相关浏览器流程通过，桌面/手机已检查。schema 11 新增父任务表，24 张既有表数据、14 个前端文件和源码签名核对通过。派工租约与内部分发参数不可从 HTTP body 传入；未来新增专业启动入口须同步 `activity.assert_bot_access`，新子任务在原事务中 `bind_child`。预算、取消、确认边界及备份见 `BOT_SUPERVISOR.md` 与 `V0.3_DEVELOPMENT.md`。

同日清理旧入口：主导航仅保留五项，默认 Bot；作品/记忆资料移入主编/Bot，模型与日志改为工具入口。旧四层和旧模型设置窗口退出构建，历史稿件改只读归档。暂存构建、九套相关浏览器验收与手机工具可见性通过，正式页面只读核对通过。14 个发布文件哈希匹配，后台不重启、数据库不迁移。具体入口、旧深链接和历史 UI 测试的保留边界已合并到上文“保留的兼容与入口约定”；旧测试命令不得冒充当前界面验收。

同日按作者要求暂停手机端更新，重点转向 Agent 配合与调用。第一批后端修复六阶 → Bot 的实际正文/审阅回执、接续路径路由预检、异常步骤终态和汇总期间的版本复核。355 项完整后端回归通过（Bot 专项 35 项），完整向上问答再回传 Bot 的用例通过。部署前无活动任务并做一致性备份；25 张表既有数据不变、schema 11 不变、前端构建不变。合同在 `BOT_SUPERVISOR.md`，证据和备份在 `V0.3_DEVELOPMENT.md` 本轮记录。后续优先协作链，不因维护惯性继续增加手机布局或视觉功能。

同日完成 Bot 内统一操作：推荐/自定义回答、版本确认、裁判决定、正文签收和记忆确认不再要求跳主页面；专业功能在 Bot 面板复用。作者上下文与回答在已有步骤 JSON 留痕，明确选择才调用原审批接口。376 项后端回归、暂存构建和六套相关浏览器流程通过，桌面截图已检查；25 张表既有数据、14 个新前端文件与签名核对通过，schema 11 未变。当前 Bot 提示词 v4，包含剧情推荐和协作澄清。输入守卫区分本地 `bot-panel` 切换、实际作品切换与新一轮提交，修改时须保留此区别。具体合同、限制和备份见 `BOT_SUPERVISOR.md` 与 `V0.3_DEVELOPMENT.md`。

随后定位作者选项回答后的 JSON 失败：上游在 arguments 后多关外层括号，且同时派工与提问，不能通过删括号绕过合同。Bot 提示词现为 v5，补充严格输出和阻塞问题约定；格式失败显示行列并保留原文、实际用量与传输信息。最新一轮首次派工前可由作者点击“重新分析（新调用）”，完整沿用上下文与讨论/执行模式，原任务不修改，不自动付费重试。382 项后端回归、暂存构建和桌面 Bot 完整流程通过；正式只读页面核对零写请求，25 张表数据、schema 11、14 个构建文件及源码签名通过。备份和证据见 `E:/codex/bot-json-fix-20261115/`。

同日完成《北国风光》真实受监督三章试行：6048汉字（含标点换行7518字符），调用59/60次，已停止。当前Bot提示词v7；新增父/旧稿参数预检、分类型回执、已采用记忆状态、蓝图实施进度判定、精确采用映射、语义指纹和SSE独立限额，后续审阅错误会显示真正的解析或引文原因。393项全量回归、最终诊断文案相关65项通过；真实桌面只读核验正文hash一致、零写请求。schema11、25表保持，模型路由与密钥未改。

试行仍暴露人工依赖：元数据格式不稳定、关键状态/说话人抽取不足、字数波动、独立专业恢复未自动归并旧Bot父任务。两次审阅元数据修正明确为manual，模型正文原样保存；不能把这次监督成功说成无人值守。第一章旧误过期来源不复活，使用逐字相同的签收归档；前两章代理技术签收供跨章输入，第三章留待用户验收。完整记录、前后快照与最终手稿在 `E:/codex/beiguo-trial-20261115/`，从 `试行记录.md` / `TRIAL_LOG.md` 接手，避免重复付费生成。

同日完成对白归属与持久化升级：六阶提示词为 `writing-hierarchy-2026-11-15-attribution`，声线/定稿只补归属增量，采用时绑定宿主正文版本，人工邻段变化触发对应复核。记忆库区分抽取不足、模型归属疑点与知情冲突，不自动赋予角色知识。完整当前底稿继续传递，上位重复文字去重；语义记忆按时点/到期/触发词装配，实际 usage 与保守估算分开。429 项全量后端回归、构建、五套受控浏览器流程和分隔符单测通过；画布明确保存与 Bot 流程用最终构建复验。正式 schema 11 → 13，保留原未接运行时的 Agent 外部记忆数据层并新增归属表，原 25 表数据、健康/源码签名与 23 个暂存发布文件核对通过。无真实模型调用，原三章未重跑；尚无超长章自动切分/续写或 Agent 自主工具检索。来源、备份、边界和验证日志见 `V0.3_DEVELOPMENT.md` 最新记录及 `E:/codex/dialogue-memory-upgrade-20261115/`。
