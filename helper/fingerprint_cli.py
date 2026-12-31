"""Run one strict, non-retrying round of the bundled lmfpd detector."""

import asyncio
from contextlib import suppress
from functools import cache
import json
import os
from pathlib import Path
import re
import shutil
import signal
from urllib.parse import urlsplit


_NODE = shutil.which("node", path="/usr/local/bin:/usr/bin")
_CLI = Path(__file__).resolve().parents[1] / "fpd/node_modules/lmfpd/bin/fpd.js"
_MAX_OUTPUT = 1024 * 1024
_TIMEOUT = 240
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,149}")
_INVALID = "指纹验证未获得完整、可信的检测结果。"


class ProbeError(Exception):
    """Inconclusive probe. Never include the command's output or inputs."""


def available() -> bool:
    return bool(_NODE and _CLI.is_file())


@cache
def reference_ids() -> frozenset[str]:
    # A model missing from the classifier's candidate set would always fail a
    # name comparison. Check the installed bank, not the server's /models list.
    try:
        index = _CLI.parents[3] / 'reference_ids.json'
        if index.is_file():
            return frozenset(json.loads(index.read_text(encoding='utf-8')))
        with (_CLI.parents[1] / 'data/unified_bank.json').open(encoding='utf-8') as stream:
            return frozenset(model['id'] for model in json.load(stream)['models'])
    except (OSError, KeyError, ValueError, TypeError):
        return frozenset()


def _result(raw: bytearray) -> tuple[str, float]:
    report = json.loads(raw)
    # fpd also exits successfully for some unscored reports. Require a single
    # completed round and calibrated confidence, not a self-reported model name.
    rounds = report["rounds"]
    counts = (report["requested_rounds"], report["completed_rounds"], report["scored_rounds"])
    if not (
        report["schema"] == "fpd-detection-v1"
        and report["cancelled"] is False
        and all(type(n) is int and n == 1 for n in counts)
        and isinstance(rounds, list) and len(rounds) == 1
    ):
        raise ProbeError(_INVALID)
    samples = rounds[0]["samples"]
    analysis = report["analysis"]
    prediction, probability = analysis["prediction"], analysis["probability"]
    if not (
        isinstance(samples, list) and len(samples) == 3 and all(s["state"] == "complete" for s in samples)
        and analysis == rounds[0]["analysis"]
        and analysis["used_outputs"] == 3
        and analysis["probability_status"] == "reference_calibrated"
        and isinstance(prediction, str) and _MODEL.fullmatch(prediction)
        and type(probability) in (int, float) and 0 <= probability <= 1
    ):
        raise ProbeError(_INVALID)
    return prediction, float(probability)


async def _run(env: dict[str, str], api: str, image: bool) -> bytearray:
    process = await asyncio.create_subprocess_exec(
        _NODE, _CLI, "detect", "--api", api, "--strict", "--count", "3", "--parallel", "1",
        "--retries", "0", "--no-update-check", "--json", *(["--image"] if image else []),
        env=env, start_new_session=True, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    raw = bytearray()
    try:
        while chunk := await process.stdout.read(65536):
            if len(raw) + len(chunk) > _MAX_OUTPUT:
                raise ProbeError(_INVALID)
            raw.extend(chunk)
        status = await process.wait()
    except BaseException:
        # Also covers cancellation and stalled SSE streams. Drain any buffered
        # pipe data after killing, otherwise wait() can hang on a paused reader.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.communicate()
        raise
    if status != 0:
        raise ProbeError(_INVALID)
    return raw


async def run_probe(base_url: str, api_key: str, model: str, api: str, *, image: bool = False) -> tuple[str, float]:
    """Return the reference-bank model ID and confidence; caller decides policy."""
    if not available():
        raise ProbeError("指纹验证工具未安装。")
    try:
        # MODEL accepts comma-separated batches in fpd; never bill a second model.
        if not all(isinstance(s, str) and s and s.isprintable() and not re.search(r"\s", s)
                   for s in (base_url, api_key, model)):
            raise ProbeError(_INVALID)
        url = urlsplit(base_url)
        if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
                or any(c in base_url for c in "?#\\") or not _MODEL.fullmatch(model)
                or api not in ("responses", "cc", "message", "gemini") or not isinstance(image, bool)):
            raise ProbeError(_INVALID)
        endpoint = base_url.rstrip("/") + ("/v1beta" if api == "gemini" else "/v1")
        # No inherited environment, shell, credentials in argv, or saved report.
        env = {"API_KEY": api_key, "BASE_URL": endpoint, "MODEL": model}
        async with asyncio.timeout(_TIMEOUT):
            raw = await _run(env, api, image)
        return _result(raw)
    except TimeoutError:
        raise ProbeError("指纹验证超时。") from None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise ProbeError(_INVALID) from None
