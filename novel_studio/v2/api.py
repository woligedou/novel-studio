"""/api/v2 路由表。

App 在 Host/同源/请求体解析之后委托到这里；错误仍由 App 统一转成
``{"error": {code, message, details}}``，避免两套错误格式。
"""

from __future__ import annotations

import re
import urllib.parse

from ..errors import ApiError, not_found, validation
from ..http_api import Response, _json_body
from . import store
from .graph import ROLE_IDS

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class V2Api:
    def __init__(self, service) -> None:
        self.service = service
        self.routes: list[tuple[str, re.Pattern, str]] = []
        self._register()

    def _route(self, method: str, pattern: str, name: str) -> None:
        self.routes.append((method, re.compile("^" + pattern + "$"), name))

    def _register(self) -> None:
        self._route("GET", r"/api/v2/health", "health")
        self._route("GET", r"/api/v2/projects/(?P<pid>[^/]+)/progress", "production_progress")
        bot = r"/api/v2/projects/(?P<pid>[^/]+)/bot"
        self._route("GET", bot, "bot_state")
        self._route('GET', bot+'/plot', 'plot_state')
        self._route('POST', bot+'/plot', 'plot_command')
        long_memory = r'/api/v2/projects/(?P<pid>[^/]+)/long-memory'
        self._route('GET', long_memory+'/navigation', 'navigation_state')
        self._route('POST', long_memory+'/navigation/build', 'navigation_build')
        self._route('GET', long_memory+'/navigation/nodes', 'navigation_nodes')
        self._route('GET', long_memory, 'long_memory_state')
        self._route('POST', long_memory + '/index', 'long_memory_index')
        self._route('GET', long_memory + '/search', 'long_memory_search')
        self._route('GET', long_memory + r'/documents/(?P<did>[^/]+)', 'long_memory_read')
        self._route("GET", r"/api/v2/projects/(?P<pid>[^/]+)/agent-memory", "agent_memory")
        self._route("POST", r"/api/v2/projects/(?P<pid>[^/]+)/agent-memory/rules", "agent_memory_rule")
        self._route("PUT", r"/api/v2/projects/(?P<pid>[^/]+)/agent-memory/rules/(?P<mid>[^/]+)", "agent_memory_rule_update")
        self._route("POST", bot + r"/tasks", "bot_start")
        self._route("POST", bot + r"/tasks/(?P<tid>[^/]+)/cancel", "bot_cancel")
        self._route("POST", bot + r"/tasks/(?P<tid>[^/]+)/respond", "bot_respond")
        creation = r"/api/v2/projects/(?P<pid>[^/]+)/creation"
        self._route("GET", creation, "creation_state")
        self._route("POST", creation + r"/jobs", "creation_start")
        self._route("POST", creation + r"/jobs/(?P<jid>[^/]+)/cancel", "creation_cancel")
        self._route("POST", creation + r"/revisions/(?P<rid>[^/]+)/decision", "creation_decision")
        self._route("POST", creation + r"/revisions/(?P<rid>[^/]+)/materialize", "creation_materialize")
        self._route("GET", r"/api/v2/steward", "steward_state")
        self._route("POST", r"/api/v2/steward/jobs", "steward_start")
        self._route("GET", r"/api/v2/steward/jobs/(?P<jid>[^/]+)", "steward_job")
        self._route("POST", r"/api/v2/steward/jobs/(?P<jid>[^/]+)/cancel", "steward_cancel")
        self._route("POST", r"/api/v2/steward/jobs/(?P<jid>[^/]+)/resume", "steward_resume")
        self._route("POST", r"/api/v2/steward/jobs/(?P<jid>[^/]+)/adopt", "steward_adopt")
        self._route("GET", r"/api/v2/bookshelf/trash", "bookshelf_trash")
        self._route("DELETE", r"/api/v2/projects/(?P<pid>[^/]+)", "bookshelf_delete")
        self._route("POST", r"/api/v2/projects/(?P<pid>[^/]+)/restore", "bookshelf_restore")
        self._route("GET", r"/api/v2/providers", "list_providers")
        self._route("POST", r"/api/v2/providers", "create_provider")
        self._route("PUT", r"/api/v2/providers/(?P<prv>[^/]+)", "update_provider")
        self._route("DELETE", r"/api/v2/providers/(?P<prv>[^/]+)", "delete_provider")
        self._route(
            "POST", r"/api/v2/providers/(?P<prv>[^/]+)/models", "provider_models"
        )
        self._route("POST", r"/api/v2/providers/(?P<prv>[^/]+)/test", "test_provider")
        self._route("GET", r"/api/v2/routes", "get_routes")
        self._route("PUT", r"/api/v2/routes", "put_routes")
        base = r"/api/v2/projects/(?P<pid>[^/]+)/chapters/(?P<cid>[^/]+)"
        grants=r'/api/v2/projects/(?P<pid>[^/]+)/extract-grants'
        branches = r'/api/v2/projects/(?P<pid>[^/]+)/sandbox'
        self._route('GET', branches, 'sandbox_list')
        self._route('POST', branches, 'sandbox_new')
        self._route('POST', branches + r'/(?P<bid>[^/]+)/events', 'sandbox_change')
        self._route('GET',grants,'grant_list'); self._route('POST',grants,'grant_create')
        self._route('POST',grants+r'/(?P<gid>[^/]+)/revoke','grant_revoke')
        self._route('GET',base+r'/memory-v2/change-card','change_card')
        self._route('POST',base+r'/memory-v2/change-card/decisions','change_decision')
        self._route("POST", base + r"/memory-v2/extract", "extract_v2_start")
        self._route("GET", base + r"/memory-v2/checklist", "extract_v2_checklist")
        self._route("GET", base + r"/memory-v2/items", "extract_v2_items")
        self._route("GET", base + r"/memory-v2/records", "extract_v2_records")
        self._route("POST", base + r"/memory-v2/decisions", "extract_v2_decide")
        self._route("GET", base + r"/workflow", "get_workflow")
        self._route("PUT", base + r"/workflow", "put_workflow")
        self._route("GET", base + r"/artifacts", "list_artifacts")
        self._route("POST", base + r"/artifacts", "add_artifact")
        self._route("POST", base + r"/decisions", "add_decision")
        self._route("GET", base + r"/runs", "list_runs")
        self._route("POST", base + r"/runs", "start_run")
        self._route("GET", base + r"/runs/(?P<rid>[^/]+)", "get_run")
        self._route("POST", base + r"/runs/(?P<rid>[^/]+)/cancel", "cancel_run")
        self._route("POST", base + r"/runs/(?P<rid>[^/]+)/recover-final", "recover_final")
        self._route("GET", base + r"/samples", "list_samples")
        self._route("POST", base + r"/samples", "create_sample")
        self._route("POST", base + r"/samples/generate", "start_sample_generation")
        self._route("GET", base + r"/samples/runs/(?P<srid>[^/]+)", "get_sample_run")
        self._route(
            "POST", base + r"/samples/runs/(?P<srid>[^/]+)/cancel", "cancel_sample_run"
        )
        self._route("POST", base + r"/samples/(?P<sid>[^/]+)/select", "select_sample")
        self._route("GET", r"/api/v2/logs", "logs")

    # ------------------------------------------------------------------
    def dispatch(
        self, method: str, path: str, query: str, body: dict
    ) -> Response:
        method = method.upper()
        allowed: list[str] = []
        for route_method, pattern, name in self.routes:
            match = pattern.match(path)
            if not match:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            params = {
                key: urllib.parse.unquote(value)
                for key, value in match.groupdict().items()
            }
            query_data = {
                key: values[-1]
                for key, values in urllib.parse.parse_qs(query).items()
            }
            return self._call(name, params, query_data, body or {})
        if allowed:
            response = _json_body(
                {
                    "error": {
                        "code": "METHOD_NOT_ALLOWED",
                        "message": "方法不允许。",
                        "details": None,
                    }
                },
                405,
            )
            response.headers.append(("Allow", ", ".join(sorted(set(allowed)))))
            return response
        raise not_found("NOT_FOUND", "接口不存在。")

    # ------------------------------------------------------------------
    def _call(
        self, name: str, params: dict[str, str], query: dict[str, str], body: dict
    ) -> Response:
        service = self.service
        if name == 'plot_state':
            return _json_body(service.plot.state(params['pid']))
        if name == 'plot_command':
            return _json_body(service.plot.command(params['pid'],body))
        if name == "production_progress":
            from .production_progress import state
            if query:
                raise validation("制作进度接口不接受查询参数。")
            return _json_body(state(service.db, params["pid"]))
        if name.startswith('sandbox_'):
            from . import story_sandbox as sandbox
            pid = params['pid']
            if name == 'sandbox_list':
                with service.db.read() as conn:
                    return _json_body(sandbox.state(conn, pid))
            if name == 'sandbox_new':
                with service.db.tx() as conn:
                    return _json_body(sandbox.create(conn, pid, body))
            return _json_body(sandbox.change(service, pid, params['bid'], body))
        if name.startswith('grant_'):
            from .extract_schedule import manage
            if query: raise validation('授权接口不接受查询参数')
            return _json_body(manage(service.db,params['pid'],name[6:],body,params.get('gid')))
        if name in ('change_card','change_decision'):
            from . import change_card
            pid,cid=params['pid'],params['cid']
            if name=='change_card':
                if set(query)-{'expanded'} or query.get('expanded','0') not in ('0','1'): raise validation('expanded 须为 0 或 1')
                with service.db.read() as c: return _json_body(change_card.card(c,pid,cid,expanded=query.get('expanded')=='1'))
            if query: raise validation('决定不接受查询参数')
            try: return _json_body(change_card.decide(service.steward.extract_v2,pid,cid,body))
            except (ValueError,TypeError) as e: raise validation(str(e)) from None
        if name.startswith('navigation_'):
            from . import navigation
            pid=params['pid']
            if name=='navigation_nodes':
                if set(query)-{'node','mode','offset'}: raise validation('导航查询含未知字段。')
                args=dict(query)
                if 'offset' in args:
                    try: args['offset']=int(args['offset'])
                    except ValueError: raise validation('offset 须为非负整数。') from None
                with service.db.read() as conn: return _json_body(navigation.query(conn,pid,None,args))
            if query: raise validation('作者导航接口不接受视角或时点覆盖。')
            return _json_body(navigation.advance(service.db,pid,body) if name=='navigation_build' else navigation.state(service.db,pid))
        if name.startswith('extract_v2_'):
            officer = service.steward.extract_v2
            pid, cid = params['pid'], params['cid']
            if name == 'extract_v2_start':
                if set(body) - {'expected_revision', 'max_calls'}:
                    raise validation('提炼接口含未知参数。')
                return _json_body(service.start_extract_v2(pid, cid, body))
            if name == 'extract_v2_decide':
                return _json_body(service.decide_memory_v2(pid, cid, body))
            if query:
                raise validation('此接口不接受查询参数。')
            if name == 'extract_v2_records':
                return _json_body(officer.records(pid, cid))
            return _json_body(officer.checklist(pid, cid, all_items=name == 'extract_v2_items'))
        if name.startswith('long_memory_'):
            from . import long_memory
            pid = params['pid']
            if name == 'long_memory_state':
                return _json_body(long_memory.state(service.db, pid))
            if name == 'long_memory_index':
                if body:
                    raise validation('索引接口不接受模型、角色或正文覆盖参数。')
                return _json_body(long_memory.rebuild(service.db, pid))
            allowed = {'chapter', 'holder'} if name == 'long_memory_read' else {'query', 'chapter', 'holder', 'scope', 'offset', 'limit'}
            if set(query) - allowed:
                raise validation('长篇记忆查询含未知参数。')
            if name == 'long_memory_read':
                return _json_body(long_memory.read(service.db, pid, params['did'], **query))
            return _json_body(long_memory.search(service.db, pid, **query))
        if name.startswith("bot_"):
            if name == "bot_state":
                return _json_body(service.bot.state(params['pid'], query.get('since', '')))
            if name == "bot_start":
                return _json_body(service.bot.start(params['pid'], body))
            if name == "bot_respond":
                return _json_body(service.bot.respond(params['pid'], params['tid'], body))
            return _json_body(service.bot.cancel(params['pid'], params['tid']))
        if name == "agent_memory":
            return _json_body(service.agent_memory(params['pid']))
        if name in {"agent_memory_rule", "agent_memory_rule_update"}:
            payload = dict(body)
            if name == "agent_memory_rule_update":
                payload['id'] = params['mid']
            return _json_body(service.save_memory_rule(params['pid'], payload))
        if name.startswith("creation_"):
            officer = service.creation
            if name == "creation_state":
                return _json_body(officer.state(params['pid']))
            if name == "creation_start":
                return _json_body(officer.start(params['pid'], body))
            if name == "creation_cancel":
                return _json_body(officer.cancel(params['pid'], params['jid']))
            if name == "creation_decision":
                return _json_body(officer.decision(params['pid'], params['rid'], body))
            return _json_body(officer.materialize(params['pid'], params['rid'], body))
        if name.startswith("steward_"):
            officer = service.steward
            if name == "steward_state":
                return _json_body(officer.state(query.get("project_id") or None))
            if name == "steward_start":
                return _json_body(officer.start(body))
            if name == "steward_job":
                return _json_body(officer.get_job(query.get('project_id') or '', params['jid']))
            if name == "steward_cancel":
                return _json_body(officer.cancel(params["jid"], body))
            if name == "steward_resume":
                return _json_body(officer.extract_v2.resume(body.get('project_id'), params['jid'], body))
            return _json_body(officer.adopt(params["jid"], body))
        if name.startswith("bookshelf_"):
            from . import bookshelf
            if name == "bookshelf_trash":
                return _json_body(bookshelf.list_trash(service.db))
            if name == "bookshelf_delete":
                return _json_body(bookshelf.delete(service.db, params["pid"], body))
            return _json_body(bookshelf.restore(service.db, params["pid"]))
        if name == "health":
            return _json_body(service.health())
        if name == "list_providers":
            return _json_body(service.list_providers())
        if name == "create_provider":
            return _json_body(service.create_provider(body))
        if name == "update_provider":
            return _json_body(service.update_provider(params["prv"], body))
        if name == "delete_provider":
            return _json_body(service.delete_provider(params["prv"], body))
        if name == "provider_models":
            return _json_body(service.provider_models(params["prv"]))
        if name == "test_provider":
            return _json_body(service.test_provider(params["prv"], body))
        if name == "get_routes":
            return _json_body(service.routes())
        if name == "put_routes":
            return _json_body(service.put_routes(body))
        if name == "get_workflow":
            return _json_body(service.get_workflow(params["pid"], params["cid"]))
        if name == "put_workflow":
            return _json_body(
                service.put_workflow(params["pid"], params["cid"], body)
            )
        if name == "list_artifacts":
            workflow = service.get_workflow(params["pid"], params["cid"])
            return _json_body(
                {
                    "artifacts": workflow["artifacts"],
                    "revision": workflow["revision"],
                }
            )
        if name == "add_artifact":
            return _json_body(
                service.add_artifact(params["pid"], params["cid"], body)
            )
        if name == "add_decision":
            return _json_body(
                service.add_decision(params["pid"], params["cid"], body)
            )
        if name == "start_run":
            return _json_body(service.start_run(params["pid"], params["cid"], body))
        if name == "recover_final":
            return _json_body(service.recover_final(params["pid"], params["cid"], params["rid"], body))
        if name == "cancel_run":
            return _json_body(
                service.cancel_run(params["pid"], params["cid"], params["rid"])
            )
        if name == "list_samples":
            return _json_body(service.list_samples(params["pid"], params["cid"]))
        if name == "create_sample":
            return _json_body(
                service.create_sample(params["pid"], params["cid"], body)
            )
        if name == "start_sample_generation":
            return _json_body(
                service.start_sample_generation(params["pid"], params["cid"], body)
            )
        if name == "get_sample_run":
            return _json_body(
                service.get_sample_run(params["pid"], params["cid"], params["srid"])
            )
        if name == "cancel_sample_run":
            return _json_body(
                service.cancel_sample_run(params["pid"], params["cid"], params["srid"])
            )
        if name == "select_sample":
            return _json_body(
                service.select_sample(
                    params["pid"], params["cid"], params["sid"], body
                )
            )
        if name == "get_run":
            return _json_body(
                service.get_run(params["pid"], params["cid"], params["rid"])
            )
        if name == "list_runs":
            return _json_body(service.list_runs(params["pid"], params["cid"]))
        if name == "logs":
            return _json_body(self._logs(query))
        raise not_found("NOT_FOUND", "接口不存在。")

    def _logs(self, query: dict[str, str]) -> dict:
        filters: dict[str, str | None] = {}
        for key in ("project_id", "chapter_id", "run_id"):
            value = (query.get(key) or "").strip()
            filters[key] = value or None
        node_id = (query.get("node_id") or "").strip()
        if node_id and node_id not in ROLE_IDS:
            raise validation("node_id 过滤值不合法。", details={"field": "node_id"})
        status = (query.get("status") or "").strip()
        if status and status not in store.LOG_STATUSES:
            raise validation(
                "status 过滤值不合法。",
                details={"field": "status", "allowed": sorted(store.LOG_STATUSES)},
            )
        limit_value = (query.get("limit") or "").strip()
        limit = 500
        if limit_value:
            try:
                limit = int(limit_value)
            except ValueError:
                raise validation("limit 必须是整数。", details={"field": "limit"}) from None
            if limit < 1 or limit > 500:
                raise validation(
                    "limit 必须在 1 到 500 之间。", details={"field": "limit"}
                )
        observation_only = query.get("observation_only") == "1"
        if observation_only and not all(filters.values()):
            # 创作岗位属于作品层；允许已验证归属的创作任务省略 chapter_id。
            with self.service.db.read() as conn:
                creation_job = conn.execute('SELECT 1 FROM v3_creation_jobs WHERE id=? AND project_id=?',
                                           (filters['run_id'], filters['project_id'])).fetchone()
                bot_job = conn.execute('SELECT 1 FROM v3_bot_tasks WHERE id=? AND project_id=?',
                                       (filters['run_id'], filters['project_id'])).fetchone()
                steward_job = conn.execute('SELECT 1 FROM v2_steward_jobs WHERE id=? AND project_id=?',
                                           (filters['run_id'], filters['project_id'])).fetchone()
            if not (creation_job or bot_job or steward_job) or filters['chapter_id']:
                raise validation("观察窗口必须指定作品、章节与运行记录。")
        return self.service.logs(
            project_id=filters["project_id"],
            chapter_id=filters["chapter_id"],
            run_id=filters["run_id"],
            node_id=node_id or None,
            status=status or None,
            limit=limit,
            observation_only=observation_only,
        )
