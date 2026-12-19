from dataclasses import replace
import unittest

from novel_studio.v2.host_projection import (
    Fact,
    HostGrant,
    Projection,
    ProjectionDenied,
    Scope,
    bot_summary_context,
    history_references,
    project_facts,
    prompt_from_projection,
    tool_read,
)


SCOPE = Scope(
    project_id="synthetic-project",
    source_revision="rev-7",
    interval_id="interval-2",
    route_id="route-a",
    candidate_id="candidate-3",
    chapter_id="chapter-8",
    scene_id="scene-1",
    audience="writer",
    story_time=420,
    presentation_order=8,
)


def fact(
    fact_id="f-approved",
    *,
    field="chapter_goal",
    text="合成的当前章节目标",
    classification="approved_task",
    source_revision="rev-7",
    scope=SCOPE,
    roles=frozenset({"writer"}),
    audiences=frozenset({"writer"}),
    status="approved",
):
    return Fact(
        fact_id=fact_id,
        field=field,
        text=text,
        classification=classification,
        source_revision=source_revision,
        scope=scope,
        roles=roles,
        audiences=audiences,
        status=status,
    )


def grant(role="writer", scope=SCOPE, ids=frozenset({"f-approved"}), approved=True):
    return HostGrant(
        grant_id="grant-11",
        authorization_id="author-approval-9",
        role=role,
        scope=scope,
        allowed_fact_ids=ids,
        approved=approved,
    )


def project(items, *, role="writer", active_scope=SCOPE, active_grant=None):
    return project_facts(
        items,
        active_grant if active_grant is not None else grant(role=role, scope=active_scope),
        role=role,
        scope=active_scope,
    )


class HostProjectionTests(unittest.TestCase):
    def test_writer_gets_only_host_approved_fact_in_exact_scope(self):
        approved = fact()
        other_candidate = fact(
            "f-other-candidate",
            text="CANARY_OTHER_CANDIDATE",
            scope=replace(SCOPE, candidate_id="candidate-4"),
        )
        projected = project([approved, other_candidate])
        self.assertEqual([item.fact_id for item in projected.facts], ["f-approved"])
        self.assertNotIn("CANARY_OTHER_CANDIDATE", prompt_from_projection(projected)[1])

    def test_writer_rejects_secret_future_unselected_or_unknown_facts(self):
        invalid_facts = [
            {"field": "future_reveal"},
            {"classification": "secret"},
            {"classification": "unclassified"},
            {"status": "draft"},
            {"status": "rejected"},
            {"scope": replace(SCOPE, story_time=SCOPE.story_time + 1)},
            {"scope": replace(SCOPE, presentation_order=SCOPE.presentation_order + 1)},
            {"scope": replace(SCOPE, route_id="unselected-route")},
            {"scope": replace(SCOPE, candidate_id="another-candidate")},
            {"source_revision": "stale-revision"},
            {"roles": frozenset({"planner"})},
            {"audiences": frozenset({"public"})},
        ]
        for changes in invalid_facts:
            with self.subTest(changes=changes):
                rejected = fact("f-rejected", text="CANARY_MUST_NOT_APPEAR", **changes)
                with self.assertRaises(ProjectionDenied):
                    project([rejected], active_grant=grant(ids=frozenset({"f-rejected"})))

    def test_planner_can_receive_only_approved_planning_fact(self):
        planning_scope = replace(SCOPE, audience="planner")
        planning_fact = fact(
            "f-plan",
            field="goal",
            text="合成规划目标",
            classification="approved_planning",
            scope=planning_scope,
            roles=frozenset({"planner"}),
            audiences=frozenset({"planner"}),
        )
        projected = project(
            [planning_fact],
            role="planner",
            active_scope=planning_scope,
            active_grant=grant("planner", planning_scope, frozenset({"f-plan"})),
        )
        self.assertEqual(projected.facts[0].text, "合成规划目标")

    def test_candidate_and_public_readers_have_separate_allowlists(self):
        candidate_scope = replace(SCOPE, audience="candidate_reader")
        candidate = fact(
            "candidate-copy",
            field="candidate_prose",
            text="合成候选正文",
            classification="candidate_output",
            scope=candidate_scope,
            roles=frozenset({"candidate_reader"}),
            audiences=frozenset({"candidate_reader"}),
            status="candidate",
        )
        candidate_projection = project(
            [candidate],
            role="candidate_reader",
            active_scope=candidate_scope,
            active_grant=grant("candidate_reader", candidate_scope, frozenset({"candidate-copy"})),
        )
        self.assertEqual(candidate_projection.facts[0].text, "合成候选正文")

        public_scope = replace(SCOPE, audience="public_reader")
        signed_public = fact(
            "public-copy",
            field="public_prose",
            text="合成已签发正文",
            classification="signed_public",
            scope=public_scope,
            roles=frozenset({"public_reader"}),
            audiences=frozenset({"public_reader"}),
            status="signed_public",
        )
        public_projection = project(
            [signed_public],
            role="public_reader",
            active_scope=public_scope,
            active_grant=grant("public_reader", public_scope, frozenset({"public-copy"})),
        )
        self.assertEqual(public_projection.facts[0].text, "合成已签发正文")

        with self.assertRaises(ProjectionDenied):
            project(
                [candidate],
                role="public_reader",
                active_scope=candidate_scope,
                active_grant=grant("public_reader", candidate_scope, frozenset({"candidate-copy"})),
            )

    def test_invalid_or_mismatched_host_grant_is_denied(self):
        bad_grants = [
            None,
            grant(approved=False),
            grant(role="planner"),
            grant(ids=frozenset()),
            replace(grant(), grant_id=""),
            replace(grant(), authorization_id=""),
        ]
        for bad_grant in bad_grants:
            with self.subTest(grant=bad_grant):
                with self.assertRaises(ProjectionDenied):
                    project_facts([fact()], bad_grant, role="writer", scope=SCOPE)

    def test_prompt_tools_bot_and_history_only_use_verified_projection(self):
        projected = project([fact()])
        prompt = prompt_from_projection(projected)[1]
        self.assertIn("合成的当前章节目标", prompt)
        self.assertEqual(tool_read(projected, "f-approved"), "合成的当前章节目标")
        with self.assertRaises(ProjectionDenied):
            tool_read(projected, "not-authorized")

        refs = history_references(
            projected,
            [
                {"entry_id": "safe", "fact_id": "f-approved", "scope": SCOPE.__dict__},
                {"entry_id": "wrong-scope", "fact_id": "f-approved", "scope": {}},
                {"entry_id": "raw-note", "fact_id": "f-private", "scope": SCOPE.__dict__, "text": "CANARY_RAW_HISTORY"},
            ],
        )
        self.assertEqual(refs, [{"entry_id": "safe", "fact_id": "f-approved"}])
        self.assertNotIn("text", refs[0])
        summary = bot_summary_context(projected)
        self.assertEqual(summary["fact_ids"], ["f-approved"])
        self.assertNotIn("CANARY_RAW_HISTORY", repr(summary))

    def test_consumers_reject_tampered_or_forged_projection(self):
        projected = project([fact()])
        tampered = replace(projected, facts=(replace(projected.facts[0], text="CANARY_TAMPERED"),))
        forged_without_receipt = Projection(
            policy_version=projected.policy_version,
            grant_id=projected.grant_id,
            authorization_id=projected.authorization_id,
            role=projected.role,
            scope=projected.scope,
            facts=projected.facts,
            receipt="",
        )
        for consumer in (prompt_from_projection, tool_read, bot_summary_context):
            with self.subTest(consumer=consumer.__name__, object="tampered"):
                with self.assertRaises(ProjectionDenied):
                    if consumer is tool_read:
                        consumer(tampered, "f-approved")
                    else:
                        consumer(tampered)
            with self.subTest(consumer=consumer.__name__, object="forged"):
                with self.assertRaises(ProjectionDenied):
                    if consumer is tool_read:
                        consumer(forged_without_receipt, "f-approved")
                    else:
                        consumer(forged_without_receipt)

    def test_history_references_reject_tampered_projection(self):
        projected = project([fact()])
        tampered = replace(projected, facts=())
        with self.assertRaises(ProjectionDenied):
            history_references(tampered, [])


if __name__ == "__main__":
    unittest.main()
