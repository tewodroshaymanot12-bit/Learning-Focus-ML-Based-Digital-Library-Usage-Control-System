import unittest

import pandas as pd

from scripts.prepare_dataset import (
    build_records,
    normalize_text,
    normalize_url,
    parse_categories,
)


class PrepareDatasetTests(unittest.TestCase):
    def test_normalize_url_discards_path_query_and_fragment_from_host_key(self) -> None:
        normalized = normalize_url("https://WWW.Example.com/article?id=secret#section")

        self.assertEqual(normalized, ("example.com", "https://example.com/article"))

    def test_normalize_text_redacts_contact_details(self) -> None:
        text, email_count, url_count, phone_count = normalize_text(
            "Contact student@example.org or call +1 (212) 555-0199 on 2025-02-12; see https://example.org/a?token=secret and example.org"
        )

        self.assertNotIn("student@example.org", text)
        self.assertNotIn("555-0199", text)
        self.assertIn("2025-02-12", text)
        self.assertNotIn("token=secret", text)
        self.assertIn("example.org", text)
        self.assertEqual(email_count, 1)
        self.assertEqual(url_count, 1)
        self.assertEqual(phone_count, 1)

    def test_parse_categories_preserves_known_multilabels(self) -> None:
        self.assertEqual(
            parse_categories('["Education", "Technology", "Education"]'),
            ["Education", "Technology"],
        )

    def test_parse_categories_rejects_unknown_labels(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unexpected source labels"):
            parse_categories(["Made-up"])

    def test_build_records_removes_conflicting_and_duplicate_text(self) -> None:
        source = pd.DataFrame(
            [
                ["https://one.example/a", "Shared", "", "en", ["News"]],
                ["https://two.example/b", "Shared", "", "en", ["Education"]],
                ["https://three.example/c", "Unique", "", "en", ["Education"]],
                ["https://four.example/d", "Unique", "", "en", ["Education"]],
            ],
            columns=["url", "title", "snippet", "language", "category"],
        )

        clean, dropped = build_records(source)

        self.assertEqual(clean["text"].tolist(), ["Unique"])
        self.assertEqual(dropped["conflicting_duplicate_text_rows"], 2)
        self.assertEqual(dropped["duplicate_text_rows"], 1)


if __name__ == "__main__":
    unittest.main()
