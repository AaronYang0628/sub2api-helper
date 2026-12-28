import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from helper import model_latency
from helper.model_latency import ModelLatency, summarize
from helper.upstream import UpstreamError

ZONE = "Asia/Shanghai"


def record(ident, when="2026-12-23T01:00:00Z", model="deepseek", first=1000, duration=4000, tokens=100):
    return {"id": ident, "created_at": when, "model": model, "first_token_ms": first, "duration_ms": duration,
            "output_tokens": tokens, "user": {"email": "private@example.test"}, "api_key": {"key": "sk-private"}}


class FakeUpstream:
    def __init__(self, records):
        self.records = records
        self.calls = []
        self.broken = None
        self.spent = lambda: None

    async def request(self, method, path, *, params=None):
        assert (method, path) == ("GET", "/api/v1/admin/usage")
        self.calls.append(params)
        self.spent()
        page, size = params["page"], params["page_size"]
        payload = {"items": self.records[(page - 1) * size:page * size], "total": len(self.records),
                   "page": page, "page_size": size}
        return self.broken(payload) if self.broken else payload


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class ModelLatencyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.binding = ("https://site.example.test", 0)
        self.zone = ZONE
        self.moment = datetime(2026, 12, 23, 12, 30, tzinfo=ZoneInfo(ZONE))
        self.clock = Clock()

    def limits(self, **values):
        for name, value in values.items():
            patcher = mock.patch.object(model_latency, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def service(self, records):
        upstream = FakeUpstream(records)
        latency = ModelLatency(upstream, lambda: self.binding, lambda: self.zone,
                               clock=lambda zone: self.moment.astimezone(zone), monotonic=self.clock)
        return latency, upstream

    def today(self, latency):
        return latency.today(self.binding)

    async def test_hours_follow_the_site_timezone_and_missing_values_are_not_zero(self):
        latency, upstream = self.service([
            record(1, "2026-12-23T01:05:00Z", first=1000),
            record(2, "2026-12-23T01:06:00.123456789Z", first=None, duration=8000),
            record(3, "2026-12-23T04:00:00Z", first=3000),
            record(4, "2026-12-23T04:00:00Z", model="glm", first=None, duration=None, tokens=0),
        ])
        data = await self.today(latency)
        self.assertEqual({key: upstream.calls[0][key] for key in ("start_date", "end_date", "timezone")},
                         {"start_date": "2026-12-23", "end_date": "2026-12-23", "timezone": ZONE})
        self.assertEqual([m["model"] for m in data["models"]], ["deepseek", "glm"])
        deepseek, glm = data["models"]
        self.assertEqual(len(deepseek["hours"]), 13)
        self.assertEqual((deepseek["hours"][9]["label"], deepseek["hours"][9]["until"]), ("09:00", "10:00"))
        self.assertEqual(deepseek["hours"][9]["first_token"], {"count": 1, "p50": 1000, "p95": 1000})
        self.assertEqual(deepseek["hours"][9]["duration"], {"count": 2, "p50": 4000, "p95": 8000})
        self.assertEqual(deepseek["hours"][12]["first_token"]["p50"], 3000)
        self.assertEqual(deepseek["hours"][10]["requests"], 0)
        self.assertEqual(deepseek["hours"][10]["first_token"], {"count": 0, "p50": None, "p95": None})
        self.assertEqual(glm["first_token"], {"count": 0, "p50": None, "p95": None})
        self.assertIsNone(glm["tokens_per_second"])
        self.assertNotIn("private", repr(data))

    async def test_rejections_without_a_forward_result_cannot_lower_latency(self):
        missing = {'request_type': 'cyber', 'first_token_ms': None, 'duration_ms': 0, 'output_tokens': 0}
        latency, _ = self.service([
            record(1), record(2) | missing, record(3, model='untimed') | missing,
            record(4, model='fast', first=None, duration=0),
            record(5, model='timed', first=None, duration=300) | {'request_type': 'cyber'},
            record(6, model='immediate', first=0, duration=0) | {'request_type': 'cyber'},
        ])
        report = await self.today(latency)
        self.assertEqual(report['records'], 6)
        models = {row['model']: row for row in report['models']}
        for row in (models['deepseek'], models['deepseek']['hours'][9]):
            self.assertEqual(row['requests'], 2)
            self.assertEqual(row['duration'], {'count': 1, 'p50': 4000, 'p95': 4000})
        self.assertEqual(models['untimed']['duration']['count'], 0)
        self.assertEqual(models['fast']['duration']['p50'], 0)
        self.assertEqual(models['timed']['duration']['p50'], 300)
        self.assertEqual(models['immediate']['duration']['p50'], 0)
        self.assertIsNone(latency.catalog_snapshot({'untimed'}))

    async def test_explicit_lower_bound_is_not_a_complete_usage_scan(self):
        latency, upstream = self.service([record(1)])
        upstream.broken = lambda payload: {**payload, 'total_is_lower_bound': True}
        with self.assertRaises(UpstreamError):
            await self.today(latency)
        self.assertTrue(upstream.calls[0]['exact_total'])
        self.assertIsNone(latency.catalog_snapshot({'deepseek'}))
        upstream.broken = lambda payload: {**payload, 'total_is_lower_bound': False}
        self.assertTrue((await self.today(latency))['complete'])

    def test_percentiles_are_observed_values_over_the_whole_day(self):
        rows = [(0, "m", value * 100, value * 1000, 10) for value in range(1, 21)]
        model = summarize(rows, [{"label": "00:00", "until": "01:00"}])[0][0]
        self.assertEqual(model["first_token"], {"count": 20, "p50": 1000, "p95": 1900})
        self.assertEqual(model["tokens_per_second"], round(1000 * 200 / 210000, 1))

    async def test_only_the_busiest_models_are_listed(self):
        self.limits(MAX_MODELS=2)
        latency, _ = self.service([record(1, model="a"), record(2, model="b"), record(3, model="c"), record(4, model="c")])
        data = await self.today(latency)
        self.assertEqual(([m["model"] for m in data["models"]], data["hidden_models"]), (["c", "a"], 1))

    async def test_a_repeated_local_hour_stays_two_hours(self):
        self.zone = "America/New_York"
        self.moment = datetime(2026, 11, 1, 23, 15, tzinfo=ZoneInfo(self.zone))
        latency, _ = self.service([record(1, "2026-11-01T01:30:00-04:00", first=1000),
                                   record(2, "2026-11-01T01:30:00-05:00", first=3000)])
        hours = (await self.today(latency))["models"][0]["hours"]
        self.assertEqual(len(hours), 25)
        self.assertEqual([h["label"] for h in hours[1:3]], ["01:00 (UTC-04)", "01:00 (UTC-05)"])
        self.assertEqual([h["first_token"]["p50"] for h in hours[1:3]], [1000, 3000])

    async def test_cache_then_read_the_day_again(self):
        self.limits(PAGE_SIZE=2)
        records = [record(i) for i in range(1, 8)]
        latency, upstream = self.service(records)
        self.assertEqual((await self.today(latency))["records"], 7)
        upstream.calls.clear()
        # Removals balanced by additions, and a late row in front: only a fresh read gets all three.
        del records[:3]
        records.extend(record(i) for i in range(8, 11))
        records.insert(0, record(11, "2026-12-23T00:00:00Z"))
        self.assertEqual((await self.today(latency))["records"], 7)
        self.assertEqual(upstream.calls, [])
        self.clock.now += model_latency.FRESH_FOR
        self.assertEqual((await self.today(latency))["records"], 8)
        self.assertEqual([call["page"] for call in upstream.calls], [1, 2, 3, 4])

    async def test_catalog_projection_is_exact_narrow_and_does_not_wait_for_a_read(self):
        self.limits(MAX_MODELS=4)
        latency, upstream = self.service([
            record(1, model="z"), record(2, model="z"), record(3, model="a", first=0, duration=None),
            record(4, model="b", first=None, duration=100), record(5, model="c", first=None, duration=None),
            record(6, model="omitted"),
        ])
        names = {"a", "b", "c", "Z", "provider/z", "omitted"}
        self.assertIsNone(latency.catalog_snapshot(names))
        self.assertEqual(upstream.calls, [])
        admin = await self.today(latency)
        async with latency.lock:
            self.assertIsNone(latency.catalog_snapshot(set()))
            self.assertIsNone(latency.catalog_snapshot({"Z", "c", "omitted"}))
            public = latency.catalog_snapshot(names)
        self.assertEqual(set(public), {"date", "timezone", "updated_at", "expires_at", "models"})
        self.assertEqual(public['expires_at'], '2026-12-23T16:00:00+00:00')
        self.assertEqual([public[key] for key in ("date", "timezone", "updated_at")],
                         ["2026-12-23", ZONE, admin["updated_at"]])
        missing = {"p50": None, "p95": None}
        empty = [{"label": f"{h:02}:00", "first_token": missing, "duration": missing} for h in range(13)]
        a, b = empty.copy(), empty.copy()
        a[9] = {**a[9], "first_token": {"p50": 0, "p95": 0}}
        b[9] = {**b[9], "duration": {"p50": 100, "p95": 100}}
        self.assertEqual(public["models"], [{"model": "a", "hours": a}, {"model": "b", "hours": b}])
        public["models"][0]["hours"][9]["first_token"]["p50"] = 7
        self.assertEqual(latency.catalog_snapshot({"a"})["models"][0]["hours"], a)
        self.assertEqual([m["model"] for m in latency.catalog_snapshot({"a", "z"})["models"]], ["a", "z"])
        self.assertEqual(len(upstream.calls), 1)

    async def test_catalog_keeps_only_a_complete_read_until_site_generation_zone_or_day_changes(self):
        self.limits(PAGE_SIZE=1, READ_BUDGET=0)
        latency, upstream = self.service([record(1), record(2)])
        snapshot = lambda: latency.catalog_snapshot({"deepseek"})
        self.assertFalse((await self.today(latency))["complete"])
        self.assertIsNone(snapshot())
        await self.today(latency)
        first = snapshot()
        self.assertIsNotNone(first)
        self.clock.now += model_latency.FRESH_FOR
        upstream.records[0]["first_token_ms"] = 20
        self.assertFalse((await self.today(latency))["complete"])
        self.assertEqual(snapshot(), first)
        upstream.broken = lambda _: {}
        with self.assertRaises(UpstreamError):
            await self.today(latency)
        self.assertEqual(snapshot(), first)
        upstream.broken = None
        await self.today(latency)
        await self.today(latency)
        self.assertEqual(snapshot()["models"][0]["hours"][9]["first_token"]["p50"], 20)
        original = self.binding
        for self.binding in ((original[0], 1), ("https://another.example.test", 0)):
            self.assertIsNone(snapshot())
        self.binding = original
        self.zone = "UTC"
        self.assertIsNone(snapshot())
        self.zone = ZONE
        self.moment += timedelta(days=1)
        self.assertIsNone(snapshot())
        self.assertEqual(len(upstream.calls), 6)

    async def test_records_written_while_reading_wait_for_the_next_refresh(self):
        for existing in (0, 999, 1000, 1200):
            latency, upstream = self.service([record(i) for i in range(1, existing + 1)])

            def late_row(payload, upstream=upstream):
                # Counted before the insert, selected after it.
                page, size = payload["page"], payload["page_size"]
                total = payload["total"]
                upstream.records.append(record(100_000 + len(upstream.records)))
                return {**payload, "total": total, "items": upstream.records[(page - 1) * size:page * size]}
            upstream.broken = late_row
            data = await self.today(latency)
            self.assertTrue(data["complete"], existing)
            self.assertEqual(data["records"], existing, existing)

    async def test_a_long_read_continues_in_later_requests_without_repeating_pages(self):
        self.limits(PAGE_SIZE=2, READ_BUDGET=10)
        latency, upstream = self.service([record(i) for i in range(1, 8)])

        def slow():
            self.clock.now += 6
        upstream.spent = slow
        self.assertEqual(await self.today(latency), {"complete": False, "read": 4, "total": 7})
        self.assertEqual((await self.today(latency))["records"], 7)
        self.assertEqual([call["page"] for call in upstream.calls], [1, 2, 3, 4])

    async def test_an_abandoned_read_starts_over(self):
        self.limits(PAGE_SIZE=2, READ_BUDGET=0)
        latency, upstream = self.service([record(i) for i in range(1, 6)])
        await self.today(latency)
        self.clock.now += model_latency.FRESH_FOR
        upstream.calls.clear()
        await self.today(latency)
        self.assertEqual(upstream.calls[0]["page"], 1)

    async def test_removal_while_reading_restarts_once(self):
        self.limits(PAGE_SIZE=2, READ_BUDGET=0)
        records = [record(i) for i in range(1, 8)]
        latency, _ = self.service(records)
        await self.today(latency)
        del records[:3]
        for _ in range(5):
            data = await self.today(latency)
            if data["complete"]:
                break
        self.assertEqual(data["records"], 4)
        self.clock.now += model_latency.FRESH_FOR
        await self.today(latency)
        del records[:1]
        await self.today(latency)
        del records[:1]
        with self.assertRaisesRegex(UpstreamError, "清理"):
            for _ in range(5):
                await self.today(latency)

    async def test_a_count_that_rose_then_fell_restarts_the_read(self):
        self.limits(PAGE_SIZE=2, READ_BUDGET=0)
        records = [record(i, model=f"batch-{(i + 1) // 2}") for i in range(1, 7)]
        latency, _ = self.service(records)
        await self.today(latency)
        records.extend(record(i, model="batch-4") for i in (7, 8))
        await self.today(latency)
        del records[:2]
        for _ in range(6):
            data = await self.today(latency)
            if data["complete"]:
                break
        self.assertEqual(sorted(m["model"] for m in data["models"]), ["batch-2", "batch-3", "batch-4"])

    async def test_one_late_row_between_pages_is_not_a_repeat(self):
        self.limits(PAGE_SIZE=2)
        records = [record(i) for i in (1, 2, 3)]
        latency, upstream = self.service(records)

        def late(payload):
            if payload["page"] == 1:
                upstream.records.insert(1, record(9))
                upstream.broken = None
            return payload
        upstream.broken = late
        self.assertEqual((await self.today(latency))["records"], 3)

    def test_half_hour_clock_changes_keep_their_offsets_and_stop_at_midnight(self):
        def buckets(name, day):
            zone = ZoneInfo(name)
            return model_latency._buckets(day, zone, datetime(day.year, day.month, day.day, 23, 59, tzinfo=zone))
        newfoundland = buckets("America/St_Johns", datetime(2026, 11, 1).date())
        self.assertEqual([b["label"] for b in newfoundland[1:3]], ["01:00 (UTC-02:30)", "01:00 (UTC-03:30)"])
        for day in (datetime(2026, 4, 5).date(), datetime(2026, 10, 4).date()):
            self.assertEqual(buckets("Australia/Lord_Howe", day)[-1]["until"], "00:00", day)

    async def test_a_new_day_drops_the_cache(self):
        latency, upstream = self.service([record(1)])
        self.assertEqual((await self.today(latency))["records"], 1)
        self.moment = datetime(2026, 12, 24, 0, 5, tzinfo=ZoneInfo(ZONE))
        upstream.records = []
        data = await self.today(latency)
        self.assertEqual((data["date"], data["records"], data["models"]), ("2026-12-24", 0, []))

    async def test_a_caller_from_before_a_rebind_gets_nothing(self):
        latency, upstream = self.service([record(1)])
        authorised = self.binding
        self.binding = ("https://site.example.test", 1)
        with self.assertRaises(HTTPException) as caught:
            await latency.today(authorised)
        self.assertEqual((caught.exception.status_code, upstream.calls), (409, []))

    async def test_rebinding_during_a_read_is_rejected_for_everyone_waiting(self):
        latency, upstream = self.service([record(1)])

        def rebind(payload):
            self.binding = ("https://other.example.test", 1)
            return payload
        upstream.broken = rebind
        authorised = self.binding
        results = await asyncio.gather(latency.today(authorised), latency.today(authorised), return_exceptions=True)
        self.assertEqual([error.status_code for error in results], [409, 409])
        self.assertEqual(len(upstream.calls), 1)

    async def test_midnight_during_the_summary_does_not_return_yesterday(self):
        latency, upstream = self.service([record(1)])
        real = model_latency.summarize

        def late(samples, buckets):
            self.moment = datetime(2026, 12, 24, 0, 1, tzinfo=ZoneInfo(ZONE))
            return real(samples, buckets)
        with mock.patch.object(model_latency, "summarize", late):
            self.assertEqual(await self.today(latency), {"complete": False, "read": 0, "total": 0})
        upstream.records = []
        self.assertEqual((await self.today(latency))["date"], "2026-12-24")

    async def test_bad_data_is_an_error_not_a_partial_chart(self):
        yesterday = "2026-12-22T01:00:00Z"
        for message, broken in [
            ("不完整", lambda p: {**p, "items": p["items"][:-1]}),
            ("不兼容", lambda p: {**p, "page_size": 100}),
            ("不兼容", lambda p: {**p, "page": 2}),
            ("不兼容", lambda p: {**p, "total": None}),
            ("不兼容", lambda p: {**p, "items": None}),
            ("字段不兼容", lambda p: {**p, "items": [{"id": 1}]}),
            ("字段不兼容", lambda p: {**p, "items": [record(1, when="yesterday")]}),
            ("字段不兼容", lambda p: {**p, "items": [record(1, first="fast")]}),
            ("今天以外", lambda p: {**p, "items": [record(1, when=yesterday)]}),
        ]:
            latency, upstream = self.service([record(1)])
            upstream.broken = broken
            with self.assertRaisesRegex(UpstreamError, message, msg=message):
                await self.today(latency)

    async def test_repeating_pages_and_oversized_days_are_rejected(self):
        self.limits(PAGE_SIZE=2)
        records = [record(i) for i in range(1, 7)]
        latency, upstream = self.service(records)
        upstream.broken = lambda payload: {**payload, "items": records[:2]}
        with self.assertRaisesRegex(UpstreamError, "重复"):
            await self.today(latency)
        latency, _ = self.service([record(1), record(1)])
        with self.assertRaisesRegex(UpstreamError, "重复"):
            await self.today(latency)
        self.limits(MAX_RECORDS=1)
        latency, _ = self.service([record(1), record(2)])
        with self.assertRaisesRegex(UpstreamError, "超过"):
            await self.today(latency)


if __name__ == "__main__":
    unittest.main()
