# -*- coding: utf-8 -*-
"""Offline tests for auto_prices.py (no network). Run: python3 -m unittest -q scripts/test_auto_prices.py"""
import datetime as dt, json, os, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import auto_prices as a  # noqa: E402

C = a.COUNTRIES
D = dt.datetime


# Replays of the real December 2026 texts (quoted from the published articles / pages).
AE_KT_DEC = ("UAE petrol and diesel prices for December 2026 announced. "
             "Super 98 petrol will cost Dh3.28 per litre, compared to Dh4.16 in November. "
             "Special 95 petrol will cost Dh3.16 per litre, compared to the current rate of Dh4.04. "
             "E-Plus 91 petrol prices will cost Dh3.09 per litre, compared to the previous rate of Dh3.97 per litre. "
             "Diesel will be charged at Dh4.24 per litre, compared to Dh4.75 in November.")
AE_WAM_STYLE = "Super “98”: AED3.28 per litre. Special “95”: AED3.16. E-plus “91”: AED3.09. Diesel: AED4.24."
AE_NOV = [4.16, 4.04, 3.97, 4.75]

QA_QNA_AR = ("الدوحة في 30 نوفمبر /قنا/ أعلنت قطر للطاقة أسعار الوقود لشهر ديسمبر. "
             "وحددت قطر للطاقة سعر لتر الديزل بـ 2.05 ريال، وسعر الجازولين 95 (سوبر) بـ 2.10 ريال للتر الواحد، "
             "وسعر الجازولين 91 (ممتاز) بـ 2.05 ريال للتر الواحد.")
# the sentence shape that caused the Dec 2026 misread of 95 (= diesel price)
QA_TRAP_EN = ("QatarEnergy announced fuel prices for December 2026. The price of premium grade petrol is QR2.05 per litre, "
              "up from QR1.95. Super grade petrol and diesel remain unchanged at QR2.10 and QR2.05 per litre respectively.")
QA_NOV = [None, 2.10, 1.95, 2.05]

ARAMCO_EN = ("<h3>Prices for the month of December 2026 (﷼ /liter)</h3><table><tr><td>Gasoline 91</td><td>2.18</td></tr>"
             "<tr><td>Gasoline 95</td><td>2.33</td></tr><tr><td>Gasoline 98</td><td>3.89</td></tr>"
             "<tr><td>Diesel</td><td>1.79</td></tr><tr><td>Kerosene</td><td>1.75</td></tr></table>")
ARAMCO_AR = ("أسعار المنتجات لشهر ديسمبر 2026 م (﷼ / لتر) بنزين 91 2.18 بنزين 95 2.33 بنزين 98 3.89 ديزل 1.79 الكيروسين 1.75")
ARAMCO_NOV_PAGE = ARAMCO_EN.replace("December", "November").replace("3.89", "5.09")
SA_CUR = [None, 2.33, 2.18, 1.79]


class Extraction(unittest.TestCase):
    def test_ae_december_replay(self):
        self.assertEqual(a.extract(C["AE"], AE_KT_DEC, AE_NOV), [3.28, 3.16, 3.09, 4.24])
        self.assertEqual(a.extract(C["AE"], AE_WAM_STYLE, AE_NOV), [3.28, 3.16, 3.09, 4.24])

    def test_qa_december_replay_arabic(self):
        self.assertEqual(a.extract(C["QA"], QA_QNA_AR, QA_NOV, C["QA"]["labels_ar"]), [None, 2.10, 2.05, 2.05])

    def test_qa_95_misread_never_recurs(self):
        p = a.extract(C["QA"], QA_TRAP_EN, QA_NOV)
        self.assertTrue(p is None or p[1] == 2.10, p)   # skipping is fine, a wrong 95 is not

    def test_aramco_page(self):
        r = a.primary_readings(C["SA"], dt.date(2026, 12, 1), SA_CUR,
                               pages={C["SA"]["primary_pages"][0]: ARAMCO_EN, C["SA"]["primary_pages"][1]: ARAMCO_AR})
        self.assertEqual([x[0] for x in r], [[3.89, 2.33, 2.18, 1.79]] * 2)
        self.assertEqual([x[3] for x in r], [{"kerosene": 1.75}] * 2)
        self.assertEqual({x[1] for x in r}, {"aramco.com"})       # EN + AR = one publisher

    def test_aramco_old_month_ignored(self):
        r = a.primary_readings(C["SA"], dt.date(2026, 12, 1), SA_CUR, pages={C["SA"]["primary_pages"][0]: ARAMCO_NOV_PAGE})
        self.assertEqual(r, [])

    def test_page_month(self):
        self.assertEqual(a.primary_page_month(a.clean(ARAMCO_EN)), dt.date(2026, 12, 1))
        self.assertEqual(a.primary_page_month(ARAMCO_AR), dt.date(2026, 12, 1))

    def test_octane_order(self):
        self.assertIsNone(a.extract(C["AE"], "Super 98 Dh3.00 Special 95 Dh3.20 E-Plus 91 Dh3.09 Diesel Dh4.24", AE_NOV))

    def test_milli_units(self):
        p = a.extract(C["OM"], "M95 239 baisa, M91 229 baisa, diesel 444 baisa", [None, 0.239, 0.229, 0.444])
        self.assertEqual(p, [None, 0.239, 0.229, 0.444])


class Guard(unittest.TestCase):
    def test_range(self):
        self.assertIsNotNone(a.guard("BH", [0.378, 0.238, 0.9, 0.245], [None] * 4))

    def test_jump(self):
        self.assertIsNotNone(a.guard("KW", [0.215, 0.105, 0.085, 0.115], [0.275, 0.105, 0.085, 0.115]))   # −22 %
        self.assertIsNone(a.guard("AE", [3.28, 3.16, 3.09, 4.24], [3.40, 3.30, 3.20, 4.30]))

    def test_two_sources(self):
        cur = [None, 2.10, 1.95, 2.05]
        one = {(None, 2.10, 2.05, 2.05): {"pubs": {"thepeninsulaqatar.com"}, "link": "x", "primary": False}}
        self.assertIsNone(a.decide("QA", one, cur)[0])
        two = {(None, 2.10, 2.05, 2.05): {"pubs": {"thepeninsulaqatar.com", "qna.org.qa"}, "link": "x", "primary": True}}
        self.assertEqual(a.decide("QA", two, cur)[0], [None, 2.10, 2.05, 2.05])

    def test_official_alone_small_move_ok_big_move_needs_more(self):
        same = {(None, 2.33, 2.18, 1.79): {"pubs": {"aramco.com"}, "link": "x", "primary": True}}
        self.assertEqual(a.decide("SA", same, SA_CUR)[0], [None, 2.33, 2.18, 1.79])
        moved = {(None, 2.40, 2.18, 1.79): {"pubs": {"aramco.com"}, "link": "x", "primary": True}}
        self.assertEqual(a.decide("SA", moved, SA_CUR)[0], [None, 2.40, 2.18, 1.79])   # owner rule: official alone
        big = {(3.28, 3.16, 3.09, 4.24): {"pubs": {"wam.ae"}, "link": "x", "primary": True}}
        self.assertIsNone(a.decide("AE", big, AE_NOV)[0])                               # -21 %: official + 1 needed
        big2 = {(3.28, 3.16, 3.09, 4.24): {"pubs": {"wam.ae", "khaleejtimes.com"}, "link": "x", "primary": True}}
        self.assertEqual(a.decide("AE", big2, AE_NOV)[0], [3.28, 3.16, 3.09, 4.24])     # the real Dec 2026 case
        news2 = {(3.28, 3.16, 3.09, 4.24): {"pubs": {"khaleejtimes.com", "gulfnews.com"}, "link": "x", "primary": False}}
        self.assertIsNone(a.decide("AE", news2, AE_NOV)[0])                             # 2 news sites only: big move held
        news3 = {(3.28, 3.16, 3.09, 4.24): {"pubs": {"khaleejtimes.com", "gulfnews.com", "albayan.ae"}, "link": "x", "primary": False}}
        self.assertEqual(a.decide("AE", news3, AE_NOV)[0], [3.28, 3.16, 3.09, 4.24])

    def test_partial_reading_supports_full_list(self):
        r = {(3.89, 2.33, 2.18, 1.79): {"pubs": {"aramco.com"}, "link": "p", "primary": True},
             (None, 2.33, 2.18, 1.79): {"pubs": {"argaam.com"}, "link": "n", "primary": False}}
        self.assertEqual(a.decide("SA", r, [None, 2.33, 2.18, 1.79])[0], [3.89, 2.33, 2.18, 1.79])
        # a new grade from one news site only is left out; the rest is confirmed by 2 publishers
        r = {(3.40, 3.16, 3.09, 4.24): {"pubs": {"x.example"}, "link": "n", "primary": False},
             (None, 3.16, 3.09, 4.24): {"pubs": {"y.example"}, "link": "m", "primary": False}}
        self.assertEqual(a.decide("AE", r, [None, 3.16, 3.09, 4.24])[0], [None, 3.16, 3.09, 4.24])
        # a grade the file carries and only one site reports differently blocks publishing
        r = {(3.40, 3.16, 3.09, 4.24): {"pubs": {"x.example"}, "link": "n", "primary": False}}
        self.assertIsNone(a.decide("AE", r, [3.28, 3.16, 3.09, 4.24])[0])

    def test_conflict(self):
        cur = [None, 2.10, 1.95, 2.05]
        r = {(None, 2.10, 2.05, 2.05): {"pubs": {"a", "b"}, "link": "x"},
             (None, 2.05, 2.05, 2.05): {"pubs": {"c", "d"}, "link": "y"}}
        p, _, problems = a.decide("QA", r, cur)
        self.assertIsNone(p)
        self.assertTrue(any("disagree" in x for x in problems))


class Periods(unittest.TestCase):
    def test_file_period(self):
        self.assertEqual(a.file_period({"month": "نوفمبر 2026"}), dt.date(2026, 11, 1))
        self.assertEqual(a.file_period({"month": "x", "period": "2026-10"}), dt.date(2026, 10, 1))
        self.assertIsNone(a.file_period({}))

    def test_expected(self):
        self.assertEqual(a.expected_period("SA", D(2026, 12, 12, 9)), dt.date(2026, 12, 1))
        self.assertEqual(a.expected_period("SA", D(2026, 12, 10, 9)), dt.date(2026, 11, 1))
        self.assertEqual(a.expected_period("KW", D(2026, 12, 12, 9)), dt.date(2026, 10, 1))
        self.assertEqual(a.expected_period("KW", D(2027, 1, 3, 9)), dt.date(2026, 10, 1))
        self.assertEqual(a.expected_period("KW", D(2027, 1, 6, 9)), dt.date(2027, 1, 1))
        self.assertEqual(a.expected_period("BH", D(2027, 1, 2, 9)), dt.date(2026, 12, 1))
        self.assertEqual(a.expected_period("AE", D(2027, 1, 1, 0)), dt.date(2027, 1, 1))

    def test_windows(self):
        self.assertEqual(a.target_month(C["AE"], D(2026, 12, 31, 14)), dt.date(2027, 1, 1))
        self.assertIsNone(a.target_month(C["AE"], D(2026, 12, 12, 14)))
        self.assertEqual(a.target_month(C["SA"], D(2026, 12, 11, 1)), dt.date(2026, 12, 1))
        self.assertEqual(a.target_month(C["KW"], D(2026, 12, 24, 1)), dt.date(2027, 1, 1))
        self.assertTrue(a.hot("AE", C["AE"], D(2026, 12, 31, 14)))
        self.assertFalse(a.hot("AE", C["AE"], D(2026, 12, 29, 14)))
        # SA stuck on November on 12 Dec = active window (the P0 bug)
        self.assertTrue(a.active("SA", C["SA"], {"month": "نوفمبر 2026"}, D(2026, 12, 12, 9)))
        self.assertFalse(a.active("SA", C["SA"], {"month": "ديسمبر 2026"}, D(2026, 12, 12, 9)))

    def test_next_window(self):
        self.assertEqual(a.next_window("AE", D(2026, 12, 12)), "2026-12-31")
        self.assertEqual(a.next_window("SA", D(2026, 12, 12)), "2026-12-31")
        self.assertEqual(a.next_window("KW", D(2026, 12, 12)), "2026-12-25")
        self.assertEqual(a.next_window("KW", D(2026, 12, 27)), "2027-03-25")
        self.assertEqual(a.next_window("BH", D(2026, 12, 12)), "2027-01-01")


class Stamp(unittest.TestCase):
    NOW = D(2026, 12, 12, 6, 0)   # UTC

    def test_current_file_gets_checked_at_and_keeps_old_fields(self):
        d = {"month": "ديسمبر 2026", "super98": 3.28, "prev_super98": 4.16, "poll_closed": "2026-12"}
        self.assertTrue(a.stamp("AE", C["AE"], d, self.NOW))
        self.assertEqual(d["checked_at"], "2026-12-12T10:00:00+04:00")
        self.assertEqual(d["checked"], "2026-12-12")
        self.assertEqual(d["period"], "2026-12")
        self.assertEqual(d["effective_from"], "2026-12-01")
        self.assertEqual(d["cadence"], "monthly")
        self.assertEqual((d["super98"], d["prev_super98"], d["poll_closed"]), (3.28, 4.16, "2026-12"))
        # not again within 3 h
        self.assertFalse(a.stamp("AE", C["AE"], d, self.NOW + dt.timedelta(hours=2)))
        self.assertTrue(a.stamp("AE", C["AE"], d, self.NOW + dt.timedelta(hours=4)))

    def test_behind_file_never_stamped(self):
        d = {"month": "نوفمبر 2026", "special95": 2.33}
        self.assertFalse(a.stamp("SA", C["SA"], d, self.NOW))
        self.assertNotIn("checked_at", d)

    def test_kuwait_is_quarterly(self):
        d = {"month": "أكتوبر 2026", "super98": 0.275}
        self.assertTrue(a.stamp("KW", C["KW"], d, self.NOW))
        self.assertEqual((d["cadence"], d["quarter"], d["period"]), ("quarterly", "2026-Q4", "2026-10"))

    def test_new_file(self):
        data = {"month": "نوفمبر 2026", "special95": 0.239, "eplus91": 0.229, "diesel": 0.258, "diesel_card": 0.258,
                "verified": False, "unverified_grades": ["eplus91"]}
        out = a.new_file("OM", C["OM"], data, [None, 0.239, 0.229, 0.26], [None, 0.239, 0.229, 0.258],
                         dt.date(2026, 12, 1), "https://example", D(2026, 11, 30, 16))
        self.assertEqual(out["month"], "ديسمبر 2026")
        self.assertEqual(out["prev_diesel"], 0.258)
        self.assertEqual(out["diesel_card"], 0.258)
        self.assertTrue(out["verified"])
        self.assertNotIn("unverified_grades", out)
        self.assertEqual(out["effective_from"], "2026-12-01")
        self.assertIn("announced_at", out)
        self.assertIn("checked_at", out)

    def test_history(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "h.json")
            h = a.history_add(p, "2026-12", [None, 2.33, 2.18, 1.79])
            a.save(p, h, compact=True)
            h = a.history_add(p, "2026-11", [None, 2.33, 2.18, 1.79])
            self.assertEqual([m["m"] for m in h["months"]], ["2026-11", "2026-12"])


WAM_TG = ('<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message_text js-message_text" dir="auto">'
          'لجنة متابعة أسعار الوقود تعلن أسعار شهر ديسمبر 2026<br/>سوبر 98: 3.28 درهم للتر<br/>خصوصي 95: 3.16 درهم<br/>'
          'إي بلس 91: 3.09 درهم<br/>الديزل: 4.24 درهم</div><a class="tgme_widget_message_date" href="https://t.me/WAMNEWS_AR/1">'
          '<time datetime="2026-11-30T06:02:00+00:00" class="time">10:02</time></a></div>')


class MonthEnd(unittest.TestCase):
    def test_telegram_post_parsed_and_read(self):
        posts = a.telegram_posts(WAM_TG, now_utc=D(2026, 11, 30, 7))
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][2], "https://t.me/WAMNEWS_AR/1")
        self.assertEqual(a.extract(C["AE"], posts[0][1], AE_NOV, C["AE"]["labels_ar"]), [3.28, 3.16, 3.09, 4.24])
        self.assertTrue(a.mentions_target(posts[0][1], dt.date(2026, 12, 1)))
        self.assertFalse(a.mentions_target(posts[0][1], dt.date(2027, 1, 1)))
        self.assertEqual(a.telegram_posts(WAM_TG, now_utc=D(2026, 12, 10)), [])   # older than 3 days

    def test_rss_items_age_and_tz(self):
        xml = ("<rss><item><title>Fuel prices</title><link>https://qna.org.qa/x</link>"
               "<pubDate>Mon, 30 Nov 2026 10:00:00 +0300</pubDate></item></rss>")
        self.assertEqual(len(a.rss_items(xml, now_utc=D(2026, 11, 30, 8))), 1)
        self.assertEqual(a.rss_items(xml, now_utc=D(2026, 12, 9)), [])

    def test_period_labels(self):
        self.assertEqual(a.period_labels(C["AE"], dt.date(2027, 1, 1), "2027-01-01"),
                         ("أسعار شهر يناير 2027، سارية من 1 يناير 2027", "Prices for January 2027, effective 1 January 2027"))
        self.assertTrue(a.period_labels(C["KW"], dt.date(2027, 1, 1), "2027-01-01")[0].startswith("أسعار الربع الأول 2027 (يناير إلى مارس)"))
        self.assertEqual(a.valid_until("AE", C["AE"], dt.date(2027, 2, 1)), "2027-02-28")
        self.assertEqual(a.valid_until("KW", C["KW"], dt.date(2027, 1, 1)), "2027-03-31")
        self.assertIsNone(a.valid_until("SA", C["SA"], dt.date(2027, 1, 1)))

    def test_sa_effective_by_first_seen_day(self):
        self.assertEqual(a.effective_from("SA", C["SA"], dt.date(2027, 1, 1), seen=dt.date(2026, 12, 31)), "2027-01-01")
        self.assertEqual(a.effective_from("SA", C["SA"], dt.date(2027, 1, 1), seen=dt.date(2027, 1, 1)), "2027-01-01")
        self.assertEqual(a.effective_from("SA", C["SA"], dt.date(2027, 1, 1), seen=dt.date(2027, 1, 10)), "2027-01-11")
        self.assertEqual(a.effective_from("BH", C["BH"], dt.date(2027, 1, 1), seen=dt.date(2027, 1, 2)), "2027-01-02")
        self.assertEqual(a.target_month(C["SA"], D(2026, 12, 31, 12)), dt.date(2027, 1, 1))
        self.assertEqual(a.target_month(C["SA"], D(2027, 1, 6, 12)), dt.date(2027, 1, 1))
        self.assertIsNone(a.target_month(C["SA"], D(2027, 1, 20, 12)))

    def test_resolved_issue_titles(self):
        dec = dt.date(2026, 12, 1)
        self.assertTrue(a.resolved_issue("AE", C["AE"], dec, "\U0001f514 أسعار ديسمبر 2026 نزلت"))
        self.assertTrue(a.resolved_issue("OM", C["OM"], dec, "⛽ OM أسعار ديسمبر 2026: شيّك بعينك"))
        self.assertTrue(a.resolved_issue("BH", C["BH"], dec, "⛽ BH أسعار ديسمبر 2026: شيّك بعينك"))
        self.assertTrue(a.resolved_issue("QA", C["QA"], dec, "مراجعة يدوية: أسعار الوقود في قطر (نوفمبر 2026)"))
        self.assertFalse(a.resolved_issue("QA", C["QA"], dec, "مراجعة يدوية: أسعار الوقود في قطر (يناير 2027)"))   # future period stays open
        self.assertFalse(a.resolved_issue("OM", C["OM"], dec, "⛽ BH أسعار ديسمبر 2026: شيّك بعينك"))           # other country
        self.assertFalse(a.resolved_issue("AE", C["AE"], dec, "تنبيه بيانات: سعر النفط لم يتحدث"))

    def test_hot_pace(self):
        self.assertTrue(a.hot("AE", C["AE"], D(2026, 12, 31, 7)))
        self.assertTrue(a.hot("AE", C["AE"], D(2027, 1, 1, 11)))
        self.assertFalse(a.hot("AE", C["AE"], D(2026, 12, 28, 11)))

    def test_push_messages(self):
        out = {"period": "2027-01", "effective_from": "2027-01-01", "super98": 2.99, "special95": 2.87, "eplus91": 2.80, "diesel": 3.95}
        msgs = a.push_messages("AE", C["AE"], out, AE_NOV, "abc")
        self.assertEqual(len(msgs), 7)
        self.assertEqual(msgs[0]["condition"], "'fuel_ae_ar' in topics || 'prices_ar' in topics")
        self.assertEqual(msgs[2]["condition"], "'fuel_ae_hi' in topics && !('prices_en' in topics)")
        self.assertEqual(msgs[0]["data"]["sha"], "abc")
        self.assertEqual(msgs[0]["android"]["notification"]["channel_id"], "prices")
        self.assertIn("يناير", msgs[0]["notification"]["title"])
        self.assertIn("effective 1 January 2027", msgs[1]["notification"]["body"])
        qa = a.push_messages("QA", C["QA"], {"period": "2027-01", "special95": 2.1}, [None, 2.1, 2.05, 2.05])
        self.assertEqual(qa[1]["condition"], "'fuel_qa_en' in topics || 'prices_qa_en' in topics")
        # each country's own grade names and Latin digits, as in the apps
        self.assertIn("خصوصي 95: 2.87", msgs[0]["notification"]["body"])
        self.assertIn("سوبر 95: 2.10", qa[0]["notification"]["body"])
        self.assertNotIn("خصوصي", qa[0]["notification"]["body"])
        self.assertIn("Super 95: 2.10", qa[1]["notification"]["body"])
        self.assertIn("2027", msgs[0]["notification"]["title"])
        self.assertFalse(any("\u0660" <= ch <= "\u0669" for m in msgs + qa for ch in m["notification"]["title"] + m["notification"]["body"]))
        sa = a.push_messages("SA", C["SA"], {"period": "2027-01", "super98": 3.5, "special95": 2.33}, [3.89, 2.33, 2.18, 1.79])
        self.assertIn("بنزين 98: 3.50 ▼", sa[0]["notification"]["body"])
        om = a.push_messages("OM", C["OM"], {"period": "2027-01", "diesel": 0.444, "diesel_card": 0.258}, [None, 0.239, 0.229, 0.444])
        self.assertIn("ديزل دون بطاقة الدعم: 0.444", om[0]["notification"]["body"])
        kw = a.push_messages("KW", C["KW"], {"period": "2027-01", "super98": 0.205}, [0.275, 0.105, 0.085, 0.115])
        self.assertIn("ألترا 98: 0.205 ▼", kw[0]["notification"]["body"])

    def test_fixture_month_change_end_to_end(self):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
        real = os.path.join(root, "..", "..")
        before = {c["file"]: open(os.path.join(real, c["file"]), "rb").read() for c in C.values()}
        for name in sorted(os.listdir(root)):
            if name.endswith(".json"):
                ok, report = a.simulate(os.path.join(root, name))
                self.assertTrue(ok, json.dumps([s for s in report["steps"] if "FAIL" in s], ensure_ascii=False, indent=1))
                self.assertEqual(len(report["pushes"]), 42)          # 6 countries x 7 messages, each exactly once
                self.assertEqual({f: d["period"] for f, d in report["files"].items()}, {c["file"]: "2027-01" for c in C.values()})
                self.assertEqual((report["files"]["prices_bh.json"]["effective_from"], report["files"]["prices_kw.json"]["quarter"]), ("2027-01-02", "2027-Q1"))
                self.assertTrue(all(m["data"]["sha"] == "SIMULATED" for m in report["pushes"]))
        # the real files were never touched
        after = {c["file"]: open(os.path.join(real, c["file"]), "rb").read() for c in C.values()}
        self.assertEqual(before, after)


# ---------------------------------------------------------------------------------------------------------------
# Reliability round, 16 Dec 2026. Every text below is quoted from the page as it was served that day.
WAM_DEC_STORY = ("انخفاض أسعار الجازولين في الإمارات بنسبة تصل إلى 22% خلال ديسمبر والديزل يتراجع بنسبة 11% "
                 "أبوظبي في 30 نوفمبر/ وام/ أعلنت لجنة متابعة أسعار الجازولين والديزل في الدولة، اعتماد أسعار بيع الوقود "
                 "بالتجزئة لشهر ديسمبر 2026، والتي شهدت انخفاضاً ملحوظاً مقارنة بأسعار شهر نوفمبر الماضي، شمل جميع فئات "
                 "الجازولين الثلاث، بالإضافة إلى وقود الديزل. وسجلت أسعار الجازولين بفئاته الثلاث (إي بلس 91، وخصوصي 95، "
                 "وسوبر 98) انخفاضاً بنسبة تصل إلى 22%، فيما تراجع سعر وقود الديزل بنسبة 11% مقارنة بالشهر السابق. "
                 "ومن المقرر أن يبدأ تطبيق الأسعار الجديدة اعتباراً من الأول من ديسمبر 2026. وحددت اللجنة أسعار بيع "
                 "الوقود بالتجزئة لشهر ديسمبر 2026 على النحو الآتي: • جازولين \"إي بلس 91\": 3.09 درهم / لتر "
                 "• جازولين \"خصوصي 95\": 3.16 درهم / لتر • جازولين \"سوبر 98\": 3.28 درهم / لتر • وقود الديزل: 4.24 درهم / لتر")
WAM_JAN25_STORY = ("أبوظبي في 31 ديسمبر/ وام/ أقرت لجنة متابعة أسعار الجازولين والديزل، أسعار الوقود لشهر يناير 2025، "
                   "على النحو التالي: - وقود الديزل: 2.68 درهم لكل لتر. - البنزين السوبر \"98\": 2.61 درهم لكل لتر. "
                   "- البنزين خصوصي \"95\": 2.50 لكل لتر. - البنزين \"إي بلس\" 91 : 2.43 درهم لكل لتر.")
# the Telegram post of 30 Nov 2026 12:07 UAE: a headline and a link, no prices
WAM_TG_REAL = ('<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message text_not_supported_wrap '
               'js-widget_message" data-post="wamnews_ar/34596"><div class="tgme_widget_message_text js-message_text" dir="auto">'
               'انخفاض أسعار <mark class="highlight">الجازولين</mark> في <a href="https://x.com/hashtag/%D8%A7?src=hashtag_click" '
               'target="_blank" rel="noopener">#الإمارات</a> بنسبة تصل إلى 22% خلال ديسمبر والديزل يتراجع بنسبة 11%<br/><br/>'
               '<a href="https://wam.ae/a/c3il911" target="_blank" rel="noopener">https://wam.ae/a/c3il911</a></div>'
               '<div class="tgme_widget_message_footer"><a class="tgme_widget_message_date" href="https://t.me/wamnews_ar/34596">'
               '<time datetime="2026-11-30T08:07:32+00:00" class="time">12:07</time></a></div></div></div>')
QNA_EN_DEC = ("QatarEnergy Sets Fuel Prices for December 2026 Doha, November 30 (QNA) - QatarEnergy announced on Monday the "
              "diesel and gasoline prices for December 2026, with Diesel and Super Gasoline (95) prices remaining unchanged, "
              "and Premium Gasoline (91) prices going up. QatarEnergy set the prices for Diesel at QAR 2.05/liter, "
              "Super Gasoline (95) at QAR 2.10/liter, and Premium Gasoline (91) at QAR 2.05/liter, respectively. (QNA)")
QNA_EN_MAR = ("QatarEnergy Announces Fuel Prices for the Month of March Doha, February 28 (QNA) - QatarEnergy Saturday announced "
              "fuel prices in the country for the upcoming month of March, with prices witnessing an increase for diesel, "
              "gasoline 95 (Super), and gasoline 91 (Premium). QatarEnergy set the price of diesel at QR 2.05 per liter, "
              "gasoline 95 (Super) at QR 1.90 per liter, and gasoline 91 (Premium) at QR 1.85 per liter. (QNA)")
# aramco.com: the value stands ABOVE the name, with inline styles between the cells
ARAMCO_REAL_EN = ("<h2>Prices for the month of December 2026 (﷼ /liter)</h2><style>.css-1x78qm6{display:flex;gap:10px;}</style>"
                  "<div><p>2.18</p><p>Gasoline 91</p></div><div><p>2.33</p><p>Gasoline 95</p></div><div><p>3.89</p><p>Gasoline 98</p></div>"
                  "<div><p>1.79</p><p>Diesel</p></div><div><p>1.75</p><p>Kerosene</p></div><p>Discover the new ProForce fuels</p>")
ARAMCO_REAL_AR = ("<h2>أسعار المنتجات لشهر ديسمبر 2026 م (﷼ / لتر)</h2><div><p>2.18</p><p>بنزين 91</p></div><div><p>2.33</p><p>بنزين 95</p></div>"
                  "<div><p>3.89</p><p>بنزين 98</p></div><div><p>1.79</p><p>ديزل</p></div><div><p>1.75</p><p>الكيروسين</p></div><p>اكتشف وقود أرامكو</p>")
SA_DEC = [3.89, 2.33, 2.18, 1.79]
BH_LIST_NOV = ("The approved prices per litre are as follows: Jayyid (91): BD0.235 ($0.63) Mumtaz (95): BD0.277 Super (98): BD0.410 "
               "Diesel: BD0.260 The committee also confirmed that diesel subsidies for Bahraini fishermen will remain in place.")
BH_PROSE_JUN = ("The committee stated that the revised prices will come into effect on June 2, 2026, covering Jayyid (91), Mumtaz (95), "
                "Super (98), and diesel fuel. According to the announcement, the price of Jayyid (91) gasoline has been set at BD 0.233 "
                "per litre, while Mumtaz (95) gasoline will be sold at BD 0.269 per litre. The price of Super (98) gasoline has been "
                "fixed at BD 0.362 per litre, and diesel will")
BH_PRICE_FIRST_SEP = ("Prices are set at 0.225 ($0.60) Bahraini dinar per litre for Jayyid (91), 0.247 dinar for Mumtaz (95), "
                      "0.380 dinar for Super (98), and 0.229 dinar for Diesel.")
KW_DEC25 = ("KUWAIT CITY, Dec 29: An oil sector source has stated that the committee reviewing the various types of state subsidies "
            "has decided to keep gasoline prices unchanged from January 1 to March 31, 2026. According to the source, the price of "
            "Ultra (98-octane) gasoline will remain at 200 fils per litre, Premium (91-octane) at 85 fils per litre, and Special "
            "(95-octane) at 105 fils per litre. The source added that the prices of diesel and kerosene will also remain unchanged "
            "at 115 fils per litre throughout the same period.")
BING_KW = ("<rss><channel>"
           "<item><title>Kuwait sets fixed gasoline prices for 3 months</title><link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;"
           "url=https%3a%2f%2fwww.arabtimesonline.com%2fnews%2fkuwait-sets-fixed-gasoline-prices-for-3-months&amp;c=1</link>"
           "<pubDate>Mon, 29 Dec 2025 22:48:00 GMT</pubDate></item>"
           "<item><title>Gasoline prices in Kuwait to remain unchanged until March 31, 2027</title><link>http://www.bing.com/news/apiclick.aspx?"
           "ref=FexRss&amp;url=https%3a%2f%2fwww.arabtimesonline.com%2fnews%2fgasoline-prices-in-kuwait-to-remain-unchanged&amp;c=2</link>"
           "<pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>"
           "<item><title>Kuwait fuel prices for January: will petrol get cheaper?</title><link>http://www.bing.com/news/apiclick.aspx?"
           "ref=FexRss&amp;url=https%3a%2f%2fwww.kuwaittimes.com%2fpreview&amp;c=3</link><pubDate>Tue, 29 Dec 2026 11:00:00 GMT</pubDate></item>"
           "</channel></rss>")


class FakeNet:
    """Serve fixed pages instead of the network for one test."""
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        self.real = a.fetch
        a.fetch = lambda url: next((t for k, t in self.pages.items() if url == k or (k.endswith("*") and url.startswith(k[:-1]))), "")
        a.PAGE_CACHE.clear()
        a.ITEM.clear()
        return self

    def __exit__(self, *exc):
        a.fetch = self.real
        a.PAGE_CACHE.clear()


class RealPages(unittest.TestCase):
    """The official pages as they really are (16 Dec 2026), not as the 12 Dec fixtures imagined them."""

    def test_wam_story_with_percentages_and_grade_list(self):
        self.assertEqual(a.extract(C["AE"], WAM_DEC_STORY, AE_NOV, C["AE"]["labels_ar"]), [3.28, 3.16, 3.09, 4.24])
        self.assertEqual(a.extract(C["AE"], WAM_JAN25_STORY, [2.61, 2.50, 2.43, 2.68], C["AE"]["labels_ar"]), [2.61, 2.50, 2.43, 2.68])

    def test_wam_telegram_headline_alone_has_no_prices_the_story_is_followed(self):
        posts = a.telegram_posts(WAM_TG_REAL, now_utc=D(2026, 11, 30, 9))
        self.assertEqual(len(posts), 1)
        self.assertIn("https://wam.ae/a/c3il911", posts[0][3])
        self.assertIsNone(a.extract(C["AE"], posts[0][1], AE_NOV, C["AE"]["labels_ar"]))
        dec = dt.date(2026, 12, 1)
        with FakeNet({"https://t.me/s/WAMNEWS_AR": WAM_TG_REAL}):                       # the story cannot be fetched
            self.assertEqual(a.official_readings(C["AE"], dec, AE_NOV, D(2026, 11, 30, 9)), [])
        with FakeNet({"https://t.me/s/WAMNEWS_AR*": WAM_TG_REAL,                        # latest posts + both searches
                      "https://wam.ae/a/c3il911": "<html><body><article>" + WAM_DEC_STORY + "</article></body></html>"}):
            r = a.official_readings(C["AE"], dec, AE_NOV, D(2026, 11, 30, 9))
        self.assertEqual(r, [([3.28, 3.16, 3.09, 4.24], "wam.ae", "https://t.me/wamnews_ar/34596")])   # once, not 3 times
        # the real December case end to end: −21 % needs the official source + one more publisher
        one = {tuple(r[0][0]): {"pubs": {"wam.ae"}, "link": r[0][2], "primary": True}}
        self.assertIsNone(a.decide("AE", one, AE_NOV)[0])
        one[tuple(r[0][0])]["pubs"].add("gulfnews.com")
        self.assertEqual(a.decide("AE", one, AE_NOV)[0], [3.28, 3.16, 3.09, 4.24])

    def test_qna_both_real_wordings(self):
        self.assertEqual(a.extract(C["QA"], QNA_EN_DEC, QA_NOV), [None, 2.10, 2.05, 2.05])
        self.assertEqual(a.extract(C["QA"], QNA_EN_MAR, [None, 1.85, 1.80, 2.00]), [None, 1.90, 1.85, 2.05])

    def test_qna_feed_to_published_january(self):
        jan = dt.date(2027, 1, 1)
        link = "https://qna.org.qa/en/News-Area/News/2026-12/31/qatarenergy-sets-fuel-prices-for-january-2027"
        feed = ("<rss><channel><item><guid>1</guid><link>" + link + "</link><title>QatarEnergy Sets Fuel Prices for January 2027</title>"
                "<description>Doha, December 31 (QNA) - QatarEnergy announced on Thursday the diesel and gasoline prices for January 2027.</description>"
                "<pubDate>Thu, 31 Dec 2026 05:10:03 Z</pubDate></item></channel></rss>")
        story = "<html><body><p>" + QNA_EN_DEC.replace("December 2026", "January 2027").replace("November 30", "December 31") + "</p></body></html>"
        cur = [None, 2.10, 2.05, 2.05]
        with FakeNet({C["QA"]["official"][0]["url"]: feed, link: story}):
            r = a.official_readings(C["QA"], jan, cur, D(2026, 12, 31, 6))
            self.assertEqual(r, [([None, 2.10, 2.05, 2.05], "qna.org.qa", link)])
            self.assertEqual(a.official_readings(C["QA"], jan, cur, D(2027, 1, 5, 6)), [])     # older than 3 days
        # unchanged numbers from the official agency = a pure period roll: published
        self.assertEqual(a.decide("QA", {tuple(r[0][0]): {"pubs": {"qna.org.qa"}, "link": link, "primary": True}}, cur)[0], [None, 2.10, 2.05, 2.05])

    def test_aramco_real_layout_value_above_name(self):
        en, ar = C["SA"]["primary_pages"]
        r = a.primary_readings(C["SA"], dt.date(2026, 12, 1), SA_DEC, pages={en: ARAMCO_REAL_EN, ar: ARAMCO_REAL_AR})
        self.assertEqual([x[0] for x in r], [SA_DEC, SA_DEC])
        self.assertEqual([x[3] for x in r], [{"kerosene": 1.75}] * 2)
        seg = a.normalise(a.clean(ARAMCO_REAL_EN))
        self.assertTrue(a.table_layout(seg[a.primary_heading(seg)[1]:], C["SA"]["primary_labels"]))
        old = a.normalise(a.clean(ARAMCO_EN))
        self.assertFalse(a.table_layout(old[a.primary_heading(old)[1]:], C["SA"]["primary_labels"]))
        # a page of another month, or a table without a grade the file carries, is never a reading
        self.assertEqual(a.primary_readings(C["SA"], dt.date(2027, 1, 1), SA_DEC, pages={en: ARAMCO_REAL_EN}), [])
        self.assertEqual(a.primary_readings(C["SA"], dt.date(2026, 12, 1), SA_DEC,
                                            pages={en: ARAMCO_REAL_EN.replace("Gasoline 98", "Premium fuel")}), [])

    def test_saudi_january_big_move_on_both_pages(self):
        en, ar = C["SA"]["primary_pages"]
        jan_en = ARAMCO_REAL_EN.replace("December 2026", "January 2027").replace("3.89", "3.10")
        jan_ar = ARAMCO_REAL_AR.replace("ديسمبر 2026", "يناير 2027").replace("3.89", "3.10")
        new = (3.10, 2.33, 2.18, 1.79)                                   # 98: −20 %
        r = a.primary_readings(C["SA"], dt.date(2027, 1, 1), SA_DEC, pages={en: jan_en, ar: jan_ar})
        self.assertEqual([tuple(x[0]) for x in r], [new, new])
        one_page = {new: {"pubs": {"aramco.com"}, "link": en, "primary": True, "both": False}}
        self.assertIsNone(a.decide("SA", one_page, SA_DEC)[0])
        both = {new: {"pubs": {"aramco.com"}, "link": en, "primary": True, "both": True}}
        self.assertEqual(a.decide("SA", both, SA_DEC)[0], list(new))
        news_only = {new: {"pubs": {"argaam.com", "arabnews.com"}, "link": "n", "primary": False, "both": True}}
        self.assertIsNone(a.decide("SA", news_only, SA_DEC)[0])          # «both» never replaces the official source

    def test_bahrain_octane_in_brackets(self):
        cur = [0.41, 0.277, 0.235, 0.26]
        self.assertEqual(a.extract(C["BH"], BH_LIST_NOV, cur), [0.41, 0.277, 0.235, 0.26])
        t, rng = a.normalise(BH_PROSE_JUN), a.PLAUSIBLE["BH"]
        self.assertEqual([a.read_number(t, C["BH"]["labels"][i], True, cur[i], rng[i]) for i in range(3)], [0.362, 0.269, 0.233])
        # «0.247 dinar for Mumtaz (95), 0.380 dinar for Super (98)»: the price is BEFORE the name; never shifted
        self.assertIsNone(a.extract(C["BH"], BH_PRICE_FIRST_SEP, [0.38, 0.247, 0.225, 0.229]))

    def test_kuwait_octane_word(self):
        self.assertEqual(a.extract(C["KW"], KW_DEC25, [0.205, 0.105, 0.085, 0.115]), [0.2, 0.105, 0.085, 0.115])

    def test_percent_is_not_a_price_and_big_moves_are_readable(self):
        rng = a.PLAUSIBLE["AE"][3]
        self.assertIsNone(a.read_number("تراجع سعر وقود الديزل بنسبة 2.5% مقارنة بالشهر السابق", "ديزل", False, 2.6, rng))
        self.assertIsNone(a.read_number("Diesel fell 2.5 per cent this month", "diesel", False, 2.6, rng))
        self.assertEqual(a.read_number("تراجع الديزل بنسبة 2.5% . وقود الديزل: 4.69 درهم", "ديزل", False, 2.72, rng), 4.69)   # +72 %, Apr 2026
        # Oman, Dec 2026: diesel 0.258 → 0.444 (+72 %) could not be read at all; now it is read and held for proof
        om_cur = [None, 0.239, 0.229, 0.258]
        p = a.extract(C["OM"], "M95 239 baisa, M91 229 baisa, diesel 444 baisa", om_cur)
        self.assertEqual(p, [None, 0.239, 0.229, 0.444])
        two = {tuple(p): {"pubs": {"timesofoman.com", "omanobserver.om"}, "link": "x", "primary": False}}
        self.assertIsNone(a.decide("OM", two, om_cur)[0])
        two[tuple(p)]["pubs"].add("muscatdaily.com")
        self.assertEqual(a.decide("OM", two, om_cur)[0], p)
        # a value near the current price always wins over a far one
        self.assertEqual(a.read_number("diesel 258 baisa with the card. Diesel 444 baisa", "diesel", True, 0.444, a.PLAUSIBLE["OM"][3]), 0.444)

    def test_unverified_base_is_not_a_big_move(self):
        cur = [0.275, 0.105, 0.085, 0.115]                               # Kuwait file: 98 flagged unverified
        new = (0.2, 0.105, 0.085, 0.115)
        two = {new: {"pubs": {"arabtimesonline.com", "kuwaittimes.com"}, "link": "x", "primary": False}}
        self.assertIsNone(a.decide("KW", two, cur)[0])
        self.assertEqual(a.decide("KW", two, cur, unverified=("super98",))[0], list(new))
        one = {new: {"pubs": {"arabtimesonline.com"}, "link": "x", "primary": False}}
        self.assertIsNone(a.decide("KW", one, cur, unverified=("super98",))[0])   # still two publishers


class StaleAndPreview(unittest.TestCase):
    JAN = dt.date(2027, 1, 1)

    def test_titles(self):
        t = lambda code, title, fresh=False: a.title_matches(C[code], title, "January", self.JAN, fresh)
        self.assertTrue(t("QA", "QatarEnergy announces fuel prices for January 2027"))
        self.assertTrue(t("QA", "QatarEnergy announces fuel prices for January"))
        self.assertFalse(t("QA", "QatarEnergy announces fuel prices for January 2026"))      # last year's story
        self.assertFalse(t("AE", "UAE fuel prices for January 2027: Will petrol rates drop?"))
        self.assertFalse(t("AE", "UAE petrol prices expected to fall in January"))
        self.assertFalse(t("BH", "Bahrain announces new fuel prices"))                        # no month, no date
        self.assertTrue(t("BH", "Bahrain announces new fuel prices", fresh=True))
        self.assertFalse(t("BH", "Fuel Price Committee approves fuel prices in Bahrain for December", fresh=True))
        self.assertTrue(t("KW", "Gasoline prices in Kuwait to remain unchanged until March 31, 2027"))
        self.assertTrue(t("KW", "Kuwait sets fuel prices for first quarter of 2027"))
        self.assertFalse(t("KW", "Kuwait sets fuel prices for first quarter of 2026"))
        self.assertFalse(t("OM", "Oman market watch: Gold, oil and exchange rates for January 2, 2027", fresh=True))

    def test_dated_address_of_another_year(self):
        now = D(2026, 12, 31, 8)
        self.assertTrue(a.url_year_stale("https://qna.org.qa/en/News-Area/News/2025-12/31/qatarenergy-announces-fuel-prices-for-january", now))
        self.assertFalse(a.url_year_stale("https://qna.org.qa/en/News-Area/News/2026-12/31/qatarenergy-announces-fuel-prices-for-january", now))
        self.assertFalse(a.url_year_stale("https://thepeninsulaqatar.com/article/31/12/2026/qatarenergy-announces-fuel-prices-for-january-2027", now))
        self.assertFalse(a.url_year_stale("https://www.gdnonline.com/Details/1405061/Fuel-Price-Committee", now))
        self.assertTrue(a.url_year_stale("https://qna.org.qa/en/news/news-details?date=31%2F12%2F2025&id=x", D(2027, 1, 1, 8)))

    def test_search_results_are_dated(self):
        with FakeNet({"https://www.bing.com/news/search*": BING_KW}):
            found = a.news(C["KW"], "January", self.JAN, D(2026, 12, 30, 6))
            self.assertEqual([(f[0], f[2]) for f in found],
                             [("Gasoline prices in Kuwait to remain unchanged until March 31, 2027", "arabtimesonline.com")])
            link = found[0][1]
            self.assertEqual(link, "https://www.arabtimesonline.com/news/gasoline-prices-in-kuwait-to-remain-unchanged")
            # a list identical to the file's counts only where no official channel exists, and only from the announcement day
            self.assertTrue(a.unchanged_ok(C["KW"], link, self.JAN))
            self.assertFalse(a.unchanged_ok(C["AE"], link, self.JAN))
            a.ITEM[link]["when"] = D(2026, 12, 20, 6)
            self.assertFalse(a.unchanged_ok(C["KW"], link, self.JAN))
            a.ITEM[link]["when"] = None
            self.assertFalse(a.unchanged_ok(C["KW"], link, self.JAN))
        a.ITEM["b"] = {"when": D(2026, 12, 1, 12, 8), "loose": False}     # bna.bh story of 1 Dec 2026 15:08 Bahrain time
        self.assertTrue(a.unchanged_ok(C["BH"], "b", dt.date(2026, 12, 1)))
        a.ITEM["b"]["when"] = D(2026, 11, 27, 9)
        self.assertFalse(a.unchanged_ok(C["BH"], "b", dt.date(2026, 12, 1)))

    def test_rss_dates(self):
        self.assertEqual(a.rss_date("Thu, 31 Dec 2026 05:10:03 Z"), D(2026, 12, 31, 5, 10, 3))
        self.assertEqual(a.rss_date("Tue, 1 Dec 2026 12:08:00 GMT"), D(2026, 12, 1, 12, 8))
        self.assertEqual(a.rss_date("Fri, 01 Jan 2027 02:30:00 +0400"), D(2026, 12, 31, 22, 30))
        self.assertIsNone(a.rss_date(""))


CUR = {"AE": [3.28, 3.16, 3.09, 4.24], "SA": [3.89, 2.33, 2.18, 1.79], "QA": [None, 2.10, 2.05, 2.05],
       "OM": [None, 0.239, 0.229, 0.444], "KW": [0.275, 0.105, 0.085, 0.115], "BH": [0.378, 0.238, 0.218, 0.245]}


class YearRollover(unittest.TestCase):
    """December 2026 → January 2027 for every country: nothing in the bot knows a year by heart."""
    JAN = dt.date(2027, 1, 1)

    def old_file(self, code):
        d = {"month": "أكتوبر 2026", "period": "2026-10"} if code == "KW" else {"month": "ديسمبر 2026", "period": "2026-12"}
        d.update({k: v for k, v in zip(a.KEYS, CUR[code]) if v is not None})
        return d

    def test_date_helpers(self):
        self.assertEqual(a.add_months(dt.date(2026, 12, 1), 1), self.JAN)
        self.assertEqual(a.add_months(self.JAN, -1), dt.date(2026, 12, 1))
        self.assertEqual(a.add_months(dt.date(2026, 10, 1), 3), self.JAN)
        self.assertEqual(a.last_day(dt.date(2026, 12, 5)), dt.date(2026, 12, 31))
        self.assertEqual(a.last_day(dt.date(2028, 2, 10)), dt.date(2028, 2, 29))
        self.assertEqual(a.quarter_start(dt.date(2027, 2, 14)), self.JAN)
        self.assertEqual(a.file_period({"month": "يناير ٢٠٢٧"}), self.JAN)
        self.assertEqual(a.ar_label(self.JAN), "يناير 2027")

    def test_every_country_waits_for_january_on_both_sides_of_midnight(self):
        for code, cfg in C.items():
            for now in (D(2026, 12, 31, 12), D(2026, 12, 31, 23, 59), D(2027, 1, 1, 0, 1), D(2027, 1, 2, 9)):
                self.assertEqual(a.target_month(cfg, now), self.JAN, (code, now))
                self.assertTrue(a.active(code, cfg, self.old_file(code), now), (code, now))
                self.assertFalse(a.active(code, cfg, {"month": "يناير 2027", "period": "2027-01"}, now), (code, now))

    def test_every_country_new_file_is_dated_2027(self):
        eff = {"AE": "2027-01-01", "SA": "2027-01-01", "QA": "2027-01-01", "OM": "2027-01-01", "KW": "2027-01-01", "BH": "2027-01-02"}
        until = {"AE": "2027-01-31", "QA": "2027-01-31", "OM": "2027-01-31", "KW": "2027-03-31"}
        for code, cfg in C.items():
            out = a.new_file(code, cfg, self.old_file(code), CUR[code], CUR[code], self.JAN, "https://example", D(2026, 12, 31, 9))
            self.assertEqual((out["month"], out["period"]), ("يناير 2027", "2027-01"), code)
            self.assertEqual(out["effective_from"], eff[code], code)
            self.assertEqual(out.get("valid_until"), until.get(code), code)
            self.assertIn("2027", out["period_label_ar"], code)
            self.assertIn("2027", out["period_label_en"], code)
            self.assertNotIn("2026", out["period_label_ar"] + out["period_label_en"], code)
            self.assertTrue(out["verified"], code)
            self.assertTrue(out["announced_at"].startswith("2026-12-31T"), code)
            if code == "KW":
                self.assertEqual(out["quarter"], "2027-Q1")
                self.assertTrue(out["period_label_ar"].startswith("أسعار الربع الأول 2027 (يناير إلى مارس)"))
            else:
                self.assertTrue(out["period_label_ar"].startswith("أسعار شهر يناير 2027"), code)
            # the new file is «current» in January and is stamped; it is never stamped as a later month
            self.assertTrue(a.stamp(code, cfg, out, D(2027, 1, 8, 6), force=True), code)
            self.assertEqual((out["period"], out["checked"]), ("2027-01", "2027-01-08"), code)
            msgs = a.push_messages(code, cfg, out, CUR[code], "sha")
            self.assertIn("يناير 2027", msgs[0]["notification"]["title"], code)
            self.assertIn("January 2027", msgs[1]["notification"]["title"], code)
            self.assertEqual(msgs[0]["data"]["period"], "2027-01", code)

    def test_every_country_old_file_goes_amber_not_wrong(self):
        # a file still on last year's period is never stamped «checked» once its period is over (the app shows it as old)
        behind_from = {"AE": D(2027, 1, 1, 0, 30), "QA": D(2027, 1, 1, 0, 30), "OM": D(2027, 1, 1, 0, 30),
                       "BH": D(2027, 1, 3, 6), "KW": D(2027, 1, 6, 6), "SA": D(2027, 1, 12, 6)}
        for code, cfg in C.items():
            d = self.old_file(code)
            self.assertTrue(a.stamp(code, cfg, d, D(2026, 12, 30, 6)), code)                       # still current on 30 Dec
            self.assertFalse(a.stamp(code, cfg, dict(d), behind_from[code], force=True), code)      # behind: untouched
            self.assertEqual(d["period"], "2026-10" if code == "KW" else "2026-12", code)

    def test_history_crosses_the_year(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "h.json")
            a.save(p, a.history_add(p, "2027-01", [1, 2, 3, 4]), compact=True)
            a.save(p, a.history_add(p, "2026-12", [1, 2, 3, 4]), compact=True)
            self.assertEqual([m["m"] for m in a.history_add(p, "2027-02", [1, 2, 3, 4])["months"]], ["2026-12", "2027-01", "2027-02"])

    def test_owner_form_year(self):
        self.assertEqual(a.form_year(1, D(2026, 12, 31, 10)), 2027)     # «يناير» typed on 31 Dec
        self.assertEqual(a.form_year(1, D(2027, 1, 1, 10)), 2027)
        self.assertEqual(a.form_year(12, D(2027, 1, 2, 10)), 2026)      # a December correction typed in January
        self.assertEqual(a.form_year(12, D(2026, 12, 15, 10)), 2026)
        self.assertEqual(a.form_year(10, D(2026, 12, 15, 10)), 2026)    # the old rule said 2027
        self.assertEqual(a.form_year(2, D(2026, 11, 30, 10)), 2027)

    def test_owner_is_told_before_midnight(self):
        self.assertFalse(a.late_for("AE", C["AE"], D(2026, 12, 31, 19, 59), []))
        self.assertTrue(a.late_for("AE", C["AE"], D(2026, 12, 31, 20, 0), []))
        self.assertTrue(a.late_for("QA", C["QA"], D(2027, 1, 1, 0, 5), []))
        self.assertFalse(a.late_for("OM", C["OM"], D(2026, 12, 30, 23), []))
        self.assertFalse(a.late_for("BH", C["BH"], D(2027, 1, 2, 11), []))
        self.assertTrue(a.late_for("BH", C["BH"], D(2027, 1, 2, 12), []))
        self.assertFalse(a.late_for("KW", C["KW"], D(2026, 12, 30, 21), []))
        self.assertTrue(a.late_for("KW", C["KW"], D(2026, 12, 31, 20), []))
        self.assertTrue(a.late_for("KW", C["KW"], D(2027, 1, 3, 9), []))

    def test_bahrain_takes_effect_on_the_second(self):
        self.assertEqual(a.effective_from("BH", C["BH"], self.JAN, seen=dt.date(2026, 12, 31)), "2027-01-02")
        self.assertEqual(a.effective_from("BH", C["BH"], self.JAN, seen=dt.date(2027, 1, 1)), "2027-01-02")
        self.assertEqual(a.effective_from("BH", C["BH"], self.JAN, seen=dt.date(2027, 1, 4)), "2027-01-04")


# timeskuwait.com, 1 Jul 2026 04:42 GMT (title and text as published)
TK_TITLE = "Kuwait raises price of Ultra Gasoline by 50 fils for three months"
TK_JUL26 = (TK_TITLE + " July 1, 2026 The committee responsible for reviewing state subsidies has approved a temporary increase "
            "in the price of Ultra gasoline (98 octane), raising it by 50 fils per litre to 275 fils, effective July 1 through "
            "September 30, 2026. The decision leaves the prices of all other fuel products unchanged. Under the revised pricing: "
            "Ultra gasoline (98 octane): 275 fils per litre (up from 225 fils) Premium gasoline (91 octane): 85 fils per litre "
            "Special gasoline (95 octane): 105 fils per litre Diesel: 115 fils per litre Kerosene: 115 fils per litre")


class NoOfficialChannel(unittest.TestCase):
    """Bahrain, Oman, Kuwait (16 Dec 2026): no official channel a robot can read; verified publisher feeds instead."""

    def test_times_kuwait_real_story(self):
        self.assertEqual(a.extract(C["KW"], TK_JUL26, [0.225, 0.105, 0.085, 0.115]), [0.275, 0.105, 0.085, 0.115])
        self.assertEqual(a.publisher("https://timeskuwait.com/kuwait-raises-price-of-ultra-gasoline-by-50-fils-for-three-months/"), "timeskuwait.com")

    def test_feed_title_without_a_month_is_kept_only_when_dated_and_about_the_country(self):
        jul = dt.date(2026, 7, 1)
        link = "https://timeskuwait.com/kuwait-raises-price-of-ultra-gasoline-by-50-fils-for-three-months/"
        item = lambda title, url, date: ("<item><title>" + title + "</title><link>" + url + "</link>" +
                                         ("<pubDate>" + date + "</pubDate>" if date else "") + "</item>")
        feed = ("<rss><channel>" + item(TK_TITLE, link, "Wed, 01 Jul 2026 04:42:44 +0000")
                + item("India lowers export duties on gasoline, diesel and jet fuel for two weeks", "https://timeskuwait.com/india", "Wed, 01 Jul 2026 05:00:00 +0000")
                + item("Will Kuwait raise gasoline prices?", "https://timeskuwait.com/will", "Wed, 01 Jul 2026 05:00:00 +0000")
                + item("Kuwait gasoline prices unchanged", "https://timeskuwait.com/undated", "")
                + item("Kuwait keeps gasoline prices for April", "https://timeskuwait.com/april", "Wed, 01 Jul 2026 05:00:00 +0000")
                + "</channel></rss>")
        with FakeNet({C["KW"]["feeds"][0]: feed}):
            found = a.feed_items(C["KW"], "يوليو", "July", D(2026, 7, 1, 6), jul)
            self.assertEqual(found, [(TK_TITLE, link, "timeskuwait.com")])
            self.assertTrue(a.ITEM[link]["loose"])                                         # the text must name month + year
            self.assertEqual(a.feed_items(C["KW"], "يوليو", "July", D(2026, 7, 1, 6)), [])  # without a target: month in title only
            self.assertEqual(a.feed_items(C["KW"], "يوليو", "July", D(2026, 7, 6, 6), jul), [])   # older than 3 days
        # one publisher is still not enough for a move over 15 % (225 → 275 fils), two are
        new = (0.275, 0.105, 0.085, 0.115)
        r = {new: {"pubs": {"timeskuwait.com"}, "link": link, "primary": False}}
        self.assertIsNone(a.decide("KW", r, [0.225, 0.105, 0.085, 0.115])[0])
        r[new]["pubs"] |= {"arabtimesonline.com", "kuwaittimes.com"}
        self.assertEqual(a.decide("KW", r, [0.225, 0.105, 0.085, 0.115])[0], list(new))

    def test_no_lookalike_channel_is_wired_as_official(self):
        # t.me/bna_ar (crypto signals), bna_bh, bnaarabic, omannews, kunanews only carry an agency's name
        for code, cfg in C.items():
            for src in cfg.get("official", []):
                if src["kind"] == "telegram":
                    self.assertEqual((code, src["url"].split("?")[0]), ("AE", "https://t.me/s/WAMNEWS_AR"))
                self.assertIn(src["pub"], a.PRIMARY)
        for code in a.NO_OFFICIAL_CHANNEL:
            self.assertFalse(C[code].get("official_works"), code)
            self.assertTrue(C[code].get("feeds"), code)
        # a newspaper is never an official source, whatever it publishes
        for pub in ("timeskuwait.com", "omanobserver.om", "newsofbahrain.com"):
            self.assertNotIn(pub, a.PRIMARY)
            self.assertIn(pub, a.TRUSTED)


class CriticRound(unittest.TestCase):
    """Review of 16 Dec 2026: every finding has its test."""

    def test_a_list_silent_about_a_carried_grade_is_never_published(self):
        cur = [3.89, 2.33, 2.18, 1.79]
        r = {(None, 2.33, 2.18, 1.90): {"pubs": {"argaam.com", "arabnews.com"}, "link": "n", "primary": False}}
        prices, link, problems = a.decide("SA", r, cur)
        self.assertIsNone(prices)
        self.assertIn("super98 (not in this list)", " ".join(problems))
        # … but it still supports the price-setter's complete list, and a grade the file never had may be absent
        full = (3.89, 2.33, 2.18, 1.90)
        r[full] = {"pubs": {"aramco.com"}, "link": "o", "primary": True}
        self.assertEqual(a.decide("SA", r, cur)[0], list(full))
        qa = {(None, 2.15, 2.0, 2.05): {"pubs": {"qna.org.qa"}, "link": "q", "primary": True}}
        self.assertEqual(a.decide("QA", qa, [None, 2.10, 2.05, 2.05])[0], [None, 2.15, 2.0, 2.05])

    def test_an_extra_grade_is_never_dropped(self):
        data = {"month": "ديسمبر 2026", "period": "2026-12", "super98": 3.89, "special95": 2.33, "eplus91": 2.18, "diesel": 1.79, "kerosene": 1.75}
        new = [3.7, 2.33, 2.18, 1.79]
        out = a.new_file("SA", C["SA"], data, new, SA_DEC, dt.date(2027, 1, 1), "x", D(2027, 1, 1, 9))
        self.assertEqual(out["kerosene"], 1.75)
        self.assertNotIn("prev_kerosene", out)
        out = a.new_file("SA", C["SA"], data, new, SA_DEC, dt.date(2027, 1, 1), "x", D(2027, 1, 1, 9), extras={"kerosene": 1.8})
        self.assertEqual((out["kerosene"], out["prev_kerosene"]), (1.8, 1.75))

    def test_fils_and_halalas_are_not_whole_currency(self):
        rng = a.PLAUSIBLE["AE"][3]
        self.assertEqual(a.read_number("Diesel rises by 4 fils to Dh4.28", "diesel", False, 4.24, rng), 4.28)
        self.assertEqual(a.read_number("ارتفع الديزل 4 فلس إلى 4.28 درهم", "ديزل", False, 4.24, rng), 4.28)
        self.assertEqual(a.read_number("Diesel up 3 halalas to 1.82 riyals", "diesel", False, 1.79, a.PLAUSIBLE["SA"][3]), 1.82)
        self.assertIsNone(a.read_number("Diesel rises by 4 fils", "diesel", False, 4.24, rng))
        self.assertEqual(a.read_number("Diesel: 115 fils per litre", "diesel", True, 0.115, a.PLAUSIBLE["KW"][3]), 0.115)   # milli countries unchanged

    def test_decimal_comma_is_never_cut(self):
        rng = a.PLAUSIBLE["QA"][3]
        self.assertIsNone(a.read_number("Diesel 2,05 riyals", "diesel", False, 2.05, rng))
        self.assertIsNone(a.read_number("الديزل ٢٫٠٥ ريال".replace("٫", "،"), "ديزل", False, 2.05, rng))
        self.assertEqual(a.read_number("Diesel 2,05 (QR 2.05 per litre)", "diesel", False, 2.05, rng), 2.05)
        self.assertEqual(a.read_number("Super 98: Dh3.28, Special 95: Dh3.16", "super 98", False, 3.28, a.PLAUSIBLE["AE"][0]), 3.28)

    def test_undated_search_result_is_never_a_source(self):
        rss = ("<rss><channel><item><title>QatarEnergy announces fuel prices for January 2027</title>"
               "<link>https://thepeninsulaqatar.com/article/x</link>{}</item></channel></rss>")
        jan, now = dt.date(2027, 1, 1), D(2026, 12, 31, 8)
        with FakeNet({"https://www.bing.com/news/search*": rss.format("")}):
            self.assertEqual(a.news(C["QA"], "January", jan, now), [])
        with FakeNet({"https://www.bing.com/news/search*": rss.format("<pubDate>not a date</pubDate>")}):
            self.assertEqual(a.news(C["QA"], "January", jan, now), [])
        with FakeNet({"https://www.bing.com/news/search*": rss.format("<pubDate>Thu, 31 Dec 2026 05:00:00 GMT</pubDate>")}):
            self.assertEqual(len(a.news(C["QA"], "January", jan, now)), 1)

    def test_both_pages_path_is_capped(self):
        en = C["SA"]["primary_pages"][0]
        for new98, ok in ((2.96, True), (2.60, True), (2.45, False)):          # −24 %, −33 %, −37 %
            new = (new98, 2.33, 2.18, 1.79)
            r = {new: {"pubs": {"aramco.com"}, "link": en, "primary": True, "both": True}}
            self.assertEqual(a.decide("SA", r, SA_DEC)[0], list(new) if ok else None, new98)
        r[new]["pubs"].add("argaam.com")                                       # above the cap: one more publisher
        self.assertEqual(a.decide("SA", r, SA_DEC)[0], list(new))

    def run_push(self, fetch_ok):
        calls, real = [], (a.git, a.time.sleep)
        def fake_git(*args):
            calls.append(args)
            rc = {"diff": 1, "pull": 1, "push": 1, "fetch": 0 if fetch_ok else 1}.get(args[0], 0)
            return subprocess.CompletedProcess(args, rc, "abc123\n", "")
        a.git, a.time.sleep = fake_git, lambda s: None
        try:
            return a.commit_push(["prices.json"], "Fuel prices: AE"), calls
        finally:
            a.git, a.time.sleep = real

    def test_failed_push_never_leaves_the_new_prices_behind(self):
        sha, calls = self.run_push(fetch_ok=True)
        self.assertEqual(sha, "")
        self.assertEqual(sum(c[0] == "push" for c in calls), 4)
        self.assertEqual(calls[-1], ("reset", "-q", "--hard", "@{upstream}"))
        sha, calls = self.run_push(fetch_ok=False)                             # no network at all
        self.assertEqual(sha, "")
        self.assertEqual(calls[-1], ("reset", "-q", "--hard", "HEAD~1"))

    def test_owner_is_told_when_confirmed_prices_cannot_be_saved(self):
        alerts, real = [], (a.check_country, a.commit_push, a.alert, a.notify, a.save, a.history_add)
        out = {"period": "2027-01"}
        a.check_country = lambda code, cfg, now, dry: ((True, (code, cfg, "يناير 2027", [1, 2, 3, 4], [1, 2, 3, 4], out), None)
                                                       if code == "AE" else (False, None, None))
        a.commit_push = lambda files, msg: ""
        a.alert = lambda title, body: alerts.append((title, body))
        a.notify = lambda changed, sha: alerts.append(("PUSHED", sha))
        try:
            a.tick(D(2026, 12, 31, 8), False)
            self.assertEqual([t for t, b in alerts], ["تنبيه: تعذّر حفظ أسعار الوقود"])
            self.assertIn("يناير 2027", alerts[0][1])
            alerts.clear()
            a.commit_push = lambda files, msg: "abc"
            a.tick(D(2026, 12, 31, 8), False)
            self.assertEqual(alerts, [("PUSHED", "abc")])
        finally:
            a.check_country, a.commit_push, a.alert, a.notify, a.save, a.history_add = real


class RepoFiles(unittest.TestCase):
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

    def test_no_yahoo_in_fuel_and_oil(self):
        # fuel + oil pipeline only (the gold workflow is owned by the gold round)
        names = ["scripts/auto_prices.py", "scripts/oil.py", ".github/workflows/oil.yml",
                 ".github/workflows/auto-prices.yml"] + [c["file"] for c in C.values()]
        hits = [n for n in names if "yahoo" in open(os.path.join(self.ROOT, n), encoding="utf-8", errors="ignore").read().lower()]
        self.assertEqual(hits, [])

    def test_data_files_backward_compatible(self):
        for code, cfg in C.items():
            d = json.load(open(os.path.join(self.ROOT, cfg["file"]), encoding="utf-8"))
            self.assertIn("month", d, code)                       # app 1.2 reads «month»
            self.assertTrue(any(k in d for k in a.KEYS), code)
            self.assertRegex(d.get("period", ""), r"^\d{4}-\d{2}$", code)   # never «2026-Q4» in period


if __name__ == "__main__":
    unittest.main()
