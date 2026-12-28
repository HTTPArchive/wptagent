import gzip
import json
import os
import tempfile
import unittest

from internal.devtools_browser import DevtoolsBrowser


class FakeDevTools(object):
    def __init__(self, fail_upload_globals=None, raise_in_batch=False):
        self.must_exit = False
        self.main_thread_blocked = False
        self.fail_upload_globals = set(fail_upload_globals or [])
        self.raise_in_batch = raise_in_batch
        self.events = []
        self.uploaded = {}
        self.in_batch = False

    def execute_js(self, script, use_execution_context=False):
        self.events.append(("execute_js", script, self.in_batch))
        for global_name in ("__wptBodiesJson", "__wptRequestsJson"):
            prefix = "globalThis." + global_name + " = "
            if script.startswith(prefix):
                if global_name in self.fail_upload_globals:
                    return None
                self.uploaded[global_name] = script
                return True
        if "delete globalThis." in script:
            return True
        return {"ran": "serial", "script": script}

    def execute_js_batch(self, scripts, max_in_flight=6):
        self.in_batch = True
        results = {}
        try:
            for name, script in scripts:
                self.events.append(("batch_item", name, script))
                if self.raise_in_batch:
                    raise RuntimeError("simulated batch failure")
                results[name] = None if script is None else {"ran": "batch", "script": script}
        finally:
            self.in_batch = False
        return results


class TestableDevtoolsBrowser(DevtoolsBrowser):
    def __init__(self, job, devtools, requests_json="[]", bodies_json="[]"):
        super(TestableDevtoolsBrowser, self).__init__(options=None, job=job)
        self.devtools = devtools
        self._requests_json = requests_json
        self._bodies_json = bodies_json
        self.get_sorted_calls = []

    def run_js_file(self, file_name):
        return None

    def start_optimization_checks(self, task):
        pass

    def get_sorted_requests_json(self, include_bodies):
        self.get_sorted_calls.append(include_bodies)
        return self._bodies_json if include_bodies else self._requests_json


def _read_metrics(tmpdir, prefix="1"):
    path = os.path.join(tmpdir, prefix + "_metrics.json.gz")
    with gzip.open(path, "rt") as f_in:
        return json.load(f_in)


class TestCollectBrowserMetricsSharedUploads(unittest.TestCase):
    def _make_task(self, tmpdir):
        return {
            "dir": tmpdir,
            "prefix": "1",
            "error": None,
            "soft_error": False,
            "page_data": {"URL": "https://example.com/"},
        }

    def test_small_payload_preuploads_before_batch_binds_once_and_cleans_up(self):
        devtools = FakeDevTools()
        job = {
            "customMetrics": {
                "00_reset": "globalThis.x = 1; return true;",
                "multi_bodies": "var a = $WPT_BODIES; var b = $WPT_BODIES; return a.length + b.length;",
                "loop_requests": "return [1,2,3].map(function(){ return $WPT_REQUESTS.length; });",
                "plain": "return 42;",
            }
        }
        browser = TestableDevtoolsBrowser(
            job,
            devtools,
            requests_json='[{"url":"https://example.com/"}]',
            bodies_json='[{"url":"https://example.com/","response_body":"ok"}]',
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            browser.collect_browser_metrics(task)
            metrics = _read_metrics(tmpdir)

        # Uploads must happen once each, and NEVER while inside execute_js_batch
        upload_events = [
            e for e in devtools.events
            if e[0] == "execute_js" and ("globalThis.__wptBodiesJson =" in e[1] or "globalThis.__wptRequestsJson =" in e[1])
        ]
        self.assertEqual(len(upload_events), 2)
        for _, _, in_batch in upload_events:
            self.assertFalse(in_batch)

        # Verify uploads occurred BEFORE any batch_item
        first_batch_idx = next(i for i, e in enumerate(devtools.events) if e[0] == "batch_item")
        for i, e in enumerate(devtools.events):
            if e[0] == "execute_js" and "globalThis.__wpt" in e[1] and "delete " not in e[1]:
                self.assertLess(i, first_batch_idx)

        # Each metric parses JSON ONCE in the wrapper preamble, not inline per reference
        bodies_script = metrics["multi_bodies"]["script"]
        self.assertEqual(bodies_script.count("JSON.parse(globalThis.__wptBodiesJson)"), 1)
        self.assertEqual(bodies_script.count("__wptAgentBodies"), 3)  # 1 var decl + 2 references
        self.assertNotIn("$WPT_BODIES", bodies_script)

        req_script = metrics["loop_requests"]["script"]
        self.assertEqual(req_script.count("JSON.parse(globalThis.__wptRequestsJson)"), 1)
        self.assertEqual(req_script.count("__wptAgentRequests"), 2)  # 1 var decl + 1 reference
        self.assertNotIn("$WPT_REQUESTS", req_script)

        # Both metrics ran in batch since payloads <= MAX_CONCURRENT_SCRIPT_BYTES
        self.assertEqual(metrics["multi_bodies"]["ran"], "batch")
        self.assertEqual(metrics["loop_requests"]["ran"], "batch")
        self.assertEqual(metrics["plain"]["ran"], "batch")

        # Cleanup deleted both globals at the end
        last_event = devtools.events[-1]
        self.assertEqual(last_event[0], "execute_js")
        self.assertIn("delete globalThis.__wptBodiesJson;", last_event[1])
        self.assertIn("delete globalThis.__wptRequestsJson;", last_event[1])

    def test_upload_failure_does_not_mark_uploaded_or_retry_or_cleanup(self):
        devtools = FakeDevTools(fail_upload_globals={"__wptBodiesJson"})
        job = {
            "customMetrics": {
                "b1": "return $WPT_BODIES.length;",
                "b2": "return $WPT_BODIES.length;",
                "ok": "return 1;",
            }
        }
        browser = TestableDevtoolsBrowser(job, devtools, bodies_json='[{"url":"https://a.test/"}]')

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            browser.collect_browser_metrics(task)
            metrics = _read_metrics(tmpdir)

        # Upload attempted only once despite 2 metrics referencing $WPT_BODIES
        upload_attempts = [
            e for e in devtools.events
            if e[0] == "execute_js" and "globalThis.__wptBodiesJson =" in e[1]
        ]
        self.assertEqual(len(upload_attempts), 1)

        # Failed metrics get None; unaffected metrics still succeed
        self.assertIsNone(metrics["b1"])
        self.assertIsNone(metrics["b2"])
        self.assertEqual(metrics["ok"]["ran"], "batch")

        # No delete cleanup should be sent for a failed upload
        delete_events = [e for e in devtools.events if e[0] == "execute_js" and "delete globalThis." in e[1]]
        self.assertEqual(delete_events, [])

    def test_heavy_bodies_runs_serially_after_parallel_batch(self):
        devtools = FakeDevTools()
        job = {
            "customMetrics": {
                "a_plain": "return 1;",
                "b_bodies_1": "return $WPT_BODIES.length;",
                "c_bodies_2": "return $WPT_BODIES.length;",
                "d_requests": "return $WPT_REQUESTS.length;",
            }
        }
        browser = TestableDevtoolsBrowser(
            job,
            devtools,
            requests_json='[{"url":"https://example.com/"}]',
            bodies_json='[{"response_body":"' + ("x" * 200) + '"}]',
        )
        browser.MAX_CONCURRENT_SCRIPT_BYTES = 100

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            browser.collect_browser_metrics(task)
            metrics = _read_metrics(tmpdir)

        # Lightweight metrics ran in batch; heavy $WPT_BODIES metrics ran serially
        self.assertEqual(metrics["a_plain"]["ran"], "batch")
        self.assertEqual(metrics["d_requests"]["ran"], "batch")
        self.assertEqual(metrics["b_bodies_1"]["ran"], "serial")
        self.assertEqual(metrics["c_bodies_2"]["ran"], "serial")

        # __wptBodiesJson uploaded once, AFTER batch finished
        last_batch_idx = max(i for i, e in enumerate(devtools.events) if e[0] == "batch_item")
        bodies_upload_indices = [
            i for i, e in enumerate(devtools.events)
            if e[0] == "execute_js" and "globalThis.__wptBodiesJson =" in e[1]
        ]
        self.assertEqual(len(bodies_upload_indices), 1)
        self.assertGreater(bodies_upload_indices[0], last_batch_idx)

    def test_encoded_upload_exceeding_max_script_bytes_is_skipped(self):
        devtools = FakeDevTools()
        # Raw length <= 120, but quotes double-escape in json.dumps(raw_json) to exceed 120
        raw_bodies = '[{"b":"' + ('\\"' * 35) + '"}]'
        self.assertLessEqual(len(raw_bodies), 120)

        job = {
            "customMetrics": {
                "b1": "return $WPT_BODIES.length;",
                "ok": "return 1;",
            }
        }
        browser = TestableDevtoolsBrowser(job, devtools, bodies_json=raw_bodies)
        browser.MAX_CUSTOM_SCRIPT_BYTES = 120

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            browser.collect_browser_metrics(task)
            metrics = _read_metrics(tmpdir)

        self.assertIsNone(metrics["b1"])
        self.assertEqual(metrics["ok"]["ran"], "batch")
        upload_events = [
            e for e in devtools.events
            if e[0] == "execute_js" and "globalThis.__wptBodiesJson =" in e[1]
        ]
        self.assertEqual(upload_events, [])

    def test_finally_cleans_up_on_batch_exception(self):
        devtools = FakeDevTools(raise_in_batch=True)
        job = {"customMetrics": {"b1": "return $WPT_BODIES.length;"}}
        browser = TestableDevtoolsBrowser(job, devtools, bodies_json='[{"url":"https://a.test/"}]')

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            with self.assertRaises(RuntimeError):
                browser.collect_browser_metrics(task)

        delete_events = [
            e for e in devtools.events
            if e[0] == "execute_js" and "delete globalThis.__wptBodiesJson;" in e[1]
        ]
        self.assertEqual(len(delete_events), 1)

    def test_must_exit_during_serial_skips_batch_uploads(self):
        devtools = FakeDevTools()

        orig_execute_js = devtools.execute_js

        def execute_and_exit(script, use_execution_context=False):
            res = orig_execute_js(script, use_execution_context)
            devtools.must_exit = True
            return res

        devtools.execute_js = execute_and_exit
        job = {
            "customMetrics": {
                "00_reset": "return true;",
                "b1": "return $WPT_BODIES.length;",
                "plain": "return 1;",
            }
        }
        browser = TestableDevtoolsBrowser(job, devtools, bodies_json='[{"url":"https://a.test/"}]')

        with tempfile.TemporaryDirectory() as tmpdir:
            task = self._make_task(tmpdir)
            browser.task = task
            browser.collect_browser_metrics(task)
            metrics = _read_metrics(tmpdir)

        self.assertEqual(browser.get_sorted_calls, [])
        self.assertIsNone(metrics["b1"])
        self.assertIsNone(metrics["plain"])


if __name__ == "__main__":
    unittest.main()
