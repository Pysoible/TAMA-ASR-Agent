import unittest

from scripts.extract_contextasr_domain_lexicon_errors import (
    build_error_record,
    find_candidate_hits,
    normalize_text,
)


class ContextASRDomainLexiconErrorsTest(unittest.TestCase):
    def test_normalize_text_ignores_spaces_case_and_punctuation(self) -> None:
        self.assertEqual(normalize_text("N P C 行为树！"), "npc行为树")

    def test_find_candidate_hit_from_reference_text(self) -> None:
        record = {
            "text": "项目超低容积率，适合改善型需求。",
            "entity_list": [],
        }
        terms = [
            {
                "term": "容积率",
                "normalized": "容积率",
                "domain": "房产",
                "subdomain": "房地产开发经营",
                "hierarchy_path": "房产 > 房地产开发经营",
                "confusable_terms": ["融资率"],
            }
        ]

        hits = find_candidate_hits(record, terms, max_hits_per_record=5)

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["term"], "容积率")
        self.assertEqual(hits[0]["match_source"], "reference_text")

    def test_error_record_prefers_known_confusable_wrong_span(self) -> None:
        record = {
            "uniq_id": "sample",
            "text": "超低的容积率确保私密性。",
            "entity_list": [],
            "domain_label": "房产",
        }
        hit = {
            "term": "容积率",
            "term_normalized": "容积率",
            "domain": "房产",
            "subdomain": "房地产开发经营",
            "hierarchy_path": "房产 > 房地产开发经营",
            "match_source": "reference_text",
            "confusable_terms": ["融资率"],
        }

        error = build_error_record(record, hit, "超低的融资率确保私密性。")

        self.assertIsNotNone(error)
        self.assertEqual(error["wrong_span"], "融资率")
        self.assertEqual(error["wrong_span_normalized"], "融资率")
        self.assertEqual(error["wrong_span_alignment"], "known_confusable")


if __name__ == "__main__":
    unittest.main()
