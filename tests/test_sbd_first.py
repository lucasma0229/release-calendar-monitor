import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import monitor_calendars as monitor

SBD = "https://sneakerbardetroit.com"
CAL = SBD + "/sneaker-release-dates/"
JORDAN = SBD + "/air-jordan-release-dates/"
HOME = SBD + "/"
ARTICLE = SBD + "/sza-vans-vansza-collection-release-date/"
SN = "https://sneakernews.com/2026/10/15/vans-sza-release-date/"


class SBDFirstTests(unittest.TestCase):
    def collect(self, fetch):
        output = io.StringIO()
        with patch.object(monitor, "http_get", side_effect=fetch), redirect_stdout(output):
            result = monitor.collect_candidates()
        return result, output.getvalue()

    def test_sources_and_existing_parsers_stay_sbd(self):
        html = {
            CAL: "<a href='/shoe/'>Air Jordan 4 Black HV0823-002</a>",
            JORDAN: "<main></main>",
            HOME: f"<a href='{ARTICLE}'>SBD</a><a href='{SN}'>SN</a>",
            ARTICLE: "<h1>SZA x Vans Authentic</h1><p>SKU: VN00115AWHT</p>",
        }
        calls = []
        def fetch(url):
            calls.append(url)
            return html[url]
        (items, ok, failed, blocked), logs = self.collect(fetch)
        self.assertEqual(calls, [CAL, JORDAN, HOME, ARTICLE])
        self.assertEqual({v.style_code for v in items}, {"HV0823-002", "VN00115AWHT"})
        self.assertEqual((ok, failed, blocked), (3, 0, False))
        self.assertIn("Air Jordan Release Dates status=zero", logs)

    def test_total_failure_stops_before_writes_or_notifications(self):
        with patch.object(monitor, "http_get", side_effect=OSError("offline")), \
                patch.object(monitor, "load_state", return_value={}), \
                patch.object(monitor, "save_state") as save, \
                patch.object(monitor, "send_telegram") as send, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(monitor.run(), 1)
        save.assert_not_called()
        send.assert_not_called()
        self.assertEqual(out.getvalue().count("status=failed"), 3)

    def test_zero_candidates_on_success_is_not_failure(self):
        with patch.object(monitor, "http_get", return_value="<main></main>"), \
                patch.object(monitor, "load_state", return_value={}), \
                patch.object(monitor, "save_state") as save, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(monitor.run(), 0)
        save.assert_not_called()
        self.assertIn("No candidates from 3 successful source(s); 0 failed", out.getvalue())

    def test_explicit_challenge_stops_remaining_source_calls(self):
        calls = []
        def fetch(url):
            calls.append(url)
            raise monitor.SourceChallenge("HTTP 403 edge challenge")
        (items, ok, failed, blocked), logs = self.collect(fetch)
        self.assertEqual(calls, [CAL])
        self.assertEqual((items, ok, failed, blocked), ([], 0, 1, True))
        self.assertEqual(logs.count("status=skipped"), 2)

    def test_redirect_to_sn_is_not_requested(self):
        r = Mock(is_redirect=True)
        r.headers = {"Location": SN}
        with patch.object(monitor.requests, "get", return_value=r) as request:
            with self.assertRaisesRegex(ValueError, "outside_sbd_allowlist"):
                monitor.http_get(CAL)
        request.assert_called_once_with(CAL, headers={"User-Agent": monitor.UA},
                                        timeout=monitor.REQUEST_TIMEOUT, allow_redirects=False)

    def test_article_failures_are_not_clean_zero(self):
        def fetch(url):
            if url == HOME:
                return f"<a href='{ARTICLE}'>SBD</a>"
            if url == ARTICLE:
                raise OSError("unreachable article")
            return "<main></main>"
        (items, ok, failed, blocked), logs = self.collect(fetch)
        self.assertEqual((items, ok, failed, blocked), ([], 2, 1, False))
        self.assertIn("Latest status=failed", logs)

    def test_cf_challenge_not_parsed_as_html(self):
        r = SimpleNamespace(status_code=403, headers={"CF-Mitigated": "challenge"})
        with patch.object(monitor.requests, "get", return_value=r) as request:
            with self.assertRaises(monitor.SourceChallenge):
                monitor.http_get(CAL)
        self.assertEqual(request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
