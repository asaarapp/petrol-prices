#!/usr/bin/env python3
"""watchdog.py — self-healing + health for every price bot (data-reliability round, 12 Dec 2026).

Runs every 15 min from two independent places (they watch each other):
  • inside the gold-live loop (always running, re-dispatches itself), and
  • watchdog.yml (staggered crons; restarts the gold-live chain if it ever stops).

Each run:
  1. reads every published file straight from the remote branches (never a stale local checkout)
  2. decides what is stale and re-dispatches the owning workflow (max once per 30 min per workflow,
     never when a run of it is already queued or running → no storms, no minute burn)
  3. once a day: a self-check against independent references
       gold     → a published UAE retail board (24K), compared with spot × FX × calibrated premium
       currency → the ECB euro reference rates (second provider)
       petrol   → the price-setter's own page where one exists (Aramco list), and period/staleness rules
       products → the product database the app queries and our hosted pages answer
  4. writes one status file per app to the `status` branch (one orphan commit, no history)
  5. opens ONE GitHub issue per real, persistent problem (deduplicated by title, formal Arabic, no emoji)
     and closes it by itself when the problem clears. A doubtful number is never published by any bot:
     the last verified value stays, with its date.
"""
import argparse, datetime as dt, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import botlib  # noqa: E402
from botlib import parse_time, utcnow, iso_utc  # noqa: E402

STATUS_BRANCH = os.environ.get("STATUS_BRANCH") or ("status" if botlib.ON_MAIN else "status-test")
LIVE_BRANCH = os.environ.get("LIVE_BRANCH") or ("live" if botlib.ON_MAIN else "live-test")
RAW = "https://raw.githubusercontent.com/asaarapp/petrol-prices/"
REDISPATCH_MIN = 30
OZ = 31.1034768
AED_PER_USD = 3.6725
GOLD_BOARD_TOL = 0.015     # 24K estimate vs published board (board moves in steps, a few times a day)
FX_TOL = 0.025             # our daily rate vs the ECB reference
PETROL_FILES = {"AE": "prices.json", "SA": "prices_sa.json", "QA": "prices_qa.json",
                "OM": "prices_om.json", "KW": "prices_kw.json", "BH": "prices_bh.json"}
COUNTRY_AR = {"AE": "الإمارات", "SA": "السعودية", "QA": "قطر", "OM": "عُمان", "KW": "الكويت", "BH": "البحرين"}


def age_min(t, now):
    return None if t is None else round((now - t).total_seconds() / 60, 1)


def read(branch, name):
    return botlib.read_branch_file(branch, name)


def market(now):
    import gold_live
    return gold_live.market_state(now.timestamp())


# ====================================================================== freshness (every run)
def check_gold(now, problems, heal):
    st = {"app": "gold", "data": [], "sources": {}}
    live = read(LIVE_BRANCH, "gold-live.json") or {}
    gj = read(botlib.BRANCH, "gold.json") or {}
    mk = market(now)
    st["market"] = mk
    checked = parse_time(live.get("checked"))
    price_t = parse_time(live.get("at"))
    lim_checked = 20 if mk == "open" else 45
    fresh_checked = checked is not None and age_min(checked, now) <= lim_checked
    fresh_price = mk != "open" or (price_t is not None and age_min(price_t, now) <= 15)
    st["data"].append({"file": "gold-live.json", "url": RAW + LIVE_BRANCH + "/gold-live.json",
                       "price_time": iso_utc(price_t) if price_t else None, "checked_at": iso_utc(checked) if checked else None,
                       "age_min": age_min(price_t, now), "limit_min": 15 if mk == "open" else None,
                       "fresh": bool(fresh_checked and fresh_price), "verified": (live.get("n") or 0) >= 2 or mk != "open",
                       "sources_agreeing": live.get("n"), "confidence": live.get("conf")})
    for sid, v in (live.get("src") or {}).items():
        st["sources"][sid] = {"last_ok": iso_utc(parse_time(v.get("ok"))) if v.get("ok") else None,
                              "last_fail": iso_utc(parse_time(v.get("fail"))) if v.get("fail") else None}
    if not fresh_checked:
        heal.append(("gold-live.yml", f"gold-live.json not checked for {age_min(checked, now)} min"))
    if mk == "open" and fresh_checked and not fresh_price:
        problems.append(("gold_sources", 6, "تنبيه بيانات: تعذّر الحصول على سعر ذهب مؤكَّد من المصادر",
                         "السوق العالمي مفتوح، لكن الروبوت لم يحصل على قراءة حديثة متفقة من مصدرين خلال آخر ساعة ونصف.\n"
                         "لم يُنشر أي رقم غير مؤكَّد، ويعرض التطبيق آخر سعر متحقَّق منه مع وقته.\n\n"
                         f"آخر سعر مؤكَّد: {live.get('spot')} دولار للأونصة في {live.get('updated')}.\n"
                         f"حالة المصادر (داخلية): {json.dumps(live.get('src'), ensure_ascii=False)}"))
    if not checked or age_min(checked, now) > 90:
        problems.append(("gold_live_down", 3, "تنبيه بيانات: توقف تحديث سعر الذهب المباشر",
                         f"آخر فحص لملف السعر المباشر قبل {age_min(checked, now)} دقيقة، رغم محاولات إعادة التشغيل التلقائية.\n"
                         "راجع صفحة Actions لسير العمل gold-live.yml."))
    # hourly file
    gt = parse_time(gj.get("at")) or parse_time(gj.get("updated"))
    lim = 130 if mk == "open" else None
    fresh = lim is None or (gt is not None and age_min(gt, now) <= lim)
    st["data"].append({"file": "gold.json", "url": RAW + "main/gold.json", "price_time": iso_utc(gt) if gt else None,
                       "checked_at": gj.get("checked_at"), "age_min": age_min(gt, now), "limit_min": lim,
                       "fresh": fresh, "verified": gj.get("verified", None)})
    if not fresh and fresh_checked:
        heal.append(("gold.yml", f"gold.json {age_min(gt, now)} min old while the market is open"))
    st["_live"], st["_gold"] = live, gj
    return st


def check_currency(now, problems, heal):
    st = {"app": "currency", "data": [], "sources": {}}
    fx = read(botlib.BRANCH, "fx.json") or {}
    checked = parse_time(fx.get("checked_at")) or parse_time(fx.get("updated_ms"))
    src_day = parse_time(fx.get("src_date"))
    src_age_d = None if src_day is None else (now - src_day).days
    fresh = checked is not None and age_min(checked, now) <= 180
    st["data"].append({"file": "fx.json", "url": RAW + "main/fx.json", "price_date": fx.get("src_date"),
                       "checked_at": iso_utc(checked) if checked else None, "age_min": age_min(checked, now),
                       "limit_min": 180, "fresh": fresh and (src_age_d is not None and src_age_d <= 2),
                       "verified": fx.get("verified"), "held": fx.get("held", []), "xcheck": fx.get("xcheck")})
    if not fresh:
        heal.append(("fx.yml", f"fx.json not checked for {age_min(checked, now)} min"))
    if src_age_d is not None and src_age_d > 3:
        problems.append(("fx_source_old", 2, "تنبيه بيانات: مصدر أسعار العملات لم يتحدث منذ أكثر من ثلاثة أيام",
                         f"تاريخ آخر أسعار منشورة من المصدر: {fx.get('src_date')}.\n"
                         "يعرض التطبيق آخر أسعار متحقَّق منها مع تاريخها. إن استمر التوقف فيلزم مصدر بديل."))
    held = fx.get("held_since") or {}
    old_held = {c: d for c, d in held.items() if parse_time(d) and (now - parse_time(d)).days >= 4}
    if old_held:
        problems.append(("fx_held", 1, "تنبيه بيانات: عملات محجوزة على آخر قيمة متحقَّق منها",
                         "قفز سعر هذه العملات قفزة كبيرة ولم يؤكدها مصدر ثانٍ، فبقيت على آخر قيمة متحقَّق منها:\n" +
                         "\n".join(f"- {c}: منذ {d}" for c, d in sorted(old_held.items())) +
                         "\n\nتُقبل القيمة الجديدة تلقائيًا إذا ثبتت ثلاثة أيام ولم يكن للعملة مصدر ثانٍ، أو إذا وافقها المصدر الثاني. "
                         "استمرار الحجز يعني تعارضًا بين المصدرين يحتاج مراجعة."))
    g = fx.get("guard") or {}
    gt = parse_time(g.get("at"))
    if gt and (src_day is None or gt.date() > src_day.date() + dt.timedelta(days=1)) and age_min(gt, now) < 180:
        problems.append(("fx_guard", 4, "تنبيه بيانات: رفض الحارس أسعار العملات الجديدة",
                         f"السبب: {g.get('reason')}\nبقيت الأسعار السابقة منشورة مع تاريخها ({fx.get('src_date')})."))
    st["_fx"] = fx
    return st


def check_petrol(now, problems, heal):
    import auto_prices as ap
    st = {"app": "petrol", "data": [], "sources": {}}
    stale_any = False
    for code, name in PETROL_FILES.items():
        d = read(botlib.BRANCH, name) or {}
        cfg = ap.COUNTRIES[code]
        local = ap.local(cfg, now.replace(tzinfo=None))
        checked = parse_time(d.get("checked_at"))
        fp = ap.file_period(d)
        exp = ap.expected_period(code, local)
        behind = fp is None or fp < exp
        fresh = checked is not None and age_min(checked, now) <= 6 * 60 and not behind
        stale_any = stale_any or checked is None or age_min(checked, now) > 6 * 60
        st["data"].append({"file": name, "country": code, "url": RAW + "main/" + name, "period": d.get("period"),
                           "expected_period": ap.period_str(exp), "checked_at": d.get("checked_at"),
                           "age_min": age_min(checked, now), "limit_min": 360, "fresh": fresh,
                           "verified": d.get("verified"), "unverified_grades": d.get("unverified_grades", [])})
        window = ap.active(code, cfg, d, local)
        if behind and not window:
            problems.append((f"petrol_behind_{code}", 2, f"تنبيه بيانات: أسعار الوقود في {COUNTRY_AR[code]} لم تُؤكَّد للفترة الحالية",
                             f"الملف {name} يحمل الفترة {d.get('period') or d.get('month')}، والمتوقع {ap.period_str(exp)}.\n"
                             "لم يُنشر رقم غير مؤكَّد. بعد التأكد من مصدرين، عدّل الملف يدويًا أو انتظر إعلان الجهة الرسمية."))
    oil = read(botlib.BRANCH, "oil.json") or {}
    oc = parse_time(oil.get("checked_at"))
    od = parse_time(oil.get("date"))
    st["data"].append({"file": "oil.json", "url": RAW + "main/oil.json", "price_date": oil.get("date"),
                       "checked_at": oil.get("checked_at"), "age_min": age_min(oc, now), "limit_min": 30 * 60,
                       "fresh": oc is not None and age_min(oc, now) <= 30 * 60 and od is not None and (now - od).days <= 10,
                       "verified": oil.get("source") == "EIA"})
    if oc is None or age_min(oc, now) > 30 * 60:
        heal.append(("oil.yml", f"oil.json not checked for {age_min(oc, now)} min"))
    if od is not None and (now - od).days > 10:
        problems.append(("oil_old", 2, "تنبيه بيانات: سعر النفط لم يتحدث منذ أكثر من عشرة أيام",
                         f"آخر يوم تداول في الملف: {oil.get('date')}. السلسلة الحكومية تتأخر عادة من ثلاثة إلى سبعة أيام."))
    if stale_any:
        heal.append(("auto-prices.yml", "a fuel file has not been checked for 6 h"))
    else:
        for code, cfg in ap.COUNTRIES.items():
            d = read(botlib.BRANCH, cfg["file"]) or {}
            if ap.active(code, cfg, d, ap.local(cfg, now.replace(tzinfo=None))):
                heal.append(("auto-prices.yml", f"announcement window open for {code}"))
                break
    return st


# ====================================================================== daily self-check (independent references)
def board_from_page(html_text):
    """Latest of TODAY's published fixes. The table header is «morning afternoon evening yesterday», but on
    some days fewer columns are filled: the LAST value is always yesterday, the ones before it are today's."""
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_text or "")
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t)
    m = re.search(r"24K ((?:[\d.]+ )+)22K ((?:[\d.]+ )+)21K", t)
    if not m:
        return None

    def latest(group):
        vals = [float(x) for x in group.split()]
        today = [v for v in vals[:-1] if v > 0] if len(vals) >= 2 else vals
        return today[-1] if today else None

    b24, b22 = latest(m.group(1)), latest(m.group(2))
    return {"24": b24, "22": b22} if b24 and 200 < b24 < 2000 else None


def selfcheck_gold(gstat, problems, now):
    live = gstat.get("_live") or {}
    spot = live.get("spot")
    cal = (live.get("cal") or {}).get("AE") or {"p24": 0.019, "ratio": {"22": 0.9259}}
    res = {"at": iso_utc(now), "ref": "published UAE retail board"}
    board = board_from_page(botlib.http("https://www.khaleejtimes.com/gold-forex", "text", tries=2,
                                        headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"}))
    if not board or not spot:
        res.update(ok=None, note="reference unavailable")
        problems.append(("gold_ref_unavailable", 7, "تنبيه بيانات: تعذّر الفحص المرجعي اليومي للذهب منذ أسبوع",
                         "لم تُقرأ لوحة الأسعار المنشورة لسبعة أيام متتالية (ربما تغيّر شكل الصفحة). الأسعار نفسها مستمرة."))
        return res
    est24 = spot / OZ * AED_PER_USD * (1 + cal["p24"])
    err = est24 / board["24"] - 1
    res.update(ok=abs(err) <= GOLD_BOARD_TOL, board24=board["24"], estimate24=round(est24, 2), err_pct=round(err * 100, 2),
               spot=spot, p24=cal["p24"])
    gj = gstat.get("_gold") or {}
    if gj.get("usd_oz") and abs(gj["usd_oz"] / spot - 1) > 0.02 and gstat.get("market") == "open":
        res["hourly_vs_live_pct"] = round((gj["usd_oz"] / spot - 1) * 100, 2)
    if not res["ok"]:
        problems.append(("gold_board", 2, "تنبيه بيانات: فرق غير طبيعي بين تقدير الذهب ولوحة الأسعار المنشورة",
                         f"عيار ٢٤ المنشور: {board['24']} درهم، وتقديرنا: {round(est24, 2)} درهم، والفرق {round(err * 100, 2)}٪ "
                         f"(الحد المقبول {GOLD_BOARD_TOL * 100}٪) في فحصين يوميين متتاليين.\n"
                         f"السعر العالمي المستخدم: {spot} دولار، والهامش المعاير: {cal['p24']}.\n"
                         "راجع المعايرة في calibration.json أو مصادر السعر العالمي."))
    return res


def selfcheck_fx(fstat, problems, now):
    import fx
    fxd = fstat.get("_fx") or {}
    day, ref = fx.parse_ecb(botlib.http(fx.ECB_URL, "text"))
    res = {"at": iso_utc(now), "ref": "ECB euro reference rates", "ref_date": day}
    if not ref or not fxd.get("r"):
        res.update(ok=None, note="reference unavailable")
        problems.append(("fx_ref_unavailable", 7, "تنبيه بيانات: تعذّر الفحص المرجعي اليومي للعملات منذ أسبوع",
                         "لم تُقرأ الأسعار المرجعية للمصدر الثاني لسبعة أيام متتالية. الأسعار نفسها مستمرة."))
        return res
    held = set(fxd.get("held", []))
    devs = {c: round((fxd["r"][c] / v - 1) * 100, 2) for c, v in ref.items()
            if c in fxd["r"] and c not in held and isinstance(fxd["r"][c], (int, float)) and v > 0}
    bad = {c: d for c, d in devs.items() if abs(d) > FX_TOL * 100}
    res.update(ok=not bad, n=len(devs), max_abs_dev_pct=max((abs(d) for d in devs.values()), default=None), over=bad)
    if bad:
        problems.append(("fx_ref", 2, "تنبيه بيانات: فرق غير طبيعي بين أسعار العملات والمصدر المرجعي",
                         "العملات التي يزيد فرقها عن " + str(FX_TOL * 100) + "٪ في فحصين يوميين متتاليين:\n" +
                         "\n".join(f"- {c}: {d}٪" for c, d in sorted(bad.items())) +
                         f"\n\nتاريخ أسعارنا: {fxd.get('src_date')}، وتاريخ المرجع: {day}."))
    return res


def selfcheck_petrol(problems, now):
    import auto_prices as ap
    res = {"at": iso_utc(now), "ref": "price-setter pages where available"}
    d = read(botlib.BRANCH, "prices_sa.json") or {}
    cfg = ap.COUNTRIES["SA"]
    fp = ap.file_period(d)
    current = [d.get(k) for k in ap.KEYS]
    try:
        readings = ap.primary_readings(cfg, fp, current) if fp else []
    except Exception as e:
        readings = []
        res["note"] = f"SA page read failed: {type(e).__name__}"
    if readings:
        p = readings[0][0]
        diff = [k for k, a, b in zip(ap.KEYS, p, current) if a is not None and b is not None and abs(a - b) > 1e-6]
        res["SA"] = {"ok": not diff, "page": p, "file": current}
        if diff:
            problems.append(("petrol_ref_SA", 2, "تنبيه بيانات: أسعار الوقود في السعودية تختلف عن صفحة الجهة المسعِّرة",
                             f"الصفحة: {p}\nالملف: {current}\nالأنواع المختلفة: {', '.join(diff)}"))
    else:
        res["SA"] = {"ok": None, "note": "page does not state the file's month (normal right after a new list)"}
    res["ok"] = all(v.get("ok") is not False for v in res.values() if isinstance(v, dict))
    return res


def selfcheck_products(problems, now):
    res = {"at": iso_utc(now), "ref": "endpoints the app uses"}
    off = botlib.http("https://world.openfoodfacts.org/api/v2/product/3017620422003.json?fields=code", "json", tries=2)
    res["product_db"] = bool(off and off.get("code"))
    pages = {}
    for p in ("products-privacy.html", "products-terms.html", "l.html", "go.html"):
        pages[p] = botlib.http("https://asaarapp.github.io/petrol-prices/" + p, "text", tries=2) is not None
    res["pages"] = pages
    res["ok"] = res["product_db"] and all(pages.values())
    if not res["product_db"]:
        problems.append(("products_db", 3, "تنبيه بيانات: قاعدة بيانات المنتجات لا تستجيب منذ ثلاثة أيام",
                         "البحث بالباركود في تطبيق المنتجات يعتمد عليها؛ بقية التطبيق يعمل."))
    if not all(pages.values()):
        problems.append(("products_pages", 2, "تنبيه بيانات: صفحات تطبيق المنتجات لا تفتح",
                         "الصفحات المتأثرة: " + ", ".join(p for p, ok in pages.items() if not ok)))
    return res


# ====================================================================== main
def heal(caller=None, daily=False, dry=False):
    now = utcnow()
    state = read(STATUS_BRANCH, "_state.json") or {}
    state.setdefault("dispatched", {})
    state.setdefault("fails", {})
    problems, actions = [], []
    stats = {}
    for name, fn in (("gold", check_gold), ("currency", check_currency), ("petrol", check_petrol)):
        try:
            stats[name] = fn(now, problems, actions)
        except Exception as e:
            botlib.log("check failed", name, type(e).__name__, e)
            stats[name] = {"app": name, "error": f"{type(e).__name__}: {e}"}
    stats["products"] = {"app": "products", "data": [], "note": "no server data: prices are entered by users; the app looks products up directly"}

    # cross-watch: the gold-live chain must always be running; the cron watchdog must have run recently
    if caller != "gold-live.yml":
        if botlib.run_active("gold-live.yml") is False:
            actions.append(("gold-live.yml", "heartbeat chain not running"))
    else:
        last = botlib.last_run_time("watchdog.yml")
        if last is None or age_min(last, now) > 90:
            actions.append(("watchdog.yml", f"cron watchdog last ran {age_min(last, now)} min ago"))

    # daily self-check
    last_sc = parse_time(state.get("selfcheck_at"))
    daily_due = daily or last_sc is None or age_min(last_sc, now) > 20 * 60
    sc = state.get("selfcheck", {})
    daily_problems = []
    if daily_due:
        for key, fn in (("gold", lambda: selfcheck_gold(stats.get("gold", {}), daily_problems, now)),
                        ("currency", lambda: selfcheck_fx(stats.get("currency", {}), daily_problems, now)),
                        ("petrol", lambda: selfcheck_petrol(daily_problems, now)),
                        ("products", lambda: selfcheck_products(daily_problems, now))):
            try:
                sc[key] = fn()
            except Exception as e:
                sc[key] = {"at": iso_utc(now), "ok": None, "note": f"{type(e).__name__}: {e}"}
        state["selfcheck_at"] = iso_utc(now)
        state["selfcheck"] = sc

    # heal (dedupe per workflow, cooldown, never while a run is queued/running)
    done = set()
    for wf, why in actions:
        if wf in done:
            continue
        done.add(wf)
        last = parse_time(state["dispatched"].get(wf))
        if last and age_min(last, now) < REDISPATCH_MIN:
            botlib.log("heal skipped (cooldown)", wf, why)
            continue
        if wf != "gold-live.yml" and botlib.run_active(wf):
            botlib.log("heal skipped (already running)", wf, why)
            continue
        botlib.log("heal:", wf, "-", why)
        if not dry and botlib.dispatch(wf):
            state["dispatched"][wf] = iso_utc(now)

    # issues: freshness problems count per run, daily problems count per daily run
    fails = state["fails"]
    active_keys = set()
    titles = {}
    for key, need, title, body in problems + daily_problems:
        active_keys.add(key)
        titles[key] = title
        state.setdefault("needs", {})[key] = need
        if key.startswith(("gold_board", "fx_ref", "petrol_ref", "products_", "gold_ref", "fx_ref_")) and not daily_due:
            continue
        fails[key] = fails.get(key, 0) + 1
        if fails[key] >= need and not dry:
            botlib.upsert_issue(title, body + "\n\n---\nأُنشئ تلقائيًا بواسطة الرقيب (scripts/watchdog.py). "
                                "يُغلق تلقائيًا عند زوال المشكلة.")
    state.setdefault("titles", {}).update(titles)
    daily_keys = ("gold_board", "fx_ref", "petrol_ref", "products_", "gold_ref", "fx_ref_")
    for key in list(fails):
        if key in active_keys:
            continue
        if key.startswith(daily_keys) and not daily_due:
            continue      # a daily check that did not run this time cannot clear its problem
        if fails[key] and not dry:
            t = state["titles"].get(key)
            if t:
                botlib.close_issue(t, "زالت المشكلة: عادت القيم ضمن الحدود في آخر فحص.")
        fails.pop(key, None)

    open_keys = {k for k, n in fails.items() if n >= state.get("needs", {}).get(k, 1)}
    # status files (one per app) + summary
    out = {}
    summary = {"generated_at": iso_utc(now), "apps": {}}
    for name, s in stats.items():
        s = {k: v for k, v in s.items() if not k.startswith("_")}
        data = s.get("data", [])
        s["generated_at"] = iso_utc(now)
        s["selfcheck"] = sc.get(name)
        s["open_problems"] = sorted({state["titles"][k] for k in open_keys if k in state.get("titles", {}) and
                                     ((k.startswith("gold") and name == "gold") or (k.startswith("fx") and name == "currency") or
                                      (k.startswith(("petrol", "oil")) and name == "petrol") or (k.startswith("products") and name == "products"))})
        s["overall"] = "error" if s.get("error") else ("stale" if any(d.get("fresh") is False for d in data)
                                                        else ("attention" if s["open_problems"] else "ok"))
        out[f"{name}.json"] = json.dumps(s, ensure_ascii=False, indent=1)
        summary["apps"][name] = s["overall"]
    out["summary.json"] = json.dumps(summary, ensure_ascii=False, indent=1)
    out["_state.json"] = json.dumps(state, ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if dry:
        for k, v in out.items():
            print("=====", k, "\n", v[:3000])
    else:
        botlib.publish_orphan(STATUS_BRANCH, out, "status " + iso_utc(now), bot="watchdog-bot")
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--daily", action="store_true", help="force the self-check now")
    ap.add_argument("--dry", action="store_true", help="no dispatch, no issue, no push; print everything")
    a = ap.parse_args()
    heal(caller="watchdog.yml", daily=a.daily, dry=a.dry)


if __name__ == "__main__":
    main()
