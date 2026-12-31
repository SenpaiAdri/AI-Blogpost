import os
import sys
import unittest
from unittest.mock import MagicMock
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from pipeline.run_stats import run_failed
from pipeline.persistence import batch_save_posts
from infra.database import get_active_topic_guidance, get_active_rss_sources
from generation.llm_client import classify_provider_error

class ReliabilityTests(unittest.TestCase):
    def test_failure_policy(self):
        self.assertTrue(run_failed(0, {'failed_ai': 5}, None))
        self.assertTrue(run_failed(1, {}, False))
        self.assertFalse(run_failed(1, {'failed_ai': 2}, True))
        self.assertFalse(run_failed(0, {'skipped_duplicate_url': 5}, None))

    def test_config_read_failures_propagate(self):
        client = MagicMock()
        client.from_.side_effect = RuntimeError('unavailable')
        for operation in (get_active_topic_guidance, get_active_rss_sources):
            with self.assertRaises(RuntimeError): operation(client)

    def test_safe_error_classification(self):
        for status, expected in [(402, 'insufficient_credits'), (429, 'rate_limited'), (401, 'provider_authentication_failed'), (500, 'provider_unavailable')]:
            error = Exception('secret bearer value')
            error.status_code = status
            self.assertEqual(classify_provider_error(error), expected)

    def test_partial_batch_save_identifies_inserted_posts(self):
        client = MagicMock()
        client.from_.return_value.upsert.return_value.execute.return_value.data = [{'id': 1}]
        client.from_.return_value.insert.return_value.execute.side_effect = [MagicMock(data=[{'id':'post-1'}]), RuntimeError('link failed')]
        result = batch_save_posts(client, [{'title':'A', 'tags':['AI']}])
        self.assertFalse(result.ok)
        self.assertEqual(result.saved_post_ids, ['post-1'])

    def test_get_all_existing_urls_paginates_and_normalizes(self):
        from infra.database import get_all_existing_urls

        client = MagicMock()
        select_query = client.from_.return_value.select.return_value
        query = select_query.order.return_value
        page_1 = MagicMock(data=[
            {'source_url': [{'name': 'A', 'url': 'https://www.example.com/a?utm_source=rss'}]},
            {'source_url': [{'name': 'B', 'url': 'https://example.com/b'}]},
        ])
        page_2 = MagicMock(data=[
            {'source_url': [{'name': 'C', 'url': 'https://example.com/c?ref=hn'}]},
        ])
        query.range.return_value.execute.side_effect = [page_1, page_2]

        urls = get_all_existing_urls(client, days=0, page_size=2)

        self.assertEqual(urls, {
            'https://example.com/a',
            'https://example.com/b',
            'https://example.com/c',
        })
        select_query.order.assert_called_with('id')
        query.gte.assert_not_called()

    def test_process_news_item_tracks_saved_url_and_save_error(self):
        from unittest.mock import patch
        from pipeline import processor

        item = MagicMock(title='Story', link='https://www.example.com/story?utm_medium=feed', source='Feed')
        existing = set()
        stats = {}
        with (
            patch.object(processor, 'validate_url', return_value=True),
            patch.object(processor, '_generate_validated_post', return_value={'title': 'Saved'}),
            patch.object(processor, 'save_post', return_value=True),
        ):
            self.assertTrue(processor.process_news_item(MagicMock(), item, existing, max_retries=1, run_stats=stats))
        self.assertIn('https://example.com/story', existing)

        with (
            patch.object(processor, 'validate_url', return_value=True),
            patch.object(processor, '_generate_validated_post', return_value={'title': 'Saved'}),
            patch.object(processor, 'save_post', return_value=False),
        ):
            self.assertFalse(processor.process_news_item(MagicMock(), item, set(), max_retries=1, run_stats=stats))
        self.assertEqual(stats['processing_errors'], 1)

if __name__ == '__main__': unittest.main()

class PipelineExitTests(unittest.TestCase):
    def test_all_generation_failures_fail_the_job(self):
        from unittest.mock import patch
        from pipeline import orchestrator

        def fail(*args, **kwargs):
            kwargs['run_stats']['failed_ai'] = 1
            kwargs['run_stats']['retried_failed'] = 1
            return {
                'claimed': 1,
                'scored_skipped': 0,
                'clustered_skipped': 0,
                'drafted': 0,
                'published': 0,
                'retried_failed': 1,
                'budget_stopped_early': False,
                'note': None,
            }

        with (
            patch.object(orchestrator, 'check_available_credits', return_value=1),
            patch.object(orchestrator, 'validate_environment', return_value=True),
            patch.object(orchestrator, 'get_supabase_client'),
            patch.object(orchestrator, 'get_active_topic_guidance', return_value=[]),
            patch.object(orchestrator, 'get_active_rss_sources', return_value=[{'name': 'Feed', 'url': 'https://example.invalid'}]),
            patch.object(orchestrator, 'get_all_existing_urls', return_value=set()),
            patch.object(orchestrator, 'get_daily_spend_usd', return_value=0.0),
            patch.object(orchestrator, 'run_discover', return_value=1),
            patch.object(orchestrator, 'run_process_queue', side_effect=fail),
            patch.object(orchestrator.cost_tracker, 'set_baseline_spend'),
            patch.object(orchestrator.cost_tracker, 'get_effective_daily_spend', return_value=0.0),
        ):
            with self.assertRaises(SystemExit) as exit_result:
                orchestrator.main()
            self.assertEqual(exit_result.exception.code, 1)

class SummaryTests(unittest.TestCase):
    def test_summary_is_visible_in_github_without_raw_provider_details(self):
        import tempfile
        from unittest.mock import patch
        from pipeline.run_stats import log_summary
        with tempfile.NamedTemporaryFile(mode='r+') as output, patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': output.name}):
            log_summary({'new_posts_saved': 1, 'failed_ai': 2, 'failed_validation': 0, 'processing_errors': 0, 'batch_insert_ok': None})
            output.seek(0)
            content = output.read()
            self.assertIn('Saved posts: 1', content)
            self.assertIn('AI failures: 2', content)
            self.assertNotIn('Batch save succeeded', content)
