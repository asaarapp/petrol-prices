"""Offline tests for gold_live.py (no network). Run: python3 -m unittest -q test_gold_live.py"""
import datetime as dt, json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gold_live as g  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gold_samples")


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def body(name):
    with open(os.path.join(SAMPLE, name), encoding="utf-8") as f:
        return json.load(f)


NOW = ts("2026-12-11T15:30:00Z")


class Parsers(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(SAMPLE), "sample bodies not copied")
    def test_real_samples(self):
        a = g.p_gold_api(body("gold-api.json"), NOW)
        b = g.p_xaus(body("xaus-full.json"), NOW)
        c = g.p_swissquote(body("swissquote.json"), NOW)
        for q in (a, b, c):
            self.assertTrue(3000 < q["usd"] < 4500, q)
        self.assertLess(abs(a["usd"] / c["usd"] - 1), g.OUTLIER)

    def test_garbage(self):
        self.assertIsNone(g.p_gold_api({"price": 0}, NOW))
        self.assertIsNone(g.p_gold_api(None, NOW))
        self.assertIsNone(g.p_swissquote({"x": 1}, NOW))
        self.assertIsNone(g.p_xaus({"spot_usd_oz": 3690, "stale": True}, NOW))


class Consensus(unittest.TestCase):
    def q(self, src, usd, age=0):
        return {"src": src, "usd": usd, "at": NOW - age}

    def test_median_three(self):
        c = g.consensus([self.q("gold-api", 3694.7), self.q("xaus", 3691.3, 60), self.q("sq", 3690.4, 200)], NOW)
        self.assertEqual(c["usd"], 3691.3)
        self.assertEqual(c["conf"], "high")
        self.assertEqual(c["at"], NOW - 200)

    def test_outlier(self):
        c = g.consensus([self.q("gold-api", 3694.7), self.q("xaus", 3691.3), self.q("sq", 3717.3)], NOW)
        self.assertEqual(c["rejected"], ["sq"])
        self.assertEqual(c["conf"], "medium")

    def test_stale_and_none(self):
        c = g.consensus([self.q("gold-api", 3694.7), self.q("xaus", 3600, 3600)], NOW)
        self.assertEqual(c["used"], ["gold-api"])
        self.assertIsNone(g.consensus([self.q("gold-api", 3694.7, 3600)], NOW))


class Market(unittest.TestCase):
    def test_hours(self):
        self.assertEqual(g.market_state(ts("2026-12-11T15:30:00Z")), "open")
        self.assertEqual(g.market_state(ts("2026-12-11T22:30:00Z")), "weekend")
        self.assertEqual(g.market_state(ts("2026-12-13T23:30:00Z")), "open")
        self.assertEqual(g.market_state(ts("2026-12-14T22:30:00Z")), "break")
        self.assertEqual(g.market_state(ts("2026-12-25T15:00:00Z")), "holiday")
        self.assertEqual(g.market_state(ts("2027-03-26T15:00:00Z")), "holiday")  # Good Friday
        self.assertEqual(g.easter(2027), dt.date(2027, 3, 28))


class Calibration(unittest.TestCase):
    def test_recovers(self):
        obs = []
        for i, s in enumerate((3660.0, 3697.0, 3733.0)):
            r = s / g.OZ * 3.6725 * 1.02
            obs.append({"at": f"2026-12-11T1{i}:00:00Z", "spot": s, "b24": r, "b22": r * 0.9259, "b21": r * 0.8879, "b18": r * 0.7611})
        c = g.calibrate(obs, [], 3.6725)
        self.assertAlmostEqual(c["p24"], 0.02, places=4)
        self.assertAlmostEqual(c["ratio"]["22"], 0.9259, places=4)
        self.assertIsNone(g.calibrate(obs[:2], [], 3.6725))

    def test_saudi_default_is_pure_purity(self):
        uae = dict(g.DEFAULT_CAL)
        sa = g.pick_cal("SA", None, uae)            # a stale copied UAE default must not stick for SA
        self.assertEqual(sa["p24"], 0.0)
        self.assertEqual(sa["ratio"], {"22": 0.9167, "21": 0.875, "18": 0.75})
        spot = 3731.42                                # audit example: 21K must be ~393.64 SAR, not 407
        g21 = spot / g.OZ * 3.75 * (1 + sa["p24"]) * sa["ratio"]["21"]
        self.assertAlmostEqual(g21, 393.64, delta=0.1)
        self.assertEqual(g.pick_cal("AE", None, None), g.DEFAULT_CAL)   # other countries unchanged
        self.assertEqual(g.pick_cal("KW", None, None)["p24"], 0.019)
        real = {"p24": 0.004, "ratio": {"21": 0.876}, "n": 3, "at": "2026-12-20"}
        self.assertEqual(g.pick_cal("SA", None, real), real)            # real readings still win
        self.assertEqual(g.pick_cal("SA", {"p24": 0.01, "n": 4}, real)["n"], 4)

    def test_spot_from_log(self):
        log = [[int(ts("2026-12-11T15:00:00Z")), 3700.0], [int(ts("2026-12-11T15:05:00Z")), 3690.0]]
        self.assertEqual(g.spot_at(log, ts("2026-12-11T15:04:00Z")), 3690.0)
        self.assertIsNone(g.spot_at(log, ts("2026-12-11T18:00:00Z")))


class Tick(unittest.TestCase):
    def test_tick_offline(self):
        bodies = {
            "https://api.gold-api.com/price/XAU": {"price": 3694.7, "updatedAt": "2026-12-11T15:29:30Z"},
            "https://xaus.com/api/v1/spot": {"spot_usd_oz": 3691.3, "price_as_of": "2026-12-11T15:29:00Z"},
            "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD":
                [{"spreadProfilePrices": [{"bid": 3690.0, "ask": 3690.8}], "ts": int((NOW - 20) * 1000)}],
            "https://api.gold-api.com/price/XAG": {"price": 42.9},
        }
        with mock.patch.object(g, "http_json", side_effect=lambda u, timeout=15: bodies.get(u)):
            out = g.tick({"out": {"kwd": 0.3071}}, now=NOW)
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["market"], "open")
        self.assertEqual(out["spot"], 3691.3)
        self.assertEqual(out["at"], int(ts("2026-12-11T15:29:00Z") * 1000))
        self.assertEqual(out["silver"], 42.9)
        self.assertEqual(out["kwd"], 0.3071)

    def test_weekend_no_network(self):
        with mock.patch.object(g, "http_json", side_effect=AssertionError("no network at weekends")):
            out = g.tick({"out": {"spot": 3690.0, "at": 1, "kwd": 0.3071, "silver": 42.0}}, now=ts("2026-12-12T12:00:00Z"))
        self.assertEqual(out["market"], "weekend")
        self.assertEqual(out["spot"], 3690.0)


if __name__ == "__main__":
    unittest.main()
