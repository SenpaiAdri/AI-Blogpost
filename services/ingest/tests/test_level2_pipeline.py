import json
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if "openai" not in sys.modules:
    openai_module = types.ModuleType("openai")
    openai_module.OpenAI = object
    sys.modules["openai"] = openai_module

import main as cli_main
from generation import llm_client
from pipeline import discover, formatting, orchestrator, persistence, process_queue
from selection import scoring
from selection.models import NewsItem


def _valid_post_payload(source_url: str = "https://example.com/story", content_extra: str = ""):
    body = ("## Release details\n\nConfirmed technical details from the official post. " * 12) + content_extra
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


class ScoringAndGroundingTests(unittest.TestCase):
    def test_build_cluster_key_normalizes_and_sorts_deterministically(self):
        k1 = scoring.build_cluster_key("The OpenAI launch of GPT-5 Turbo for developers")
        k2 = scoring.build_cluster_key("Developers get GPT-5 Turbo from OpenAI launch")
        self.assertEqual(k1, k2)
        self.assertNotIn("the", k1.split("-"))
        self.assertNotIn("for", k1.split("-"))

    def test_build_cluster_key_uses_fallback_title_when_signature_empty(self):
        key = scoring.build_cluster_key("and the of", fallback_title="DeepSeek Releases R2 Benchmark")
        self.assertIn("deepseek", key)
        self.assertIn("r2", key)

    def test_find_ungrounded_urls_allows_source_domain_and_scraped_urls(self):
        content = (
            "Read [primary](https://www.example.com/story?utm_source=x), "
            "[docs](https://docs.example.com/api), "
            "[cited](https://bench.org/results), and "
            "[hallucinated](https://fake-news.invalid/made-up)."
        )
        ungrounded = scoring.find_ungrounded_urls(
            content,
            allowed_urls={"https://example.com/story"},
            source_text="Full benchmark at https://bench.org/results?ref=rss.",
        )
        self.assertEqual(ungrounded, ["https://fake-news.invalid/made-up"])

    def test_score_candidate_parses_json_tracks_cost_and_clamps(self):
        fake_msg = MagicMock(
            content=json.dumps({
                "score": 11.4,
                "reason": "Major model release.",
                "story_signature": "openai gpt 5 release",
            })
        )
        fake_response = MagicMock(
            choices=[MagicMock(message=fake_msg)],
            usage=MagicMock(prompt_tokens=300, completion_tokens=80),
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create.return_value = fake_response

        with (
            patch.object(scoring, "OPENROUTER_API_KEY", "test-key"),
            patch.object(scoring, "OpenAI", return_value=fake_client),
            patch.object(scoring.cost_tracker, "should_continue", return_value=True),
            patch.object(scoring.cost_tracker, "track_request") as track,
        ):
            res = scoring.score_candidate(
                title="OpenAI releases GPT-5",
                source_name="Example",
                snippet="New model",
                scraped_content="Full technical report.",
            )

        self.assertIsNotNone(res)
        self.assertEqual(res["score"], 10.0)
        self.assertEqual(res["cluster_key"], scoring.build_cluster_key("openai gpt 5 release"))
        self.assertGreater(res["cost_usd"], 0)
        track.assert_called_once()

    def test_score_candidate_sets_insufficient_credits_on_402(self):
        error = RuntimeError("quota exceeded")
        error.status_code = 402
        fake_client = MagicMock()
        fake_client.chat.completions.create.side_effect = error

        with (
            patch.object(scoring, "OPENROUTER_API_KEY", "test-key"),
            patch.object(scoring, "OpenAI", return_value=fake_client),
            patch.object(scoring.cost_tracker, "should_continue", return_value=True),
        ):
            res = scoring.score_candidate("Title", "Src", "Snippet", "Body")

        self.assertIsNone(res)
        self.assertEqual(llm_client.generation_failure_reason(), "insufficient_credits")


class LlmClientCostMetadataTests(unittest.TestCase):
    def test_generate_with_openrouter_attaches_cost_usd(self):
        payload = {
            "title": "Cost metadata check",
            "slug": "cost-metadata-check",
            "tldr": ["One"],
            "content": "## Update\n\nDetailed verified news content. " * 20,
            "excerpt": "Verified news update.",
            "tags": ["AI"],
        }
        fake_response = MagicMock(
            choices=[MagicMock(message=MagicMock(content=json.dumps(payload), refusal=None), finish_reason="stop")],
            usage=MagicMock(prompt_tokens=1000, completion_tokens=500),
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create.return_value = fake_response

        with (
            patch.object(llm_client, "OPENROUTER_API_KEY", "test-key"),
            patch.object(llm_client, "OpenAI", return_value=fake_client),
            patch.object(llm_client, "cost_tracker"),
            patch.object(llm_client, "calculate_cost_usd", return_value=0.000155),
        ):
            result = llm_client.generate_with_openrouter(
                topic="Cost metadata",
                article_content="Source text",
                source_name="Example",
                source_url="https://example.com/post",
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["usage_metadata"]["cost_usd"], 0.000155)


class FormattingAndPersistenceTests(unittest.TestCase):
    def test_format_context_includes_secondary_sources(self):
        item = NewsItem(
            title="Primary Story",
            link="https://example.com/primary",
            snippet="Snippet",
            source="Example",
            pub_date=datetime(2026, 12, 1, 10, 0, 0),
        )
        context = formatting.format_context_for_ai(
            item,
            "Primary article body",
            source_name="Example",
            secondary_sources=[
                {"name": "OtherOutlet", "title": "Follow-up angle", "url": "https://other.example/story"},
            ],
        )
        self.assertIn("Additional Coverage:", context)
        self.assertIn("OtherOutlet: Follow-up angle (https://other.example/story)", context)

    def test_save_post_returning_id_recovers_existing_id_on_duplicate_error(self):
        client = MagicMock()
        client.from_.return_value.upsert.return_value.execute.return_value.data = [{"id": 10}]
        client.from_.return_value.insert.return_value.execute.side_effect = RuntimeError("duplicate key value violates unique constraint")

        with patch.object(persistence, "get_post_id_by_ingest_item", return_value="existing-post-id"):
            post_id = persistence.save_post_returning_id(
                client,
                {"title": "Test", "tags": ["AI"], "ingest_item_id": "item-1"},
            )
        self.assertEqual(post_id, "existing-post-id")


class DiscoverStageTests(unittest.TestCase):
    def test_discover_enqueues_unseen_valid_items_without_llm_calls(self):
        now = datetime(2026, 12, 1, 12, 0, 0)
        items = [
            NewsItem("AI model release", "https://example.com/seen?utm_source=rss", "AI news", "Feed A", now),
            NewsItem("AI bad url", "javascript:alert(1)", "AI news", "Feed A", now),
            NewsItem("AI fresh one", "https://example.com/fresh-1?ref=hn", "LLM update", "Feed A", now),
            NewsItem("AI fresh dup", "https://www.example.com/fresh-1", "LLM update", "Feed B", now),
        ]
        stats = {}
        with (
            patch.object(discover, "fetch_all_news", return_value=items),
            patch.object(discover, "filter_tech_news", return_value=items),
            patch.object(discover, "enqueue_ingest_items", return_value=1) as enqueue,
        ):
            count = discover.run_discover(
                client=MagicMock(),
                active_topics=[],
                active_rss_sources=[],
                existing_urls={"https://example.com/seen"},
                run_stats=stats,
            )

        self.assertEqual(count, 1)
        self.assertEqual(stats["discovered"], 1)
        self.assertEqual(stats["skipped_duplicate_url"], 1)
        self.assertEqual(stats["skipped_invalid_url"], 1)
        enqueued_rows = enqueue.call_args.args[1]
        self.assertEqual(len(enqueued_rows), 1)
        self.assertEqual(enqueued_rows[0]["canonical_url"], "https://example.com/fresh-1")
        self.assertEqual(enqueued_rows[0]["status"], "NEW")


class ProcessQueueTests(unittest.TestCase):
    def _base_item(self, **overrides):
        row = {
            "id": "item-1",
            "canonical_url": "https://example.com/story",
            "url": "https://example.com/story",
            "source_name": "Example",
            "title": "New AI Framework Ships",
            "snippet": "Fast AI framework.",
            "published_at": datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).isoformat(),
            "status": "NEW",
            "cluster_key": None,
            "secondary_sources": [],
            "scraped_content": None,
            "relevance_score": None,
            "attempts": 0,
        }
        row.update(overrides)
        return row

    def test_resumes_from_cached_scraped_and_routes_draft(self):
        item = self._base_item(status="SCRAPED", scraped_content="Cached article body.")
        updates = []
        stats = {}
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "scrape_article") as scrape,
            patch.object(process_queue, "score_candidate", return_value={
                "score": 6.5,
                "reason": "Solid update",
                "story_signature": "ai framework",
                "cluster_key": "ai-framework",
                "model": "score-model",
                "input_tokens": 100,
                "output_tokens": 20,
                "cost_usd": 0.00001,
            }),
            patch.object(process_queue, "find_cluster_primary", return_value=None),
            patch.object(process_queue, "generate_blog_post", return_value=_valid_post_payload()),
            patch.object(process_queue, "save_post_returning_id", return_value="post-123") as save,
            patch.object(process_queue, "log_ai_generation_result") as audit,
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), stats)

        scrape.assert_not_called()
        self.assertEqual(outcome["drafted"], 1)
        self.assertEqual(outcome["published"], 0)
        saved_post = save.call_args.args[1]
        self.assertFalse(saved_post["is_published"])
        self.assertIsNone(saved_post["published_at"])
        self.assertEqual(saved_post["ingest_item_id"], "item-1")
        self.assertEqual(updates[-1][1]["status"], "DRAFTED")
        self.assertEqual(updates[-1][1]["post_id"], "post-123")
        self.assertIsNone(updates[-1][1]["locked_by"])
        stages = [c.kwargs["stage"] for c in audit.call_args_list]
        self.assertEqual(stages, ["score", "generate"])

    def test_auto_publishes_high_score_and_passes_secondary_sources(self):
        secondary = [{"name": "TechOutlet", "url": "https://techoutlet.example/coverage", "title": "TechOutlet angle"}]
        item = self._base_item(
            status="SCORED",
            scraped_content="Cached body.",
            relevance_score=8.7,
            secondary_sources=secondary,
        )
        updates = []
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "score_candidate") as scorer,
            patch.object(process_queue, "generate_blog_post", return_value=_valid_post_payload()) as gen,
            patch.object(process_queue, "save_post_returning_id", return_value="post-pub"),
            patch.object(process_queue, "log_ai_generation_result"),
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), {})

        scorer.assert_not_called()
        self.assertIn("Additional Coverage:", gen.call_args.kwargs["article_content"])
        self.assertIn("TechOutlet angle", gen.call_args.kwargs["article_content"])
        self.assertEqual(outcome["published"], 1)
        self.assertEqual(updates[-1][1]["status"], "PUBLISHED")

    def test_low_score_skips_generation(self):
        item = self._base_item(scraped_content="Cached")
        updates = []
        stats = {}
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "score_candidate", return_value={
                "score": 2.5,
                "reason": "PR fluff",
                "story_signature": "pr fluff",
                "cluster_key": "pr-fluff",
                "model": "score-model",
                "input_tokens": 50,
                "output_tokens": 10,
                "cost_usd": 0.000005,
            }),
            patch.object(process_queue, "generate_blog_post") as gen,
            patch.object(process_queue, "log_ai_generation_result"),
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), stats)

        gen.assert_not_called()
        self.assertEqual(outcome["scored_skipped"], 1)
        self.assertEqual(stats["scored_skipped"], 1)
        self.assertEqual(updates[-1][1]["status"], "SKIPPED")
        self.assertIsNone(updates[-1][1]["locked_by"])

    def test_clusters_duplicate_and_attaches_secondary_source(self):
        item = self._base_item(scraped_content="Cached")
        primary = {"id": "primary-99", "secondary_sources": []}
        updates = []
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "score_candidate", return_value={
                "score": 7.5,
                "reason": "Big story",
                "story_signature": "openai gpt 5",
                "cluster_key": "5-gpt-openai",
                "model": "score-model",
                "input_tokens": 80,
                "output_tokens": 20,
                "cost_usd": 0.000008,
            }),
            patch.object(process_queue, "find_cluster_primary", return_value=primary),
            patch.object(process_queue, "append_secondary_source") as attach,
            patch.object(process_queue, "generate_blog_post") as gen,
            patch.object(process_queue, "log_ai_generation_result"),
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), {})

        gen.assert_not_called()
        attach.assert_called_once()
        self.assertEqual(outcome["clustered_skipped"], 1)
        self.assertEqual(updates[-1][1]["status"], "SKIPPED")
        self.assertEqual(updates[-1][1]["score_reason"], "clustered_duplicate:primary-99")

    def test_402_preserves_attempts_releases_all_locks_and_stops(self):
        items = [self._base_item(id="item-1", attempts=1, scraped_content="Body"), self._base_item(id="item-2")]
        updates = []
        llm_client.set_generation_failure_reason("insufficient_credits")
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=items),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "score_candidate", side_effect=lambda **kw: (llm_client.set_generation_failure_reason("insufficient_credits") or None)),
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), {})

        self.assertTrue(outcome["budget_stopped_early"])
        self.assertEqual(outcome["note"], "insufficient_credits")
        self.assertEqual(len(updates), 2)
        for _item_id, fields in updates:
            self.assertNotIn("attempts", fields)
            self.assertIsNone(fields["locked_by"])
            self.assertIsNone(fields["locked_at"])

    def test_budget_exhausted_releases_locks_without_scoring(self):
        items = [self._base_item(id="item-1"), self._base_item(id="item-2")]
        updates = []
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=items),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=False),
            patch.object(process_queue, "score_candidate") as scorer,
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), {})

        scorer.assert_not_called()
        self.assertTrue(outcome["budget_stopped_early"])
        self.assertEqual([i for i, _ in updates], ["item-1", "item-2"])

    def test_transient_failure_uses_exponential_backoff_and_preserves_cache(self):
        item = self._base_item(status="SCORED", scraped_content="Cached body", relevance_score=7.0, attempts=1)
        updates = []
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "generate_blog_post", side_effect=RuntimeError("Bearer secret-token boom")),
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), {})

        self.assertEqual(outcome["retried_failed"], 1)
        fields = updates[-1][1]
        self.assertEqual(fields["status"], "FAILED")
        self.assertEqual(fields["attempts"], 2)
        self.assertIn("next_retry_at", fields)
        self.assertNotIn("secret-token", fields["last_error"])
        self.assertNotIn("scraped_content", fields)
        self.assertNotIn("relevance_score", fields)

    def test_ungrounded_url_fails_validation(self):
        item = self._base_item(status="SCORED", scraped_content="Cached body", relevance_score=7.5)
        bad_post = _valid_post_payload(content_extra=" See https://hallucinated.example.org/fake.")
        updates = []
        stats = {}
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value=None),
            patch.object(process_queue.cost_tracker, "should_continue", return_value=True),
            patch.object(process_queue, "generate_blog_post", return_value=bad_post),
            patch.object(process_queue, "save_post_returning_id") as save,
            patch.object(process_queue, "log_ai_generation_result") as audit,
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            outcome = process_queue.run_process_queue(MagicMock(), [], set(), stats)

        save.assert_not_called()
        self.assertEqual(outcome["retried_failed"], 1)
        self.assertEqual(stats["failed_validation"], 1)
        self.assertEqual(audit.call_args.kwargs["failure_reason"], "ungrounded_urls")
        self.assertTrue(updates[-1][1]["last_error"].startswith("ungrounded_urls:"))

    def test_idempotent_retry_finalizes_existing_post(self):
        item = self._base_item(status="SCORED", relevance_score=6.0)
        updates = []
        with (
            patch.object(process_queue, "claim_ingest_items", return_value=[item]),
            patch.object(process_queue, "get_post_id_by_ingest_item", return_value="existing-post-42"),
            patch.object(process_queue, "generate_blog_post") as gen,
            patch.object(process_queue, "update_ingest_item", side_effect=lambda _c, i, f: updates.append((i, f))),
        ):
            process_queue.run_process_queue(MagicMock(), [], set(), {})

        gen.assert_not_called()
        self.assertEqual(updates[-1][1]["post_id"], "existing-post-42")
        self.assertEqual(updates[-1][1]["status"], "DRAFTED")
        self.assertIsNone(updates[-1][1]["locked_by"])


class CliAndOrchestratorStageTests(unittest.TestCase):
    def test_parse_args_stage_choices(self):
        self.assertIsNone(cli_main.parse_args([]).stage)
        self.assertEqual(cli_main.parse_args(["--stage", "discover"]).stage, "discover")
        self.assertEqual(cli_main.parse_args(["--stage", "process"]).stage, "process")
        self.assertEqual(cli_main.parse_args(["--stage", "all"]).stage, "all")

    def test_discover_stage_skips_credit_check_and_process_queue(self):
        with (
            patch.object(orchestrator, "validate_environment", return_value=True) as env_check,
            patch.object(orchestrator, "check_available_credits") as credit_check,
            patch.object(orchestrator, "get_supabase_client", return_value=MagicMock()),
            patch.object(orchestrator, "get_active_topic_guidance", return_value=[]),
            patch.object(orchestrator, "get_active_rss_sources", return_value=[]),
            patch.object(orchestrator, "get_all_existing_urls", return_value=set()),
            patch.object(orchestrator, "run_discover", return_value=4) as discover_fn,
            patch.object(orchestrator, "run_process_queue") as process_fn,
            patch.object(orchestrator, "log_summary") as log_sum,
        ):
            orchestrator.main(stage="discover")

        env_check.assert_called_once_with(require_openrouter=False)
        credit_check.assert_not_called()
        discover_fn.assert_called_once()
        process_fn.assert_not_called()
        summary = log_sum.call_args.args[0]
        self.assertEqual(summary["stage"], "discover")
        self.assertEqual(summary["note"], "discover_only")

    def test_process_stage_checks_credits_sets_baseline_and_skips_discover(self):
        with (
            patch.object(orchestrator, "validate_environment", return_value=True) as env_check,
            patch.object(orchestrator, "check_available_credits", return_value=2.0) as credit_check,
            patch.object(orchestrator, "get_supabase_client", return_value=MagicMock()),
            patch.object(orchestrator, "get_active_topic_guidance", return_value=[]),
            patch.object(orchestrator, "get_active_rss_sources", return_value=[]),
            patch.object(orchestrator, "get_all_existing_urls", return_value=set()),
            patch.object(orchestrator, "get_daily_spend_usd", return_value=0.42) as spend_fn,
            patch.object(orchestrator.cost_tracker, "set_baseline_spend") as set_base,
            patch.object(orchestrator.cost_tracker, "get_effective_daily_spend", return_value=0.55),
            patch.object(orchestrator, "run_discover") as discover_fn,
            patch.object(orchestrator, "run_process_queue", return_value={
                "claimed": 2,
                "scored_skipped": 0,
                "clustered_skipped": 0,
                "drafted": 1,
                "published": 1,
                "retried_failed": 0,
                "budget_stopped_early": False,
                "note": None,
            }) as process_fn,
            patch.object(orchestrator, "log_summary") as log_sum,
        ):
            orchestrator.main(stage="process")

        env_check.assert_called_once_with(require_openrouter=True)
        credit_check.assert_called_once()
        discover_fn.assert_not_called()
        spend_fn.assert_called_once()
        set_base.assert_called_once_with(0.42)
        process_fn.assert_called_once()
        summary = log_sum.call_args.args[0]
        self.assertEqual(summary["stage"], "process")
        self.assertEqual(summary["daily_spend_usd"], 0.55)
        self.assertEqual(summary["new_posts_saved"], 2)


if __name__ == "__main__":
    unittest.main()
