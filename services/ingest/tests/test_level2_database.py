import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from infra import database
from infra.ai_audit import log_ai_generation_result
from infra import metrics
from models import PostInsertModel


class Level2DatabaseTests(unittest.TestCase):
    def test_enqueue_ingest_items_upserts_and_returns_inserted_count(self):
        client = MagicMock()
        table = client.from_.return_value
        table.upsert.return_value.execute.return_value.data = [{'id': '1'}, {'id': '2'}]

        items = [
            {'canonical_url': 'https://example.com/a', 'url': 'https://example.com/a', 'source_name': 'Feed', 'title': 'A'},
            {'canonical_url': 'https://example.com/b', 'url': 'https://example.com/b', 'source_name': 'Feed', 'title': 'B'},
        ]
        inserted = database.enqueue_ingest_items(client, items)

        self.assertEqual(inserted, 2)
        client.from_.assert_called_with('ingest_items')
        table.upsert.assert_called_with(items, on_conflict='canonical_url', ignore_duplicates=True)

    def test_enqueue_ingest_items_empty_noop(self):
        client = MagicMock()
        self.assertEqual(database.enqueue_ingest_items(client, []), 0)
        client.from_.assert_not_called()

    def test_claim_ingest_items_calls_rpc_with_expected_args(self):
        client = MagicMock()
        expected = [{'id': 'item-1', 'status': 'NEW'}]
        client.rpc.return_value.execute.return_value.data = expected

        rows = database.claim_ingest_items(
            client,
            worker_id='worker-1',
            batch_size=4,
            max_attempts=5,
            lease_seconds=600,
        )

        self.assertEqual(rows, expected)
        client.rpc.assert_called_once_with(
            'claim_ingest_items',
            {
                'p_worker_id': 'worker-1',
                'p_batch_size': 4,
                'p_max_attempts': 5,
                'p_lease_seconds': 600,
            },
        )

    def test_update_ingest_item_sets_updated_at_without_mutating_input(self):
        client = MagicMock()
        query = client.from_.return_value.update.return_value
        query.eq.return_value.execute.return_value.data = [{'id': 'item-1', 'status': 'SCRAPED'}]
        fields = {'status': 'SCRAPED'}

        updated = database.update_ingest_item(client, 'item-1', fields)

        self.assertEqual(updated, {'id': 'item-1', 'status': 'SCRAPED'})
        self.assertNotIn('updated_at', fields)
        sent_payload = client.from_.return_value.update.call_args.args[0]
        self.assertEqual(sent_payload['status'], 'SCRAPED')
        self.assertIn('updated_at', sent_payload)
        query.eq.assert_called_once_with('id', 'item-1')

    def test_update_ingest_item_preserves_explicit_updated_at(self):
        client = MagicMock()
        client.from_.return_value.update.return_value.eq.return_value.execute.return_value.data = []

        result = database.update_ingest_item(
            client,
            'item-1',
            {'status': 'SKIPPED', 'updated_at': '2026-12-29T00:00:00+00:00'},
        )

        self.assertIsNone(result)
        sent_payload = client.from_.return_value.update.call_args.args[0]
        self.assertEqual(sent_payload['updated_at'], '2026-12-29T00:00:00+00:00')

    def test_find_cluster_primary_queries_active_statuses_excluding_self(self):
        client = MagicMock()
        expected = {'id': 'primary-1', 'cluster_key': 'openai-model', 'secondary_sources': []}
        q = client.from_.return_value.select.return_value
        q.eq.return_value.neq.return_value.in_.return_value.gte.return_value.order.return_value.order.return_value.limit.return_value.execute.return_value.data = [expected]

        found = database.find_cluster_primary(client, 'openai-model', exclude_id='item-2', lookback_hours=48)

        self.assertEqual(found, expected)
        q.eq.assert_called_once_with('cluster_key', 'openai-model')
        q.eq.return_value.neq.assert_called_once_with('id', 'item-2')
        q.eq.return_value.neq.return_value.in_.assert_called_once_with('status', ['SCORED', 'DRAFTED', 'PUBLISHED'])

    def test_find_cluster_primary_blank_key_returns_none(self):
        client = MagicMock()
        self.assertIsNone(database.find_cluster_primary(client, '', exclude_id='item-2'))
        client.from_.assert_not_called()

    def test_append_secondary_source_dedupes_by_normalized_url(self):
        client = MagicMock()
        client.from_.return_value.update.return_value.eq.return_value.execute.return_value.data = [{'id': 'primary-1'}]
        primary = {
            'id': 'primary-1',
            'url': 'https://example.com/primary',
            'secondary_sources': [
                {'name': 'Existing', 'url': 'https://www.other.com/story?utm_source=rss'},
            ],
        }

        # Duplicate of existing secondary (tracking params + www normalized)
        database.append_secondary_source(client, primary, {'name': 'Dup', 'url': 'https://other.com/story'})
        client.from_.assert_not_called()

        # Duplicate of primary URL itself
        database.append_secondary_source(client, primary, {'name': 'Self', 'url': 'https://www.example.com/primary?ref=feed'})
        client.from_.assert_not_called()

        # Distinct source gets appended
        database.append_secondary_source(client, primary, {'name': 'NewSrc', 'url': 'https://third.com/news'})
        client.from_.assert_called_once_with('ingest_items')
        sent_payload = client.from_.return_value.update.call_args.args[0]
        self.assertEqual(len(sent_payload['secondary_sources']), 2)
        self.assertEqual(sent_payload['secondary_sources'][1]['url'], 'https://third.com/news')
        self.assertEqual(len(primary['secondary_sources']), 2)

    def test_get_post_id_by_ingest_item(self):
        client = MagicMock()
        q = client.from_.return_value.select.return_value
        q.eq.return_value.limit.return_value.execute.return_value.data = [{'id': 'post-abc'}]

        self.assertEqual(database.get_post_id_by_ingest_item(client, 'item-1'), 'post-abc')
        q.eq.assert_called_once_with('ingest_item_id', 'item-1')

        q.eq.return_value.limit.return_value.execute.return_value.data = []
        self.assertIsNone(database.get_post_id_by_ingest_item(client, 'item-2'))

    def test_get_daily_spend_usd_paginates_and_skips_nulls(self):
        client = MagicMock()
        query = client.from_.return_value.select.return_value.gte.return_value.order.return_value
        page_1 = MagicMock(data=[{'cost_usd': 0.125}, {'cost_usd': None}])
        page_2 = MagicMock(data=[{'cost_usd': '0.375'}, {'cost_usd': 'bad'}])
        page_3 = MagicMock(data=[])
        query.range.return_value.execute.side_effect = [page_1, page_2, page_3]

        total = database.get_daily_spend_usd(client, since_iso='2026-12-29T00:00:00+00:00', page_size=2)

        self.assertAlmostEqual(total, 0.50, places=6)
        self.assertEqual(query.range.call_count, 3)
        gte_mock = client.from_.return_value.select.return_value.gte
        self.assertEqual(gte_mock.call_count, 3)
        gte_mock.assert_called_with('created_at', '2026-12-29T00:00:00+00:00')


class MetricsAndAuditTests(unittest.TestCase):
    def test_calculate_cost_usd_known_and_fallback_model(self):
        known = metrics.calculate_cost_usd('deepseek/deepseek-v4-flash-0731', 1_000_000, 1_000_000)
        self.assertAlmostEqual(known, 0.065 + 0.18, places=6)

        with patch.object(metrics, 'COST_PER_MILLION_TOKENS', 0.5):
            fallback = metrics.calculate_cost_usd('unknown/model', 500_000, 500_000)
        self.assertAlmostEqual(fallback, 0.5, places=6)

    def test_cost_tracker_baseline_budget_enforcement(self):
        tracker = metrics.CostTracker()
        with patch.object(metrics, 'DAILY_BUDGET_LIMIT', 1.0):
            tracker.set_baseline_spend(0.80)
            self.assertAlmostEqual(tracker.get_effective_daily_spend(), 0.80, places=6)
            self.assertFalse(tracker.is_over_budget())
            self.assertTrue(tracker.should_continue())

            with patch.object(metrics, 'COST_PER_MILLION_TOKENS', 1.0):
                req_cost = tracker.track_request('unknown/model', 100_000, 150_000)

            self.assertAlmostEqual(req_cost, 0.25, places=6)
            self.assertAlmostEqual(tracker.get_effective_daily_spend(), 1.05, places=6)
            self.assertTrue(tracker.is_over_budget())
            self.assertFalse(tracker.should_continue())

    def test_ai_audit_writes_level2_columns(self):
        client = MagicMock()
        log_ai_generation_result(
            client,
            topic='AI Release',
            source_name='Feed',
            source_url='https://example.com/post',
            status='success',
            output_json={'ai_model': 'deepseek/deepseek-v4-flash-0731'},
            validated=True,
            input_tokens=1200,
            output_tokens=450,
            cost_usd=0.000159,
            stage='score',
        )

        payload = client.from_.return_value.insert.call_args.args[0]
        self.assertEqual(payload['input_tokens'], 1200)
        self.assertEqual(payload['output_tokens'], 450)
        self.assertAlmostEqual(payload['cost_usd'], 0.000159, places=6)
        self.assertEqual(payload['stage'], 'score')

    def test_post_insert_model_accepts_optional_ingest_item_id(self):
        base = {
            'title': 'Sample AI Article Title',
            'content': 'A' * 500,
            'tldr': ['Summary point'],
            'source_url': [{'name': 'Feed', 'url': 'https://example.com/article'}],
            'tags': ['AI'],
        }
        m_default = PostInsertModel(**base)
        self.assertIsNone(m_default.ingest_item_id)

        m_linked = PostInsertModel(
            **base,
            ingest_item_id='11111111-1111-1111-1111-111111111111',
            usage_metadata={'input_tokens': 1200, 'output_tokens': 450, 'cost_usd': 0.000159},
        )
        self.assertEqual(m_linked.ingest_item_id, '11111111-1111-1111-1111-111111111111')
        self.assertAlmostEqual(m_linked.usage_metadata['cost_usd'], 0.000159, places=6)


if __name__ == '__main__':
    unittest.main()
