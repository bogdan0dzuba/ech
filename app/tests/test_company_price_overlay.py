"""Регрессия наложения повторного обхода. Только синтетические данные."""
import copy
import unittest

from echo_api import company_draft as cd


def price(value):
    return {"field": "price_note", "kind": "price", "value": value,
            "quotes": [value], "page_path": "/prices", "status": "found",
            "sensitive": True}


def draft():
    return cd.build([price("Монтаж 100 руб")], {}, None, {}, version=1,
                    host="example.test", origin="https://example.test")


class OverlayTests(unittest.TestCase):
    def test_untouched_price_replaced_without_mutating_input(self):
        original = draft()
        before = copy.deepcopy(original)
        result, changed = cd.overlay(original, [price("Монтаж 200 руб")], 2)
        self.assertTrue(changed)
        self.assertEqual(original, before)
        self.assertEqual([i["text"] for i in result["fields"]["price_note"]], ["Монтаж 200 руб"])

    def test_confirmed_and_manual_items_survive_rescan(self):
        for origin, status, flags in [
            ("site", "confirmed", {}),
            ("brief", "confirmed", {}),
            ("client", "suggested", {}),
            ("site", "found", {"edited": True}),
            ("site", "found", {"touched": True}),
            ("site", "found", {"hidden": True}),
        ]:
            with self.subTest(origin=origin, status=status, flags=flags):
                original = draft()
                item = original["fields"]["price_note"][0]
                item.update(origin=origin, status=status, **flags)
                before = copy.deepcopy(item)
                result, _ = cd.overlay(original, [price("Монтаж 200 руб")], 2)
                self.assertIn(before, result["fields"]["price_note"])
                self.assertEqual(item, before)

    def test_confirmed_field_skipped_even_when_scan_changes(self):
        original = draft()
        fields = cd.confirmed_fields(original, True)
        result, changed = cd.overlay(original, [price("Монтаж 200 руб")], 2, skip_fields=fields)
        self.assertFalse(changed)
        self.assertEqual(result, original)

    def test_empty_scan_removes_only_untouched_system_items(self):
        original = draft()
        item = original["fields"]["price_note"][0]
        item.update(origin="client", status="suggested")
        result, _ = cd.overlay(original, [], 2)
        self.assertEqual(result["fields"]["price_note"], [item])


if __name__ == "__main__":
    unittest.main()
