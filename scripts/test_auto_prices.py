# -*- coding: utf-8 -*-
"""Offline tests for auto_prices.py (no network). Run: python3 -m unittest -q scripts/test_auto_prices.py"""
import datetime as dt, json, os, sys, tempfile, unittest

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
                self.assertEqual(len(report["pushes"]), 14)
                self.assertTrue(all(m["data"]["sha"] == "SIMULATED" for m in report["pushes"]))
        # the real files were never touched
        after = {c["file"]: open(os.path.join(real, c["file"]), "rb").read() for c in C.values()}
        self.assertEqual(before, after)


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
