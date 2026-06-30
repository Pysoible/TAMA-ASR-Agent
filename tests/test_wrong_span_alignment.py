import unittest

from scripts.build_clean_domain_term_error_samples import aligned_wrong_span, normalize_text


class WrongSpanAlignmentTest(unittest.TestCase):
    def assert_aligned(self, correct: str, wrong: str, target: str, expected: str) -> None:
        correct_norm = normalize_text(correct)
        wrong_norm = normalize_text(wrong)
        target_norm = normalize_text(target)
        start = correct_norm.index(target_norm)
        end = start + len(target_norm)
        self.assertEqual(aligned_wrong_span(correct_norm, wrong_norm, start, end), expected)

    def test_keeps_target_sized_span_when_suffix_is_shared(self) -> None:
        self.assert_aligned("现房全搜罗", "线房全搜罗", "现房", "线房")

    def test_does_not_include_shared_business_suffix(self) -> None:
        self.assert_aligned("准现房销售", "准线房销售", "现房", "线房")

    def test_keeps_equal_character_inside_target(self) -> None:
        self.assert_aligned("现房尾房", "现防尾房", "现房", "现防")


if __name__ == "__main__":
    unittest.main()
