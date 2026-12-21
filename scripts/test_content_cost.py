"""Проверки расчета стоимости без обращения к поставщику."""

import unittest
from decimal import Decimal as D

from content_cost import estimate, nonnegative


class CostTest(unittest.TestCase):
    def test_editor_revision_and_recheck(self):
        result = estimate(30, D("2"), D("8"), (1000, 500), (800, 100),
                          (600, 300), D("0.2"))
        self.assertEqual(result["author"], D("0.18"))
        self.assertEqual(result["editor"], D("0.072"))
        self.assertEqual(result["revision"], D("0.0216"))
        self.assertEqual(result["recheck"], D("0.0144"))
        self.assertEqual(result["total"], D("0.288"))

    def test_no_revision(self):
        result = estimate(1, D("1"), D("1"), (1, 1), (1, 1), (1, 1), D("0"))
        self.assertEqual(result["total"], D("0.000004"))
        self.assertEqual(result["recheck"], 0)

    def test_invalid(self):
        for value in ("NaN", "Infinity", "-1", "abc"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                nonnegative(value)
        for count, share, tokens in [(0, D("0"), (1, 1)), (1, D("1.1"), (1, 1)),
                                     (1, D("NaN"), (1, 1)), (1, D("0"), (-1, 1))]:
            with self.subTest(count=count, share=share), self.assertRaises(ValueError):
                estimate(count, D("1"), D("1"), tokens, (1, 1), (1, 1), share)
