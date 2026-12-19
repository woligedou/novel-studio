"""按已有成果投影制作进度；读取不创建工作流、不批准候选、不刷新失效缓存。"""
from __future__ import annotations

from .. import repo
from ..errors import ApiError
from ..util import canonical_json, sha256_text
from . import creation_context as context, graph, store, workflows
from . import steward
from .agent_memory import source_valid


STAGES = (
    ("skeleton", "骨架"), ("action", "演进"), ("scene", "场景"),
    ("rhetoric", "修辞"), ("voice", "声线"),
    ("actor", "人物审阅"), ("judge", "裁判与作者决定"), ("final", "定稿"),
)
STOPPED = {"failed", "cancelled", "interrupted", "paused", "awaiting_author", "budget_exhausted"}


def step(sid, label, status, detail, target, *, optional=False):
    return dict(id=sid, label=label, status=status, detail=detail, target=target, optional=optional)


class Progress:
    def __init__(self, conn, pid):
        self.conn, self.pid = conn, pid
        self.project = steward.project(conn, pid)
        self.revisions = [dict(r) for r in conn.execute(
            "SELECT * FROM v3_creation_revisions WHERE project_id=? ORDER BY revision DESC,rowid DESC", (pid,))]
        self.jobs = [dict(r) for r in conn.execute(
            "SELECT * FROM v3_creation_jobs WHERE project_id=? ORDER BY rowid DESC", (pid,))]
        self.links = [dict(r) for r in conn.execute(
            "SELECT * FROM v3_creation_links WHERE project_id=?", (pid,))]
        self.chapters = [dict(r) for r in conn.execute(
            "SELECT * FROM chapters WHERE project_id=? ORDER BY number", (pid,))]
        self.by_chapter = {c["id"]: c for c in self.chapters}
        self.memories = steward.active_memories(conn, pid)
        self.planning_candidate = conn.execute(
            "SELECT * FROM v2_steward_jobs WHERE project_id=? AND kind='planning' ORDER BY rowid DESC LIMIT 1",
            (pid,)).fetchone()
        self.validity = {}
        self.groups, self.arc_steps, self.section_work = [], [], []
        self.seen_chapters = set()

    def valid(self, row):
        if row["id"] not in self.validity:
            self.validity[row["id"]] = context.valid(self.conn, row)
        return self.validity[row["id"]]

    def plan_rows(self, scope):
        rows = [r for r in self.revisions if r["scope_key"] == scope]
        active = next((r for r in rows if r["status"] == "approved"), None)
        # 新候选仍待决定；被拒候选不撤销作者此前已批准的正式版本。
        current = next((r for r in rows if r["status"] in {"proposed", "approved"}), None)
        return current or (rows[0] if rows else None), active

    def plan_step(self, sid, label, kind, scope, *, parent=None, target_key=None):
        current, active = self.plan_rows(scope)
        target = dict(view="creation", kind=kind)
        if parent:
            target["parent_id"] = parent
        if target_key:
            target["target_key"] = target_key
        if current:
            target["revision_id"] = current["id"]
        job = next((j for j in self.jobs if j["scope_key"] == scope), None)
        if job and job["status"] == "running":
            status, detail = "running", "正在生成，完成后仍需作者确认。"
        elif current:
            valid, why = self.valid(current)
            if current["status"] in {"rejected", "superseded"}:
                status, detail = "missing", "最近候选已拒绝或被替代，尚无可用确认版本。"
            elif not valid:
                status, detail = "stale", why
            elif current["status"] == "approved":
                status, detail = "complete", f"已确认第 {current['revision']} 版。"
            else:
                status, detail = "generated", f"已生成第 {current['revision']} 版，待作者确认。"
                if active and self.valid(active)[0]:
                    detail += f" 当前仍沿用已确认第 {active['revision']} 版。"
        elif job and job["status"] in STOPPED:
            status, detail = "blocked", "最近任务未完成，请查看任务记录并处理后继续。"
        else:
            status, detail = "missing", "尚未生成。"
        return step(sid, label, status, detail, target), active or current

    def material(self, key, label, saved, candidate=None):
        target = dict(view="plan", material=key)
        if saved:
            return step(f"book:{key}", label, "complete", "作者资料已保存。", target, optional=True)
        job = self.planning_candidate
        if job and job["status"] == "completed" and store.loads(job["result"], {}).get("settings", {}).get(key):
            ok = job["baseline"] == context.project_hash(self.conn, self.pid) and source_valid(self.conn, job["id"])
            return step(f"book:{key}", label, "generated" if ok else "stale",
                        "资料候选已生成，待作者保存采用。" if ok else "候选生成后的作者资料已变化，请重新核对。",
                        dict(view="steward", kind="planning", revision_id=job["id"], material=key), optional=True)
        if candidate:
            ok, why = self.valid(candidate)
            return step(f"book:{key}", label, "generated" if ok else "stale",
                        "专项候选已生成，尚未保存为作者资料。" if ok else why,
                        dict(view="creation", kind="book", revision_id=candidate["id"]), optional=True)
        return step(f"book:{key}", label, "missing", "尚未准备，可在创作规划中继续补充。", target, optional=True)

    def legacy_memory(self, sid, label, kind, cid=None, *, optional=False):
        target = dict(view="steward", kind=kind,
                      material="initial_memory" if kind == "initial" else "chapter_memory")
        if cid:
            target["chapter_id"] = cid
        snapshots = [m for m in self.memories if m["kind"] == kind and m["chapter_id"] == cid]
        job = self.conn.execute(
            "SELECT * FROM v2_steward_jobs WHERE project_id=? AND kind=? AND chapter_id IS ? ORDER BY rowid DESC LIMIT 1",
            (self.pid, kind, cid)).fetchone()
        snapshot = snapshots[-1] if snapshots else None
        if job or snapshot:
            target["revision_id"] = job["id"] if job else snapshot["job_id"]
        if snapshot and (not job or job["id"] == snapshot["job_id"]):
            return step(sid, label, "complete" if snapshot["valid"] else "stale",
                        f"已确认 {len(snapshot['entries'])} 条记忆。" if snapshot["valid"] else "记忆来源已变化，需重新整理确认。",
                        target, optional=optional)
        if job:
            try:
                valid = steward._baseline(self.conn, self.pid, kind, cid)[-1] == job["baseline"]
                valid = valid and source_valid(self.conn, job["id"])
            except ApiError:
                valid = False
            if not valid:
                status, detail = "stale", "记忆来源已变化，旧候选不能继续使用。"
            elif job["status"] == "running":
                status, detail = "running", "正在整理记忆。"
            elif job["status"] == "completed":
                status, detail = "generated", "记忆候选已生成，待作者确认采用。"
            else:
                status, detail = "blocked", "记忆整理尚未完成，请查看任务记录。"
        else:
            status, detail = "missing", "尚未整理确认记忆。"
        return step(sid, label, status, detail, target, optional=optional)

    def build(self):
        direction, direction_row = self.plan_step("book:direction", "故事方向", "direction", "direction")
        book, book_row = self.plan_step("book:plan", "全书规划", "book", "book",
                                       parent=direction_row["id"] if direction_row else None)
        book_data = store.loads(book_row["content"], {}) if book_row else {}
        opinions = book_data.get("specialist_opinions", [])
        characters = book_row if any(o.get("role") == "character_planner" for o in opinions) else None
        world = book_row if any(o.get("role") == "world_planner" for o in opinions) else None
        p = self.project
        steps = [
            direction,
            self.material("characters", "人物资料", bool(p["characters"]), characters),
            self.material("world", "世界设定", bool(p["world"].strip()), world),
            self.material("outline", "作者大纲资料", bool(p["outline"].strip())),
            book,
            self.legacy_memory("book:initial_memory", "初始记忆确认", "initial", optional=True),
        ]
        if book_data.get("threads"):
            ok = book_row and self.valid(book_row)[0]
            steps.insert(5, step("book:threads", "伏笔与兑现计划",
                "complete" if ok and book_row["status"] == "approved" else "generated" if ok else "stale",
                f"已列出 {len(book_data['threads'])} 条全书伏笔计划；随全书规划确认。",
                dict(view="creation", kind="book", revision_id=book_row["id"]), optional=True))
        self.groups.append(dict(id="book", title="全书准备", scope="book", steps=steps))
        summary = self.character_summaries()
        if summary:
            steps.append(summary)
        if book_row:
            for index, arc in enumerate(book_data.get("arcs", []), 1):
                self.arc(book_row, arc, index)
        for chapter in self.chapters:
            if chapter["id"] not in self.seen_chapters:
                self.chapter(chapter, None, "未关联当前纲节；保留原章节顺序。")
        # 必须先完成全书所有纲节；随后按节的章纲、交接、正文循环推进。
        has_planning = any(r["kind"] in {"direction", "book", "arc", "chapters"} for r in self.revisions)
        legacy_prose = any(c["content"].strip() for c in self.chapters)
        ordered = [direction, book, *self.arc_steps] if has_planning or not legacy_prose else []
        unlinked = [g for g in self.groups if g["scope"] == "chapter" and not g.get("parent_id")]
        actual_links = {link["chapter_id"] for link in self.links}
        inserted_legacy = set()
        for item in self.section_work:
            if (item["id"].endswith(":plan") and item["target"].get("kind") == "chapters"
                    and not item["target"].get("revision_id")):
                # 默认新章纲排在现有章节之后，旧章未签收时不能把作者带到必然拒绝的生成入口。
                for group in unlinked:
                    cid = group["chapter_id"]
                    if cid not in actual_links and cid not in inserted_legacy:
                        ordered.extend(self.chapter_work(group))
                        inserted_legacy.add(cid)
            ordered.append(item)
        for group in self.groups:
            if (group["scope"] == "chapter" and not group.get("parent_id")
                    and group["chapter_id"] not in inserted_legacy):
                ordered.extend(self.chapter_work(group))
        pending = next((s for s in ordered if s["status"] != "complete" and not s.get("optional")), None)
        all_steps = [s for g in self.groups for s in g["steps"]]
        return dict(project_id=self.pid, groups=self.groups,
                    summary=dict(total=len(all_steps),
                                 complete=sum(s["status"] == "complete" for s in all_steps),
                                 generated=sum(s["status"] == "generated" for s in all_steps),
                                 stale=sum(s["status"] == "stale" for s in all_steps)),
                    next_step=dict(step_id=pending["id"], label=pending["label"], reason=pending["detail"],
                                   target=pending["target"]) if pending else None)

    def character_summaries(self):
        from .character_progress import SPECIALIST, VERSION, specialist_key
        rows = self.conn.execute(
            "SELECT id,result,baseline FROM v2_steward_jobs WHERE project_id=? AND kind=? AND status='completed' "
            "ORDER BY rowid DESC", (self.pid, SPECIALIST)).fetchall()
        if not rows:
            return None
        known, verified = set(), 0
        for row in rows:
            data = store.loads(row["result"], {})
            before, holder = data.get("before"), data.get("holder")
            if not before or not holder or (before, holder) in known:
                continue
            known.add((before, holder))
            cached = self.conn.execute(
                "SELECT p.content FROM v3_progress_lookup l JOIN v3_character_progress p ON p.version=l.version "
                "WHERE l.project_id=? AND l.before_chapter=? AND l.contract=?", (self.pid, before, VERSION)).fetchone()
            # 仅使用仍被来源触发器保留的当前查找指针；总览不重建派生总结。
            if cached:
                source = store.loads(cached["content"], {}).get("source_version")
                verified += bool(source and row["baseline"] == specialist_key(self.pid, before, holder, source))
        return step("book:character_progress", "角色进度总结",
                    "complete" if known and verified == len(known) else "blocked",
                    f"已保留 {len(known)} 份人物时点总结，{verified} 份来源已核实。"
                    + ("其余需在总结页核对当前来源。" if verified < len(known) else ""),
                    dict(view="steward", kind=SPECIALIST, revision_id=rows[0]["id"], material="character_progress"),
                    optional=True)

    def arc(self, book, arc, index):
        gid = f"arc:{book['id']}:{arc['key']}"
        item, row = self.plan_step(gid + ":plan", "纲与全部节规划", "arc", gid,
                                  parent=book["id"], target_key=arc["key"])
        self.arc_steps.append(item)
        self.groups.append(dict(id=gid, title=f"第 {index} 纲 · {arc['title']}", scope="arc",
                                parent_id="book", steps=[item]))
        if row:
            for number, section in enumerate(store.loads(row["content"], {}).get("sections", []), 1):
                self.section(row, section, number, gid)

    def section(self, arc, section, number, parent):
        gid = f"section:{arc['id']}:{section['key']}"
        scope = f"chapters:{arc['id']}:{section['key']}"
        plan, row = self.plan_step(gid + ":plan", "本节章纲", "chapters", scope,
                                  parent=arc["id"], target_key=section["key"])
        if plan["status"] == "missing":
            try:
                context.require_section_turn(self.conn, self.pid, arc, section["key"])
            except ApiError as exc:
                plan.update(status="blocked", detail=exc.message)
        steps = [plan]
        work = [plan]
        data = store.loads(row["content"], {}) if row else {}
        links = {l["plan_key"]: l["chapter_id"] for l in self.links if row and l["revision_id"] == row["id"]}
        if row:
            entries = data.get("chapters", [])
            ready = (row["status"] == "approved" and self.valid(row)[0])
            linked = sum(key in links and links[key] in self.by_chapter for key in (x["key"] for x in entries))
            state = "complete" if ready and linked == len(entries) and entries else "missing" if ready else "blocked"
            detail = f"已关联 {linked}/{len(entries)} 章。" if ready else "先确认当前有效章纲，再交给六阶。"
            handoff = step(gid + ":handoff", "章纲交给六阶", state, detail,
                           dict(view="creation", kind="chapters", revision_id=row["id"],
                                parent_id=arc["id"], target_key=section["key"], material="handoff"))
            steps.append(handoff)
            work.append(handoff)
        self.groups.append(dict(id=gid, title=f"第 {number} 节 · {section['title']}",
                                scope="section", parent_id=parent, steps=steps))
        self.section_work.extend(work)
        for entry in data.get("chapters", []):
            cid = links.get(entry["key"])
            if cid in self.by_chapter:
                group = self.chapter(self.by_chapter[cid], gid, "")
                self.section_work.extend(self.chapter_work(group))

    def chapter_work(self, group):
        chapter = self.by_chapter[group["chapter_id"]]
        steps = [s for s in group["steps"] if not s.get("optional")]
        cid = chapter["id"]
        has_artifact = self.conn.execute(
            "SELECT 1 FROM v2_artifacts WHERE project_id=? AND chapter_id=? LIMIT 1",
            (self.pid, cid)).fetchone()
        # 手写/导入正文不必补跑不存在的稿位；缺项照列，下一步尊重已有正文。
        if chapter["content"].strip() and (not has_artifact or (
                chapter["committed_revision"] == chapter["revision"] and not chapter["needs_review"])):
            return [s for s in steps if s["id"] in {
                group["id"] + ":commit", group["id"] + ":extract", group["id"] + ":memory"}]
        return steps

    def effective_artifacts(self, cid, workflow):
        rows = list(self.conn.execute(
            "SELECT a.id,a.parent_ids,a.stale,d.source_id FROM v2_artifacts a "
            "LEFT JOIN v3_agent_memory_dependencies d ON d.source_id=a.id "
            "WHERE a.project_id=? AND a.chapter_id=? ORDER BY a.rowid", (self.pid, cid)))
        invalid = {r["id"] for r in rows if r["stale"]}
        for row in rows:
            if invalid.intersection(store.loads(row["parent_ids"], [])) or (
                    row["source_id"] and not source_valid(self.conn, row["id"])):
                invalid.add(row["id"])
        baseline_changed = bool(workflow and not workflows.fingerprint_matches(
            self.conn, self.pid, cid, workflow["input_fingerprint"]))
        latest = store.latest_artifacts_for(self.conn, cid)
        return {a["node_id"]: dict(a, stale=a["stale"] or baseline_changed or a["id"] in invalid) for a in latest}

    def chapter(self, chapter, parent, detail):
        cid = chapter["id"]
        self.seen_chapters.add(cid)
        gid = f"chapter:{cid}"
        workflow = store.workflow_row(self.conn, cid)
        current = self.effective_artifacts(cid, workflow)
        graph_value = store.loads(workflow["graph"], graph.default_graph()) if workflow else graph.default_graph()
        nodes = set(graph.plan_nodes(graph_value, "skeleton", True))
        running = self.conn.execute(
            "SELECT current_node,node_id,status FROM v2_runs WHERE project_id=? AND chapter_id=? "
            "ORDER BY rowid DESC LIMIT 1", (self.pid, cid)).fetchone()
        link = context.chapter_link(self.conn, self.pid, cid)
        plan_status = "complete" if chapter["plan"].strip() else "missing"
        plan_detail = "章计划已保存。" if chapter["plan"].strip() else "尚未准备章计划。"
        if link and not link["valid"]:
            plan_status, plan_detail = "stale", link["reason"] or "关联章纲尚未确认或已失效。"
        steps = [step(gid + ":plan", "章计划", plan_status, plan_detail,
                      dict(view="write", chapter_id=cid, material="plan"))]
        for node, label in STAGES:
            artifact = current.get(node)
            optional = node not in nodes
            target = dict(view="canvas", chapter_id=cid, node_id=node)
            if running and running["status"] == "running" and (running["current_node"] or running["node_id"]) == node:
                status, text = "running", "此稿位正在生成。"
            elif artifact and artifact["stale"]:
                status, text = "stale", "上游输入或来源已变化，旧成果待更新。"
            elif artifact and artifact["content"].strip():
                review = artifact.get("review") or {}
                if review.get("valid") is False or (node in {"actor", "judge"} and not review.get("valid")):
                    status, text = "blocked", "已保留输出，但尚未通过交付校验。"
                elif node == "judge" and workflows.unresolved_blocking(self.conn, artifact):
                    status, text = "generated", "裁判报告已生成，重大问题待作者决定。"
                else:
                    status, text = "complete", f"已生成有效第 {artifact['revision']} 版。"
            elif running and running["status"] in STOPPED and (running["current_node"] or running["node_id"]) == node:
                status, text = "blocked", "任务停在此稿位，请查看保留记录后继续。"
            else:
                status, text = "missing", "尚未生成。"
            if node == "final" and status == "missing" and "judge" in nodes:
                judge = current.get("judge")
                if not judge or judge["stale"] or not (judge.get("review") or {}).get("valid"):
                    status, text = "blocked", "当前画布启用裁判，请先取得当前有效裁判报告。"
                elif workflows.unresolved_blocking(self.conn, judge):
                    status, text = "blocked", "裁判提出的重大问题尚需作者决定。"
            steps.append(step(gid + ":" + node, label, status, text, target, optional=optional))
        eligible = {r["chapter_id"] for r in repo.committed_sources(self.conn, self.pid, metadata_only=True)[0]}
        committed = (chapter["committed_revision"] is not None and chapter["revision"] == chapter["committed_revision"]
                     and not chapter["needs_review"] and cid in eligible)
        has_commit = chapter["committed_revision"] is not None
        if committed:
            status, text = "complete", f"当前正文 r{chapter['revision']} 已签收。"
        elif has_commit or chapter["needs_review"]:
            status, text = "stale", "当前正文或前文已变化，需重新检查并签收。"
        elif chapter["content"].strip():
            status, text = "generated", "正文已保存，尚未签收当前版本。"
        else:
            status, text = "missing", "先完成并采用正文，再检查签收。"
        # 手工写作仍展示六阶缺项，但已签收正文不反推各稿位已经生成。
        steps.append(step(gid + ":commit", "正文检查与签收", status, text, dict(view="write", chapter_id=cid)))
        steps.extend(self.chapter_memory(chapter, committed, gid))
        review = next((r for r in self.revisions if r["kind"] == "review" and
                       store.loads(r["dependencies"], {}).get("artifact", {}).get("chapter_id") == cid), None)
        if review:
            ok, why = self.valid(review)
            steps.append(step(gid + ":review", "定稿独立复查", "complete" if ok else "stale",
                              "复查报告已生成，意见由作者处理。" if ok else why,
                              dict(view="creation", kind="review", chapter_id=cid, revision_id=review["id"]), optional=True))
        settings = store.loads(workflow["settings"], {}) if workflow else {}
        for name, kind, label in (("style_sample", "style", "文风样本"), ("voice_samples", "voice", "声线样本")):
            count = self.conn.execute(
                "SELECT count(*) FROM v2_samples WHERE project_id=? AND chapter_id=? AND kind=? AND trim(content)!=''",
                (self.pid, cid, kind)).fetchone()[0]
            if settings.get(name) or count:
                selected = bool(settings.get(name))
                steps.append(step(gid + ":" + name, label, "complete" if selected else "generated",
                                  "样本已保存至当前工作流。" if selected else f"样本库已有 {count} 份，待选择采用。",
                                  dict(view="canvas", chapter_id=cid, material="samples"), optional=True))
        result = dict(id=gid, title=f"第 {chapter['number']} 章 · {chapter['title'] or '未命名章节'}",
                      scope="chapter", chapter_id=cid, detail=detail, steps=steps)
        if parent:
            result["parent_id"] = parent
        self.groups.append(result)
        return result

    def chapter_memory(self, chapter, committed, gid):
        cid = chapter["id"]
        target = dict(view="memory", chapter_id=cid, material="chapter_memory")
        job = self.conn.execute(
            "SELECT * FROM v2_steward_jobs WHERE project_id=? AND chapter_id=? AND kind='extract_v2' "
            "ORDER BY rowid DESC LIMIT 1", (self.pid, cid)).fetchone()
        history = self.conn.execute(
            "SELECT 1 FROM v4_extract_candidates WHERE project_id=? AND chapter_id=? LIMIT 1", (self.pid, cid)).fetchone()
        if not committed:
            status = "stale" if job or history else "blocked"
            text = "正文来源待更新，请先重新检查签收。" if status == "stale" else "先签收当前正文。"
            return [step(gid + ":extract", "章节记忆提炼", status, text, target),
                    step(gid + ":memory", "记忆确认", status, text, target)]
        digest = sha256_text(chapter["content"])
        fingerprint = sha256_text(canonical_json([self.pid, cid, chapter["committed_revision"], digest]))
        dispatch = self.conn.execute(
            "SELECT * FROM v4_extract_dispatch WHERE project_id=? AND chapter_id=? AND source_revision=? "
            "AND content_hash=? ORDER BY rowid DESC LIMIT 1",
            (self.pid, cid, chapter["committed_revision"], digest)).fetchone()
        # 同文重签可能复用旧任务；只有当前签收版的宿主重放回执才能证明已完成。
        replay = bool(dispatch and dispatch["reason"] == "SAME_TEXT_NO_RESEND" and dispatch["job_id"])
        if replay and (not job or job["baseline"] != fingerprint):
            job = self.conn.execute(
                "SELECT * FROM v2_steward_jobs WHERE project_id=? AND chapter_id=? AND id=?",
                (self.pid, cid, dispatch["job_id"])).fetchone()
        if not job:
            legacy = self.legacy_memory(gid + ":memory", "记忆确认", "chapter", cid)
            if legacy["status"] in {"complete", "generated", "stale", "running"}:
                extracted = "complete" if legacy["status"] in {"complete", "generated"} else legacy["status"]
                return [step(gid + ":extract", "章节记忆提炼", extracted,
                             "已有旧版章节记忆整理成果。" if extracted == "complete" else legacy["detail"],
                             legacy["target"]), legacy]
            reason = "尚未提炼当前签收正文。"
            if dispatch and not dispatch["job_id"]:
                reason += " 自动提炼正在等待有效授权或额度，可进入记忆页处理。"
            return [step(gid + ":extract", "章节记忆提炼", "missing", reason, target),
                    step(gid + ":memory", "记忆确认", "blocked", "先完成章节记忆提炼。", target)]
        result = store.loads(job["result"], {})
        if not replay and job["baseline"] != fingerprint:
            status, text = "stale", "现有提炼属于旧签收版本，需更新。"
        elif job["status"] == "running":
            status, text = "running", "正在提炼当前章节。"
        elif job["status"] != "completed" or not result.get("complete"):
            status, text = "blocked", "提炼任务未完整完成，请查看失败段或恢复任务。"
        else:
            status, text = "complete", "当前签收版本已完成全部分段提炼。"
        extracted = step(gid + ":extract", "章节记忆提炼", status, text, target)
        if status != "complete":
            return [extracted, step(gid + ":memory", "记忆确认", "stale" if status == "stale" else "blocked",
                                    text if status == "stale" else "先完成当前版本的全部提炼。", target)]
        candidates = list(self.conn.execute(
            "SELECT e.needs_confirmation,e.status,e.invalidation_status,m.invalidation_status record_invalidation "
            "FROM v4_extract_candidates e LEFT JOIN v4_memory_records m ON m.id=e.record_id AND m.project_id=e.project_id "
            "WHERE e.project_id=? AND e.chapter_id=? AND e.source_revision=?",
            (self.pid, cid, chapter["committed_revision"])))
        stale = sum((r["invalidation_status"] == "stale" or r["record_invalidation"] == "stale")
                    and r["status"] not in {"rejected", "retired"} for r in candidates)
        pending = sum(r["needs_confirmation"] and r["status"] not in {"confirmed", "rejected", "retired"} for r in candidates)
        # 关键变化卡还可能包含在场或删除差异，不能只数候选条目就宣称全已确认。
        from .change_card import card
        changes = card(self.conn, self.pid, cid, expanded=True)
        pending_groups = sum(g["status"] == "pending" for g in changes["groups"])
        if stale:
            status, text = "stale", f"有 {stale} 条记忆来源已失效，需更新后重新确认。"
        elif pending or pending_groups:
            status, text = "generated", f"待确认 {pending} 条关键记忆、{pending_groups} 组变化。"
        else:
            status, text = "complete", "需作者决定的记忆已处理。" if candidates or changes["groups"] else "提炼已完成，无待确认记忆。"
        return [extracted, step(gid + ":memory", "记忆确认", status, text, target)]


def state(db, pid):
    with db.read() as conn:
        from . import plot_store
        if not plot_store.enabled(conn,pid):
            return Progress(conn, pid).build()
        s=plot_store.read(conn,pid)
        preview=plot_store.snapshot(conn,pid)
        stale=preview['hash']!=s['base']['hash']
        labels={'ready':'开始本节','running':'查看本节进度','budget':'补充调用额度','choose_route':'选择路线',
                'choose_candidate':'采用工作稿','decision':'处理裁判问题','awaiting_signature':'核对并签收正文',
                'unknown':'核对发送结果','paused':'继续当前步骤','check_failed':'修复核对','signed':'进入下一节'}
        finished=s['phase']=='signed' and s['index']+1==len(s['plan']['targets']) and not stale
        label='重新核对起点' if stale else '终点归档' if finished else labels.get(s['phase'],'处理剧情问题')
        target=dict(view='steward',kind='plot')
        status='stale' if stale else 'complete' if finished else 'running' if s['phase']=='running' else 'generated'
        detail=s.get('error') or s['target']['goal']
        main=step('plot:work',label,status,detail,target)
        groups=[dict(id='plot',title='剧情区间 · '+s['interval'],scope='section',steps=[main])]
        for v in preview['prefix']:
            cid=v['id']
            groups.append(dict(id='plot:'+cid,title=f"第 {v['number']} 章",scope='chapter',chapter_id=cid,
                steps=[step('signed:'+cid,'查看签收本','complete',f"已签第 {v['revision']} 版",dict(view='write',chapter_id=cid))]))
        n=len(groups)
        return dict(project_id=pid,groups=groups,summary=dict(total=n,complete=n-1+int(finished),generated=int(status=='generated'),stale=int(stale)),
            next_step=None if finished else dict(step_id=main['id'],label=label,reason=detail,target=target))
