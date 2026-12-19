"""v0.2 服务聚合：独立的 provider/workflow/engine 门面。

不替换旧 Service 的任何方法；只新增 ``Service.v2``，由 /api/v2 使用。
"""

from __future__ import annotations

from . import VERSION, prompts, samples, schema, store, workflows
from .engine import Engine
from .providers import ProviderService
from .steward import Steward
from .creation import Creation
from .bot_supervisor import BotSupervisor


class V2Service:
    def __init__(self, service) -> None:
        self.service = service
        self.db = service.db
        schema.ensure_schema(self.db)
        from ..credentials import migrate_keys

        migrate_keys(self.db)
        self.providers = ProviderService(self.db)
        self.providers.ensure_legacy_clone()
        self.engine = Engine(self.db, self.providers)
        self.samples = samples.SampleService(self.db, self.providers)
        self.steward = Steward(self.db, self.providers)
        self.creation = Creation(self.db, self.providers)
        self.bot = BotSupervisor(self)
        from .plot_service import PlotService
        self.plot = PlotService(self)
        self.steward.extract_v2.on_plot_completed = self.plot.extracted

    def close(self) -> None:
        self.plot.close()
        self.bot.close()
        self.creation.close()
        self.steward.close()
        self.samples.close()
        self.engine.close()

    # ------------------------------------------------------------------
    def start_extract_v2(self, project_id, chapter_id, body):
        return self.steward.start({**body, 'kind': 'extract_v2', 'project_id': project_id, 'chapter_id': chapter_id})

    def decide_memory_v2(self, project_id, chapter_id, body):
        return self.steward.extract_v2.decide(project_id, chapter_id, body)

    def list_providers(self) -> dict:
        return self.providers.list()

    def create_provider(self, body: dict) -> dict:
        return self.providers.create(body)

    def update_provider(self, provider_id: str, body: dict) -> dict:
        return self.providers.update(provider_id, body)

    def delete_provider(self, provider_id: str, body: dict) -> dict:
        return self.providers.delete(provider_id, body)

    def provider_models(self, provider_id: str) -> dict:
        return self.providers.list_models(provider_id)

    def test_provider(self, provider_id: str, body: dict) -> dict:
        return self.providers.test(provider_id, body)

    def routes(self) -> dict:
        return self.providers.routes()

    def put_routes(self, body: dict) -> dict:
        return self.providers.put_routes(body)

    def agent_memory(self, project_id: str) -> dict:
        from .agent_memory import state
        return state(self.db, project_id)

    def save_memory_rule(self, project_id: str, body: dict) -> dict:
        from .agent_memory import save_rule
        return save_rule(self.db, project_id, body)

    # ------------------------------------------------------------------
    def get_workflow(self, project_id: str, chapter_id: str) -> dict:
        return workflows.get_workflow(self.db, project_id, chapter_id)

    def put_workflow(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return workflows.put_workflow(self.db, project_id, chapter_id, body)

    def add_artifact(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return workflows.add_manual_artifact(self.db, project_id, chapter_id, body)

    def add_decision(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return workflows.add_decision(self.db, project_id, chapter_id, body)

    def start_run(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return self.engine.start(project_id, chapter_id, body)

    def recover_final(self, project_id: str, chapter_id: str, run_id: str, body: dict) -> dict:
        return self.engine.recover_final(project_id, chapter_id, run_id, body)

    def cancel_run(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        return self.engine.cancel(project_id, chapter_id, run_id)

    def get_run(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        with self.db.read() as conn:
            from ..errors import not_found

            row = store.run_row(conn, run_id)
            if (
                row is None
                or row["project_id"] != project_id
                or row["chapter_id"] != chapter_id
            ):
                raise not_found("RUN_NOT_FOUND", "运行不存在或不属于该章节。")
            return {"run": store.run_payload(row)}

    def list_runs(self, project_id: str, chapter_id: str) -> dict:
        with self.db.read() as conn:
            store.ensure_workflow(conn, project_id, chapter_id)
            return {"runs": store.runs_for(conn, chapter_id)}

    # ------------------------------------------------------------------
    def list_samples(self, project_id: str, chapter_id: str) -> dict:
        return self.samples.list(project_id, chapter_id)

    def create_sample(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return self.samples.create_manual(project_id, chapter_id, body)

    def start_sample_generation(self, project_id: str, chapter_id: str, body: dict) -> dict:
        return self.samples.start_generate(project_id, chapter_id, body)

    def get_sample_run(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        return self.samples.run(project_id, chapter_id, run_id)

    def cancel_sample_run(self, project_id: str, chapter_id: str, run_id: str) -> dict:
        return self.samples.cancel(project_id, chapter_id, run_id)

    def select_sample(self, project_id: str, chapter_id: str, sample_id: str, body: dict) -> dict:
        return self.samples.select(project_id, chapter_id, sample_id, body)

    # ------------------------------------------------------------------
    def logs(
        self,
        *,
        project_id: str | None = None,
        chapter_id: str | None = None,
        run_id: str | None = None,
        node_id: str | None = None,
        status: str | None = None,
        limit: int = 500,
        observation_only: bool = False,
    ) -> dict:
        with self.db.read() as conn:
            logs = store.query_logs(
                conn,
                project_id=project_id,
                chapter_id=chapter_id,
                run_id=run_id,
                node_id=node_id,
                status=status,
                limit=limit,
                observation_only=observation_only,
            )
        return {"logs": logs}

    def health(self) -> dict:
        return {"ok": True, "version": VERSION}
