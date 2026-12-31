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
            failures += [report(used_outputs=2), report(probability_status="unavailable"),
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

    async def test_errors_and_excess_output_never_include_process_data(self):
        for action in ("print(os.environ['API_KEY'])", f"print({json.dumps(report())!r}); sys.exit(1)",
                       "sys.stdout.write('x' * 3000000); time.sleep(10)"):
            self.script.write_text("import os, sys, time\nprint('private response', file=sys.stderr)\n" + action)
            with self.assertRaises(cli.ProbeError) as err:
                await asyncio.wait_for(cli.run_probe(*ARGS), 3)
            self.assertEqual(str(err.exception), cli._INVALID)
            self.assertIsNone(err.exception.__cause__)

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
                with self.assertRaises(asyncio.CancelledError if cancel else cli.ProbeError):
                    await asyncio.wait_for(task, 3)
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
                replies = {
                    "responses": {"status": "completed", "output": [{"type": "message", "content": [
                        {"type": "output_text", "text": text}]}]},
                    "cc": {"choices": [{"finish_reason": "stop", "message": {"content": text}}]},
                    "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]},
                    "gemini": {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]},
                }
                self.send_response(429 if limited else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(replies[api]).encode())

        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            try:
                for api, path, auth, limited in (
                    ("responses", "/v1/responses", "Authorization", False),
                    ("cc", "/v1/chat/completions", "Authorization", False),
                    ("message", "/v1/messages", "x-api-key", False),
                    ("gemini", "/v1beta/models/test-model:streamGenerateContent?alt=sse", "x-goog-api-key", False),
                    ("cc", "/v1/chat/completions", "Authorization", True),
                ):
                    calls.clear()
                    image = api == "message"
                    probe = cli.run_probe(f"http://127.0.0.1:{gateway.server_port}", KEY, "test-model", api, image=image)
                    if limited:
                        with self.assertRaises(cli.ProbeError):
                            await probe
                    else:
                        name, p = await probe
                        self.assertTrue(name and 0 <= p <= 1)
                    expected = "Bearer " + KEY if auth == "Authorization" else KEY
                    self.assertEqual(calls, [(path, expected, image)] * 3)
            finally:
                await asyncio.to_thread(gateway.shutdown)
                thread.join()
