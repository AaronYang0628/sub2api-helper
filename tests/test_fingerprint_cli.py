import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from helper import fingerprint_cli as cli


KEY = "fake-probe-secret"
ARGS = ("https://gateway.invalid/site/", KEY, "test-model", "responses")


def report(**overrides):
    analysis = {"prediction": "reference-model", "prediction_name": "not-the-id",
                "probability": 0.95, "probability_status": "reference_calibrated",
                "used_outputs": 3, **overrides}
    return {
        "schema": "fpd-detection-v1", "cancelled": False,
        "requested_rounds": 1, "completed_rounds": 1, "scored_rounds": 1,
        "rounds": [{"samples": [{"state": "complete"} for _ in range(3)], "analysis": analysis}],
        "analysis": analysis,
    }


class FingerprintCliTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.script = Path(temp.name) / "fake_cli.py"
        self.enterContext(patch.multiple(cli, _NODE=sys.executable, _CLI=self.script))

    async def test_isolated_command_and_single_model(self):
        self.assertFalse(cli.available())
        with self.assertRaises(cli.ProbeError):
            await cli.run_probe(*ARGS)
        self.script.write_text(f"""
import os, sys
api = sys.argv[3]
assert sys.argv[1:3] == ['detect', '--api']
assert sys.argv[4:] == ['--strict', '--count', '3', '--parallel', '1', '--retries', '0', '--no-update-check', '--json'] + (['--image'] if api == 'cc' else [])
assert set(os.environ) - {{'LC_CTYPE'}} == {{'API_KEY', 'BASE_URL', 'MODEL'}}
assert os.environ['API_KEY'] == {KEY!r} and os.environ['MODEL'] == 'test-model'
assert os.environ['BASE_URL'] == 'https://gateway.invalid/site/' + ('v1beta' if api == 'gemini' else 'v1')
assert sys.stdin.read() == ''
print({json.dumps(report())!r})
""")
        with patch.dict(os.environ, {"ADMIN_TOKEN": "do-not-inherit", "NODE_OPTIONS": "unsafe"}):
            for api in ("responses", "cc", "message", "gemini"):
                result = await cli.run_probe(*ARGS[:3], api, image=api == "cc")
                self.assertEqual(result, ("reference-model", 0.95))
        with patch.object(cli, "_run") as run:
            for index, value in [(0, "https://a@b"), (0, "ftp://b"), (0, "https://b?a"),
                                 (0, "https://b?"), (0, "https://b#"), (0, "https://a b"), (1, ""),
                                 (1, " key"), (2, ""), (2, "m "), (2, "first,second"), (3, "--tokenizer")]:
                args = list(ARGS)
                args[index] = value
                with self.assertRaises(cli.ProbeError):
                    await cli.run_probe(*args)
            run.assert_not_called()

    async def test_only_calibrated_complete_results_not_threshold_or_name_matching(self):
        self.script.touch()
        with patch.object(cli, "_run", new_callable=AsyncMock) as run:
            for p in (0, 0.94999, 0.95, 1):
                run.return_value = json.dumps(report(probability=p)).encode()
                self.assertEqual(await cli.run_probe(*ARGS), ("reference-model", p))
            failures = [report(probability=p) for p in (None, False, "0.4", -1, 1.2, float("nan"), float("inf"))]
            failures += [report(prediction=p) for p in (None, "", "  ", "bad\nname", ["m"])]
            failures += [report(used_outputs=2), report(used_outputs=3.0), report(probability_status="unavailable"),
                         report(decision="not_model"), report(decision="partial"), report(decision="unscorable"),
                         report(decision="other"), report() | {"scored_rounds": True},
                         report() | {"analysis": None}, report() | {"scored_rounds": 0},
                         report() | {"completed_rounds": True}, report() | {"rounds": {}},
                         report() | {"analysis": report(prediction="other")["analysis"]},
                         report() | {"cancelled": True}, report() | {"rounds": []},
                         report() | {"rounds": report()["rounds"] * 2},
                         report() | {"rounds": [{"samples": [{"state": "failed"}] * 3}]},
                         {}, None, []]
            for data in [json.dumps(r).encode() for r in failures] + [b"\xff", b"{", b"[[" * 3000]:
                run.return_value = data
                with self.assertRaises(cli.ProbeError):
                    await cli.run_probe(*ARGS)

    async def test_contradictory_fields_cannot_yield_a_score_or_sample_count(self):
        self.script.touch()
        failed = report() | {"scored_rounds": 0}
        failed["rounds"][0]["samples"][2] = {"state": "failed", "error": "HTTP 429: limited"}
        with patch.object(cli, "_run", new_callable=AsyncMock) as run:
            for data in (failed, report(results=[]), report(probability=True) | {"analysis": report(probability=1)["analysis"]},
                         report(used_outputs=3.0) | {"analysis": report()["analysis"]}):
                run.return_value = json.dumps(data).encode()
                with self.assertRaises(cli.ProbeError) as err:
                    await cli.run_probe(*ARGS)
                self.assertEqual(err.exception.diagnostic, {"code": "invalid_report"})

    async def test_errors_and_excess_output_never_include_process_data(self):
        for action, code in (("print(os.environ['API_KEY'])", "invalid_report"),
                             (f"print({json.dumps(report())!r}); sys.exit(1)", "process_error"),
                             ("sys.exit(1)", "process_error"),
                             ("sys.stdout.write('x' * 3000000); time.sleep(10)", "invalid_report")):
            self.script.write_text("import os, sys, time\nprint('private response', file=sys.stderr)\n" + action)
            with self.assertRaises(cli.ProbeError) as err:
                await asyncio.wait_for(cli.run_probe(*ARGS), 3)
            self.assertEqual(str(err.exception), cli._INVALID)
            self.assertIsNone(err.exception.__cause__)
            self.assertEqual(err.exception.diagnostic, {"code": code})
            self.assertNotIn(KEY, err.exception.message)
            self.assertNotIn("private", err.exception.message)

    async def test_failure_report_only_exposes_known_reasons_and_sample_counts(self):
        self.script.touch()
        private = f"https://gateway.invalid/{KEY} The model refused the request. HTTP 429: private"
        legacy = cli.ProbeError(private, valid_samples=True, failed_sample=4)
        self.assertEqual(legacy.diagnostic, {"code": "unknown"})
        self.assertNotIn(KEY, str(legacy) + repr(vars(legacy)))
        data = report() | {"scored_rounds": 0}
        del data["analysis"], data["rounds"][0]["analysis"]
        data["rounds"][0]["error"] = private
        sample = {"state": "failed", "rawText": private, "text": private}
        data["rounds"][0]["samples"][1] = sample
        with patch.object(cli, "_run", new_callable=AsyncMock) as run:
            for error, code in ((private, "unknown"), ({"message": private}, "unknown"),
                                (f"HTTP 403: {private}", "request_rejected"),
                                (f"HTTP 500: {private}", "request_failed"),
                                (f"Upstream error: {private}", "request_failed"),
                                (f"Responses request did not complete: {private}.", "incomplete"),
                                ("Timed out after 60s waiting for the first SSE byte.", "timeout"),
                                ("The SSE response contains invalid JSON.", "invalid_response")):
                sample["error"] = error
                run.return_value = json.dumps(data).encode()
                with self.assertRaises(cli.ProbeError) as err:
                    await cli.run_probe(*ARGS)
                self.assertEqual(err.exception.diagnostic, {"code": code, "valid_samples": 2, "failed_sample": 2})
                self.assertNotIn(KEY, str(err.exception) + repr(vars(err.exception)))
                self.assertNotIn("private", err.exception.message)
            sample["state"] = private
            run.return_value = json.dumps(data).encode()
            with self.assertRaises(cli.ProbeError) as err:
                await cli.run_probe(*ARGS)
            self.assertEqual(err.exception.diagnostic, {"code": "invalid_report"})

    async def test_scoring_diagnostics_are_distinct_from_sample_failures(self):
        self.script.touch()
        with patch.object(cli, "_run", new_callable=AsyncMock) as run:
            for data, code in ((report(probability=None, probability_status="unavailable"), "uncalibrated"),
                               (report(decision="unscorable") | {"scored_rounds": 0}, "unscorable"),
                               (report(decision="not_model") | {"scored_rounds": 0}, "not_model")):
                run.return_value = json.dumps(data).encode()
                with self.assertRaises(cli.ProbeError) as err:
                    await cli.run_probe(*ARGS)
                self.assertEqual(err.exception.diagnostic, {"code": code, "valid_samples": 3})

    async def test_timeout_and_cancel_kill_and_reap_child(self):
        self.script.write_text("import time; time.sleep(30)")
        launch = asyncio.create_subprocess_exec
        for cancel in (False, True):
            started = asyncio.Event()

            async def track(*args, **kwargs):
                self.child = await launch(*args, **kwargs)
                started.set()
                return self.child

            with patch.object(asyncio, "create_subprocess_exec", track), patch.object(cli, "_TIMEOUT", 1):
                task = asyncio.create_task(cli.run_probe(*ARGS))
                await asyncio.wait_for(started.wait(), 3)
                if cancel:
                    task.cancel()
                with self.assertRaises(asyncio.CancelledError if cancel else cli.ProbeError) as err:
                    await asyncio.wait_for(task, 3)
                if not cancel:
                    self.assertEqual(err.exception.diagnostic, {"code": "timeout"})
                self.assertLess(self.child.returncode, 0)


class BundledCliTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(cli.available(), "requires local Node 22+ and npm --prefix fpd ci")
    async def test_real_cli_against_loopback_only(self):
        calls = []
        rng = random.Random(123)

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = self.rfile.read(int(self.headers["content-length"]))
                calls.append((self.path, self.headers.get(auth), b"image/png" in payload))
                text = ", ".join(str(rng.randint(1, 150) + 200 * (i % 2)) for i in range(500))
                if failure == "not_model":
                    text = ", ".join(["1"] * 500)
                third = len(calls) == 3
                if third and failure == "too_few_numbers":
                    text = "1, 2, 3"
                if third and failure == "incomplete":
                    # A finish_reason without the terminal [DONE] frame is insufficient.
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    event = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                    return
                message = {"refusal": "private refusal"} if third and failure == "refused" else {"content": text}
                replies = {
                    "responses": {"status": "completed", "output": [{"type": "message", "content": [
                        {"type": "output_text", "text": text}]}]},
                    "cc": {"choices": [{"finish_reason": "stop", "message": message}]},
                    "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]},
                    "gemini": {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]},
                }
                if failure == "rate_limited":
                    replies[api] = {"error": {"message": "private gateway response"}}
                self.send_response(429 if failure == "rate_limited" else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(replies[api]).encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{gateway.server_port}"
                failure = None
                for api, path, auth in (
                    ("responses", "/v1/responses", "Authorization"),
                    ("cc", "/v1/chat/completions", "Authorization"),
                    ("message", "/v1/messages", "x-api-key"),
                    ("gemini", "/v1beta/models/test-model:streamGenerateContent?alt=sse", "x-goog-api-key"),
                ):
                    calls.clear()
                    image = api == "message"
                    name, p = await cli.run_probe(base, KEY, "test-model", api, image=image)
                    self.assertTrue(name and 0 <= p <= 1)
                    expected = "Bearer " + KEY if auth == "Authorization" else KEY
                    self.assertEqual(calls, [(path, expected, image)] * 3)

                api, auth = "cc", "Authorization"
                for failure, valid, first in (("too_few_numbers", 2, 3), ("incomplete", 2, 3),
                                              ("refused", 2, 3), ("rate_limited", 0, 1), ("not_model", 3, None)):
                    with self.subTest(failure=failure):
                        calls.clear()
                        with self.assertRaises(cli.ProbeError) as err:
                            await cli.run_probe(base, KEY, "test-model", api)
                        self.assertEqual(calls, [("/v1/chat/completions", "Bearer " + KEY, False)] * 3)
                        diagnostic = {"code": failure, "valid_samples": valid}
                        if first:
                            diagnostic["failed_sample"] = first
                        self.assertEqual(err.exception.diagnostic, diagnostic)
                        self.assertNotIn("private", err.exception.message)
                        if failure == "incomplete":
                            self.assertEqual(err.exception.message, "有效样本 2/3 · 第 3 条响应未完整结束")
            finally:
                await asyncio.to_thread(gateway.shutdown)
                thread.join()
