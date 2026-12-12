"""Offline tests for the reliability layer (botlib, fx cross-check, gold_hourly, watchdog parsers). No network."""
import datetime as dt, json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import botlib  # noqa: E402
import fx  # noqa: E402
import gold_hourly  # noqa: E402
import watchdog  # noqa: E402

ECB = """<gesmes:Envelope><Cube><Cube time='2026-12-11'>
<Cube currency='USD' rate='1.0500'/><Cube currency='INR' rate='97.30'/><Cube currency='PHP' rate='61.20'/>
<Cube currency='GBP' rate='0.8300'/></Cube></Cube></gesmes:Envelope>"""


class Times(unittest.TestCase):
    def test_parse(self):
        u = dt.timezone.utc
        self.assertEqual(botlib.parse_time("2026-12-12 07:27"), dt.datetime(2026, 12, 12, 3, 27, tzinfo=u))
        self.assertEqual(botlib.parse_time(1765526400000), dt.datetime.fromtimestamp(1765526400, u))
        self.assertEqual(botlib.parse_time("2026-12-12T08:10:00+03:00"), dt.datetime(2026, 12, 12, 5, 10, tzinfo=u))
        self.assertEqual(botlib.parse_time("2026-12-11"), dt.datetime(2026, 12, 11, tzinfo=u))
        self.assertIsNone(botlib.parse_time("garbage"))
        self.assertIsNone(botlib.parse_time(None))


class FxCrossCheck(unittest.TestCase):
    def test_parse_ecb(self):
        day, ref = fx.parse_ecb(ECB)
        self.assertEqual(day, "2026-12-11")
        self.assertAlmostEqual(ref["INR"], 97.30 / (1.05 * 3.6725), places=6)
        self.assertAlmostEqual(ref["USD"], 1 / 3.6725, places=6)
        self.assertIn("EUR", ref)
        self.assertEqual(fx.parse_ecb(""), (None, {}))

    def test_agreeing_jump_is_published(self):
        _, ref = fx.parse_ecb(ECB)
        new = {"INR": ref["INR"], "USD": 1 / 3.6725}
        old = {"INR": ref["INR"] / 1.05}          # +5 % jump, but the second provider agrees
        out, held, rep, _ = fx.cross_check(new, old, {}, ref, "2026-12-11")
        self.assertEqual(out["INR"], new["INR"])
        self.assertEqual(held, {})
        self.assertEqual(rep["n"], 1)

    def test_doubtful_jump_is_held(self):
        _, ref = fx.parse_ecb(ECB)
        old = {"INR": ref["INR"], "PKR": 75.0}
        new = {"INR": ref["INR"] * 1.2, "PKR": 75.0 * 1.3, "USD": 1 / 3.6725}
        out, held, rep, seen = fx.cross_check(new, old, {"PKR": "2026-12-09"}, ref, "2026-12-11")
        self.assertEqual(out["INR"], old["INR"])     # jumped and disagrees with the ECB
        self.assertEqual(out["PKR"], 75.0)           # no second provider, +30 %
        self.assertEqual(held, {"INR": "2026-12-11", "PKR": "2026-12-09"})
        self.assertEqual(rep["over_tol"], ["INR"])

    def test_stable_real_move_is_accepted_after_three_days(self):
        out, held, _, _ = fx.cross_check({"EGP": 20.0}, {"EGP": 15.0}, {"EGP": "2026-12-08"}, {}, "2026-12-11", {"EGP": 19.9})
        self.assertEqual(out["EGP"], 20.0)
        self.assertEqual(held, {})
        out, held, _, seen = fx.cross_check({"EGP": 20.0}, {"EGP": 15.0}, {"EGP": "2026-12-10"}, {}, "2026-12-11", {"EGP": 19.9})
        self.assertEqual(out["EGP"], 15.0)
        self.assertEqual(seen, {"EGP": 20.0})

    def test_small_move_without_reference_passes(self):
        out, held, _, _ = fx.cross_check({"PKR": 76.0}, {"PKR": 75.0}, {}, {}, "2026-12-11")
        self.assertEqual(out["PKR"], 76.0)
        self.assertEqual(held, {})


class GoldHourly(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        os.chdir(self.tmp)
        botlib.save("gold.json", {"updated": "2026-12-11 23:00", "usd_oz": 3700.0, "k": {"24": 436.75, "22": 404.5, "21": 387.75, "18": 332.25},
                                  "prev24": 436.0, "silver_g": 5.1, "prev_silver_g": 5.0, "hours": [], "alerted": {}})
        botlib.save("gold_history.json", {"d": [["2026-12-10", 436.0, 5.0], ["2026-12-11", 436.75, 5.1]]}, compact=True)
        botlib.save("fx.json", {"r": {"INR": 25.2, "PKR": 75.4}})

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def c(self, usd, iso):
        return {"usd": usd, "at": dt.datetime.fromisoformat(iso).timestamp(), "used": ["gold-api", "xaus", "sq"], "conf": "high"}

    def test_writes_source_time_and_keeps_format(self):
        now = dt.datetime(2026, 12, 14, 6, 0, tzinfo=dt.timezone.utc)
        ok, msgs = gold_hourly.build(self.c(3720.0, "2026-12-14T05:58:00+00:00"), 43.0, now)
        self.assertTrue(ok)
        d = botlib.load("gold.json")
        self.assertEqual(d["updated"], "2026-12-14 09:58")
        self.assertEqual(d["at"], int(dt.datetime(2026, 12, 14, 5, 58, tzinfo=dt.timezone.utc).timestamp() * 1000))
        for k in ("k", "prev24", "silver_g", "prev_silver_g", "home", "hours", "fx", "usd_oz"):
            self.assertIn(k, d)
        self.assertEqual(d["source"], "consensus")
        self.assertTrue(d["verified"])
        self.assertAlmostEqual(d["fx"]["INR"], 25.2 * 3.6725, places=4)
        self.assertTrue(any(t == "gold_daily_ar" for t, _, _ in msgs))   # 10:00 Dubai, inside the morning window

    def test_older_price_is_not_written(self):
        now = dt.datetime(2026, 12, 11, 20, 0, tzinfo=dt.timezone.utc)
        ok, _ = gold_hourly.build(self.c(3720.0, "2026-12-11T18:00:00+00:00"), 43.0, now)
        self.assertFalse(ok)

    def test_big_jump_guard(self):
        botlib.save("gold.json", dict(botlib.load("gold.json"), updated="2026-12-14 09:00"))
        now = dt.datetime(2026, 12, 14, 6, 0, tzinfo=dt.timezone.utc)
        ok, _ = gold_hourly.build(self.c(4100.0, "2026-12-14T05:58:00+00:00"), 43.0, now)
        self.assertFalse(ok)


class WeekendSeed(unittest.TestCase):
    def test_last_open_is_friday_close(self):
        import gold_live
        sat = dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(gold_live.last_open_ts(sat), dt.datetime(2026, 12, 11, 22, 0, tzinfo=dt.timezone.utc).timestamp())

    def test_weekend_seed_time_is_the_close(self):
        # 12 Dec 2026: two feeds stamped Friday's frozen price with the current time
        from unittest import mock
        import gold_live
        sat = dt.datetime(2026, 12, 12, 6, 54, tzinfo=dt.timezone.utc).timestamp()
        bodies = {"https://api.gold-api.com/price/XAU": {"price": 3731.42, "updatedAt": "2026-12-12T06:54:00Z"},
                  "https://xaus.com/api/v1/spot": {"spot_usd_oz": 3731.0, "price_as_of": "2026-12-12T06:53:00Z"}}
        with mock.patch.object(gold_live, "http_json", side_effect=lambda u, timeout=15: bodies.get(u)):
            out = gold_live.tick({"out": {}}, now=sat)
        self.assertEqual(out["market"], "weekend")
        self.assertEqual(out["at"], int(dt.datetime(2026, 12, 11, 22, 0, tzinfo=dt.timezone.utc).timestamp() * 1000))
        # an older file with a wrong weekend time is corrected too
        out = gold_live.tick({"out": {"spot": 3731.42, "at": int(sat * 1000), "kwd": 0.31}}, now=sat + 600)
        self.assertEqual(out["at"], int(dt.datetime(2026, 12, 11, 22, 0, tzinfo=dt.timezone.utc).timestamp() * 1000))


class Board(unittest.TestCase):
    def test_board_parse(self):
        page = "<td>Ounce 3,700 3,710 3,705 3,690</td> <tr><td>24K</td><td>445.00</td><td>446.25</td><td>0</td><td>443.5</td></tr>" \
               "<tr><td>22K</td><td>412.00</td><td>413.25</td><td>0</td><td>410.5</td></tr><tr><td>21K</td></tr>"
        b = watchdog.board_from_page(page)
        self.assertEqual(b, {"24": 446.25, "22": 413.25})
        self.assertIsNone(watchdog.board_from_page("<html>nothing</html>"))

    def test_board_parse_two_columns(self):
        # real layout seen on 12 Dec 2026 (a Saturday): one fix of today, then yesterday
        page = "type morning afternoon evening yesterday Ounce 13,989 13,958 24K 449.75 448.75 22K 416.25 415.50 21K 399.25"
        self.assertEqual(watchdog.board_from_page(page), {"24": 449.75, "22": 416.25})


if __name__ == "__main__":
    unittest.main()
