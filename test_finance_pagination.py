import unittest
from finance_pagination import collect_pages


class PaginationTests(unittest.TestCase):
    def test_multiple_pages(self):
        pages = {1: {"items": [{"id": "a"}, {"id": "b"}]}, 2: {"items": [{"id": "c"}]}}
        self.assertEqual(len(collect_pages(lambda s, e, page: pages[page], "s", "e", "items", 2)), 3)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            collect_pages(lambda s, e, page: {"items": [{"id": "a"}]}, "s", "e", "items", 1)

    def test_invalid_schema(self):
        with self.assertRaisesRegex(ValueError, "Unexpected collection schema"):
            collect_pages(lambda s, e, page: {}, "s", "e", "items", 2)

    def test_schema_diagnostic_contains_only_field_names_and_types(self):
        response = {"data": {"transactions": [{"id": "secret-id", "amount": 999}]}, "requestId": "private"}
        with self.assertRaises(ValueError) as caught:
            collect_pages(lambda s, e, page: response, "s", "e", "entries", 50)
        message = str(caught.exception)
        self.assertIn("data:dict", message)
        self.assertIn("entries_type=missing", message)
        self.assertNotIn("secret-id", message)
        self.assertNotIn("999", message)
        self.assertNotIn("private", message)

    def test_non_object_response_diagnostic(self):
        with self.assertRaisesRegex(ValueError, "response_type=list"):
            collect_pages(lambda s, e, page: [], "s", "e", "items", 20)

    def test_limit(self):
        with self.assertRaises(ValueError):
            collect_pages(lambda s, e, page: {"items": [{"id": str(page)}]}, "s", "e", "items", 1, 2)

    def test_empty(self):
        self.assertEqual(collect_pages(lambda s, e, page: {"items": []}, "s", "e", "items", 2), [])

    def test_short_page_with_explicit_continuation(self):
        pages = {
            1: {"items": [{"id": "a"}], "hasNext": True},
            2: {"items": [{"id": "b"}], "hasNext": False},
        }
        result = collect_pages(lambda s, e, page: pages[page], "s", "e", "items", 20)
        self.assertEqual([row["id"] for row in result], ["a", "b"])
