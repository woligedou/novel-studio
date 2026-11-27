# v0.1 前后端共享 API 约定

所有 API JSON UTF-8。成功直接返回下列对象，无额外 data 包装。错误 HTTP 400/404/409/422/502，形如 {"error":{"code":"STALE_REVISION","message":"中文消息","details":{}}}。ID 为 string，revision/world_revision 为整数；时间 ISO 字符串。端点以 /api 开头。无 Cookie 登录，本地单用户，绑定 loopback、只接受同源写入，不开放任意跨域。

## 对象

### T3a 作者提炼授权与关键变化卡（2026-11-18）

下表 `P=/api/v2/projects/{pid}`，`C=P/chapters/{cid}/memory-v2`。这些是作者接口，不是模型工具。沿用同源写保护及上述错误外层；作品从路径取得，不能靠 body 覆盖。授权时间为带时区的 ISO 时间；范围为章号闭区间。

| 方法、路径 | 输入 | 成功响应 |
| --- | --- | --- |
| `GET P/extract-grants` | 无 | `{grants:[...]}`，含已过期/撤回项；新作品 `[]`。 |
| `POST P/extract-grants` | `{first_chapter,last_chapter,total_limit,expires_at,chapter_limit?}`，正整数，单章默认 2 | `{grant}`。含 `id,project_id`、范围和上限、`reserved,used,expires_at,revoked_revision`。不发起任务。增额是作者显式另建授权；同章已花额度不清零。 |
| `POST P/extract-grants/{gid}/revoke` | `{}` | `{grant}`，幂等；撤回后释放未发预留，不退已发。 |
| `GET C/change-card` | 可选 `?expanded=0\|1`，默认 0 | `{chapter_id,source_revision,revision,groups,raw_count,group_count,overflow,message,extract_status}`。卡 `revision` 是不透明字符串，不是整数。默认最多 8 组；`expanded=1` 取同一张卡的全部。`overflow` 总为超出 8 的组数。零组时 `message=本章没有待决定的关键变化`；应同时查看 `extract_status`，等待提炼不是“已完成且没有变化”。 |
| `POST C/change-card/decisions` | `{source_revision,expected_revision,group_id,action,changes?,entity_id?}` | 提交后新的默认卡，刷新再操作下一组。同一请求只处理明确选定的一组；服务端不迭代客户端未选组。 |

组为 `{id,kind,scene_id,status,people,items}`，`kind=presence/conflict/secret/lie/reversal/thread`；`items` 含 `item_id,candidate,target,action,people,source,before`，候选另有数字 `revision,status`。`source` 有 `chapter_id,revision,start,end,quote`；`before` 为旧依据对象、判据数组或 null。人物列表是受影响或待消歧的身份，不是人物权限。坐标为 Unicode code point 半开区间。排序按权限疑项/冲突、秘密/谎言、反转/事项，再按引文位置及稳定 ID。

候选组 `action=confirm/modify_confirm/reject/undo`；`changes` 是 `{候选ID:{payload?,evidence?,scene?,story_time?,story_order?}}`，修改后经现有逐条校验。共同涉及多个未决组的条目，只有其他组亦已批准才发布；不能借修改一个组批准另外一个。后章独立核定的谎言判据组可确认、驳回或撤销，不能改写世界判据。在场用 `present/absent` 加具体 `entity_id`，候选转场用 `cut`；也可 `reject/undo`。群体称谓不能展开为任意个人。撤销不能覆盖随后作出的冲突编辑。

`POST /api/projects/{pid}/chapters/{cid}/commit` 原响应增 `extract_status` 和 `warnings` 中 `code=CHAPTER_EXTRACT` 项；只报告签收之后的状态，不等待模型。有任务时用 `GET /api/v2/steward/jobs/{jid}?project_id={pid}` 查看分段、账单及错误。`extract_status` 为 `{status,reason,job_id,required,remaining}`；等待无上游调用，任务失败不改变签收。超额例：`{status:"waiting",reason:"GRANT_QUOTA",job_id:null,required:3,remaining:2}`；无法估算时数值为 null。任务的首次调度回执不随后台完成而改写，请刷新卡或任务。

错误：422 `VALIDATION_ERROR`（参数、身份、引文或动作无效）、`EXTRACT_BUDGET`、`EXTRACT_ROUTE`；404 `PROJECT_NOT_FOUND/GRANT_NOT_FOUND/JOB_NOT_FOUND`；409 `CARD_STALE`、`BOT_BUSY`、`STEWARD_BUSY`、`STALE_MEMORY_SOURCE`、`GRANT_REVOKED/GRANT_EXPIRED/GRANT_QUOTA/GRANT_INACTIVE`、`EXTRACT_STATE/EXTRACT_SOURCE_CHANGED/EXTRACT_VERSION_CHANGED`。无签收版不能取卡；同源保护失败仍走 HTTP 层的原有拒绝。对自动入口，`NO_GRANT` 等预检拒绝是签收成功响应内的等待原因，不是签收 HTTP 错误。无预授权的既有**作者显式**提炼及逐项清单仍可用；这不是免授权自动触发的后门。

Project: {id,title,genre,premise,world,outline,characters,world_revision,created_at,updated_at}。
characters: [{id,name,description}] 是作者计划，不自动代表角色知情。

Chapter: {id,project_id,number,title,plan,content,annotations,revision,content_hash,status,committed_revision,needs_review,updated_at}。
status 为 draft 或 committed；编辑已签收章节会产生新草稿，保留 committed_revision 指向的正式正文。plan/content/annotations 为 string。content_hash 同时覆盖 title/plan/content/annotations 等签收相关载荷，具体序列化由后端统一处理。列表可返回相同对象，首版无需分页。

Check: {id,chapter_id,revision,content_hash,world_revision,verdict,coverage,issues,created_at}。
issues: [{code,severity,message,evidence,payload}]；severity error/warn/info。coverage 与 payload 允许对象。evidence 为 string，可为空。

AISettings: {base_url,model,has_api_key,mode}；mode unconfigured/remote/demo；GET 不返回 api_key。

## 作品与章节

- GET /api/health -> {ok:true,version:"0.1.0"}
- GET /api/bootstrap -> {projects:Project[],active_project_id:string|null,ai:AISettings}
- POST /api/projects {title,genre?,premise?} -> Project
- GET /api/projects/:pid -> {project:Project,chapters:Chapter[]}
- PUT /api/projects/:pid {title,genre,premise,world,outline,characters} -> Project（仅作者规划）
- POST /api/projects/:pid/chapters {title?,plan?} -> Chapter（按本作品顺序 number+1）
- GET /api/projects/:pid/chapters/:cid -> {chapter:Chapter,check:Check|null}
- PUT /api/projects/:pid/chapters/:cid {expected_revision,title,plan,content,annotations} -> Chapter
- POST /api/projects/:pid/chapters/:cid/check {expected_revision} -> Check
- POST /api/projects/:pid/chapters/:cid/commit {expected_revision,check_id,idempotency_key,acknowledge_insufficient:boolean,acknowledgement_reason:string} -> {chapter:Chapter,world_revision,affected_chapters:number[],readiness:"ready"}
- GET /api/projects/:pid/export -> text/markdown，签收章节按 number 排序；Content-Disposition 下载名。
- GET /api/projects/:pid/report -> text/markdown，当前检查报告。

同一作品的 cid 校验归属。正文保存/检查/签收并发须版本校验。检查不更新权威记忆。签收含 error 必须拒绝；warn 或 insufficient 要求 acknowledge_insufficient=true 且非空理由。首版用户人工确认操作为签收来源，服务器在成功事务内记录版本和理由。

## 记忆

- GET /api/projects/:pid/memory?chapter=N&holder=god -> {world_revision,chapter,holder,characters:[{id,name}],facts:object[],events:object[],units:object[],coverage:object,readiness:"ready",empty:boolean}
- holder 为角色 ID 时，同样结构，facts/events 不暴露作者私有信息；角色认知放 units，包含 ref/summary/belief/visible_props/status 等现有库可提供字段。chapter 默认为最后签收章，0/无签收返回明确空数据。

## AI

- GET /api/settings/ai -> AISettings
- PUT /api/settings/ai {base_url,model,mode,api_key?} -> AISettings；不传 api_key 保留，空字符串明确清除。
- POST /api/settings/ai/models {base_url?,api_key?} -> {models:[{id:string}]}。使用当前表单连接信息 GET 上游的 /models，保留 API 路径前缀；也接受以 /models 或 /chat/completions 结尾的地址。不需要 model，不保存设置、不修改正文；不传密钥仅在规范化上游地址与已保存地址一致时复用本机密钥，换上游必须重新提供密钥。只返回上游真实模型 ID，去重并保留上游顺序，不内置候选列表；空列表显式展示，鉴权/接口不存在/限流/超时/格式错误明确提示。禁止跟随重定向或在响应/日志中回显密钥及上游错误正文。
- POST /api/projects/:pid/chapters/:cid/generate {expected_revision,task:"draft"|"revise",instruction:string} -> {candidate_id,chapter_id,revision,world_revision,content,mode:"demo"|"remote",model,context_summary:string}
- generate 不修改草稿/记忆；前端显式采用才通过保存 API 写新草稿，丢弃只清空当前候选。候选响应绑定输入 revision；当前草稿已变化则提示过期，不能直接覆盖。
- 远端调用仅使用用户设置的服务，默认不联网。超时/HTTP错误/空响应应清楚反馈，日志不含 key。普通 chat/completions 非流式即可。demo 必须在 UI 持续标记，并以独立确定性样例服务演示调用链，不能假装智能生成。

接口变更需兼容；后端遇到库字段不一致，在适配层归一化，前端可容忍额外字段。

## 2026-11-11 实现增量

以下为后端已经实现并通过业务测试的兼容扩展。原有端点继续有效。

- POST /api/projects/:pid/activate -> {active_project_id}，保存当前作品选择。
- GET /api/projects/:pid/chapters/:cid/candidates?status=pending|adopted|discarded -> {candidates:Candidate[]}；status 可省略。
- POST /api/projects/:pid/chapters/:cid/candidates/:candidate_id/adopt {expected_revision} -> {chapter,candidate}；校验候选基线后保存为新草稿，revision 增加。
- POST /api/projects/:pid/chapters/:cid/candidates/:candidate_id/discard -> {candidate}；重复丢弃幂等，已采用候选不能丢弃。

候选异常：409 CANDIDATE_NOT_PENDING / CANDIDATE_EXPIRED / CANDIDATE_ALREADY_ADOPTED，404 CANDIDATE_NOT_FOUND。

新增返回字段：
- Project.is_demo: boolean。
- Chapter.extraction: partial|complete；Chapter.extraction_confirmed: boolean；Chapter.committed_at: string|null。
- Candidate.stale、demo、task、status、base_revision、world_revision。
- generate.task、demo；commit.verdict、acknowledged_insufficient、noop、affected_chapter_details（id/number/title）。
- memory.extra（relations/promises/characters/summary 等现有库字段，按视角过滤）。

章节保存请求还接受可选 extraction 与 extraction_confirmed 字段。设置 complete 时须有显式人工确认 extraction_confirmed=true，否则返回 422 EXTRACTION_CONFIRMATION_REQUIRED；partial 会清除确认状态。它们是可写请求字段，不只是展示字段。

实际 verdict 为 clean / issues_found / insufficient。签收是否阻断必须同时检查 issues 中的 error，不能仅按 verdict 判断；非 clean 的允许签收情况仍需承认与理由。生成和保存内容不会自动完成签收。

## 2026-11-12 分层试写增量

- `POST .../chapters/:cid/generate` 的 task 扩展为 `draft | revise | expand | deepen | polish`，原请求兼容。后三项必须传 `parent_candidate_id`，并绑定同章节、同草稿 revision 和同 world_revision 的未丢弃父稿。
- 阶段顺序为 draft/revise → expand → deepen → polish，允许跳过阶段；重跑或分支应选择较早的父稿。同层或逆向父稿返回 422；过期父稿返回 409 `STALE_CONTEXT`。
- 每次调用只产出一个候选，不自动改正文或调用后续阶段。prompt 包含实际输入稿与原始基准稿。失败不插入成功记录，不覆盖既有层稿；上下文在生成期间改变则拒绝迟到结果。
- `GET .../chapters/:cid/candidates` 每项新增 `stage_label`、`trace`；trace 为 null 代表旧记录没有输入快照，不做事后重建。非空 trace 含 `candidate_id`、`parent_candidate_id`、`input_content`、`original_content`、`request_prompt`、`system_prompt`、`elapsed_seconds`。不包含 API key 或 Authorization 头。
- 数据库 schema v2 只新增 `candidate_traces` 表并提升版本元数据，原候选、作品、草稿、签收与设置保持不变。输入输出快照属于敏感作者资料，与原数据库一起本地保存。
- 本扩展是手动分层试验，不包含自动审稿、语义边界验证、模型内部推理、流式输出或完整 Pipeline 2.6。
