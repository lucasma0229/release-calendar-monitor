"""Offline regressions using minimal markup matching the inspected public SN cards."""
import unittest
from datetime import datetime, timedelta, timezone
from html import escape
from unittest.mock import patch

import monitor_calendars as monitor
from sn_release import (SNCard, article_url, change_kind, chosen_cards, discover_articles,
                        parse_sn, plan_reads, refresh_track, remember)

BASE = "https://sneakernews.com"
NB = BASE + "/2026/10/26/jjjjound-new-balance-990v3-tan-black-u9904d8/"
TEKKEN = BASE + "/2026/11/09/dotswoosh-tekken-nike-air-max-1-king/"
VANS = BASE + "/2026/10/15/vans-sza-release-date/"
AJ4 = BASE + "/2026/11/11/air-jordan-4-spotlight-hv0823-002-release-date/"
NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def card(name, sku, date, price, local=(("US", ""),)):
    labels = "".join(f"<div><span>{k}:</span><strong>{escape(v)}</strong></div>"
                     for k, v in zip(("SKU", "RELEASE DATE", "RETAIL PRICE"), (sku, date, price)))
    locations = "".join(f'<h4 class="cntry-title">{r} <span class="cntry-date">{d}</span></h4>'
                        for r, d in local)
    return f"""<div class="prod-below-cnt sn-prod-cnt">
    <h3>WHERE TO BUY</h3><div class="prod-cat-row"><div class="prod-row-header">
    <h2>{escape(name)}</h2><div class="prod-cat-subtitle">{labels}</div></div>
    <div class="prod-cat-body">{locations}</div></div></div>"""


def article(*cards, old_text=""):
    return ('<h1>Never miss a drop</h1><main id="main-content"><h1>New Balance headline</h1>'
            f'<div class="sneaker-post-content">{old_text}{"".join(cards)}</div>'
            '<aside>' + card("Unrelated sneaker", "UN123456", "Dec 31, 2026", "$900") + '</aside></main>')


class SneakerNewsTests(unittest.TestCase):
    def test_rollback_and_no_cross_card_fill(self):
        html = article(
            card("Tekken x Nike Air Max 1 Low Poly", "IW1290-001", "Unknown", "$160"),
            card("Tekken x Nike Air Max 1 King", "IW1296-900", "Dec 18, 2026", "$160",
                 (("US", "12/18/2026 Friday"),)),
            old_text="<p>Article published November 9, 2026</p>")
        self.assertEqual([(v.sku, v.release_date) for v in parse_sn(html, TEKKEN)],
                         [("IW1290-001", None), ("IW1296-900", "2026-12-18")])

    def test_vans_unhyphenated_variants(self):
        html = article(card("SZA x Vans Authentic", "VN00115AWHT", "Oct 22, 2026", "$110"),
                       card("SZA x Vans Knu Skool Mule", "VN00119WBA2", "Oct 22, 2026", "$115"))
        self.assertEqual([(v.sku, v.price) for v in parse_sn(html, VANS)],
                         [("VN00115AWHT", "$110"), ("VN00119WBA2", "$115")])

    def test_aj4_and_market_specific_dates(self):
        release = parse_sn(article(card("Air Jordan 4 Spotlight", "HV0823-002", "Jan 15, 2027", "$215")),
                           AJ4)[0]
        self.assertEqual((release.sku, release.release_date, release.price, release.region),
                         ("HV0823-002", "2027-01-15", "$215", "US"))
        mixed = parse_sn(article(card("Air Jordan 4", "HV0823-002", "Jan 15, 2027", "$215",
                                      (("US", "01/15/2027 Friday"), ("CN", "")))), AJ4)
        self.assertEqual([(v.region, v.release_date, v.price) for v in mixed],
                         [("US", "2027-01-15", None), ("CN", None, None)])

    def test_jjjjound_recheck_and_updates_only_once(self):
        def release(label, local):
            return parse_sn(article(card("JJJJound x New Balance 990v3", "U9904D8", label, "$220",
                                         (("US", local),)),
                                    old_text="<p>Originally planned for October 29th</p>"), NB)[0]
        old = release("Oct 29, 2026", "10/29/2026 Thursday")
        new = release("Dec 22, 2026", "12/22/2026 Tuesday")
        tracked = {}
        refresh_track(tracked, NB, [old], NOW - timedelta(days=45))
        self.assertEqual(plan_reads([], tracked, NOW, 12), [NB])  # not on the home page
        state = {"sn_tracked": tracked, "sn_versions": {old.key: remember(None, old, NOW)}}
        sent, messages = {}, []
        self.assertEqual(monitor.deliver_sn(state, [new], sent, NOW, 12, [messages.append]), 1)
        self.assertIn("2026-10-29 → 2026-12-22", messages[0])
        self.assertIn(NB, messages[0])
        self.assertEqual(monitor.deliver_sn(state, [new], sent, NOW, 12, [messages.append]), 0)
        self.assertEqual(len(messages), 1)

    def test_legacy_seed_and_partial_fields(self):
        v = SNCard(NB, "New Balance", "U9904D8", "US", "2026-12-22", "$220")
        missing = SNCard(NB, v.name, v.sku, v.region, None, None)
        self.assertEqual(change_kind(None, v, legacy_seen=True), "baseline")
        previous = remember(None, v, NOW)
        self.assertIsNone(change_kind(previous, missing))
        self.assertEqual(remember(previous, missing, NOW)["date"], "2026-12-22")

    def test_conflicting_candidates_are_not_sent(self):
        a = SNCard(NB, "New Balance", "U9904D8", "US", "2026-12-22", "$220")
        b = SNCard(NB, a.name, a.sku, a.region, "2026-10-29", "$220")
        self.assertEqual(chosen_cards([a,b]), ([], ["U9904D8|US"]))

    def test_source_discovery_and_review(self):
        snippet = f'<a href="{NB}?utm_source=test">SN</a><a href="{NB}#store">duplicate</a>'
        self.assertEqual(discover_articles(snippet, BASE), [NB])
        self.assertIsNone(article_url("https://sneakernews.com.example/2026/12/01/foo/"))
        self.assertIsNone(parse_sn("<h1>Access Denied</h1>", NB))
        row = parse_sn(article(old_text="<p>Old story: SKU: U9904D8</p>"), NB)[0]
        self.assertFalse(row.sku)
        self.assertEqual(row.name, "New Balance headline")

    def test_sbd_path_stays_legacy(self):
        sbd = "https://sneakerbardetroit.com/sza-vans-vansza-collection-release-date/"
        self.assertFalse(monitor.is_sn_source(sbd))
        self.assertTrue(monitor.is_sn_source(TEKKEN))
        row = monitor.parse_article("<h1>SZA x Vans Authentic</h1><p>SKU: VN00115AWHT</p><p>Price: $110</p>",
                                    sbd, "SBD | Latest")
        self.assertEqual((row.style_code, row.price), ("VN00115AWHT", "$110"))
        self.assertNotIn("Source:", monitor.format_push_message(row))

    def test_run_uses_sn_details_and_keeps_sbd_messages_unchanged(self):
        sbd_root = "https://sneakerbardetroit.com/"
        sbd_article = sbd_root + "sza-vans-vansza-collection-release-date/"
        endpoints = {
            sbd_root: f'<a href="{sbd_article}">SBD article</a>',
            sbd_article: "<h1>SZA x Vans Authentic</h1><p>SKU: VN00115AWHT</p><p>Price: $110</p>",
            BASE + "/": f'<main><a href="{TEKKEN}">SN article</a></main>',
            TEKKEN: article(
                card("Tekken x Nike Air Max 1 Low Poly", "IW1290-001", "Unknown", "$160"),
                card("Tekken x Nike Air Max 1 King", "IW1296-900", "Dec 18, 2026", "$160")),
        }
        legacy = monitor.parse_article(endpoints[sbd_article], sbd_article, "SBD | Latest")
        state = {"sent": {}}
        messages = []
        def telegram(token, chat, message):
            if token and chat:
                messages.append(message)
        with patch.dict(monitor.os.environ, {"TG_BOT_TOKEN": "test", "TG_CHAT_ID": "fake"}, clear=True), \
                patch.object(monitor, "load_state", return_value=state), \
                patch.object(monitor, "save_state"), patch.object(monitor, "http_get", side_effect=lambda url: endpoints.get(url, "")), \
                patch.object(monitor, "send_telegram", side_effect=telegram), \
                patch.object(monitor, "send_wecom"), patch.object(monitor, "post_github_issue_comment"):
            self.assertEqual(monitor.run(), 0)
            self.assertEqual(len(messages), 3)
            self.assertIn(monitor.format_push_message(legacy), messages)
            self.assertTrue(any("Style Code: IW1290-001\nRelease Date: Unknown" in m for m in messages))
            self.assertTrue(any("Style Code: IW1296-900\nRelease Date: 2026-12-18" in m for m in messages))
            self.assertEqual(monitor.run(), 0)
            self.assertEqual(len(messages), 3)

    def test_collect_runs_sn_only_and_due_old_page(self):
        tracked = {}
        refresh_track(tracked, NB, [], NOW - timedelta(days=15))
        state = {"sn_tracked": tracked}
        def get(url):
            self.assertTrue(monitor.is_sn_source(url))
            if url == NB:
                return article(card("JJJJound x New Balance 990v3", "U9904D8", "Dec 22, 2026", "$220"))
            return "<main>empty calendar fixture</main>"
        with patch.object(monitor, "http_get", side_effect=get):
            self.assertEqual([v.sku for v in monitor.collect_sn(state, NOW)], ["U9904D8"])
        self.assertGreater(state["sn_tracked"][NB]["next"], NOW.isoformat())


if __name__ == "__main__":
    unittest.main()
