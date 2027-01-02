import os
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if "supabase" not in sys.modules:
    sys.modules["supabase"] = types.ModuleType("supabase")
if "dotenv" not in sys.modules:
    dotenv_module = types.ModuleType("dotenv")
    dotenv_module.load_dotenv = lambda *args, **kwargs: None
    sys.modules["dotenv"] = dotenv_module
if "openai" not in sys.modules:
    openai_module = types.ModuleType("openai")
    openai_module.OpenAI = object
    sys.modules["openai"] = openai_module

from comments import runner as comments_runner
from infra import database
from infra.ai_audit import log_ai_generation_result
from infra.openrouter_credits import CreditCheckError
from pipeline import orchestrator, process_queue


def _valid_post_payload(source_url: str = "https://example.com/story"):
    body = "## Release details\n\nConfirmed technical details from the official post. " * 12
    return {
        "title": "New Open Source Model Ships",
        "slug": "new-open-source-model-ships",
        "content": body,
        "excerpt": "A new open source model ships with lower latency.",
        "tldr": ["Model shipped with lower latency", "Open weights available"],
        "source_url": [{"name": "Example", "url": source_url}],
        "tags": ["AI", "Open Source"],
        "ai_model": "deepseek/deepseek-v4-flash-0731",
        "usage_metadata": {"input_tokens": 1200, "output_tokens": 500, "cost_usd": 0.000168},
    }


class IngestRunsDatabaseTests(unittest.TestCase):
    def test_start_ingest_run_inserts_row_and_returns_run_id(self):
        client = MagicMock()
        client.from_.return_value.insert.return_value.execute.return_value.data = [{"id": "run-123"}]

        run_id = database.start_ingest_run(
            client,
            pipeline="ingest",
            trigger_source="manual_admin",
            stage="process",
            openrouter_credits_usd=4.1234567,
            config_snapshot={"DAILY_BUDGET_LIMIT": 2.0},
            started_at="2027-01-02T00:00:00+00:00",
        )

        self.assertEqual(run_id, "run-123")
        client.from_.assert_called_once_with("ingest_runs")
        payload = client.from_.return_value.insert.call_args.args[0]
        self.assertEqual(payload["pipeline"], "ingest")
        self.assertEqual(payload["trigger_source"], "manual_admin")
        self.assertEqual(payload["stage"], "process")
        self.assertEqual(payload["status"], "running")
        self.assertAlmostEqual(payload["openrouter_credits_usd"], 4.123457, places=6)
        self.assertEqual(payload["config_snapshot"], {"DAILY_BUDGET_LIMIT": 2.0})
        self.assertEqual(payload["started_at"], "2027-01-02T00:00:00+00:00")

    def test_start_ingest_run_normalizes_invalid_values_and_fails_safe(self):
        client = MagicMock()
        client.from_.return_value.insert.return_value.execute.side_effect = RuntimeError("db down")

        run_id = database.start_ingest_run(
            client,
            pipeline="unknown_pipeline",
            trigger_source="unknown_trigger",
        )
        self.assertIsNone(run_id)
        payload = client.from_.return_value.insert.call_args.args[0]
        self.assertEqual(payload["pipeline"], "ingest")
        self.assertEqual(payload["trigger_source"], "schedule")

        self.assertIsNone(database.start_ingest_run(None, pipeline="ingest"))

    def test_finish_ingest_run_updates_row_and_preserves_credits_when_omitted(self):
        client = MagicMock()
        update_query = client.from_.return_value.update.return_value
        update_query.eq.return_value.execute.return_value.data = [{"id": "run-123", "status": "completed"}]

        updated = database.finish_ingest_run(
            client,
            "run-123",
            status="completed",
            discovered_count=5,
            processed_count=3,
            posts_published_count=2,
            posts_drafted_count=1,
            comments_created_count=0,
            skipped_count=1,
            error_count=0,
            total_input_tokens=1500,
            total_output_tokens=600,
            total_cost_usd=0.0004567,
            openrouter_credits_usd=None,
            note="ok",
            finished_at="2027-01-02T00:05:00+00:00",
        )

        self.assertEqual(updated, {"id": "run-123", "status": "completed"})
        client.from_.assert_called_once_with("ingest_runs")
        payload = client.from_.return_value.update.call_args.args[0]
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["discovered_count"], 5)
        self.assertEqual(payload["processed_count"], 3)
        self.assertEqual(payload["posts_published_count"], 2)
        self.assertEqual(payload["posts_drafted_count"], 1)
        self.assertEqual(payload["skipped_count"], 1)
        self.assertEqual(payload["total_input_tokens"], 1500)
        self.assertEqual(payload["total_output_tokens"], 600)
        self.assertAlmostEqual(payload["total_cost_usd"], 0.000457, places=6)
        self.assertNotIn("openrouter_credits_usd", payload)
        self.assertEqual(payload["note"], "ok")
        update_query.eq.assert_called_once_with("id", "run-123")

    def test_finish_ingest_run_writes_credits_and_fails_safe(self):
        client = MagicMock()
        client.from_.return_value.update.return_value.eq.return_value.execute.side_effect = RuntimeError("timeout")

        result = database.finish_ingest_run(
            client,
            "run-123",
            status="budget_stopped",
            openrouter_credits_usd=0.02,
            note="insufficient_credits",
        )
        self.assertIsNone(result)
        payload = client.from_.return_value.update.call_args.args[0]
        self.assertEqual(payload["status"], "budget_stopped")
        self.assertAlmostEqual(payload["openrouter_credits_usd"], 0.02, places=6)

        # No-op when run_id is None
        client2 = MagicMock()
        self.assertIsNone(database.finish_ingest_run(client2, None, status="completed"))
        client2.from_.assert_not_called()


class AuditRunIdPropagationTests(unittest.TestCase):
    def test_log_ai_generation_result_sets_run_id_only_when_provided(self):
        client = MagicMock()
        log_ai_generation_result(
            client,
            topic="Topic A",
            source_name="Feed",
            source_url="https://example.com/a",
            status="scored",
            run_id="run-abc",
        )
        payload_with = client.from_.return_value.insert.call_args.args[0]
        self.assertEqual(payload_with["run_id"], "run-abc")

        log_ai_generation_result(
            client,
            topic="Topic B",
            source_name="Feed",
            source_url="https://example.com/b",
            status="scored",
        )
        payload_without = client.from_.return_value.insert.call_args.args[0]
        self.assertNotIn("run_id", payload_without)

    def test_process_queue_propagates_run_id_to_all_audit_logs(self):
        item = {
            "id": "item-1",
            "canonical_url": "https://example.com/story",
            "url": "https://example.com/story",
            "source_name": "Example",
            "title": "New AI Framework Ships",
            "snippet": "Fast AI framework.",
            "published_at": "2027-01-01T10:00:00+00:00",
            "status": "SCRAPED",
            "cluster_key": None,
            "secondary_sources": [],
            "scraped_content": "Cached article body.",
            "relevance_score": None,
            "attempts": 0,
        }
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "score_candidate", return_value={
                "score": 8.5,
                "reason": "Major release",
                "story_signature": "ai framework",
                "cluster_key": "ai-framework",
                "model": "score-model",
                "input_tokens": 100,
                "output_tokens": 20,
                "cost_usd": 0.00001,
            }),
            patch.object(process_queue, "find_cluster_primary", return_value=None),
            patch.object(process_queue, "generate_blog_post", return_value=_valid_post_payload()),
            patch.object(process_queue, "save_post_returning_id", return_value="post-1"),
            patch.object(process_queue, "log_ai_generation_result") as audit,
            patch.object(process_queue, "update_ingest_item"),
        ):
            process_queue.run_process_queue(MagicMock(), [], set(), {}, run_id="run-xyz")

        self.assertEqual(audit.call_count, 2)
        for call in audit.call_args_list:
            self.assertEqual(call.kwargs["run_id"], "run-xyz")


class OrchestratorRunTelemetryTests(unittest.TestCase):
    def _run_orchestrator(
        self,
        *,
        stage="all",
        credits=3.5,
        discovered=2,
        queue_outcome=None,
        queue_side_effect=None,
        discover_side_effect=None,
        trigger_source="manual_admin",
    ):
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"INGEST_TRIGGER_SOURCE": trigger_source}))
            stack.enter_context(patch.object(orchestrator, "validate_environment", return_value=True))
            stack.enter_context(patch.object(orchestrator, "check_available_credits", return_value=credits))
            stack.enter_context(patch.object(orchestrator, "get_supabase_client", return_value=MagicMock()))
            stack.enter_context(patch.object(orchestrator, "get_active_topic_guidance", return_value=[]))
            stack.enter_context(patch.object(orchestrator, "get_active_rss_sources", return_value=[]))
            stack.enter_context(patch.object(orchestrator, "get_all_existing_urls", return_value=set()))
            stack.enter_context(patch.object(orchestrator, "get_daily_spend_usd", return_value=0.10))
            stack.enter_context(patch.object(orchestrator.cost_tracker, "set_baseline_spend"))
            stack.enter_context(patch.object(orchestrator.cost_tracker, "get_effective_daily_spend", return_value=0.15))
            stack.enter_context(patch.object(orchestrator, "log_summary"))

            start_mock = stack.enter_context(patch.object(orchestrator, "start_ingest_run", return_value="run-001"))
            finish_mock = stack.enter_context(patch.object(orchestrator, "finish_ingest_run"))

            if discover_side_effect is not None:
                stack.enter_context(patch.object(orchestrator, "run_discover", side_effect=discover_side_effect))
            else:
                def _discover(_c, _t, _r, _e, stats):
                    stats["discovered"] = discovered
                    return discovered
                stack.enter_context(patch.object(orchestrator, "run_discover", side_effect=_discover))

            if queue_side_effect is not None:
                proc_mock = stack.enter_context(patch.object(orchestrator, "run_process_queue", side_effect=queue_side_effect))
            else:
                outcome = queue_outcome or {
                    "claimed": 2,
                    "scored_skipped": 1,
                    "clustered_skipped": 0,
                    "drafted": 0,
                    "published": 1,
                    "retried_failed": 0,
                    "budget_stopped_early": False,
                    "note": None,
                }
                proc_mock = stack.enter_context(patch.object(orchestrator, "run_process_queue", return_value=outcome))

            orchestrator.main(stage=stage)
            return start_mock, finish_mock, proc_mock

    def test_completed_run_records_config_snapshot_credits_tokens_and_counts(self):
        def _process(_client, _topics, _existing, run_stats=None, max_items=5, run_id=None):
            self.assertEqual(run_id, "run-001")
            orchestrator.cost_tracker.track_request("deepseek/deepseek-v4-flash-0731", 1000, 400)
            run_stats["claimed"] = 3
            run_stats["published"] = 1
            run_stats["drafted"] = 1
            run_stats["scored_skipped"] = 1
            return {
                "claimed": 3,
                "scored_skipped": 1,
                "clustered_skipped": 0,
                "drafted": 1,
                "published": 1,
                "retried_failed": 0,
                "budget_stopped_early": False,
                "note": None,
            }

        start_mock, finish_mock, proc_mock = self._run_orchestrator(
            discovered=4,
            queue_side_effect=_process,
            trigger_source="manual_admin",
        )

        start_mock.assert_called_once()
        start_kwargs = start_mock.call_args.kwargs
        self.assertEqual(start_kwargs["pipeline"], "ingest")
        self.assertEqual(start_kwargs["trigger_source"], "manual_admin")
        self.assertEqual(start_kwargs["stage"], "all")
        self.assertAlmostEqual(start_kwargs["openrouter_credits_usd"], 3.5, places=6)
        snapshot = start_kwargs["config_snapshot"]
        for key in (
            "DAILY_BUDGET_LIMIT",
            "RELEVANCE_SCORE_THRESHOLD",
            "AUTO_PUBLISH_SCORE_THRESHOLD",
            "OPENROUTER_MIN_CREDITS_USD",
            "OPENROUTER_PRIMARY_MODEL",
            "OPENROUTER_FALLBACK_MODELS",
            "INGEST_SCHEDULE_UTC",
        ):
            self.assertIn(key, snapshot)

        self.assertEqual(proc_mock.call_args.kwargs["run_id"], "run-001")

        finish_mock.assert_called_once()
        finish_kwargs = finish_mock.call_args.kwargs
        self.assertEqual(finish_mock.call_args.args[1], "run-001")
        self.assertEqual(finish_kwargs["status"], "completed")
        self.assertEqual(finish_kwargs["discovered_count"], 4)
        self.assertEqual(finish_kwargs["processed_count"], 3)
        self.assertEqual(finish_kwargs["posts_published_count"], 1)
        self.assertEqual(finish_kwargs["posts_drafted_count"], 1)
        self.assertEqual(finish_kwargs["skipped_count"], 1)
        self.assertEqual(finish_kwargs["error_count"], 0)
        self.assertEqual(finish_kwargs["total_input_tokens"], 1000)
        self.assertEqual(finish_kwargs["total_output_tokens"], 400)
        self.assertGreater(finish_kwargs["total_cost_usd"], 0)

    def test_partial_failure_status_when_some_posts_saved_and_some_failed(self):
        def _partial(_client, _topics, _existing, run_stats=None, max_items=5, run_id=None):
            run_stats["claimed"] = 2
            run_stats["published"] = 1
            run_stats["failed_ai"] = 1
            run_stats["retried_failed"] = 1
            return {
                "claimed": 2,
                "scored_skipped": 0,
                "clustered_skipped": 0,
                "drafted": 0,
                "published": 1,
                "retried_failed": 1,
                "budget_stopped_early": False,
                "note": None,
            }

        _, finish_mock, _ = self._run_orchestrator(queue_side_effect=_partial)
        finish_kwargs = finish_mock.call_args.kwargs
        self.assertEqual(finish_kwargs["status"], "partial_failure")
        self.assertEqual(finish_kwargs["posts_published_count"], 1)
        self.assertEqual(finish_kwargs["error_count"], 1)

    def test_failed_status_recorded_before_sys_exit_when_all_items_fail(self):
        def _all_failed(_client, _topics, _existing, run_stats=None, max_items=5, run_id=None):
            run_stats["claimed"] = 2
            run_stats["failed_ai"] = 2
            run_stats["retried_failed"] = 2
            return {
                "claimed": 2,
                "scored_skipped": 0,
                "clustered_skipped": 0,
                "drafted": 0,
                "published": 0,
                "retried_failed": 2,
                "budget_stopped_early": False,
                "note": None,
            }

        with patch.object(orchestrator, "finish_ingest_run") as finish_mock:
            with ExitStack() as stack:
                stack.enter_context(patch.object(orchestrator, "validate_environment", return_value=True))
                stack.enter_context(patch.object(orchestrator, "check_available_credits", return_value=2.0))
                stack.enter_context(patch.object(orchestrator, "get_supabase_client", return_value=MagicMock()))
                stack.enter_context(patch.object(orchestrator, "get_active_topic_guidance", return_value=[]))
                stack.enter_context(patch.object(orchestrator, "get_active_rss_sources", return_value=[]))
                stack.enter_context(patch.object(orchestrator, "get_all_existing_urls", return_value=set()))
                stack.enter_context(patch.object(orchestrator, "get_daily_spend_usd", return_value=0.0))
                stack.enter_context(patch.object(orchestrator, "run_discover", return_value=2))
                stack.enter_context(patch.object(orchestrator, "run_process_queue", side_effect=_all_failed))
                stack.enter_context(patch.object(orchestrator, "start_ingest_run", return_value="run-fail"))
                stack.enter_context(patch.object(orchestrator, "log_summary"))
                with self.assertRaises(SystemExit) as exit_ctx:
                    orchestrator.main()
            self.assertEqual(exit_ctx.exception.code, 1)
            finish_mock.assert_called_once()
            self.assertEqual(finish_mock.call_args.kwargs["status"], "failed")
            self.assertEqual(finish_mock.call_args.kwargs["error_count"], 2)

    def test_unhandled_exception_finishes_run_as_failed_in_finally(self):
        with patch.object(orchestrator, "finish_ingest_run") as finish_mock:
            with ExitStack() as stack:
                stack.enter_context(patch.object(orchestrator, "validate_environment", return_value=True))
                stack.enter_context(patch.object(orchestrator, "check_available_credits", return_value=2.0))
                stack.enter_context(patch.object(orchestrator, "get_supabase_client", return_value=MagicMock()))
                stack.enter_context(patch.object(orchestrator, "get_active_topic_guidance", side_effect=RuntimeError("boom")))
                stack.enter_context(patch.object(orchestrator, "start_ingest_run", return_value="run-crash"))
                with self.assertRaises(RuntimeError):
                    orchestrator.main()
            finish_mock.assert_called_once()
            self.assertEqual(finish_mock.call_args.args[1], "run-crash")
            self.assertEqual(finish_mock.call_args.kwargs["status"], "failed")
            self.assertEqual(finish_mock.call_args.kwargs["error_count"], 1)
            self.assertIn("boom", finish_mock.call_args.kwargs["note"])

    def test_budget_stopped_status_recorded_on_early_stop(self):
        _, finish_mock, _ = self._run_orchestrator(
            queue_outcome={
                "claimed": 3,
                "scored_skipped": 0,
                "clustered_skipped": 0,
                "drafted": 0,
                "published": 1,
                "retried_failed": 0,
                "budget_stopped_early": True,
                "note": "insufficient_credits",
            }
        )
        finish_kwargs = finish_mock.call_args.kwargs
        self.assertEqual(finish_kwargs["status"], "budget_stopped")
        self.assertEqual(finish_kwargs["posts_published_count"], 1)
        self.assertEqual(finish_kwargs["note"], "insufficient_credits")


class CommentsRunnerTelemetryTests(unittest.TestCase):
    def test_process_post_propagates_run_id_and_stage_to_audit_logs(self):
        post = {"id": "p1", "slug": "post-1", "title": "Post 1", "excerpt": "E", "content": "C"}
        body = (
            "One thing I'd flag in the post's claim about caching: it holds for read-heavy "
            "feeds, but write-heavy workloads still need invalidation."
        )

        def _fake_score(_post):
            comments_runner.cost_tracker.track_request("deepseek/deepseek-v4-flash-0731", 120, 30)
            return (8.5, "good", "model-a")

        def _fake_generate(_post):
            comments_runner.cost_tracker.track_request("deepseek/deepseek-v4-flash-0731", 200, 80)
            return {
                "body": body, "ai_model": "model-a", "input_tokens": 200, "output_tokens": 80,
            }

        with (
            patch.object(comments_runner, "score_post", side_effect=_fake_score),
            patch.object(comments_runner, "generate_comment_for_post", side_effect=_fake_generate),
            patch.object(comments_runner, "save_comment", return_value=True),
            patch.object(comments_runner, "log_ai_generation_result") as audit,
        ):
            outcome = comments_runner.process_post(MagicMock(), post, commented_ids=set(), run_id="c-run-1")

        self.assertEqual(outcome, "commented")
        self.assertEqual(audit.call_count, 2)
        scored_kwargs = audit.call_args_list[0].kwargs
        self.assertEqual(scored_kwargs["status"], "scored")
        self.assertEqual(scored_kwargs["stage"], "comment")
        self.assertEqual(scored_kwargs["run_id"], "c-run-1")
        self.assertTrue(scored_kwargs["validated"])
        self.assertEqual(scored_kwargs["input_tokens"], 120)
        self.assertEqual(scored_kwargs["output_tokens"], 30)
        self.assertGreater(scored_kwargs["cost_usd"], 0)
        self.assertEqual(
            scored_kwargs["output_json"],
            {"score": 8.5, "reason": "good", "ai_model": "model-a"},
        )

        gen_kwargs = audit.call_args_list[1].kwargs
        self.assertEqual(gen_kwargs["status"], "comment_generated")
        self.assertEqual(gen_kwargs["stage"], "comment")
        self.assertEqual(gen_kwargs["run_id"], "c-run-1")
        self.assertEqual(gen_kwargs["input_tokens"], 200)
        self.assertEqual(gen_kwargs["output_tokens"], 80)
        self.assertGreater(gen_kwargs["cost_usd"], 0)

    def test_process_post_logs_scored_audit_even_when_generation_fails(self):
        post = {"id": "p2", "slug": "post-2", "title": "Post 2", "excerpt": "E", "content": "C"}

        def _fake_score(_post):
            comments_runner.cost_tracker.track_request("deepseek/deepseek-v4-flash-0731", 150, 40)
            return (8.0, "strong", "model-a")

        with (
            patch.object(comments_runner, "score_post", side_effect=_fake_score),
            patch.object(comments_runner, "generate_comment_for_post", return_value=None),
            patch.object(comments_runner, "log_ai_generation_result") as audit,
        ):
            outcome = comments_runner.process_post(MagicMock(), post, commented_ids=set(), run_id="c-run-2")

        self.assertEqual(outcome, "failed_generate")
        self.assertEqual(audit.call_count, 2)
        scored_kwargs = audit.call_args_list[0].kwargs
        self.assertEqual(scored_kwargs["status"], "scored")
        self.assertEqual(scored_kwargs["stage"], "comment")
        self.assertEqual(scored_kwargs["run_id"], "c-run-2")
        self.assertTrue(scored_kwargs["validated"])
        self.assertEqual(scored_kwargs["input_tokens"], 150)
        self.assertEqual(scored_kwargs["output_tokens"], 40)
        self.assertGreater(scored_kwargs["cost_usd"], 0)

        failed_kwargs = audit.call_args_list[1].kwargs
        self.assertEqual(failed_kwargs["status"], "comment_generation_failed")
        self.assertEqual(failed_kwargs["stage"], "comment")
        self.assertEqual(failed_kwargs["run_id"], "c-run-2")
        self.assertIsNone(failed_kwargs["input_tokens"])
        self.assertIsNone(failed_kwargs["output_tokens"])
        self.assertIsNone(failed_kwargs["cost_usd"])

    def test_comments_main_records_completed_run_with_credits_and_counts(self):
        def _fake_loop(_client, _posts, run_id=None):
            self.assertEqual(run_id, "c-run-100")
            comments_runner.cost_tracker.track_request("deepseek/deepseek-v4-flash-0731", 500, 150)
            return {"commented": 2, "skipped_score": 1, "skipped_exists": 1}

        env = {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_KEY": "svc-key",
            "OPEN_ROUTER_API_KEY": "or-key",
            "INGEST_TRIGGER_SOURCE": "manual_ci",
        }
        with (
            patch.dict(os.environ, env),
            patch.object(comments_runner, "check_available_credits", return_value=7.25),
            patch.object(comments_runner, "get_supabase_client", return_value=MagicMock()),
            patch.object(comments_runner, "get_daily_spend_usd", return_value=0.05),
            patch.object(comments_runner, "get_recent_posts", return_value=[{"id": "1"}, {"id": "2"}, {"id": "3"}, {"id": "4"}]),
            patch.object(comments_runner, "run_loop", side_effect=_fake_loop),
            patch.object(comments_runner, "start_ingest_run", return_value="c-run-100") as start_mock,
            patch.object(comments_runner, "finish_ingest_run") as finish_mock,
        ):
            comments_runner.main()

        start_kwargs = start_mock.call_args.kwargs
        self.assertEqual(start_kwargs["pipeline"], "ai_comments")
        self.assertEqual(start_kwargs["trigger_source"], "manual_ci")
        self.assertEqual(start_kwargs["stage"], "comment")
        self.assertAlmostEqual(start_kwargs["openrouter_credits_usd"], 7.25, places=6)
        self.assertIn("COMMENTS_THRESHOLD", start_kwargs["config_snapshot"])

        finish_kwargs = finish_mock.call_args.kwargs
        self.assertEqual(finish_mock.call_args.args[1], "c-run-100")
        self.assertEqual(finish_kwargs["status"], "completed")
        self.assertEqual(finish_kwargs["discovered_count"], 4)
        self.assertEqual(finish_kwargs["processed_count"], 4)
        self.assertEqual(finish_kwargs["comments_created_count"], 2)
        self.assertEqual(finish_kwargs["skipped_count"], 2)
        self.assertEqual(finish_kwargs["error_count"], 0)
        self.assertEqual(finish_kwargs["total_input_tokens"], 500)
        self.assertEqual(finish_kwargs["total_output_tokens"], 150)
        self.assertGreater(finish_kwargs["total_cost_usd"], 0)

    def test_comments_main_handles_missing_credit_key_and_budget_stop_and_errors(self):
        env = {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_SERVICE_KEY": "svc-key",
            "OPEN_ROUTER_API_KEY": "or-key",
        }
        # Budget stopped (credits 402) + credit snapshot unavailable
        with (
            patch.dict(os.environ, env),
            patch.object(comments_runner, "check_available_credits", side_effect=CreditCheckError("credit_check_failed")),
            patch.object(comments_runner, "get_supabase_client", return_value=MagicMock()),
            patch.object(comments_runner, "get_daily_spend_usd", return_value=0.0),
            patch.object(comments_runner, "get_recent_posts", return_value=[{"id": "1"}]),
            patch.object(comments_runner, "run_loop", return_value={"failed_credits": 1}),
            patch.object(comments_runner, "start_ingest_run", return_value="c-run-budget") as start_mock,
            patch.object(comments_runner, "finish_ingest_run") as finish_mock,
        ):
            comments_runner.main()

        self.assertIsNone(start_mock.call_args.kwargs["openrouter_credits_usd"])
        self.assertEqual(finish_mock.call_args.kwargs["status"], "budget_stopped")
        self.assertEqual(finish_mock.call_args.kwargs["note"], "insufficient_credits")

        # Partial failure
        with (
            patch.dict(os.environ, env),
            patch.object(comments_runner, "check_available_credits", side_effect=CreditCheckError("credit_check_failed")),
            patch.object(comments_runner, "get_supabase_client", return_value=MagicMock()),
            patch.object(comments_runner, "get_daily_spend_usd", return_value=0.0),
            patch.object(comments_runner, "get_recent_posts", return_value=[{"id": "1"}, {"id": "2"}]),
            patch.object(comments_runner, "run_loop", return_value={"commented": 1, "failed_generate": 1}),
            patch.object(comments_runner, "start_ingest_run", return_value="c-run-partial"),
            patch.object(comments_runner, "finish_ingest_run") as finish_mock,
        ):
            comments_runner.main()

        self.assertEqual(finish_mock.call_args.kwargs["status"], "partial_failure")
        self.assertEqual(finish_mock.call_args.kwargs["comments_created_count"], 1)
        self.assertEqual(finish_mock.call_args.kwargs["error_count"], 1)

        # Unhandled exception -> failed in finally
        with (
            patch.dict(os.environ, env),
            patch.object(comments_runner, "check_available_credits", side_effect=CreditCheckError("credit_check_failed")),
            patch.object(comments_runner, "get_supabase_client", return_value=MagicMock()),
            patch.object(comments_runner, "get_daily_spend_usd", return_value=0.0),
            patch.object(comments_runner, "get_recent_posts", side_effect=RuntimeError("supabase timeout")),
            patch.object(comments_runner, "start_ingest_run", return_value="c-run-err"),
            patch.object(comments_runner, "finish_ingest_run") as finish_mock,
        ):
            with self.assertRaises(RuntimeError):
                comments_runner.main()

        self.assertEqual(finish_mock.call_args.kwargs["status"], "failed")
        self.assertEqual(finish_mock.call_args.kwargs["error_count"], 1)
        self.assertIn("supabase timeout", finish_mock.call_args.kwargs["note"])


if __name__ == "__main__":
    unittest.main()
