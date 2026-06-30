import unittest

from scripts.build_contextasr_mandarin_benchmark import (
    CONTEXTASR_BASE_URL,
    audio_url,
    normalize_contextasr_record,
)


class ContextASRBenchmarkTest(unittest.TestCase):
    def test_normalizes_contextasr_record(self) -> None:
        raw = {
            "uniq_id": "CLUENER2020-005448_ZH",
            "language": "Mandarin",
            "duration": 37.8340625,
            "audio": "audio/ContextASR-Speech/Mandarin/CLUENER2020-005448_ZH.wav",
            "text": "虚幻引擎五做的《天启之门》才是真香。",
            "domain_label": "游戏产业分析",
            "entity_list": ["虚幻引擎五", "天启之门"],
        }

        record = normalize_contextasr_record(raw, "ContextASR-Speech")

        self.assertEqual(record["benchmark"], "ContextASR-Bench")
        self.assertEqual(record["subset"], "ContextASR-Speech")
        self.assertEqual(record["uniq_id"], "CLUENER2020-005448_ZH")
        self.assertEqual(record["domain_label"], "游戏产业分析")
        self.assertEqual(record["entity_count"], 2)
        self.assertEqual(record["entity_list"], ["虚幻引擎五", "天启之门"])
        self.assertTrue(record["audio_url"].endswith("/audio/ContextASR-Speech/Mandarin/CLUENER2020-005448_ZH.wav"))

    def test_audio_url_encodes_relative_path(self) -> None:
        url = audio_url("audio/ContextASR-Speech/Mandarin/a b.wav")

        self.assertEqual(
            url,
            f"{CONTEXTASR_BASE_URL}/audio/ContextASR-Speech/Mandarin/a%20b.wav",
        )


if __name__ == "__main__":
    unittest.main()
