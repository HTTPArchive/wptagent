import json
import unittest
from unittest.mock import patch

from HTTPArchive import constants, httparchive


def _make_har(page_extras=None, lighthouse=None):
    page = {
        "id": "page_1_0_1",
        "title": "https://example.com/",
        "startedDateTime": "2026-07-01T00:00:00.000Z",
        "_URL": "https://example.com/",
        "testID": "260701_Dx_1",
        "pageTimings": {"onLoad": 1000, "onContentLoad": 500, "_startRender": 300},
    }
    if page_extras:
        page.update(page_extras)
    har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "WebPageTest", "version": "1.0"},
            "pages": [page],
            "entries": [],
        }
    }
    if lighthouse is not None:
        har["_lighthouse"] = lighthouse
    return har


class TestHttpArchiveTrim(unittest.TestCase):
    def test_get_custom_metrics_preserves_falsy_values_when_trimmed(self):
        page = {
            "_custom": [
                "parsed_css",
                "num_iframes",
                "has_shadow_root",
                "empty_str",
                "empty_list",
                "empty_dict",
                "null_metric",
                "small_obj",
                "huge_metric",
            ],
            "_parsed_css": [{"url": "https://example.com/a.css", "ast": {}}],
            "_num_iframes": 0,
            "_has_shadow_root": False,
            "_empty_str": '""',
            "_empty_list": [],
            "_empty_dict": {},
            "_null_metric": None,
            "_small_obj": {"ok": 1},
            "_huge_metric": {"blob": "x" * 200000},
        }

        trimmed_json = httparchive.get_custom_metrics(page, "test1", max_size=100000)
        trimmed = json.loads(trimmed_json)

        self.assertNotIn("parsed_css", trimmed)
        self.assertNotIn("huge_metric", trimmed)
        self.assertEqual(trimmed["num_iframes"], 0)
        self.assertIs(trimmed["has_shadow_root"], False)
        self.assertEqual(trimmed["empty_str"], "")
        self.assertEqual(trimmed["empty_list"], [])
        self.assertEqual(trimmed["empty_dict"], {})
        self.assertIsNone(trimmed["null_metric"])
        self.assertEqual(trimmed["small_obj"], {"ok": 1})

    def test_get_custom_metrics_all_oversized_returns_empty_object(self):
        page = {
            "_custom": ["huge_a", "huge_b"],
            "_huge_a": {"data": "a" * 200000},
            "_huge_b": {"data": "b" * 200000},
        }

        trimmed_json = httparchive.get_custom_metrics(page, "test2", max_size=100000)
        self.assertEqual(trimmed_json, "{}")

    def test_get_custom_metrics_utf8_byte_limit(self):
        # 40,000 3-byte UTF-8 chars = 120,000 bytes (> 100,000 byte limit)
        page = {
            "_custom": ["cjk_big", "ascii_ok"],
            "_cjk_big": {"text": "\u65e5" * 40000},
            "_ascii_ok": {"text": "ok"},
        }

        trimmed_json = httparchive.get_custom_metrics(page, "test3", max_size=100000)
        trimmed = json.loads(trimmed_json)
        self.assertNotIn("cjk_big", trimmed)
        self.assertEqual(trimmed["ascii_ok"], {"text": "ok"})

    def test_get_page_trims_oversized_custom_metrics_and_preserves_large_lighthouse(self):
        max_bytes = constants.MaxContentSize.STREAMING_INSERTS.value
        lighthouse = {
            "audits": {
                "big-audit": {"details": "L" * 1200000},
            }
        }
        har = _make_har(
            page_extras={
                "_custom": ["num_iframes", "has_shadow_root", "small", "huge"],
                "_num_iframes": 0,
                "_has_shadow_root": False,
                "_small": {"a": 1},
                "_huge": {"blob": "x" * max_bytes},
            },
            lighthouse=lighthouse,
        )

        with patch.object(
            httparchive.HarJsonToSummary,
            "generate_pages",
            return_value=({"url": "https://example.com/"}, []),
        ):
            rows = httparchive.get_page("chrome-Jul_1_2026/test.har", har)

        self.assertIsNotNone(rows)
        row = rows[0]
        self.assertEqual(row["payload"], "{}")
        metrics = json.loads(row["custom_metrics"])
        self.assertNotIn("huge", metrics)
        self.assertEqual(metrics["num_iframes"], 0)
        self.assertIs(metrics["has_shadow_root"], False)
        self.assertEqual(metrics["small"], {"a": 1})
        # Lighthouse (>1 MB) must be preserved when trimming custom_metrics already fits under 10 MB
        self.assertGreater(len(row["lighthouse"]), 1000000)
        self.assertIn("big-audit", json.loads(row["lighthouse"])["audits"])

    def test_get_page_drops_lighthouse_when_still_oversized_after_trim(self):
        max_bytes = constants.MaxContentSize.STREAMING_INSERTS.value
        # 120 metrics of 80 KB each (~9.6 MB): survives per-metric 100 KB trim,
        # combined with a 1.5 MB lighthouse report (>10 MB total) -> drops lighthouse, keeps metrics.
        custom_names = [f"m_{i}" for i in range(115)]
        extras = {"_custom": custom_names}
        for name in custom_names:
            extras[f"_{name}"] = {"v": "a" * 80000}
        lighthouse = {"audits": {"lh": {"details": "L" * 1500000}}}
        har = _make_har(page_extras=extras, lighthouse=lighthouse)

        with patch.object(
            httparchive.HarJsonToSummary,
            "generate_pages",
            return_value=({"url": "https://example.com/"}, []),
        ):
            rows = httparchive.get_page("chrome-Jul_1_2026/test.har", har)

        self.assertIsNotNone(rows)
        row = rows[0]
        self.assertEqual(row["lighthouse"], "{}")
        self.assertEqual(len(json.loads(row["custom_metrics"])), len(custom_names))
        self.assertLessEqual(len(httparchive.to_json(row).encode("utf-8")), max_bytes)

    def test_get_page_drops_custom_metrics_when_still_oversized_without_lighthouse(self):
        # 130 metrics of 85 KB each (~11 MB) -> exceeds 10 MB even after per-metric 100 KB trim
        # and dropping lighthouse -> falls back to custom_metrics = '{}'
        custom_names = [f"m_{i}" for i in range(130)]
        extras = {"_custom": custom_names}
        for name in custom_names:
            extras[f"_{name}"] = {"v": "b" * 85000}
        har = _make_har(page_extras=extras, lighthouse={"audits": {"lh": {"ok": True}}})

        with patch.object(
            httparchive.HarJsonToSummary,
            "generate_pages",
            return_value=({"url": "https://example.com/"}, []),
        ):
            rows = httparchive.get_page("chrome-Jul_1_2026/test.har", har)

        self.assertIsNotNone(rows)
        row = rows[0]
        self.assertEqual(row["lighthouse"], "{}")
        self.assertEqual(row["custom_metrics"], "{}")


if __name__ == "__main__":
    unittest.main()
