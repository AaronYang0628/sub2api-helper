"""Static artwork preservation and network-free model generation contracts."""

import asyncio
import base64
from dataclasses import replace
from http.server import ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from helper.benchmark import extract_content
from helper.config import Config
from helper.gallery_generation import (
    _artwork_source,
    ARTWORK_CSP, FAILURE_MESSAGES, GenerationFailure, GalleryGenerationError, EmptyArtwork, IncompleteArtwork, MAX_HTML_BYTES,
    MAX_RESPONSE_BYTES, MAX_TEXT_BYTES, REASONING_EFFORTS, SHAPE_TYPES, UnsupportedReasoningEffort, _response_shape,
    MAX_ERROR_BYTES, generate_artwork, public_generation_detail, public_generation_summary, sanitize_artwork,
)
try:
    from tests.mock_upstream import Handler as MockUpstreamHandler
except ModuleNotFoundError:
    from mock_upstream import Handler as MockUpstreamHandler


GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
GIF_URI = "data:image/gif;base64," + base64.b64encode(GIF).decode()


class FenceParsingTests(unittest.TestCase):
    def test_pathological_inputs_stay_linear(self):
        import time
        for text in ("`" * 200000, "```html" * 50000, "```x\n" * 50000, "```\n" * 50000):
            start = time.perf_counter()
            _artwork_source(text)
            self.assertLess(time.perf_counter() - start, 2)

    def test_inline_backticks_do_not_truncate_or_pair(self):
        svg = '<svg><title>a</title><text data-tip="```">x</text><!-- ``` --></svg>'
        got, complete = _artwork_source("use ``` in prose\n```svg\n" + svg + "\n```")
        self.assertEqual((got, complete), (svg, True))

    def test_unrelated_fence_before_svg_and_truncated_tail(self):
        got, complete = _artwork_source("```text\nhi\n```\n```svg\n<svg><g>\n```")
        self.assertEqual((got, complete), ("<svg><g>", True))
        got, complete = _artwork_source("```svg\n<svg><g>")
        self.assertEqual((got, complete), ("<svg><g>", False))


class SanitizerTests(unittest.TestCase):
    def test_svg_shapes_gradients_and_animations_keep_canonical_attributes(self):
        source = '''<svg viewBox="0 0 200 100" xmlns="http://www.w3.org/2000/svg">
        <defs><linearGradient id="sun" gradientTransform="rotate(30)"><stop offset="0%" stop-color="#ff0"/><stop offset="100%" stop-color="orange"/></linearGradient></defs>
        <circle cx="50" cy="50" r="20" fill="url(#sun)"><animate attributeName="r" values="20;25;20" dur="3s" repeatCount="indefinite"/></circle>
        <g><animateTransform attributeName="transform" type="rotate" from="0 50 50" to="360 50 50" dur="5s" repeatCount="indefinite"/><path d="M0 0L20 20"/></g></svg>'''
        content = sanitize_artwork(source)
        for expected in ('viewBox="0 0 200 100"', '<linearGradient', 'gradientTransform="rotate(30)"', 'fill="url(#sun)"', '<animate attributeName="r"', 'values="20;25;20"', 'repeatCount="indefinite"', '<animateTransform', '<path d="M0 0L20 20"'):
            self.assertIn(expected, content)

    def test_document_fence_css_animation_and_html_layout_survive(self):
        source = '''Here is the artwork:
```html
<!doctype html><html><head><style>
@import "https://evil.test/font.css";
.sky {background:linear-gradient(#123,#456); display:grid; --sun:#fc0}
@keyframes float {from {transform:translateY(0)} 50%,to {transform:translateY(-10px)}}
@media (max-width:600px) {.sky {width:100%}}
.sun {animation:float 3s ease-in-out infinite; border-radius:50%; box-shadow:0 0 20px gold}
</style></head><body><main class="sky"><h1>星光 &amp; 海洋</h1><div class="sun" style="width:40px;height:40px;background:var(--sun)"></div></main></body></html>
```
'''
        content = sanitize_artwork(source)
        self.assertIn("@keyframes float", content)
        self.assertIn("@media (max-width:600px)", content)
        self.assertIn("linear-gradient(#123,#456)", content)
        self.assertIn('class="sun"', content)
        self.assertIn("星光 &amp; 海洋", content)
        self.assertNotIn("@import", content)
        self.assertNotIn("evil.test", content)
        self.assertNotIn("<html", content)
        self.assertNotIn("<body", content)

    def test_script_events_external_elements_and_forms_are_removed(self):
        source = '''<div onclick="alert(1)">safe<script>alert('BAD')</script>
        <iframe src="https://evil.test">BAD</iframe><object data="https://evil.test">BAD</object>
        <form action="https://evil.test"><input value="BAD"><button>BAD</button></form>
        <meta http-equiv="refresh" content="0;url=https://evil.test"><base href="https://evil.test">
        <link rel="stylesheet" href="https://evil.test"><a href="javascript:alert(1)">BAD</a>
        <template><img src="https://evil.test"></template><noscript>BAD</noscript>
        <img src="https://evil.test/x.png" srcset="https://evil.test/y.png 2x" onerror="alert(1)" alt="photo">
        <svg onload="alert(1)"><foreignObject><div>BAD</div></foreignObject><script>BAD</script><rect width="10"/></svg></div>'''
        content = sanitize_artwork(source)
        self.assertIn("safe", content)
        self.assertIn('<rect width="10">', content)
        for forbidden in ("BAD", "alert", "evil.test", "onclick", "onload", "onerror", "foreignObject", "srcset", "<script", "<form", "<iframe", "<object", "<base", "<link", "<meta"):
            self.assertNotIn(forbidden, content)

    def test_css_fetching_functions_escapes_bindings_and_script_are_dropped(self):
        source = r'''<div style="background:url(https://evil.test/a);color:orange;behavior:url(#bad);filter:expression(alert(1));background-image:image-set('https://evil.test' 1x);--image:url(https://evil.test)">hi</div>
        <style>.ok{color:red;background:u/**/rl(https://evil.test)} @font-face{font-family:x;src:url(https://evil.test)} .no{background:\75rl(https://evil.test)}</style>'''
        content = sanitize_artwork(source)
        self.assertIn("color:orange", content)
        for forbidden in ("evil.test", "behavior", "expression", "image-set", "@font-face", "\\75"):
            self.assertNotIn(forbidden, content)

    def test_svg_only_local_references_and_safe_animation_targets(self):
        source = '''<svg xml:base="https://evil.test/"><defs><path id="p" d="M0 0L1 1"/></defs>
        <use href="#p"/><use href="https://evil.test/x.svg#p"/><use xlink:href="&#106;avascript:alert(1)"/>
        <animate attributeName="href" values="https://evil.test"/>
        <set attributeName="onload" to="alert(1)"/>
        <animate attributeName="fill" values="red;url(https://evil.test)" begin="click"/>
        <animate attributeName="opacity" from="0" to="1" begin="0s" dur="2s"/>
        </svg>'''
        content = sanitize_artwork(source)
        self.assertIn('href="#p"', content)
        self.assertIn('attributeName="opacity"', content)
        self.assertIn('begin="0s"', content)
        for forbidden in ("xml:base", "evil.test", "javascript", "alert", 'attributeName="href"', 'attributeName="onload"', 'begin="click"'):
            self.assertNotIn(forbidden, content)

    def test_inline_gif_is_validated_and_animation_bytes_preserved(self):
        content = sanitize_artwork('<div><img src="' + GIF_URI + '"></div>')
        self.assertIn(GIF_URI, content)
        with self.assertRaises(EmptyArtwork):
            sanitize_artwork('<div><img src="data:image/gif;base64,PHNjcmlwdD4="/><img src="data:image/svg+xml;base64,PHN2Zz4="/></div>')

    def test_entities_are_text_and_attributes_remain_escaped(self):
        content = sanitize_artwork('<div title="&quot; onmouseover=&quot;alert(1)">&lt;script&gt;&amp;</div>')
        self.assertIn('title="&quot; onmouseover=&quot;alert(1)"', content)
        self.assertIn("&lt;script&gt;&amp;", content)
        self.assertNotIn('<script>', content)

    def test_unknown_namespaces_and_malformed_nesting_cannot_emit_scripts(self):
        content = sanitize_artwork('<div>before<math><annotation-xml encoding="text/html"><script>BAD</script></annotation-xml></math><svg><g><script>BAD</script></svg>after</div>')
        self.assertIn("before", content)
        self.assertIn("after", content)
        self.assertNotIn("BAD", content)
        self.assertTrue(content.endswith("</div>"))

    def test_empty_shell_checks_do_not_require_text_or_motion(self):
        for source in ('<main><canvas></canvas><script>draw()</script></main>', '<canvas></canvas>',
                       '<svg><title>title only</title><defs><circle r="2"/></defs></svg>',
                       '<style>main{width:99px}</style><main></main>'):
            with self.subTest(source=source), self.assertRaises(EmptyArtwork):
                sanitize_artwork(source)
        for source in ('<style>.dot{width:4px;height:4px;background:gold}</style><div class="dot"></div>',
                       '<style>body::after{content:"★"}</style>', '<body style="background:teal"></body>',
                       '<svg><defs><circle id="c" r="2"/></defs><use href="#c"/></svg>', '<hr>'):
            with self.subTest(source=source):
                self.assertTrue(sanitize_artwork(source))

    def test_plain_text_is_not_changed_or_rendered_as_markup(self):
        self.assertIsNone(sanitize_artwork("A < B and nothing else."))
        self.assertIsNone(sanitize_artwork("```python\nprint('hello')\n```"))

    def test_svg_with_xml_prolog_doctype_and_comments_is_recognized_and_stripped(self):
        artwork = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="teal"/></svg>'
        prolog = '<?xml version="1.0" encoding="UTF-8"?>\n'
        doctype = '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">\n'
        expected = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="teal"></rect></svg>'
        for source in (prolog + artwork, doctype + artwork, "  <!-- 湖畔 -->\n" + prolog + doctype + artwork,
                       "好的，这是您要的作品：\n\n```svg\n" + prolog + artwork + "\n```",
                       "```XML\n" + doctype + artwork + "\n```\n", "```svg+xml\n" + artwork + "\n```",
                       "﻿\n```svg\r\n" + artwork + "\r\n```"):
            with self.subTest(source=source[:24]):
                content = sanitize_artwork(source)
                self.assertEqual(content, expected)
                for forbidden in ("<?xml", "DOCTYPE", "w3.org/Graphics", "好的", "<!--"):
                    self.assertNotIn(forbidden, content)

    def test_any_fence_tag_is_unwrapped_and_earlier_non_artwork_fences_are_skipped(self):
        for tag in ("html", "svg", "xml", "HTML", "plaintext", "text", 'html title="x"', "", "  "):
            with self.subTest(tag=tag):
                self.assertEqual(sanitize_artwork(f"```{tag}\n<div>作品</div>\n```"), "<div>作品</div>")
        source = ("先看说明：\n```python\nprint('<div>不是作品</div>')\n```\n"
                  "```json\n{\"html\": \"<div>也不是</div>\"}\n```\n\n```html\n<div>作品</div>\n```\n完毕。")
        self.assertEqual(sanitize_artwork(source), "<div>作品</div>")
        # The first artwork fence wins; a fence without markup is never artwork.
        self.assertEqual(sanitize_artwork("```html\n<div>第一幅</div>\n```\n```html\n<p>第二幅</p>\n```"), "<div>第一幅</div>")
        self.assertIsNone(sanitize_artwork("```python\nprint(1)\n```"))

    def test_unclosed_fence_keeps_balanced_artwork_but_rejects_open_tags(self):
        self.assertTrue(issubclass(IncompleteArtwork, ValueError))
        self.assertEqual(sanitize_artwork("```html\n<div>完整</div>"), "<div>完整</div>")
        self.assertEqual(sanitize_artwork("```python\nprint(1)\n```\n```html\n<p>完整</p>"), "<p>完整</p>")
        for source in ("```html\n<div><span>未闭合", "```svg\n<?xml version=\"1.0\"?><svg><rect width=\"1\"",
                       "```python\nprint(1)\n```\n```html\n<div>之后被截断"):
            with self.subTest(source=source), self.assertRaises(IncompleteArtwork):
                sanitize_artwork(source)
        # An unclosed fence alone proves nothing: text without markup stays plain text.
        self.assertIsNone(sanitize_artwork("```html\n只有文字没有标签"))
        self.assertIsNone(sanitize_artwork("```python\nprint('<div>'"))

    def test_html_bound_and_deep_nesting_fail_closed(self):
        with self.assertRaises(ValueError):
            sanitize_artwork("<div>" + "x" * MAX_HTML_BYTES + "</div>")
        with self.assertRaises(ValueError):
            sanitize_artwork("<div>" * 129)

    def test_policy_has_independent_execution_and_network_boundaries(self):
        for directive in ("default-src 'none'", "img-src data:", "script-src 'none'", "connect-src 'none'", "form-action 'none'", "frame-src 'none'", "base-uri 'none'"):
            self.assertIn(directive, ARTWORK_CSP)


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks, self.closed, self.consumed = chunks, False, 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.consumed += 1
            yield chunk

    async def aclose(self):
        self.closed = True


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = Config(sub2api_url="https://sub2api.test", sub2api_admin_key="admin-secret", admin_token="helper-secret")
        self.request = SimpleNamespace(model="art-model", api_format="chat", api_key="ordinary-key", prompt="画一幅静态 SVG 海景。")

    async def run_with(self, handler, **client_options):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), **client_options) as client:
            return await generate_artwork(self.config, self.request, client)

    async def test_chat_generation_keeps_raw_svg_and_uses_only_ordinary_key(self):
        requests = []

        def handler(request):
            requests.append(request)
            self.assertEqual(str(request.url), "https://sub2api.test/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer ordinary-key")
            self.assertEqual(request.headers["Accept-Encoding"], "identity")
            for forbidden in ("x-api-key", "cookie"):
                self.assertNotIn(forbidden, request.headers)
            body = json.loads(request.content)
            self.assertGreaterEqual(body["max_tokens"], 6000)
            self.assertEqual(body["messages"][0]["content"], self.request.prompt)
            self.assertFalse(body["stream"])
            return httpx.Response(200, json={"choices": [{"message": {"content": '<svg viewBox="0 0 10 10"><text>https://example.test/a.png</text><circle r="2"/></svg>'}}]})

        result = await self.run_with(handler, headers={"x-api-key": "admin-secret"}, cookies={"admin": "helper-secret"}, auth=("admin", "secret"))
        self.assertEqual(result["kind"], "html")
        self.assertIn("https://example.test/a.png", result["content"])
        self.assertIn("<circle", result["content"])
        self.assertIsInstance(result["latency_ms"], int)
        self.assertEqual(len(requests), 1)

    async def test_responses_generation_parses_text_parts_and_keeps_css(self):
        self.request.api_format = "responses"

        def handler(request):
            self.assertEqual(request.url.path, "/v1/responses")
            body = json.loads(request.content)
            self.assertEqual(body["input"], self.request.prompt)
            self.assertGreaterEqual(body["max_output_tokens"], 6000)
            return httpx.Response(200, json={"output": [{"type": "reasoning", "summary": []}, {"type": "message", "content": [{"type": "output_text", "text": '<div style="color:gold">海</div>'}]}]})

        result = await self.run_with(handler)
        self.assertEqual(result["content"], '<div style="color:gold">海</div>')

    async def test_output_budget_uses_protocol_field_or_is_omitted(self):
        for api_format, field, path in (("chat", "max_tokens", "/v1/chat/completions"),
                                        ("responses", "max_output_tokens", "/v1/responses")):
            for budget in (None, 1, 16384, 393216):
                with self.subTest(api_format=api_format, budget=budget):
                    self.request.api_format = api_format
                    self.request.max_output_tokens = budget
                    calls = []

                    def handler(request):
                        calls.append(request)
                        body = json.loads(request.content)
                        self.assertEqual(request.url.path, path)
                        actual = {k: v for k, v in body.items() if k in {"max_tokens", "max_output_tokens"}}
                        self.assertEqual(actual, {} if budget is None else {field: budget})
                        if api_format == "chat":
                            return httpx.Response(200, json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
                        return httpx.Response(200, json={"output": [], "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}})

                    with self.assertRaises(GenerationFailure) as raised:
                        await self.run_with(handler)
                    self.assertEqual(raised.exception.code, "output_truncated")
                    self.assertEqual(len(calls), 1)

    async def test_invalid_explicit_output_budget_never_sends_a_request(self):
        for budget in (0, -1, 393217, True, "8192", 8192.0):
            with self.subTest(budget=budget), self.assertRaises(GenerationFailure) as raised:
                self.request.max_output_tokens = budget
                await self.run_with(lambda _: self.fail("Invalid output budget reached the gateway"))
            self.assertEqual(raised.exception.detail, "config=budget")

    async def test_missing_and_default_effort_preserve_original_request_shape(self):
        for api_format in ("chat", "responses"):
            for explicit_default in (False, True):
                self.request.api_format = api_format
                if explicit_default:
                    self.request.reasoning_effort = "default"
                elif hasattr(self.request, "reasoning_effort"):
                    del self.request.reasoning_effort

                def handler(request):
                    payload = json.loads(request.content)
                    self.assertNotIn("reasoning_effort", payload)
                    self.assertNotIn("reasoning", payload)
                    self.assertNotIn("thinking", payload)
                    return httpx.Response(200, json={"choices": [{"message": {"content": "完成"}}]} if api_format == "chat" else {"output": [{"type": "message", "content": [{"type": "output_text", "text": "完成"}]}]})

                await self.run_with(handler)

    async def test_effort_uses_exact_protocol_field_without_provider_or_model_rewrites(self):
        # ``none`` is retired from requests; every remaining level is sent as is.
        self.assertNotIn("none", REASONING_EFFORTS)
        self.assertEqual(REASONING_EFFORTS, frozenset({"default", "minimal", "low", "medium", "high", "xhigh", "max"}))
        for api_format in ("chat", "responses"):
            for effort in sorted(REASONING_EFFORTS - {"default"}):
                self.request.api_format = api_format
                self.request.reasoning_effort = effort
                self.request.model = "provider-alias/glm-5.3"

                def handler(request):
                    payload = json.loads(request.content)
                    self.assertEqual(payload["model"], self.request.model)
                    self.assertNotIn("thinking", payload)
                    self.assertNotIn("output_config", payload)
                    if api_format == "chat":
                        self.assertEqual(payload["reasoning_effort"], effort)
                        self.assertNotIn("reasoning", payload)
                        return httpx.Response(200, json={"choices": [{"message": {"content": "完成"}}]})
                    self.assertEqual(payload["reasoning"], {"effort": effort})
                    self.assertNotIn("reasoning_effort", payload)
                    return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": "完成"}]}]})

                await self.run_with(handler)

    async def test_invalid_effort_is_rejected_before_network(self):
        calls = []
        for invalid in (None, True, [], {}, "", "HIGH", "ultra", "none\nsecret", "none", "None", " none "):
            self.request.reasoning_effort = invalid
            with self.assertRaises(GalleryGenerationError) as failed:
                await self.run_with(lambda request: calls.append(request))
            self.assertEqual((failed.exception.code, failed.exception.detail), ("request_invalid", "config=effort"))
            self.assertIn("本次未调用模型", str(failed.exception))
        self.assertEqual(calls, [])

    async def test_retired_none_effort_is_never_sent_on_either_protocol(self):
        # A stored legacy ``none`` must be converted by the caller; the request builder itself
        # refuses it rather than sending it or silently picking another level.
        for api_format in ("chat", "responses"):
            self.request.api_format = api_format
            calls = []
            self.request.reasoning_effort = "none"
            with self.subTest(api_format=api_format), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda request: calls.append(request))
            self.assertEqual((failed.exception.code, failed.exception.detail), ("request_invalid", "config=effort"))
            self.assertIsNone(failed.exception.summary)
            self.assertEqual(calls, [])

    async def test_glm_length_cutoff_without_artwork_is_classified_from_a_single_unchanged_request(self):
        # Offline stand-in for the reported glm-5.4 run: Chat Completions, effort "high",
        # finish_reason=length, one text part without artwork and a reasoning field.
        # It proves only that the gateway reported a length cut-off. The usage block and the
        # unflagged reasoning text say nothing here about how many tokens were really spent.
        self.request.model, self.request.reasoning_effort = "glm-5.4", "high"
        shape = "chat items=message parts=text thought=0 status=length reason=-"
        payloads = [
            {"id": "chatcmpl-glm-fixture", "created": 1793692629, "model": "glm-5.4",
             "choices": [{"index": 0, "message": {"role": "assistant", "content": [{"type": "text", "text": ""}],
                                                   "reasoning_content": "private chain of thought"}, "finish_reason": "length"}],
             "usage": {"prompt_tokens": 4211, "completion_tokens": 8192, "total_tokens": 12403,
                       "prompt_tokens_details": None, "completion_tokens_details": None}},
            {"choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}]},
            {"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": " \n"}]}, "finish_reason": "length"}]},
            {"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": "```html\n<div><span>画到一半"}]},
                          "finish_reason": "length"}]},
        ]
        for payload, code in zip(payloads, ["output_truncated", "output_truncated", "output_truncated", "artwork_incomplete"]):
            calls = []
            stream = Stream([json.dumps(payload, ensure_ascii=False).encode()])

            def handler(request):
                calls.append(request)
                return httpx.Response(200, stream=stream, headers={"Content-Type": "application/json"})

            with self.subTest(code=code), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(handler)
            self.assertEqual((failed.exception.code, failed.exception.detail), (code, shape))
            self.assertEqual(str(failed.exception), FAILURE_MESSAGES[code])
            self.assertIn("不会自动重试", str(failed.exception))
            self.assertIn("降低思考强度", str(failed.exception))
            self.assertIsNone(failed.exception.summary)
            self.assertEqual(public_generation_detail(failed.exception), shape)
            self.assertEqual(len(calls), 1, "a length cut-off is never retried")
            self.assertTrue(stream.closed)
            # The request is the same as before: the configured level and the unchanged output limit.
            body = json.loads(calls[0].content)
            self.assertEqual((body["model"], body["reasoning_effort"], body["max_tokens"], body["stream"]), ("glm-5.4", "high", 8192, False))
            self.assertEqual(str(calls[0].url), "https://sub2api.test/v1/chat/completions")
            durable = str(failed.exception) + (failed.exception.detail or "") + json.dumps(public_generation_summary(failed.exception))
            for forbidden in ("private chain", "画到一半", "8192", "12403", "4211", "chatcmpl-glm-fixture", "ordinary-key"):
                self.assertNotIn(forbidden, durable)

    async def test_rejected_explicit_effort_is_safe_closed_and_never_retried(self):
        self.request.reasoning_effort = "xhigh"
        for status in (400, 422):
            calls = []
            stream = Stream([b'{"error":{"param":"Reasoning.Effort","message":"ordinary-key upstream secret details"}}'])

            def handler(request):
                calls.append(request)
                return httpx.Response(status, stream=stream, headers={"Content-Type": "application/json"})

            with self.assertRaises(UnsupportedReasoningEffort) as rejected:
                await self.run_with(handler)
            self.assertEqual(len(calls), 1)
            self.assertEqual(json.loads(calls[0].content)["reasoning_effort"], "xhigh")
            self.assertIn("不会自动重试", str(rejected.exception))
            self.assertNotIn("ordinary-key", str(rejected.exception))
            self.assertNotIn("secret", str(rejected.exception))
            self.assertEqual(stream.consumed, 1)
            self.assertTrue(stream.closed)
            self.assertEqual(public_generation_summary(rejected.exception)['message'], '<redacted> upstream secret details')
            # The legacy diagnostic and public message stay fixed.
            self.assertEqual(rejected.exception.detail, f"http={status}")
            self.assertEqual(public_generation_detail(rejected.exception), f"http={status}")
            self.assertNotIn("http=", str(rejected.exception))
            self.assertNotIn("secret", rejected.exception.detail)
        for status in (None, True, "400", 400.0):
            with self.subTest(status=status):
                self.assertIsNone(UnsupportedReasoningEffort(status).detail)

    async def test_message_only_enum_uses_exact_response_request_once(self):
        self.request.reasoning_effort, self.request.api_format, self.request.model = 'medium', 'responses', 'glm-5.3'
        message = "'reasoning_effort' must be one of: 'low', 'high', 'max'"
        for msg, param, levels in ((message, None, ['low', 'high', 'max']),
                                   (message.replace('reasoning_effort', 'reasoning.effort') + ", 'low'", None, ['low', 'high', 'max']),
                                   (message, 'temperature', []), (message.replace('reasoning_effort', 'temperature'), None, []),
                                   (message + ", 'higher'", None, []), (message + '<tag>', None, [])):
            calls = []
            def reject(request):
                calls.append(request)
                return httpx.Response(400, json={'error': {'message': msg, 'type': 'invalid_request_error',
                                      'code': 'invalid_parameter_error', **({'param': param} if param else {})}})
            with self.subTest(msg=msg, param=param), self.assertRaises(UnsupportedReasoningEffort if levels else GenerationFailure) as fail:
                await self.run_with(reject)
            request, = calls
            self.assertEqual(request.url.path, '/v1/responses')
            body = json.loads(request.content)
            self.assertEqual(body['reasoning'], {'effort': 'medium'})
            self.assertNotIn('reasoning_effort', body)
            self.assertEqual(getattr(fail.exception, 'allowed', []), levels)

    async def test_default_rejection_and_permission_failure_do_not_claim_effort_error(self):
        for effort, status in (("default", 400), ("high", 403), ("high", 500)):
            self.request.reasoning_effort = effort
            with self.assertRaises(GalleryGenerationError) as failed:
                await self.run_with(lambda request: httpx.Response(status, json={"error": "upstream secret"}))
            self.assertNotIsInstance(failed.exception, UnsupportedReasoningEffort)
            self.assertNotIn("upstream secret", str(failed.exception))

    async def test_empty_shell_is_not_success_or_raw_text_but_inline_image_still_wins(self):
        self.request.api_format = 'responses'
        shell = '<html><head><title>only title</title></head><body><main><canvas></canvas><script>draw()</script></main></body></html>'
        msg = {'type': 'message', 'content': [{'type': 'output_text', 'text': shell}]}
        payload = {'status': 'completed', 'output': [msg]}
        calls = []
        def handler(req):
            calls.append(req)
            return httpx.Response(200, json=payload)
        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(handler)
        self.assertEqual(failed.exception.code, 'artwork_empty')
        self.assertNotIn('only title', str(failed.exception) + failed.exception.detail)
        self.assertEqual(len(calls), 1)
        payload['output'].append({'type': 'image_generation_call', 'output_format': 'gif', 'result': base64.b64encode(GIF).decode()})
        self.assertEqual((await self.run_with(handler))['content'], GIF_URI)

    async def test_safe_failure_codes_distinguish_http_response_and_artwork_errors(self):
        cases = [
            (httpx.Response(503, text="ordinary-key secret no accounts"), "unavailable"),
            (httpx.Response(401, text="ordinary-key secret"), "authentication"),
            (httpx.Response(403, text="ordinary-key secret"), "authentication"),
            (httpx.Response(429, text="ordinary-key secret"), "rate_limited"),
            (httpx.Response(400, text="ordinary-key secret"), "request_rejected"),
            (httpx.Response(502, text="ordinary-key secret"), "gateway"),
            (httpx.Response(200, text="ordinary-key secret invalid JSON"), "response_format"),
            (httpx.Response(200, json={"output": []}), "response_format"),
            (httpx.Response(200, json={"choices": [{"message": {}}]}), "response_format"),
            (httpx.Response(200, json={"choices": [{"message": {"content": None, "reasoning_content": "secret thinking"}, "finish_reason": "length"}]}), "output_truncated"),
            (httpx.Response(200, json={"choices": [{"message": {"content": "<div>" + "x" * MAX_HTML_BYTES + "</div>"}}]}), "artwork_invalid"),
            (httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1)), "response_too_large"),
        ]
        for response, code in cases:
            calls = []

            def handler(request):
                calls.append(request)
                return response

            with self.subTest(code=code), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(handler)
            self.assertEqual(failed.exception.code, code)
            self.assertEqual(len(calls), 1)
            for forbidden in ("ordinary-key", "secret", "sub2api.test", self.request.prompt):
                self.assertNotIn(forbidden, str(failed.exception) + (failed.exception.detail or ""))
            self.assertTrue(response.is_closed)

    async def test_truncated_refused_and_incomplete_outputs_get_specific_safe_codes(self):
        def chat(content, finish_reason="stop", **extra):
            # finish_reason belongs to the choice; reasoning_content and refusal to the message.
            return ("chat", {"choices": [{"message": {"content": content, **extra}, "finish_reason": finish_reason}]})

        def responses(status, output, reason=None):
            return ("responses", {"status": status, "incomplete_details": None if reason is None else {"reason": reason}, "output": output})

        def message(*content):
            return [{"type": "message", "content": list(content)}]

        cases = [
            (*chat(None, "length", reasoning_content="secret thinking"), "output_truncated"),
            (*chat([{"type": "text", "text": "secret draft", "thought": True}], "length"), "output_truncated"),
            (*chat("```html\n<div><span>secret truncated", "length"), "artwork_incomplete"),
            (*chat([{"type": "refusal", "refusal": "secret refusal"}]), "refused"),
            (*chat(None, refusal="secret refusal"), "refused"),
            (*chat(None, "content_filter"), "refused"),
            (*responses("incomplete", message({"type": "output_text", "text": ""}), "content_filter"), "refused"),
            (*chat([{"type": "text", "text": " \n "}]), "empty_output"),
            (*responses("incomplete", [{"type": "reasoning", "summary": []}], "max_output_tokens"), "output_truncated"),
            (*responses("incomplete", message({"type": "output_text", "text": ""})), "output_truncated"),
            (*responses("incomplete", message({"type": "output_text", "text": "```svg\n<svg><rect"}), "max_output_tokens"), "artwork_incomplete"),
            (*responses("completed", message({"type": "refusal", "refusal": "secret refusal"})), "refused"),
            (*responses("completed", message({"type": "output_text", "text": "   "})), "empty_output"),
        ]
        for api_format, payload, code in cases:
            calls = []
            self.request.api_format = api_format

            def handler(request):
                calls.append(request)
                return httpx.Response(200, json=payload)

            with self.subTest(api_format=api_format, code=code), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(handler)
            self.assertEqual(failed.exception.code, code)
            self.assertEqual(str(failed.exception), FAILURE_MESSAGES[code])
            self.assertIn("不会自动重试", str(failed.exception))
            self.assertEqual(len(calls), 1)
            for forbidden in ("secret", self.request.prompt):
                self.assertNotIn(forbidden, str(failed.exception) + (failed.exception.detail or ""))

    async def test_thought_parts_are_not_artwork_in_chat_and_responses(self):
        for api_format, payload in (
            ("chat", {"choices": [{"message": {"content": [
                {"type": "text", "text": "先构思：需要一片海", "thought": True},
                {"type": "output_text", "text": "<div>正式作答</div>", "thought": False}]}}]}),
            # A thought part without text is reasoning, not a malformed response.
            ("chat", {"choices": [{"message": {"content": [{"type": "text", "thought": True}, {"type": "text", "text": "<div>正式作答</div>"}]}}]}),
            ("responses", {"status": "completed", "output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "secret summary"}]},
                {"type": "message", "content": [{"type": "output_text", "text": "内部草稿", "thought": True}, {"type": "output_text", "text": "<div>正式作答</div>"}]}]}),
        ):
            with self.subTest(api_format=api_format):
                self.request.api_format = api_format
                result = await self.run_with(lambda request: httpx.Response(200, json=payload))
                self.assertEqual((result["kind"], result["content"]), ("html", "<div>正式作答</div>"))

    async def test_thought_only_output_is_empty_and_counts_thoughts_in_the_diagnostic(self):
        payload = {"choices": [{"message": {"content": [{"type": "text", "text": "secret thinking", "thought": True}, {"type": "text", "thought": True}]}, "finish_reason": "stop"}]}
        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(lambda request: httpx.Response(200, json=payload))
        self.assertEqual(failed.exception.code, "empty_output")
        self.assertEqual(failed.exception.detail, "chat items=message parts=text thought=2 status=stop reason=-")

    async def test_failure_diagnostic_names_allowlisted_structure_and_never_content(self):
        self.request.api_format = "responses"
        payload = {"status": "failed", "error": {"code": "server_error", "message": "ordinary-key secret"}, "output": [
            {"type": "future_vendor_item", "input": "secret input"},
            {"type": "message", "content": [{"type": "summary_text", "text": "secret summary"}, {"type": "output_text", "text": ""}]}]}
        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(lambda request: httpx.Response(200, json=payload))
        self.assertEqual(failed.exception.code, "empty_output")
        self.assertEqual(failed.exception.detail, "responses items=other,message parts=other,output_text thought=0 status=failed reason=-")
        for forbidden in ("secret", "ordinary-key", "future_vendor_item", "summary_text", "server_error", "http"):
            self.assertNotIn(forbidden, failed.exception.detail)
        # An unknown finish reason is upstream text as well: it never becomes a durable diagnostic.
        self.request.api_format = "chat"
        with self.assertRaises(GenerationFailure) as marked:
            await self.run_with(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": None}, "finish_reason": "private-marker"}]}))
        self.assertEqual((marked.exception.code, marked.exception.detail), ("empty_output", "chat items=message parts=- thought=0 status=other reason=-"))

    def test_response_shape_is_bounded_and_reads_structure_only(self):
        self.assertEqual(_response_shape(None, "chat"), "chat shape=unreadable")
        self.assertEqual(_response_shape([], "chat"), "chat shape=unreadable")
        self.assertEqual(_response_shape({"choices": []}, "chat"), "chat shape=unreadable")
        self.assertEqual(_response_shape({"choices": [{"message": {"content": {"html": "<b>x</b>"}}}]}, "chat"), "chat shape=unreadable")
        self.assertEqual(_response_shape({"output": {}}, "responses"), "responses shape=unreadable")
        self.assertEqual(_response_shape({"choices": [{"message": {"content": None}, "finish_reason": "length"}]}, "chat"), "chat items=message parts=- thought=0 status=length reason=-")
        self.assertEqual(_response_shape({"choices": [{"message": {"content": [{"type": "text", "thought": True}, {"type": "vendor_part", "text": "x"}]},
                                                         "finish_reason": "stop; ordinary-key secret"}]}, "chat"),
                         "chat items=message parts=text,other thought=1 status=other reason=-")
        self.assertEqual(_response_shape({"status": "completed", "output": [{"type": "web_search_call", "status": "completed"}]}, "responses"),
                         "responses items=web_search_call parts=- thought=0 status=completed reason=-")
        # Statuses and reasons are a known vocabulary too: an identifier-like upstream string is not recorded.
        self.assertEqual(_response_shape({"choices": [{"message": {"content": None}, "finish_reason": "private-marker"}]}, "chat"),
                         "chat items=message parts=- thought=0 status=other reason=-")
        self.assertEqual(_response_shape({"status": "incomplete", "incomplete_details": {"reason": "private-reason"}, "output": []}, "responses"),
                         "responses items=- parts=- thought=0 status=incomplete reason=other")
        for finish, reason in (("stop", None), ("length", None), ("content_filter", None), ("end_turn", None), ("max_tokens", None),
                               ("incomplete", "max_output_tokens"), ("incomplete", "content_filter"), ("failed", None), ("cancelled", None)):
            payload = {"status": finish, "incomplete_details": None if reason is None else {"reason": reason}, "output": []}
            self.assertEqual(_response_shape(payload, "responses"), f"responses items=- parts=- thought=0 status={finish} reason={reason or '-'}")
        for payload in ({"status": "incomplete", "incomplete_details": {"reason": "r" * 500}, "output": [{"type": kind} for kind in sorted(SHAPE_TYPES)]},
                        {"status": "x" * 500, "output": []}):
            shape = _response_shape(payload, "responses")
            self.assertLessEqual(len(shape), 200)
            self.assertEqual(public_generation_detail(GenerationFailure("gateway", shape)), shape)
            self.assertNotIn("xxxx", shape)
            self.assertNotIn("rrrr", shape)

    async def test_http_failures_preserve_legacy_detail_and_reject_unknown_envelopes(self):
        for effort, api_format, status, code in (("default", "chat", 502, "gateway"), ("default", "responses", 400, "request_rejected"),
                                                 ("low", "chat", 429, "rate_limited"), ("max", "responses", 503, "unavailable")):
            with self.subTest(status=status, effort=effort, api_format=api_format):
                self.request.reasoning_effort, self.request.api_format = effort, api_format
                stream = Stream([b'{"error":"ordinary-key secret upstream details"}'])
                with self.assertRaises(GenerationFailure) as failed:
                    await self.run_with(lambda request: httpx.Response(status, stream=stream, headers={"Content-Type": "application/json"}))
                detail = f"http={status} effort={effort} format={api_format}"
                self.assertEqual((failed.exception.code, failed.exception.detail), (code, detail))
                self.assertEqual(public_generation_detail(failed.exception), detail)
                self.assertEqual(str(failed.exception), FAILURE_MESSAGES[code])
                self.assertEqual(stream.consumed, 1)
                summary = public_generation_summary(failed.exception)
                self.assertEqual(summary['status'], status)
                self.assertIsNone(summary['message'])
                for forbidden in ("secret", "ordinary-key", "http="):
                    self.assertNotIn(forbidden, str(failed.exception))

    async def test_gateway_summary_redacts_before_clipping_and_preserves_chinese(self):
        self.config = replace(self.config, sub2api_url='https://sub2api.test:8443')
        secrets = [self.request.api_key, 'https://other.test/private?a=1', 'wss://socket.test/key', 'www.other.test',
                   'person+account@example.test', 'Bearer token123', 'Bearer ' + self.request.api_key + '-private-suffix',
                   'sk-secret', 'sk-ant-secret', 'ghp_12345',
                   'gho_1234', 'xoxb-12345', 'AKIA1234', 'AIza1234', 'eyJ1234', 'pkcs81234', 'a1' * 16,
                   'xyz/' * 12, 'SUB2API.TEST:8443', 'sub2api.test']
        fields = {'type': 'gateway.error', 'code': -123, 'message': '模型异常\x00\n' + ' '.join(secrets) + ' 完毕'}
        request_id = 'c2ccbb92-5d01-4b63-bc66-bd77633660c3'
        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(lambda _: httpx.Response(429, json={'error': fields},
                                headers={'X-Client-Request-ID': request_id, 'Retry-After': '0012'}))
        summary = public_generation_summary(failed.exception)
        self.assertEqual(set(summary), {'status', 'type', 'code', 'message', 'request_id', 'retry_after', 'elapsed_ms'})
        self.assertEqual((summary['status'], summary['type'], summary['code'], summary['request_id'], summary['retry_after']),
                         (429, 'gateway.error', '-123', request_id, 12))
        self.assertIs(type(summary['elapsed_ms']), int)
        self.assertGreaterEqual(summary['elapsed_ms'], 0)
        self.assertTrue(summary['message'].startswith('模型异常 '))
        self.assertTrue(summary['message'].endswith(' 完毕'))
        for secret in secrets + ['private-suffix', 'token123', ':8443', '\x00', '\n']:
            self.assertNotIn(secret, summary['message'])

        # 10,000 characters, but under 16 KiB on the wire. The key crosses the message budget.
        message = ('good 例 ' * 41 + self.request.api_key + ' 明' + 'more ' * 2100)[:10000]
        with self.assertRaises(GenerationFailure) as long:
            await self.run_with(lambda _: httpx.Response(400, content=json.dumps({'code': 'invalid', 'message': message},
                                                                                 ensure_ascii=False).encode()))
        summary = long.exception.summary
        self.assertEqual((summary['type'], summary['code']), (None, 'invalid'))
        self.assertEqual(len(summary['message']) + len(summary['code']) + 2, 300)
        self.assertIn('例', summary['message'])
        self.assertNotIn('ordinary', summary['message'])

    async def test_redaction_placeholder_cannot_itself_disclose_key_or_hostname(self):
        self.request.api_key = 'redacted'
        self.config = replace(self.config, sub2api_url='https://host')
        for message in ('model key redacted is invalid', 'connection to host failed'):
            with self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda _: httpx.Response(503, json={'error': {'message': message}}))
            self.assertIsNone(failed.exception.summary['message'])
            self.assertEqual(failed.exception.summary['status'], 503)

    async def test_summary_keeps_ordinary_words_that_merely_contain_a_key_prefix(self):
        message = 'Invalid task-id: risk-based check failed for mask-value and baiza1234'
        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': message, 'code': 'task-not-found',
                                                                             'type': 'invalid_request_error'}}))
        summary = failed.exception.summary
        self.assertEqual((summary['type'], summary['code']), ('invalid_request_error', 'task-not-found'))
        self.assertEqual(summary['message'], message)

    async def test_gateway_summary_redacts_credentials_split_by_invisible_code_points(self):
        key = self.request.api_key
        # combining joiner, variation selector, ZWJ, private use, then the Hangul jamo fillers and the braille blank,
        # which Unicode classes as letters and a symbol although nothing is drawn for them.
        for mark in ('͏', '️', '‍', '', '\u115f', '\u1160', '\u3164', '\uffa0', '\u2800'):
            for secret in (key[:4] + mark + key[4:], 'sk-a' + mark + 'bcdef'):
                with self.subTest(mark=mark), self.assertRaises(GenerationFailure) as failed:
                    await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': f'key {secret} rejected'}}))
                self.assertEqual(failed.exception.summary['message'], 'key <redacted> rejected')
                self.assertNotIn(key[4:], failed.exception.summary['message'])
        # Marks outside a credential are ordinary text and stay.
        with self.assertRaises(GenerationFailure) as accented:
            await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': 'é ' + key}}))
        self.assertEqual(accented.exception.summary['message'], 'é <redacted>')

    async def test_gateway_summary_redacts_a_key_echoed_with_blanks_or_controls_inside(self):
        key = self.request.api_key
        # Controls and blanks are normalized to a space before matching, which would split the key into
        # two harmless-looking halves that together still spell the credential.
        for sep in ('\n', '\r', '\t', ' ', chr(0xA0)):
            for split_at in (4, 9):
                with self.subTest(sep=repr(sep), split_at=split_at), self.assertRaises(GenerationFailure) as failed:
                    await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': f'bad key {key[:split_at]}{sep}{key[split_at:]} rejected'}}))
                self.assertEqual(failed.exception.summary['message'], 'bad key <redacted> rejected')
        # An emoji modifier draws a swatch of its own but is a splitter inside a token.
        for modifier in (chr(0x1F3FB), chr(0x1F3FF)):
            with self.subTest(modifier=hex(ord(modifier))), self.assertRaises(GenerationFailure) as split:
                await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': f'key {key[:4]}{modifier}{key[4:]} rejected'}}))
            self.assertEqual(split.exception.summary['message'], 'key <redacted> rejected')
        # Spaces in ordinary prose are untouched when the key is not there.
        with self.assertRaises(GenerationFailure) as prose:
            await self.run_with(lambda _: httpx.Response(400, json={'error': {'message': 'invalid ordinary key: no such model'}}))
        self.assertEqual(prose.exception.summary['message'], 'invalid ordinary key: no such model')

    async def test_error_body_has_its_own_deadline_and_keeps_the_http_classification(self):
        class Slow(Stream):
            async def __aiter__(self):
                self.consumed += 1
                yield b'{"error":{"message":"slow'
                await asyncio.sleep(0.4)
                self.consumed += 1
                yield b' marker"}}'

        stream, calls = Slow([]), []
        with patch('helper.gallery_generation.ERROR_BODY_TIMEOUT', 0.05):
            started = asyncio.get_running_loop().time()
            with self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda request: (calls.append(request), httpx.Response(429, stream=stream))[1])
        self.assertLess(asyncio.get_running_loop().time() - started, 0.3)
        self.assertEqual((failed.exception.code, failed.exception.detail), ('rate_limited', 'http=429 effort=default format=chat'))
        self.assertEqual((failed.exception.summary['status'], failed.exception.summary['message']), (429, None))
        self.assertEqual((len(calls), stream.consumed, stream.closed), (1, 1, True))

    async def test_headers_and_error_fields_are_validated_without_clipping(self):
        # Namespaced codes can occupy all 64 characters without looking like opaque credentials.
        code = 'provider:failure:' * 3 + 'quota_limited'
        self.assertEqual(len(code), 64)
        with self.assertRaises(GenerationFailure) as ident:
            await self.run_with(lambda _: httpx.Response(400, json={'code': code, 'message': 'bad model'}))
        self.assertEqual(ident.exception.summary['code'], code)
        for request_id in ('sk-1234567', 'ghp_123456', 'x' * 100, 'bad space', 'bad\tvalue', 'short'):
            with self.subTest(request_id=request_id), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda _: httpx.Response(403, json={'error': {'code': 10**12, 'type': 'has spaces', 'message': 12}},
                                    headers={'X-Client-Request-ID': request_id, 'Retry-After': 'Tue, 01 Dec 2026 12:00:00 GMT'}))
            for field in ('type', 'code', 'message', 'request_id', 'retry_after'):
                self.assertIsNone(failed.exception.summary[field])

    async def test_body_bounds_truncation_and_unreadable_errors_keep_http_classification(self):
        body = b'{"error":{"message":"gateway marker"}}'
        class Broken(Stream):
            async def __aiter__(self):
                yield body
                raise httpx.ReadError('interrupted')

        for stream, headers, message, reads in (
                (Stream([body.ljust(MAX_ERROR_BYTES)]), {}, 'gateway marker', 1),
                (Stream([body.ljust(MAX_ERROR_BYTES), b' ', b' ']), {}, None, 2),
                (Stream([body]), {'Content-Length': str(MAX_ERROR_BYTES + 1)}, None, 0),
                (Stream([body]), {'Content-Length': str(len(body) + 1)}, None, 1),
                (Stream([body]), {'Content-Encoding': 'gzip'}, None, 0),
                (Stream([body[:-1]]), {}, None, 1), (Stream([b'[]']), {}, None, 1),
                (Broken([]), {}, None, 0)):
            with self.subTest(headers=headers, message=message), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda _: httpx.Response(429, stream=stream, headers=headers))
            self.assertEqual(failed.exception.code, 'rate_limited')
            self.assertEqual((failed.exception.summary['status'], failed.exception.summary['message']), (429, message))
            self.assertEqual(stream.consumed, reads)
            self.assertTrue(stream.closed)

    async def test_effort_requires_specific_param_or_unsupported_wording(self):
        self.request.reasoning_effort = 'high'
        for fields, specific in (({'param': 'reasoning_effort'}, True), ({'message': 'unsupported reasoning level'}, True),
                                 ({'message': '该模型不支持推理力度'}, True), ({'message': 'effort is not allowed'}, True),
                                 ({'message': 'unknown model'}, False), ({'param': 'max_tokens', 'message': 'invalid max_tokens'}, False),
                                 ({'message': 'reasoning enabled'}, False)):
            with self.subTest(fields=fields), self.assertRaises(UnsupportedReasoningEffort if specific else GenerationFailure) as failed:
                await self.run_with(lambda _: httpx.Response(400, json={'error': fields}))
            self.assertEqual(failed.exception.summary['status'], 400)
            if not specific:
                self.assertEqual(failed.exception.code, 'request_rejected')

    def test_summary_validation_rejects_foreign_or_malformed_records(self):
        valid = {'status': 502, 'type': 'gateway', 'code': 'bad', 'message': '网关故障', 'request_id': None,
                 'retry_after': None, 'elapsed_ms': 1}
        foreign = RuntimeError()
        foreign.summary = valid
        self.assertIsNone(public_generation_summary(foreign))
        for ctor in (lambda s: GenerationFailure('gateway', summary=s), lambda s: UnsupportedReasoningEffort(422, s)):
            self.assertEqual(public_generation_summary(ctor(valid)), valid)
            for changes in ({'extra': 1}, {'status': True}, {'elapsed_ms': -1}, {'retry_after': '1'}, {'message': 'x' * 299},
                            {'message': []}, {'code': 1}, {'type': 'wrong type'}, {'request_id': 'sk-123456'}):
                self.assertIsNone(public_generation_summary(ctor(valid | changes)))
            self.assertIsNone(public_generation_summary(ctor({'status': 400})))

    def test_public_detail_is_bounded_and_never_taken_from_foreign_exceptions(self):
        self.assertEqual(public_generation_detail(GenerationFailure("gateway", "http=502")), "http=502")
        self.assertEqual(public_generation_detail(GenerationFailure("unknown-code", "http=502")), "http=502")
        exact = GenerationFailure("gateway", "x" * 200)
        self.assertEqual((exact.detail, public_generation_detail(exact)), ("x" * 200, "x" * 200))
        for detail in ("", "x" * 201, 5, None, ["http=502"], "http=502\n", "http://sub2api.test/v1", "模型输出", "effort=high;secret", "a\tb"):
            with self.subTest(detail=detail):
                failure = GenerationFailure("gateway", detail)
                self.assertIsNone(failure.detail)
                self.assertIsNone(public_generation_detail(failure))
                self.assertIsNone(UnsupportedReasoningEffort().detail)
        self.assertIsNone(public_generation_detail(None))

        class Foreign(RuntimeError):
            detail = "http=502"

        # Only our own failure types are consulted, never whatever else carries a ``detail``.
        self.assertIsNone(public_generation_detail(Foreign()))
        self.assertIsNone(public_generation_detail(RuntimeError("ordinary-secret-key")))
        # Whatever a detail says, the public message stays the fixed text of the code.
        forged = GenerationFailure("gateway")
        forged.detail = "http=502 effort=secret format=chat"
        self.assertEqual(str(forged), FAILURE_MESSAGES["gateway"])
        self.assertNotIn("secret", str(forged))

    async def test_invalid_request_configuration_never_claims_a_gateway_response(self):
        original = vars(self.request).copy()
        calls = []
        for attr, value, diagnostic in (("api_key", "模型密钥", "key"), ("api_key", "\r\nbad", "key"),
                                        ("prompt", " ", "prompt"), ("model", "x" * 257, "model"),
                                        ("api_format", [], "format"), ("reasoning_effort", None, "effort"),
                                        ("timeout_seconds", True, "timeout")):
            self.request = SimpleNamespace(**(original | {attr: value}))
            with self.subTest(attr=attr), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda request: calls.append(request))
            self.assertEqual((failed.exception.code, failed.exception.detail), ("request_invalid", "config=" + diagnostic))
            self.assertIsNone(failed.exception.summary)
            self.assertIn("本次未调用模型", str(failed.exception))
            self.assertNotIn(self.request.api_key, str(failed.exception))
        for attr, diagnostic in (("prompt", "prompt"), ("model", "model"), ("api_format", "format"), ("api_key", "key")):
            self.request = SimpleNamespace(**{name: value for name, value in original.items() if name != attr})
            with self.subTest(missing=attr), self.assertRaises(GenerationFailure) as failed:
                await self.run_with(lambda request: calls.append(request))
            self.assertEqual((failed.exception.code, failed.exception.detail), ("request_invalid", "config=" + diagnostic))
        self.assertEqual(calls, [])

    async def test_connection_failure_has_distinct_safe_code(self):
        def handler(request):
            raise httpx.ConnectError("ordinary-key admin-secret", request=request)

        with self.assertRaises(GenerationFailure) as failed:
            await self.run_with(handler)
        self.assertEqual(failed.exception.code, "connection")
        self.assertNotIn("admin-secret", str(failed.exception))

    async def test_configured_deadline_applies_to_total_and_read_wait_without_retry(self):
        self.config = replace(self.config, gallery_timeout_seconds=600)
        calls, total_limits = [], []
        original_timeout = asyncio.timeout

        def short_deadline(seconds):
            total_limits.append(seconds)
            return original_timeout(.01)

        async def handler(request):
            calls.append(request)
            self.assertEqual(request.extensions["timeout"]["read"], 600)
            await asyncio.sleep(1)
            return httpx.Response(200, json={"choices": [{"message": {"content": "never reached"}}]})

        with patch("helper.gallery_generation.asyncio.timeout", side_effect=short_deadline):
            with self.assertRaises(GenerationFailure) as failed:
                await self.run_with(handler)
        self.assertEqual(failed.exception.code, "timeout")
        self.assertEqual(total_limits, [600])
        self.assertEqual(len(calls), 1)
        self.assertIn("结果未确认", str(failed.exception))
        self.assertIn("不会自动重试", str(failed.exception))

    async def test_per_group_deadline_overrides_default_and_stays_out_of_gateway_body(self):
        original_timeout = asyncio.timeout
        for selected, expected in ((600, 600), (900, 900), (30, 30), (None, 240)):
            self.request.timeout_seconds = selected
            observed = []

            def deadline(seconds):
                observed.append(seconds)
                return original_timeout(seconds)

            def handler(request):
                self.assertEqual(request.extensions["timeout"]["read"], expected)
                self.assertNotIn("timeout_seconds", json.loads(request.content))
                return httpx.Response(200, json={"choices": [{"message": {"content": "完成"}}]})

            with self.subTest(selected=selected), patch("helper.gallery_generation.asyncio.timeout", side_effect=deadline):
                self.assertEqual((await self.run_with(handler))["content"], "完成")
            self.assertEqual(observed, [expected])
        for invalid in (True, 29, 901, 600.5, "600", "secret"):
            self.request.timeout_seconds = invalid
            calls = []
            with self.subTest(invalid=invalid), self.assertRaises(GalleryGenerationError):
                await self.run_with(lambda request: calls.append(request))
            self.assertEqual(calls, [])

    async def test_optional_title_uses_plain_document_title_or_first_heading(self):
        for source, expected in (
            ('<html><head><title>星光 &amp; 海洋</title></head><body><h1>后备标题</h1></body></html>', "星光 & 海洋"),
            ('<main><h2>  第一幅 <span>作品</span> </h2><h1>另一标题</h1></main>', "第一幅 作品"),
            ('<svg><title>' + "海" * 110 + '</title><circle r="1"/></svg>', "海" * 100),
        ):
            with self.subTest(expected=expected):
                result = await self.run_with(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": source}}]}))
                self.assertEqual(result["title"], expected)

    async def test_inline_response_gif_saved_without_fetching_or_reencoding(self):
        self.request.api_format = "responses"
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"output": [{"type": "image_generation_call", "result": base64.b64encode(GIF).decode(), "output_format": "gif"}]})

        result = await self.run_with(handler)
        self.assertEqual((result["kind"], result["mime"], result["content"]), ("image", "image/gif", GIF_URI))
        self.assertEqual(len(calls), 1)

    async def test_direct_raster_gif_response_is_supported(self):
        result = await self.run_with(lambda request: httpx.Response(200, content=GIF, headers={"content-type": "image/gif"}))
        self.assertEqual(result["content"], GIF_URI)

    async def test_external_media_is_never_fetched_or_stored(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "![art](https://evil.test/a.gif)"}}]})

        with self.assertRaises(GalleryGenerationError):
            await self.run_with(handler)
        self.assertEqual(len(calls), 1)

    async def test_unsupported_inline_data_is_not_stored_as_plain_base64(self):
        with self.assertRaises(GalleryGenerationError):
            await self.run_with(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "data:image/svg+xml;base64,PHN2Zz4="}}]}))

    async def test_schema_valid_eight_thousand_character_prompt_is_accepted(self):
        self.request.prompt = "海" * 8000
        result = await self.run_with(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "完成"}}]}))
        self.assertEqual(result["content"], "完成")

    async def test_plain_text_truncation_is_utf8_safe(self):
        result = await self.run_with(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "海" * MAX_TEXT_BYTES}}]}))
        self.assertEqual(result["kind"], "text")
        self.assertLessEqual(len(result["content"].encode()), MAX_TEXT_BYTES)
        self.assertTrue(result["content"].endswith("海"))

    async def test_redirect_error_and_upstream_secret_are_not_exposed_or_retried(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(307, headers={"location": "https://evil.test/admin-secret"}, text="upstream ordinary-key admin-secret")

        with self.assertRaises(GalleryGenerationError) as raised:
            await self.run_with(handler, follow_redirects=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual((raised.exception.code, raised.exception.summary['status']), ('gateway', 307))
        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("ordinary-key", str(raised.exception))

    async def test_oversized_stream_fails_and_response_is_closed(self):
        stream = Stream([b"x" * 65536] * (MAX_RESPONSE_BYTES // 65536 + 4))
        with self.assertRaises(GalleryGenerationError):
            await self.run_with(lambda request: httpx.Response(200, stream=stream))
        self.assertTrue(stream.closed)
        self.assertLess(stream.consumed, len(stream.chunks))

    async def test_compressed_response_is_rejected_without_decompression(self):
        stream = Stream([b"not even gzip"])
        with self.assertRaises(GalleryGenerationError):
            await self.run_with(lambda request: httpx.Response(200, stream=stream, headers={"content-encoding": "gzip"}))
        self.assertEqual(stream.consumed, 0)
        self.assertTrue(stream.closed)

    async def test_timeout_has_safe_error_and_no_retry(self):
        calls = []

        def handler(request):
            calls.append(request)
            raise httpx.ReadTimeout("ordinary-key admin-secret", request=request)

        with self.assertRaises(GalleryGenerationError) as raised:
            await self.run_with(handler)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("secret", str(raised.exception))

    async def test_malformed_payload_cannot_fall_back_to_unsanitized_html(self):
        for payload in ({"choices": []}, {"choices": [{"message": {"content": {"html": "<script>bad</script>"}}}]}, {"choices": [{"message": {"content": "<div>" + "x" * MAX_HTML_BYTES + "</div>"}}]}):
            with self.subTest(payload_type=type(payload)):
                with self.assertRaises(GalleryGenerationError):
                    await self.run_with(lambda request: httpx.Response(200, json=payload))


class ThoughtPartTests(unittest.TestCase):
    def test_benchmark_answers_ignore_thought_parts_in_both_formats(self):
        chat = {"choices": [{"message": {"content": [
            {"type": "text", "text": "Let me compute 17 × 23 first", "thought": True}, {"type": "output_text", "text": "391"}]}}]}
        self.assertEqual(extract_content(chat, "chat"), ("391", [], 0))
        responses = {"output": [{"type": "reasoning", "summary": []}, {"type": "message", "content": [
            {"type": "output_text", "text": "thinking it through", "thought": True}, {"type": "output_text", "text": "391"}]}]}
        self.assertEqual(extract_content(responses, "responses"), ("391", [], 0))
        # A thought without text is reasoning, not a malformed response; a real answer part without text still is.
        bare = {"choices": [{"message": {"content": [{"type": "text", "thought": True}, {"type": "text", "text": "391"}]}}]}
        self.assertEqual(extract_content(bare, "chat"), ("391", [], 0))
        with self.assertRaises(ValueError):
            extract_content({"choices": [{"message": {"content": [{"type": "text"}]}}]}, "chat")


class MockUpstreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_fenced_fixture_artwork_is_unwrapped_in_both_formats(self):
        # The container fixture answers gallery prompts like models that ignore "no Markdown".
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstreamHandler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        try:
            config = SimpleNamespace(sub2api_url=f"http://127.0.0.1:{server.server_address[1]}")
            for api_format in ("chat", "responses"):
                with self.subTest(api_format=api_format):
                    request = SimpleNamespace(model="fixture-model", api_format=api_format, api_key="fixture-model-key", prompt="画廊验证：用 SVG 画湖畔。")
                    # Loopback must not be routed through a developer's environment proxy.
                    async with httpx.AsyncClient(trust_env=False) as client:
                        result = await generate_artwork(config, request, client)
                    self.assertEqual((result["kind"], result["title"]), ("html", "湖畔"))
                    self.assertIn('<rect width="60" height="40" fill="#1b766e">', result["content"])
                    for forbidden in ("<script", "alert", "好的", "<?xml", "```"):
                        self.assertNotIn(forbidden, result["content"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
