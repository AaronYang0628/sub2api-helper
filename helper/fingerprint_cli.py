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
_REASONS = {
    "unknown": "未取得有效结果，原因未知",
    "rate_limited": "请求被限流（HTTP 429）",
    "request_rejected": "请求被网关拒绝",
    "request_failed": "网关请求失败",
    "invalid_response": "网关响应格式异常",
    "incomplete": "响应未完整结束",
    "refused": "响应被拒答或过滤",
    "too_few_numbers": "响应中的有效数字不足",
    "not_model": "数字序列不像模型回答，检测器无法评分",
    "unscorable": "检测器无法评分",
    "uncalibrated": "检测器未给出校准置信度",
    "process_error": "指纹检测进程异常退出",
    "timeout": "检测超时",
    "invalid_report": "指纹检测报告格式异常",
    "unavailable": "指纹验证工具未安装",
    "invalid_input": "指纹检测参数无效",
}


class ProbeError(Exception):
    """Inconclusive probe. Never include the command's output or inputs."""

    def __init__(self, code: str = "unknown", *, valid_samples: int | None = None,
                 failed_sample: int | None = None):
        super().__init__(_INVALID)
        if type(code) is not str or code not in _REASONS:
            code = "unknown"
        self.diagnostic = {"code": code}
        prefix = ""
        if type(valid_samples) is int and 0 <= valid_samples <= 3:
            self.diagnostic["valid_samples"] = valid_samples
            prefix = f"有效样本 {valid_samples}/3 · "
        if type(failed_sample) is int and 1 <= failed_sample <= 3:
            self.diagnostic["failed_sample"] = failed_sample
            prefix += f"第 {failed_sample} 条"
        self.message = prefix + _REASONS[code]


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


def _sample_reason(error: object) -> str:
    # Only lmfpd's own messages/prefixes. HTTP and provider error suffixes
    # contain arbitrary upstream text; never search them for other causes.
    if not isinstance(error, str):
        return "unknown"
    if error.startswith("HTTP 429: "):
        return "rate_limited"
    if re.match(r"HTTP 4[0-9]{2}: ", error):
        return "request_rejected"
    if re.match(r"HTTP 5[0-9]{2}: ", error) or error.startswith("Upstream error: ") or error == "fetch failed":
        return "request_failed"
    if error.startswith(("The response did not complete (", "Responses request did not complete: ")):
        return "incomplete"
    if error == "The model refused the request.":
        return "refused"
    if re.fullmatch(r"Too few valid numbers: [0-9]+; need at least [0-9]+\.", error):
        return "too_few_numbers"
    if re.fullmatch(r"Timed out after [0-9]+s waiting for the (first SSE byte|JSON response)\.", error):
        return "timeout"
    if error in ("The SSE response contains invalid JSON.", "The server did not return valid JSON or SSE.",
                 "The server returned an empty SSE body."):
        return "invalid_response"
    return "unknown"


def _analysis(raw: bytearray) -> dict:
    report = json.loads(raw)
    rounds = report["rounds"]
    counts = (report["requested_rounds"], report["completed_rounds"])
    scored = report["scored_rounds"]
    if not (
        report["schema"] == "fpd-detection-v1"
        and report["cancelled"] is False
        and all(type(n) is int and n == 1 for n in counts)
        and type(scored) is int and scored in (0, 1)
        and isinstance(rounds, list) and len(rounds) == 1 and isinstance(rounds[0], dict)
    ):
        raise ProbeError("invalid_report")
    current = rounds[0]
    samples = current["samples"]
    if not (isinstance(samples, list) and len(samples) == 3 and all(
        isinstance(s, dict) and s.get("state") in ("complete", "failed") for s in samples
    )):
        raise ProbeError("invalid_report")
    analysis, round_analysis = report.get("analysis"), current.get("analysis")
    if analysis != round_analysis or any(s["state"] == "complete" and "error" in s for s in samples):
        raise ProbeError("invalid_report")
    failed = [i for i, sample in enumerate(samples) if sample["state"] == "failed"]
    if failed:
        # Strict mode skips analysis altogether if any request failed.
        if scored or analysis is not None:
            raise ProbeError("invalid_report")
        first = failed[0]
        raise ProbeError(_sample_reason(samples[first].get("error")),
                         valid_samples=3 - len(failed), failed_sample=first + 1)

    if not scored and analysis is None:
        raise ProbeError("unscorable", valid_samples=3)
    # Dict equality alone treats true as 1 and 3.0 as 3.
    if not isinstance(analysis, dict) or any(
        type(analysis.get(key)) is not type(round_analysis.get(key)) for key in ("used_outputs", "probability")
    ):
        raise ProbeError("invalid_report")
    used = analysis.get("used_outputs")
    if type(used) is not int or not 0 <= used <= 3:
        raise ProbeError("invalid_report")
    if "results" in analysis:
        results = analysis["results"]
        if not isinstance(results, list) or bool(results) != bool(scored):
            raise ProbeError("invalid_report")
    if not scored:
        code = "not_model" if analysis.get("decision") == "not_model" else "unscorable"
        raise ProbeError(code, valid_samples=used)
    if used != 3 or "decision" in analysis or "error" in current:
        raise ProbeError("invalid_report")
    if analysis.get("probability_status") == "unavailable":
        raise ProbeError("uncalibrated", valid_samples=3)
    return analysis


def _result(raw: bytearray) -> tuple[str, float]:
    analysis = _analysis(raw)
    prediction, probability = analysis["prediction"], analysis["probability"]
    if not (
        analysis["probability_status"] == "reference_calibrated"
        and isinstance(prediction, str) and _MODEL.fullmatch(prediction)
        and type(probability) in (int, float) and 0 <= probability <= 1
    ):
        raise ProbeError("invalid_report")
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
                raise ProbeError("invalid_report")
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
        # lmfpd writes a failure report before exiting 1. Extract diagnostics
        # only: even a complete, calibrated ranking cannot override this exit.
        if status == 1 and raw:
            _analysis(raw)
        raise ProbeError("process_error")
    return raw


async def run_probe(base_url: str, api_key: str, model: str, api: str, *, image: bool = False) -> tuple[str, float]:
    """Return the reference-bank model ID and confidence; caller decides policy."""
    if not available():
        raise ProbeError("unavailable")
    try:
        # MODEL accepts comma-separated batches in fpd; never bill a second model.
        if not all(isinstance(s, str) and s and s.isprintable() and not re.search(r"\s", s)
                   for s in (base_url, api_key, model)):
            raise ProbeError("invalid_input")
        url = urlsplit(base_url)
        if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
                or any(c in base_url for c in "?#\\") or not _MODEL.fullmatch(model)
                or api not in ("responses", "cc", "message", "gemini") or not isinstance(image, bool)):
            raise ProbeError("invalid_input")
    except ValueError:
        raise ProbeError("invalid_input") from None
    endpoint = base_url.rstrip("/") + ("/v1beta" if api == "gemini" else "/v1")
    # No inherited environment, shell, credentials in argv, or saved report.
    env = {"API_KEY": api_key, "BASE_URL": endpoint, "MODEL": model}
    try:
        async with asyncio.timeout(_TIMEOUT):
            raw = await _run(env, api, image)
        return _result(raw)
    except TimeoutError:
        raise ProbeError("timeout") from None
    except OSError:
        raise ProbeError("process_error") from None
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ProbeError("invalid_report") from None
