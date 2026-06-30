import unittest

from scripts.evaluate_contextasr_entity_asr import entity_present, extract_entity_errors


class ContextASREntityEvalTest(unittest.TestCase):
    def test_entity_present_ignores_spaces_and_punctuation(self) -> None:
        self.assertTrue(entity_present("听说 NPC行为树 很复杂", "N P C 行为树"))
        self.assertTrue(entity_present("虚幻引擎五发布了", "虚幻引擎五"))

    def test_extracts_missing_entities(self) -> None:
        record = {
            "uniq_id": "sample-1",
            "domain_label": "游戏产业分析",
            "entity_list": ["虚幻引擎五", "寒霜物理系统"],
            "text": "虚幻引擎五和寒霜物理系统都被提到了。",
            "audio_url": "https://example.com/audio.wav",
        }

        errors = extract_entity_errors(record, "虚幻引擎五被提到了。")

        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["target_entity"], "寒霜物理系统")
        self.assertEqual(errors[0]["error_type"], "entity_missing_or_corrupted")


if __name__ == "__main__":
    unittest.main()
