"""Проверки сценарного расчета."""

import unittest

from content_capacity import calculate
from content_queue import TASKS


class CapacityTest(unittest.TestCase):
    def test_default_scenarios(self):
        for clients, required, actions in [(10, 220, 30), (50, 1100, 150), (100, 2200, 300)]:
            with self.subTest(clients=clients):
                row = calculate(clients)
                self.assertEqual(row.required_runs, required)
                self.assertEqual(row.owner_actions, actions)
                self.assertEqual(row.scheduled_slots, 720)
                self.assertEqual(row.spare_slots, 720 - required)
                self.assertIsNone(row.subscription_capacity)

    def test_partial_batch_and_reduced_capacity(self):
        row = calculate(2, articles=4, batch=3, days=28, hours_between_runs=2,
                        topic_runs=1, subscription_runs=8)
        self.assertEqual(row.runs_per_client, 5)
        self.assertEqual(row.required_runs, 10)
        self.assertEqual(row.scheduled_slots, 336)
        self.assertEqual(row.slots_needed_days, 1)
        self.assertEqual(row.subscription_capacity, 8)
        self.assertEqual(row.effective_slots, 8)
        self.assertEqual(row.shortfall, 2)

    def test_no_topics_and_single_article_batches(self):
        row = calculate(1, articles=30, batch=1, topic_runs=0)
        self.assertEqual(row.required_runs, 60)
        self.assertEqual(row.manual_runs, 22)
        self.assertIsNone(calculate(1, articles=4).manual_runs)

    def test_queue_with_rejects_covers_fifty_clients(self):
        row = calculate(50, hours_between_runs=2, tasks_per_run=TASKS, accept_percent=58)
        self.assertEqual((row.runs_per_client, row.required_runs, row.scheduled_slots), (38, 1900, 2880))
        self.assertEqual(row.slots_needed_days, 20)
        self.assertLess(calculate(50, hours_between_runs=2, accept_percent=58).spare_slots, 0)

    def test_invalid(self):
        for kwargs in [{"clients": 0}, {"clients": 1, "batch": 4},
                       {"clients": 1, "days": 0}, {"clients": 1, "topic_runs": -1},
                       {"clients": 1, "subscription_runs": -1}, {"clients": 1, "tasks_per_run": 0},
                       {"clients": 1, "accept_percent": 0}, {"clients": 1, "accept_percent": 101},
                       {"clients": 1, "hours_between_runs": 721}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                calculate(**kwargs)
