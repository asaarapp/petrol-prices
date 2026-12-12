#!/usr/bin/env python3
"""gold_hourly.py — gold.json + gold_history.json (hourly file read by every app version) and gold push alerts.

Replaces the inline script of .github/workflows/gold.yml (data-reliability round, 12 Dec 2026):
  • spot = the 3-source consensus of gold_live.py (median, 0.5 % outlier reject). Yahoo / Stooq are gone.
  • INR / PKR from our own fx.json (CC0 data, cross-checked by fx.py). No other FX provider.
  • `updated` / `at` = the time of the price itself (source time), never our run time; `checked_at` = our check.
  • A new price that moves more than 8 % from the last published one in under 3 h is not published
    (kept with its date; the watchdog opens an issue if the file then goes stale).
  • The file format is unchanged (k uses the same karat ratios as before), so old app versions keep working.
  • Called by gold_live.py once an hour, or standalone by gold.yml (fallback path).
"""
import datetime as dt, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import botlib  # noqa: E402

OZ = 31.1034768
AED_PER_USD = 3.6725
TOLA = 11.6638
KARAT_RATIO = {"24": 1.0, "22": 0.9262, "21": 0.888, "18": 0.761}   # unchanged file convention (apps recompute)
UAE_PREMIUM = 1.0      # 9 Dec 2026: world spot only, no invented local markup
INDIA_DUTY = 1.06
PK_PREMIUM = 1.0
MOVE_ALERT_PCT = 1.5
MAX_MOVE_3H = 0.08
DUBAI = dt.timezone(dt.timedelta(hours=4))


def q(v, step=0.25):
    return round(round(v / step) * step, 2)


def karats(usd_oz):
    g24 = usd_oz * AED_PER_USD / OZ * UAE_PREMIUM
    return {k: q(g24 * r) for k, r in KARAT_RATIO.items()}


def fx_rates():
    r = (botlib.load("fx.json", {}) or {}).get("r", {})
    try:
        inr, pkr = r["INR"] * AED_PER_USD, r["PKR"] * AED_PER_USD
        if 50 < inr < 200 and 150 < pkr < 600:
            return {"INR": round(inr, 6), "PKR": round(pkr, 6)}
    except Exception:
        pass
    return None


def build(c, silver_usd, now_utc, closed=False):
    """Writes gold.json + gold_history.json from consensus c. Returns (ok, messages)."""
    old = botlib.load("gold.json", {}) or {}
    hist = botlib.load("gold_history.json", {"note": "", "d": []}) or {"note": "", "d": []}
    now = now_utc.astimezone(DUBAI)
    today = now.strftime("%Y-%m-%d")
    messages = []
    alerted = dict(old.get("alerted", {}))

    if closed:
        # market closed: prices stay as they are (with their real date); only the morning summary, if due
        if 9 <= now.hour < 12 and alerted.get("daily") != today and old.get("k"):
            alerted["daily"] = today
            k = old["k"]
            messages += [
                ("gold_daily_ar", "☀️ سعر الذهب اليوم ➖", f"عيار ٢٤: {k['24']:.2f} • ٢٢: {k['22']:.2f} • ٢١: {k['21']:.2f} درهم"),
                ("gold_daily_en", "☀️ Gold price today ➖", f"24K: {k['24']:.2f} • 22K: {k['22']:.2f} • 21K: {k['21']:.2f} AED"),
            ]
            old["alerted"] = alerted
            botlib.save("gold.json", old)
            return True, messages
        return False, []

    gold = c["usd"]
    price_t = dt.datetime.fromtimestamp(c["at"], dt.timezone.utc)
    last_t = botlib.parse_time(old.get("at")) or botlib.parse_time(old.get("updated"))
    if last_t and price_t <= last_t:
        botlib.log("gold.json already holds this or a newer price")
        return False, []
    if old.get("usd_oz") and last_t and (price_t - last_t) < dt.timedelta(hours=3) \
            and abs(gold / old["usd_oz"] - 1) > MAX_MOVE_3H:
        botlib.log("guard: move", old["usd_oz"], "->", gold, "in under 3 h; not published")
        return False, []

    silver = silver_usd or old.get("silver_usd_oz")
    k = karats(gold)
    silver_g = round(silver * AED_PER_USD / OZ, 3) if silver else old.get("silver_g")
    price_local = price_t.astimezone(DUBAI)
    day = price_local.strftime("%Y-%m-%d")

    d = hist.get("d", [])
    if d and d[-1][0] == day:
        d[-1] = [day, k["24"], silver_g]
    elif not d or d[-1][0] < day:
        d.append([day, k["24"], silver_g])
    hist["d"] = d[-2000:]
    hist["note"] = "[date, gold 24K AED/gram, silver AED/gram] — daily"
    hist.setdefault("premium", UAE_PREMIUM)

    prev_row = next((r for r in reversed(d) if r[0] < day), None)
    prev24 = prev_row[1] if prev_row else k["24"]
    prev_s = prev_row[2] if prev_row else silver_g

    stamp = price_local.strftime("%Y-%m-%d %H")
    hours = [h for h in old.get("hours", []) if h[0] >= (price_local - dt.timedelta(hours=36)).strftime("%Y-%m-%d %H")]
    hours = [h for h in hours if h[0] != stamp] + [[stamp, k["24"]]]

    rates = fx_rates() or old.get("fx")
    home = old.get("home")
    if rates:
        inr_g = gold * rates["INR"] / OZ
        pkr_g = gold * rates["PKR"] / OZ
        home = {
            "india_24_10g": round(inr_g * 10 * INDIA_DUTY),
            "india_22_10g": round(inr_g * 10 * INDIA_DUTY * 0.9167),
            "pak_24_tola": round(pkr_g * TOLA * PK_PREMIUM),
            "pak_22_tola": round(pkr_g * TOLA * PK_PREMIUM * 0.9167),
            "india_24_aed_g": round(inr_g * INDIA_DUTY / rates["INR"] * AED_PER_USD, 2),
            "pak_24_aed_g": round(pkr_g * PK_PREMIUM / rates["PKR"] * AED_PER_USD, 2),
        }

    data = {
        "updated": price_local.strftime("%Y-%m-%d %H:%M"),       # time of the price itself (UAE)
        "at": int(c["at"] * 1000),                                 # same, epoch ms (Android reads it)
        "checked_at": botlib.iso_utc(now_utc),
        "source": "consensus",
        "n_sources": len(c.get("used", [])),
        "conf": c.get("conf"),
        "verified": len(c.get("used", [])) >= 2,
        "usd_oz": round(gold, 2),
        "silver_usd_oz": round(silver, 3) if silver else None,
        "k": k,
        "prev24": prev24,
        "silver_g": silver_g,
        "prev_silver_g": prev_s,
        "fx": rates,
        "home": home,
        "hours": hours,
        "alerted": alerted,
    }

    pct = (k["24"] - prev24) / prev24 * 100 if prev24 else 0
    direction = "up" if pct > 0 else "down"
    if abs(pct) >= MOVE_ALERT_PCT and alerted.get("move") != today + direction and day == today:
        alerted["move"] = today + direction
        arrow = "📈" if pct > 0 else "📉"
        word_ar = "ارتفع" if pct > 0 else "نزل"
        word_en = "up" if pct > 0 else "down"
        messages += [
            ("gold_move_ar", f"{arrow} الذهب {word_ar} {abs(pct):.1f}٪ اليوم", f"عيار ٢٤: {k['24']:.2f} درهم • عيار ٢٢: {k['22']:.2f} درهم"),
            ("gold_move_en", f"{arrow} Gold is {word_en} {abs(pct):.1f}% today", f"24K: AED {k['24']:.2f} • 22K: AED {k['22']:.2f}"),
        ]
    if 9 <= now.hour < 12 and alerted.get("daily") != today:     # cron/loop may miss 09:00 exactly
        alerted["daily"] = today
        sign = "⬆️" if pct > 0 else ("⬇️" if pct < 0 else "➖")
        messages += [
            ("gold_daily_ar", f"☀️ سعر الذهب اليوم {sign}", f"عيار ٢٤: {k['24']:.2f} • ٢٢: {k['22']:.2f} • ٢١: {k['21']:.2f} درهم"),
            ("gold_daily_en", f"☀️ Gold price today {sign}", f"24K: {k['24']:.2f} • 22K: {k['22']:.2f} • 21K: {k['21']:.2f} AED"),
        ]

    botlib.save("gold.json", data)
    botlib.save("gold_history.json", hist, compact=True)
    botlib.log("gold.json", data["updated"], k, "n", data["n_sources"], "pct", round(pct, 2))
    return True, messages + country_messages(messages, gold, k)


def country_messages(messages, gold, k):
    fxr = (botlib.load("fx.json", {}) or {}).get("r", {})
    others = {"sa": ("SAR", "ريال"), "kw": ("KWD", "دينار"), "qa": ("QAR", "ريال"), "bh": ("BHD", "دينار"),
              "om": ("OMR", "ريال"), "eg": ("EGP", "جنيه"), "jo": ("JOD", "دينار"), "iq": ("IQD", "دينار"),
              "ma": ("MAD", "درهم"), "tn": ("TND", "دينار")}
    base = (gold * AED_PER_USD / OZ) / k["24"] if k.get("24") else 0
    extra = []
    for cc, (cur, cur_ar) in others.items():
        rate = fxr.get(cur)
        if not rate or not base:
            continue
        kc = {kk: v * base * rate for kk, v in k.items()}
        fmt = (lambda v: f"{v:,.0f}") if rate > 50 else (lambda v: f"{v:.2f}")
        for topic, title, _ in messages:
            t = topic.replace("gold_", f"gold_{cc}_", 1).replace(f"gold_{cc}_move_", f"gold_move_{cc}_").replace(f"gold_{cc}_daily_", f"gold_daily_{cc}_")
            if topic == "gold_move_ar":
                body = f"عيار ٢٤: {fmt(kc['24'])} {cur_ar} • عيار ٢٢: {fmt(kc['22'])} {cur_ar}"
            elif topic == "gold_move_en":
                body = f"24K: {cur} {fmt(kc['24'])} • 22K: {cur} {fmt(kc['22'])}"
            elif topic == "gold_daily_ar":
                body = f"عيار ٢٤: {fmt(kc['24'])} • ٢٢: {fmt(kc['22'])} • ٢١: {fmt(kc['21'])} {cur_ar}"
            elif topic == "gold_daily_en":
                body = f"24K: {fmt(kc['24'])} • 22K: {fmt(kc['22'])} • 21K: {fmt(kc['21'])} {cur}"
            else:
                continue
            extra.append((t, title, body))
    return extra


def send(messages):
    key = os.environ.get("FIREBASE_KEY")
    if not messages or not key or not botlib.ON_MAIN:
        botlib.log("push skipped:", len(messages), "messages")
        return
    import requests
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(key)
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    creds.refresh(Request())
    url = f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send"
    for topic, title, body in messages:
        r = requests.post(url, timeout=30, headers={"Authorization": "Bearer " + creds.token},
                          json={"message": {"topic": topic, "notification": {"title": title, "body": body},
                                            "android": {"priority": "HIGH", "notification": {"channel_id": "gold"}}}})
        print(topic, r.status_code, r.text[:120])


def run(c, silver_usd, dry=False, closed=False):
    """Build + commit gold.json from consensus c (None with closed=True). Pushes only after the commit landed."""
    now = botlib.utcnow()
    box = {}

    def b():
        ok, msgs = build(c, silver_usd, now, closed)
        box["msgs"] = msgs
        return ok

    if dry:
        b()
        botlib.log("dry run:", len(box.get("msgs", [])), "messages")
        return
    if botlib.commit_regen(["gold.json", "gold_history.json"], "Gold prices update", b, bot="gold-bot"):
        send(box.get("msgs", []))


def main():
    import gold_live
    dry = "--dry" in sys.argv
    gold_live.FORCE_OPEN = "--force-open" in sys.argv
    now = botlib.utcnow().timestamp()
    if "--if-stale" in sys.argv:
        lim = float(sys.argv[sys.argv.index("--if-stale") + 1])
        old = botlib.load("gold.json", {}) or {}
        t = botlib.parse_time(old.get("at")) or botlib.parse_time(old.get("updated"))
        if t and (now - t.timestamp()) / 60 <= lim:
            botlib.log("gold.json is fresh (the gold-live loop is writing it); nothing to do")
            return
    if gold_live.market_state(now) != "open":
        run(None, None, dry=dry, closed=True)
        return
    c = gold_live.consensus(gold_live.fetch_quotes(now), now)
    if not c:
        botlib.log("no fresh agreeing source; gold.json kept as it is")
        return
    run(c, gold_live.silver(now), dry=dry)


if __name__ == "__main__":
    main()
