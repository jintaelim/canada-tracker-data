"""수집 실패가 이전 데이터를 지우지 않는지 확인한다. 네트워크는 쓰지 않는다.

로컬에서 실패 경로만 재현:
  python -m unittest test_collect.py
"""
import datetime as dt
import io
import json
import subprocess
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import collect

ROOT = Path(__file__).parent
PUBLISHED_AT = "2026-11-27T22:28:19Z"
PTIME_LAST_SUCCESS = "2026-11-20T00:00:00Z"
NEWS_AT = "2026-12-01T12:00:00Z"


def previous_data():
    return {
        "schemaVersion": 1,
        "generatedAt": PUBLISHED_AT,
        "fetchStatus": {
            "ircc_ptime": {
                "ok": False,
                "attemptedAt": PUBLISHED_AT,
                "lastSuccessAt": PTIME_LAST_SUCCESS,
                "keptPrevious": True,
                "error": "TimeoutError: old",
            }
        },
        "sources": {
            "ircc_ptime": {"label": "IRCC 처리기간", "url": "https://example.com/ptime", "updated": "November 25, 2026"},
            "ircc_flpt": {"label": "IRCC 예상 처리기간", "url": "https://example.com/flpt", "updated": "November 17, 2026"},
            "esdc_lmia": {"label": "ESDC LMIA 처리기간", "url": "https://example.com/lmia", "updated": "October 2026"},
            "ircc_ee": {"label": "IRCC Express Entry 초청 회차", "url": "https://example.com/ee", "updated": "November 26, 2026"},
            "ircc_ptime_country": {"label": "IRCC 국가별 처리기간", "url": "https://example.com/country", "updated": "November 25, 2026"},
            "irb_rpd": {"label": "IRB 난민 심사 통계", "url": "https://example.com/irb", "updated": "January to September 2026"},
        },
        "programs": {
            "pr_card": {"text": "50 days", "days": 50, "source": "ircc_ptime"},
            "ee_cec": {"text": "6 months", "days": 183, "source": "ircc_flpt", "flptKey": "cec"},
            "lmia_high_wage": {"text": "10 business days", "days": 14, "businessDays": 10, "source": "esdc_lmia"},
        },
        "waitByMonth": {"cec": {"2026-11": {"text": "5 months", "monthsLeft": 5, "ahead": 100}}},
        "lmia": {"unit": "business_days", "period": "October 2026", "streams": {"high_wage": 10}},
        "expressEntry": {"rounds": [{"date": "2026-11-26", "name": "General", "size": 1000, "crs": 500}]},
        "refugee": {"rpd": {"2026": {"period": "January to September 2026"}}},
        "byCountry": {"visitor_outland": {"KR": 20}},
        "countries": {"KR": "South Korea"},
    }


def previous_news():
    return {
        "schemaVersion": 1,
        "generatedAt": NEWS_AT,
        "items": [{
            "source": "IRCC", "type": "news releases", "date": "2026-11-20",
            "title": "Old notice", "summary": "Kept", "url": "https://example.com/old",
        }],
        "fetchStatus": {
            "ok": True, "attemptedAt": NEWS_AT, "lastSuccessAt": NEWS_AT, "keptPrevious": False,
        },
    }


def history():
    return {"schemaVersion": 1, "series": {
        "pr_card": [["2026-11-25", 50]],
        "wp_outland__KR": [["2026-11-25", 30]],
    }}


def news_atom():
    day = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    return f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Fresh notice</title>
    <updated>{day}T15:00:00Z</updated>
    <category term="news releases"/>
    <link href="https://example.com/new"/>
    <summary>Hello from IRCC</summary>
  </entry>
</feed>
"""


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


class Response:
    def __init__(self, text):
        self._body = text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._body


class CollectFailureTest(unittest.TestCase):
    def setUp(self):
        self._local = collect.LOCAL_DIR

    def tearDown(self):
        collect.LOCAL_DIR = self._local

    def _run(self, out, src):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = collect.main([str(out), "--from-dir", str(src)])
        return code, buf.getvalue()

    def _seed(self, src, *, ptime=None, news_xml=None, previous=True):
        src.mkdir(parents=True, exist_ok=True)
        if previous:
            write_json(src / "previous-data.json", previous_data())
            write_json(src / "previous-news.json", previous_news())
            write_json(src / "history.json", history())
        if ptime is not None:
            write_json(src / "nc.json", ptime)
        if news_xml is not None:
            (src / "news-ircc.xml").write_text(news_xml, encoding="utf-8")

    def test_cli_dry_run_keeps_previous_when_sources_missing(self):
        with self._tmp() as (out, src):
            self._seed(src)
            proc = subprocess.run(
                [sys.executable, str(ROOT / "collect.py"), str(out), "--from-dir", str(src)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn("Traceback", proc.stdout)
            self.assertIn("이전 데이터를 유지합니다", proc.stdout)
            self.assertIn("::warning::", proc.stdout)
            self.assertIn("새 기록 0", proc.stdout)
            data = json.loads((out / "v1" / "data.json").read_text(encoding="utf-8"))
            news = json.loads((out / "v1" / "news.json").read_text(encoding="utf-8"))
            saved = json.loads((out / "v1" / "history.json").read_text(encoding="utf-8"))
            self._assert_kept(data, news, saved)
            rules = (out / "v1" / "deadline-rules.json").read_text(encoding="utf-8")
            self.assertEqual(rules, (ROOT / "deadline-rules.json").read_text(encoding="utf-8"))

    def test_timeout_keeps_previous_and_still_updates_news(self):
        tried = []

        def fake(req, timeout=None):
            self.assertEqual(timeout, collect.FETCH_TIMEOUT)
            url = req.full_url
            base = url.split("?", 1)[0]
            tried.append(base)
            if base == collect.DATA_URL:
                self.assertIn("?cb=", url)
                return Response(json.dumps(previous_data()))
            if base == collect.NEWS_URL:
                return Response(json.dumps(previous_news()))
            if base == collect.HISTORY_URL:
                return Response(json.dumps(history()))
            if "api.io.canada.ca" in url:
                return Response(news_atom())
            if "canada.ca" in base or "irb-cisr.gc.ca" in base:
                raise TimeoutError("The read operation timed out")
            raise AssertionError(url)

        with self._tmp() as (out, _src), mock.patch.object(collect.urllib.request, "urlopen", fake), \
                mock.patch.object(collect.time, "sleep") as sleep:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = collect.main([str(out)])
            text = buf.getvalue()
            self.assertEqual(code, 0, text)
            self.assertNotIn("Traceback", text)
            self.assertIn("TimeoutError: The read operation timed out", text)
            self.assertIn("이전 데이터를 유지합니다", text)
            self.assertEqual(tried.count(collect.IRCC_PTIME), collect.FETCH_ATTEMPTS)
            self.assertEqual(tried.count(collect.IRCC_FLPT), collect.FETCH_ATTEMPTS)
            self.assertEqual(tried.count(collect.ESDC_LMIA), collect.FETCH_ATTEMPTS)
            self.assertEqual(tried.count(collect.IRCC_EE), collect.FETCH_ATTEMPTS)
            self.assertEqual(tried.count(collect.IRCC_PTIME_COUNTRY), collect.FETCH_ATTEMPTS)
            self.assertNotIn(collect.IRCC_COUNTRY_NAMES, tried)
            self.assertEqual(tried.count(collect.DATA_URL), 1)
            retried = [url for url in tried if tried.count(url) == collect.FETCH_ATTEMPTS]
            self.assertEqual(sleep.call_count, len(set(retried)))
            self.assertTrue(all(call.args == (collect.FETCH_BACKOFF,) for call in sleep.call_args_list))
            data = json.loads((out / "v1" / "data.json").read_text(encoding="utf-8"))
            news = json.loads((out / "v1" / "news.json").read_text(encoding="utf-8"))
            saved = json.loads((out / "v1" / "history.json").read_text(encoding="utf-8"))
            self._assert_kept(data, news, saved, news_refreshed=True)
            self.assertTrue(data["fetchStatus"]["news"]["ok"])
            self.assertTrue(news["fetchStatus"]["ok"])
            self.assertEqual(news["items"][0]["title"], "Fresh notice")

    def test_fresh_ptime_replaces_only_that_source(self):
        with self._tmp() as (out, src):
            self._seed(src, ptime={
                "default-update": {"lastupdated": "December 2, 2026"},
                "pr_card": {"existing_pr": "40 days", "new_pr": "33 days"},
            }, news_xml=news_atom())
            code, text = self._run(out, src)
            self.assertEqual(code, 0, text)
            data = json.loads((out / "v1" / "data.json").read_text(encoding="utf-8"))
            saved = json.loads((out / "v1" / "history.json").read_text(encoding="utf-8"))
            news = json.loads((out / "v1" / "news.json").read_text(encoding="utf-8"))
            self.assertEqual(data["programs"]["pr_card"]["days"], 40)
            self.assertEqual(data["sources"]["ircc_ptime"]["updated"], "December 2, 2026")
            self.assertFalse(data["sources"]["ircc_ptime"]["stale"])
            self.assertEqual(data["fetchStatus"]["ircc_ptime"]["lastSuccessAt"], data["fetchStatus"]["ircc_ptime"]["attemptedAt"])
            self.assertFalse(data["fetchStatus"]["ircc_ptime"]["keptPrevious"])
            self.assertEqual(data["programs"]["ee_cec"]["days"], 183)
            self.assertTrue(data["sources"]["ircc_flpt"]["stale"])
            self.assertEqual(data["waitByMonth"]["cec"]["2026-11"]["ahead"], 100)
            self.assertEqual(data["programs"]["lmia_high_wage"]["businessDays"], 10)
            self.assertEqual(saved["series"]["pr_card"], [["2026-11-25", 50], ["2026-12-02", 40]])
            self.assertEqual(saved["series"]["wp_outland__KR"], [["2026-11-25", 30]])
            self.assertEqual(news["items"][0]["title"], "Fresh notice")
            self.assertTrue(news["fetchStatus"]["ok"])

    def test_format_change_keeps_previous_ptime(self):
        with self._tmp() as (out, src):
            self._seed(src, ptime={})
            code, text = self._run(out, src)
            self.assertEqual(code, 0, text)
            self.assertIn("KeyError", text)
            data = json.loads((out / "v1" / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(data["programs"]["pr_card"]["days"], 50)
            self.assertTrue(data["fetchStatus"]["ircc_ptime"]["keptPrevious"])
            self.assertIn("KeyError", data["fetchStatus"]["ircc_ptime"]["error"])

    def test_news_without_prior_status_keeps_its_generated_at(self):
        with self._tmp() as (out, src):
            self._seed(src)
            news = previous_news()
            del news["fetchStatus"]
            write_json(src / "previous-news.json", news)
            code, text = self._run(out, src)
            self.assertEqual(code, 0, text)
            saved = json.loads((out / "v1" / "news.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["generatedAt"], NEWS_AT)
            self.assertEqual(saved["items"][0]["title"], "Old notice")
            self.assertFalse(saved["fetchStatus"]["ok"])
            self.assertTrue(saved["fetchStatus"]["keptPrevious"])
            self.assertEqual(saved["fetchStatus"]["lastSuccessAt"], NEWS_AT)

    def test_no_previous_and_no_fetch_writes_nothing(self):
        with self._tmp() as (out, src):
            code, text = self._run(out, src)
            self.assertEqual(code, 1, text)
            self.assertIn("파일을 쓰지 않습니다", text)
            self.assertIn("::error::", text)
            self.assertFalse((out / "v1" / "data.json").exists())
            self.assertFalse((out / "v1" / "news.json").exists())

    def test_baseline_timeout_writes_nothing(self):
        def fake(req, timeout=None):
            raise TimeoutError("The read operation timed out")

        with self._tmp() as (out, _src), mock.patch.object(collect.urllib.request, "urlopen", fake), \
                mock.patch.object(collect.time, "sleep") as sleep:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = collect.main([str(out)])
            self.assertEqual(code, 1, buf.getvalue())
            self.assertIn("파일을 쓰지 않습니다", buf.getvalue())
            self.assertFalse((out / "v1" / "data.json").exists())
            self.assertEqual(sleep.call_count, collect.FETCH_ATTEMPTS - 1)

    def test_fetch_retries_timeout_then_raises(self):
        calls = {"n": 0}

        def fake(req, timeout=None):
            calls["n"] += 1
            self.assertEqual(timeout, collect.FETCH_TIMEOUT)
            raise TimeoutError("The read operation timed out")

        collect.LOCAL_DIR = None
        with mock.patch.object(collect.urllib.request, "urlopen", fake), mock.patch.object(collect.time, "sleep") as sleep, \
                redirect_stdout(io.StringIO()):
            with self.assertRaises(TimeoutError):
                collect.fetch("https://www.canada.ca/content/dam/ircc/documents/json/data-ptime-non-country-en.json")
        self.assertEqual(calls["n"], collect.FETCH_ATTEMPTS)
        sleep.assert_called_once_with(collect.FETCH_BACKOFF)

    def test_fetch_does_not_retry_client_errors(self):
        calls = {"n": 0}

        def fake(req, timeout=None):
            calls["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 404, "missing", hdrs=None, fp=None)

        collect.LOCAL_DIR = None
        with mock.patch.object(collect.urllib.request, "urlopen", fake), mock.patch.object(collect.time, "sleep") as sleep:
            with self.assertRaises(urllib.error.HTTPError):
                collect.fetch("https://www.canada.ca/missing.json")
        self.assertEqual(calls["n"], 1)
        sleep.assert_not_called()

    def test_fetch_succeeds_on_second_attempt(self):
        calls = {"n": 0}

        def fake(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("timed out")
            return Response('{"ok": true}')

        collect.LOCAL_DIR = None
        with mock.patch.object(collect.urllib.request, "urlopen", fake), mock.patch.object(collect.time, "sleep"), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(collect.fetch("https://example.com/data.json"), '{"ok": true}')
        self.assertEqual(calls["n"], 2)

    def _assert_kept(self, data, news, saved, news_refreshed=False):
        self.assertEqual(data["schemaVersion"], 1)
        self.assertEqual(data["programs"]["pr_card"]["days"], 50)
        self.assertEqual(data["programs"]["ee_cec"]["days"], 183)
        self.assertEqual(data["programs"]["lmia_high_wage"]["businessDays"], 10)
        self.assertEqual(data["waitByMonth"]["cec"]["2026-11"]["monthsLeft"], 5)
        self.assertEqual(data["lmia"]["streams"]["high_wage"], 10)
        self.assertEqual(data["expressEntry"]["rounds"][0]["crs"], 500)
        self.assertEqual(data["refugee"]["rpd"]["2026"]["period"], "January to September 2026")
        self.assertEqual(data["byCountry"]["visitor_outland"]["KR"], 20)
        self.assertEqual(data["countries"]["KR"], "South Korea")
        self.assertEqual(data["sources"]["ircc_ptime"]["updated"], "November 25, 2026")
        self.assertTrue(data["sources"]["ircc_ptime"]["stale"])
        self.assertEqual(data["sources"]["ircc_ptime"]["fetchedAt"], PTIME_LAST_SUCCESS)
        status = data["fetchStatus"]["ircc_ptime"]
        self.assertFalse(status["ok"])
        self.assertTrue(status["keptPrevious"])
        self.assertEqual(status["lastSuccessAt"], PTIME_LAST_SUCCESS)
        self.assertNotEqual(status["attemptedAt"], status["lastSuccessAt"])
        self.assertTrue(data["sources"]["ircc_flpt"]["stale"])
        self.assertEqual(data["fetchStatus"]["ircc_flpt"]["lastSuccessAt"], PUBLISHED_AT)
        self.assertEqual(saved["series"], history()["series"])
        if news_refreshed:
            return
        self.assertEqual(news["generatedAt"], NEWS_AT)
        self.assertEqual(news["items"][0]["title"], "Old notice")
        self.assertFalse(news["fetchStatus"]["ok"])
        self.assertTrue(news["fetchStatus"]["keptPrevious"])
        self.assertEqual(news["fetchStatus"]["lastSuccessAt"], NEWS_AT)
        self.assertFalse(data["fetchStatus"]["news"]["ok"])

    def _tmp(self):
        return _Tmp(self)


class _Tmp:
    def __init__(self, test):
        self.test = test

    def __enter__(self):
        import tempfile
        self._out = tempfile.TemporaryDirectory()
        self._src = tempfile.TemporaryDirectory()
        return Path(self._out.name), Path(self._src.name)

    def __exit__(self, *args):
        self._out.cleanup()
        self._src.cleanup()


if __name__ == "__main__":
    unittest.main()
