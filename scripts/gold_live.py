#!/usr/bin/env python3
"""gold_live.py — 5-minute gold spot consensus for the Gold app, and the heartbeat of all price bots.

Design: _store/gold-round-2026-12-12/data/ACCURACY.md §7 (deployed 12 Dec 2026, data-reliability round).

Each tick (every 5 min while the New York market is open, every 15 min otherwise):
  1. XAU/USD from 3 keyless sources (gold-api.com, xaus.com, Swissquote public feed as a validator only)
  2. keep readings ≤ 6 min old; median; reject anything > 0.5 % from the median (futures / token prices)
  3. market state in New York time (weekend, daily break, Christmas, New Year, Good Friday): no spot calls when closed
  4. KWD (the only non-pegged GCC currency) from our own fx.json (CC0 data, already cross-checked)
  5. retail calibration (premium over spot + karat ratios) from calibration.json, matched to our own spot log
  6. write gold-live.json + spot_log.json as ONE orphan commit on branch `live` (the app reads `spot` + `at`)
  7. once an hour (market open): gold.json + gold_history.json on main (scripts/gold_hourly.py)
  8. every 15 min: the watchdog (scripts/watchdog.py) checks every other bot and restarts what is stale

Modes:
  --loop 330 --every 300   tick for 330 min, then exit (the workflow re-dispatches itself)
  --once                   one tick
  --dry                    no git, no push, no dispatch; print JSON
  --force-open             treat the market as open (test runs on a weekend)
No third-party name is ever written into a field the app displays; `used` / `src` hold internal ids only.
"""
import argparse, datetime as dt, json, os, statistics, sys, time
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import botlib  # noqa: E402

OZ = 31.1034768
OUTLIER = 0.005
MAX_AGE_S = 6 * 60
NY = ZoneInfo("America/New_York")
AED_PER_USD = 3.6725
PEGS = {"AED": 3.6725, "SAR": 3.75, "QAR": 3.64, "BHD": 0.376, "OMR": 0.3845}
COUNTRY_CUR = {"AE": "AED", "SA": "SAR", "QA": "QAR", "BH": "BHD", "OM": "OMR", "KW": "KWD"}
DEFAULT_CAL = {"p24": 0.019, "ratio": {"22": 0.9259, "21": 0.8879, "18": 0.7611}, "n": 0, "at": None}
# Per-country defaults until calibration.json holds >= 3 real board readings for that country.
# SA: Saudi daily quotes are pure spot x purity, no shop premium (Saudi audit 12 Dec 2026: 24K/21K = 0.8759).
COUNTRY_DEFAULT_CAL = {
    "SA": {"p24": 0.0, "ratio": {"22": 0.9167, "21": 0.875, "18": 0.75}, "n": 0, "at": None},
}


def default_cal(cc):
    return dict(COUNTRY_DEFAULT_CAL.get(cc) or DEFAULT_CAL)
LIVE_BRANCH = os.environ.get("LIVE_BRANCH") or ("live" if botlib.ON_MAIN else "live-test")
FORCE_OPEN = False


def http_json(url, timeout=15):
    return botlib.http(url, "json", tries=2, timeout=timeout)


def iso(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def sane(v, lo=500.0, hi=20000.0):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo < v < hi


# ---------------------------------------------------------------- sources (pure parsers)
def p_gold_api(j, now):
    if isinstance(j, dict) and sane(j.get("price")):
        return {"src": "gold-api", "usd": float(j["price"]), "at": iso(j.get("updatedAt") or "") or now}


def p_xaus(j, now):
    if isinstance(j, dict) and not j.get("stale") and sane(j.get("spot_usd_oz")):
        return {"src": "xaus", "usd": float(j["spot_usd_oz"]), "at": iso(j.get("price_as_of") or "") or now}


def p_swissquote(j, now, lo=500.0, hi=20000.0, src="sq"):
    try:
        best = j[0]["spreadProfilePrices"][0]
        mid = (best["bid"] + best["ask"]) / 2
        if sane(mid, lo, hi):
            return {"src": src, "usd": mid, "at": j[0]["ts"] / 1000.0}
    except Exception:
        return None


GOLD_SOURCES = [
    ("https://api.gold-api.com/price/XAU", p_gold_api),
    ("https://xaus.com/api/v1/spot", p_xaus),
    # Swissquote publishes no API terms → server-side validator only, never shown, easy to drop.
    ("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD", p_swissquote),
]


# ---------------------------------------------------------------- validation
def consensus(quotes, now, last=None):
    fresh = [q for q in quotes if q and sane(q["usd"]) and now - q["at"] <= MAX_AGE_S and q["at"] <= now + 120]
    stale = [q["src"] for q in quotes if q and q not in fresh]
    if not fresh:
        return None
    if len(fresh) == 1:
        q = fresh[0]
        return {"usd": q["usd"], "used": [q["src"]], "rejected": stale, "at": q["at"], "conf": "low"}
    if len(fresh) == 2:
        a, b = fresh
        if abs(a["usd"] / b["usd"] - 1) <= OUTLIER:
            return {"usd": (a["usd"] + b["usd"]) / 2, "used": [a["src"], b["src"]], "rejected": stale,
                    "at": min(a["at"], b["at"]), "conf": "medium"}
        keep = min(fresh, key=lambda q: abs(q["usd"] - last)) if last else next((q for q in fresh if q["src"] == "gold-api"), a)
        return {"usd": keep["usd"], "used": [keep["src"]], "rejected": stale + [q["src"] for q in fresh if q is not keep],
                "at": keep["at"], "conf": "low"}
    m = statistics.median(q["usd"] for q in fresh)
    ok = [q for q in fresh if abs(q["usd"] / m - 1) <= OUTLIER]
    bad = [q["src"] for q in fresh if q not in ok]
    return {"usd": statistics.median(q["usd"] for q in ok), "used": [q["src"] for q in ok], "rejected": stale + bad,
            "at": min(q["at"] for q in ok), "conf": "high" if len(ok) >= 3 else ("medium" if len(ok) == 2 else "low")}


def fetch_quotes(now, state=None):
    quotes = []
    for url, parse in GOLD_SOURCES:
        q = parse(http_json(url), now)
        quotes.append(q)
        if state is not None:
            src = state.setdefault("src", {})
            name = url.split("/")[2]
            sid = {"api.gold-api.com": "gold-api", "xaus.com": "xaus"}.get(name, "sq")
            src.setdefault(sid, {})["ok" if q else "fail"] = int(now * 1000)
    return quotes


# ---------------------------------------------------------------- market hours
def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    return dt.date(y, (h + l - 7 * m + 114) // 31, ((h + l - 7 * m + 114) % 31) + 1)


def is_holiday(d):
    return (d.month, d.day) in ((12, 25), (1, 1)) or d == easter(d.year) - dt.timedelta(days=2)


def market_state(ts):
    if FORCE_OPEN:
        return "open"
    t = dt.datetime.fromtimestamp(ts, NY)
    wd, h = t.weekday(), t.hour  # Mon=0 … Sun=6
    session = t.date() + dt.timedelta(days=1) if h >= 18 else t.date()
    if wd == 5 or (wd == 4 and h >= 17) or (wd == 6 and h < 18):
        return "weekend"
    if is_holiday(session):
        return "holiday"
    if h == 17:
        return "break"
    return "open"


def last_open_ts(now):
    """The last moment the market was open before `now` (5-min steps, at most 6 days back)."""
    t = now - (now % 300)
    for _ in range(6 * 288):
        if market_state(t - 1) == "open":
            return t
        t -= 300
    return now


# ---------------------------------------------------------------- FX (KWD) and silver
def kwd_rate():
    """USD→KWD from our own fx.json (CC0 daily data, already cross-checked by fx.py). Sanity 0.28–0.33."""
    r = (botlib.load("fx.json", {}) or {}).get("r", {}).get("KWD")
    v = r * AED_PER_USD if isinstance(r, (int, float)) else None
    return round(v, 5) if sane(v, 0.28, 0.33) else None


def silver(now):
    """Median of two keyless silver feeds (1 % agreement), else the single one."""
    vals = []
    j = http_json("https://api.gold-api.com/price/XAG")
    if isinstance(j, dict) and sane(j.get("price"), 5, 500):
        vals.append(float(j["price"]))
    q = p_swissquote(http_json("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAG/USD"),
                     now, 5, 500, "sq")
    if q:
        vals.append(q["usd"])
    if len(vals) == 2 and abs(vals[0] / vals[1] - 1) > 0.01:
        vals = vals[:1]   # disagree → trust the primary feed only
    return round(statistics.median(vals), 3) if vals else None


# ---------------------------------------------------------------- calibration
def spot_at(log, ts, tol=600):
    """Spot from our own 5-min log nearest to ts (within tol seconds)."""
    best = min(log, key=lambda r: abs(r[0] - ts), default=None)
    return best[1] if best and abs(best[0] - ts) <= tol else None


def calibrate(observations, log, per_usd, cc="AE"):
    """observations: [{"at": iso, "b24": .., "b22": .., "b21": .., "b18": ..}] read by a person from public boards."""
    pts = []
    for o in observations:
        ts = iso(o.get("at", ""))
        s = o.get("spot") or (spot_at(log, ts) if ts else None)
        if sane(s) and o.get("b24"):
            pts.append((s, o))
    if len(pts) < 3:
        return None
    prem = statistics.median(o["b24"] / (s / OZ * per_usd) - 1 for s, o in pts)
    if not -0.01 <= prem <= 0.06:
        return None
    ratio = {}
    for k in ("22", "21", "18"):
        r = [o[f"b{k}"] / o["b24"] for _, o in pts if o.get(f"b{k}")]
        if len(r) >= 3:
            ratio[k] = round(statistics.median(r), 4)
    return {"p24": round(prem, 4), "ratio": ratio or default_cal(cc)["ratio"], "n": len(pts),
            "at": max(o["at"] for _, o in pts)[:10]}


def pick_cal(cc, fresh, prev):
    """A fresh calibration wins; else the previous one only if it came from real readings (n >= 3);
    else the country's own default (an old copied default must never stick, e.g. UAE values for SA)."""
    if fresh:
        return fresh
    if prev and (prev.get("n") or 0) >= 3:
        return prev
    return default_cal(cc)


def load(path, default):
    return botlib.load(path, default)


# ---------------------------------------------------------------- one tick
def tick(state, now=None):
    now = now or time.time()
    market = market_state(now)
    prev = state.get("out") or {}
    quotes = []
    # closed market → zero spot calls, except one seed call when we have no price at all yet
    if market == "open" or not prev.get("spot"):
        quotes = fetch_quotes(now, state)
    c = consensus(quotes, now, state.get("last")) if quotes else None
    if c is None and quotes and market != "open":
        # seed on a closed market: the last close is older than MAX_AGE_S, accept it when the feeds agree
        ok = [q for q in quotes if q]
        if ok:
            m = statistics.median(q["usd"] for q in ok)
            agree = [q for q in ok if abs(q["usd"] / m - 1) <= OUTLIER]
            if len(agree) >= 2:
                # some feeds stamp a frozen weekend price with the current time: never claim a time after the close
                c = {"usd": statistics.median(q["usd"] for q in agree), "used": [q["src"] for q in agree],
                     "rejected": [q["src"] for q in ok if q not in agree],
                     "at": min(min(q["at"] for q in agree), last_open_ts(now)),
                     "conf": "high" if len(agree) >= 3 else "medium"}
    if c and market != "open":
        # some feeds stamp a frozen weekend/holiday price with the current time: never claim a time after the close
        c["at"] = min(c["at"], last_open_ts(now))
    if c:
        state["last"] = c["usd"]
        state["consensus"] = c
        state["log"] = [r for r in state.get("log", []) if now - r[0] <= 8 * 86400] + [[int(now), round(c["usd"], 2)]]
    cal_obs = load("calibration.json", {}).get("observations", {})
    kwd = (kwd_rate() if (not prev.get("kwd") or (market == "open" and int(now) % 3600 < 300)) else None) or prev.get("kwd")
    cal = {cc: pick_cal(cc, calibrate(obs, state.get("log", []), PEGS.get(COUNTRY_CUR.get(cc, "")) or kwd or 0.307, cc),
                        (prev.get("cal") or {}).get(cc)) for cc, obs in cal_obs.items()}
    at_ms = int(c["at"] * 1000) if c else prev.get("at")
    if at_ms and market != "open":
        at_ms = min(at_ms, int(last_open_ts(now) * 1000))
    out = {
        "v": 1,
        "spot": round(c["usd"], 2) if c else prev.get("spot"),
        "at": at_ms,                                                # SOURCE time (ms), not our run time
        "updated": dt.datetime.fromtimestamp((at_ms or now * 1000) / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "checked": int(now * 1000),                                 # heartbeat: when the bot last looked
        "n": len(c["used"]) if c else 0,
        "conf": c["conf"] if c else ("closed" if market != "open" else "none"),
        "used": c["used"] if c else [],
        "rejected": c["rejected"] if c else [],
        "market": market,
        "silver": (silver(now) if c else None) or prev.get("silver"),
        "kwd": kwd,
        "cal": cal,
        "src": state.get("src") or prev.get("src") or {},          # per-source last ok / fail (ms), internal ids
    }
    state["out"] = out
    return out


# ---------------------------------------------------------------- publish (orphan commit on `live`)
def publish(out, log_rows):
    return botlib.publish_orphan(LIVE_BRANCH, {
        "gold-live.json": json.dumps(out, ensure_ascii=False, separators=(",", ":")),
        "spot_log.json": json.dumps(log_rows, separators=(",", ":")),
    }, "live " + out["updated"], bot="gold-bot")


def code_updated():
    """True when scripts/ or calibration.json changed on the branch since this run checked out, so a fix
    reaches users within one tick instead of after the 5.5 h loop. Data-only commits do not count."""
    sha, ref = os.environ.get("GITHUB_SHA"), os.environ.get("GITHUB_REF_NAME")
    if not sha or not ref:
        return False
    try:
        import subprocess
        subprocess.run(["git", "fetch", "-q", "--depth=50", "origin", ref], capture_output=True, timeout=60)
        r = subprocess.run(["git", "diff", "--name-only", sha, "FETCH_HEAD", "--", "scripts", "calibration.json"],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def main(argv=None):
    global FORCE_OPEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, default=0, help="minutes to keep running")
    ap.add_argument("--every", type=int, default=300, help="seconds between ticks while the market is open")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force-open", action="store_true")
    ap.add_argument("--no-hourly", action="store_true", help="do not write gold.json")
    ap.add_argument("--no-watchdog", action="store_true")
    a = ap.parse_args(argv)
    FORCE_OPEN = a.force_open

    prev_out = botlib.read_branch_file(LIVE_BRANCH, "gold-live.json") or load("_prev/gold-live.json", {}) or {}
    prev_log = botlib.read_branch_file(LIVE_BRANCH, "spot_log.json") or load("_prev/spot_log.json", []) or []
    state = {"out": prev_out, "last": prev_out.get("spot"), "log": prev_log, "src": prev_out.get("src") or {}}
    end = time.time() + a.loop * 60
    last_hour, last_watch = None, 0.0
    while True:
        out = tick(state)
        print(json.dumps({k: out[k] for k in ("spot", "updated", "n", "conf", "used", "rejected", "market", "silver", "kwd")}), flush=True)
        if a.dry:
            print(json.dumps(out, ensure_ascii=False, indent=1))
        else:
            publish(out, state["log"])
        # hourly gold.json (old app versions, notifications, history) from the SAME consensus
        hour = time.strftime("%Y-%m-%d %H", time.gmtime())
        if not a.no_hourly and state.get("consensus") and hour != last_hour and out["market"] == "open":
            try:
                import gold_hourly
                gold_hourly.run(state["consensus"], out.get("silver"), dry=a.dry)
                last_hour = hour
            except Exception as e:
                botlib.log("hourly gold.json failed:", type(e).__name__, e)
        elif not a.no_hourly and out["market"] != "open" and hour != last_hour \
                and 5 <= time.gmtime().tm_hour < 8:      # 09:00–12:00 Dubai: the morning summary on a closed market
            try:
                import gold_hourly
                gold_hourly.run(None, None, dry=a.dry, closed=True)
                last_hour = hour
            except Exception as e:
                botlib.log("morning summary failed:", type(e).__name__, e)
        # watchdog for every other bot, every 15 min
        if not a.no_watchdog and not a.dry and time.time() - last_watch >= 15 * 60:
            try:
                import watchdog
                watchdog.heal(caller="gold-live.yml")
            except Exception as e:
                botlib.log("watchdog failed:", type(e).__name__, e)
            last_watch = time.time()
        wait = a.every if out["market"] == "open" else 15 * 60
        if a.once or a.loop <= 0 or time.time() + wait > end:
            break
        if not a.dry and code_updated():
            botlib.log("new code on the branch: ending this loop so the chained run picks it up")
            break
        time.sleep(wait)
    # always chain: this loop is also the heartbeat that watches the other bots
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write(f"chain={'no' if (a.once or a.dry) else 'yes'}\n")


if __name__ == "__main__":
    main()
