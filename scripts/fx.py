"""fx.py — daily currency rates for the Currency app (fx.json + fx_history.json).

Moved out of .github/workflows/fx.yml (12 Dec 2026, data-reliability round) and hardened:
  • retries with backoff on every fetch
  • second, independent provider: the ECB euro reference rates (official, free) cross-check every currency
    the ECB publishes; a currency that jumps AND disagrees with the ECB is HELD at its last verified value
    (listed in "held" with "held_since"), never published
  • a currency without a second provider that jumps more than 10 % in a day is held the same way
  • checked_at / verified / xcheck fields; on a guard rejection only "guard" + "checked_at" are written
  • --dry: fetch and print, write nothing, send nothing
"""
import json, os, sys, datetime, time, re

DRY = "--dry" in sys.argv or bool(os.environ.get("DRY_RUN"))

try:
    import requests
except ImportError:  # للتجربة بدون نت
    requests = None

# ================= الإعدادات =================
AED_PER_USD = 3.6725     # الدرهم مربوط بالدولار

# العملات (كم تساوي ١ درهم) + أسماؤها للإشعارات
CUR = {
    "INR": ("الروبية الهندية", "Indian Rupee", "روبية", "INR"),
    "PKR": ("الروبية الباكستانية", "Pakistani Rupee", "روبية", "PKR"),
    "PHP": ("البيسو الفلبيني", "Philippine Peso", "بيسو", "PHP"),
    "BDT": ("التاكا البنغلاديشية", "Bangladeshi Taka", "تاكا", "BDT"),
    "EGP": ("الجنيه المصري", "Egyptian Pound", "جنيه", "EGP"),
    "NPR": ("الروبية النيبالية", "Nepalese Rupee", "روبية", "NPR"),
    "LKR": ("الروبية السريلانكية", "Sri Lankan Rupee", "روبية", "LKR"),
    "IDR": ("الروبية الإندونيسية", "Indonesian Rupiah", "روبية", "IDR"),
    "AFN": ("الأفغاني", "Afghan Afghani", "أفغاني", "AFN"),
    "JOD": ("الدينار الأردني", "Jordanian Dinar", "دينار", "JOD"),
    "MAD": ("الدرهم المغربي", "Moroccan Dirham", "درهم مغربي", "MAD"),
    "TND": ("الدينار التونسي", "Tunisian Dinar", "دينار", "TND"),
    "KES": ("الشلن الكيني", "Kenyan Shilling", "شلن", "KES"),
    "UGX": ("الشلن الأوغندي", "Ugandan Shilling", "شلن", "UGX"),
    "ETB": ("البير الإثيوبي", "Ethiopian Birr", "بير", "ETB"),
    "NGN": ("النايرا النيجيرية", "Nigerian Naira", "نايرا", "NGN"),
    "CNY": ("اليوان الصيني", "Chinese Yuan", "يوان", "CNY"),
    "TRY": ("الليرة التركية", "Turkish Lira", "ليرة", "TRY"),
    "RUB": ("الروبل الروسي", "Russian Ruble", "روبل", "RUB"),
    "SAR": ("الريال السعودي", "Saudi Riyal", "ريال", "SAR"),
    "OMR": ("الريال العماني", "Omani Rial", "ريال", "OMR"),
    "KWD": ("الدينار الكويتي", "Kuwaiti Dinar", "دينار", "KWD"),
    # ➕ جاليات كبيرة في الإمارات
    "SDG": ("الجنيه السوداني", "Sudanese Pound", "جنيه سوداني", "SDG"),
    "YER": ("الريال اليمني", "Yemeni Rial", "ريال يمني", "YER"),
    "SYP": ("الليرة السورية", "Syrian Pound", "ليرة سورية", "SYP"),
    "LBP": ("الليرة اللبنانية", "Lebanese Pound", "ليرة لبنانية", "LBP"),
    "IQD": ("الدينار العراقي", "Iraqi Dinar", "دينار عراقي", "IQD"),
    "SOS": ("الشلن الصومالي", "Somali Shilling", "شلن", "SOS"),
    "ILS": ("الشيكل", "Shekel", "شيكل", "ILS"),
    "BHD": ("الدينار البحريني", "Bahraini Dinar", "دينار", "BHD"),
    "QAR": ("الريال القطري", "Qatari Riyal", "ريال قطري", "QAR"),
    "VND": ("الدونغ الفيتنامي", "Vietnamese Dong", "دونغ", "VND"),
    "THB": ("البات التايلندي", "Thai Baht", "بات", "THB"),
    "MYR": ("الرينغيت الماليزي", "Malaysian Ringgit", "رينغيت", "MYR"),
    "CAD": ("الدولار الكندي", "Canadian Dollar", "دولار كندي", "CAD"),
    "AUD": ("الدولار الأسترالي", "Australian Dollar", "دولار أسترالي", "AUD"),
    "ZAR": ("الراند الجنوب أفريقي", "South African Rand", "راند", "ZAR"),
    "USD": ("الدولار الأمريكي", "US Dollar", "دولار", "USD"),
    "EUR": ("اليورو", "Euro", "يورو", "EUR"),
    "GBP": ("الجنيه الإسترليني", "British Pound", "جنيه إسترليني", "GBP"),
    # ➕ عملات «تعرّف على العملة» فقط: أسعار وتاريخ، بدون إشعارات (التطبيق ما يتصل بأي مصدر ثاني)
    "JPY": ("الين الياباني", "Japanese Yen", "ين", "JPY"),
    "CHF": ("الفرنك السويسري", "Swiss Franc", "فرنك سويسري", "CHF"),
    "GEL": ("اللاري الجورجي", "Georgian Lari", "لاري", "GEL"),
    "AZN": ("المانات الأذربيجاني", "Azerbaijani Manat", "مانات", "AZN"),
    "KRW": ("الوون الكوري", "South Korean Won", "وون", "KRW"),
    "UZS": ("السوم الأوزبكي", "Uzbekistani Som", "سوم أوزبكي", "UZS"),
    "KGS": ("السوم القرغيزي", "Kyrgyz Som", "سوم قرغيزي", "KGS"),
    "AMD": ("الدرام الأرميني", "Armenian Dram", "درام", "AMD"),
    "CZK": ("الكرونة التشيكية", "Czech Koruna", "كرونة", "CZK"),
    "UAH": ("الهريفنيا الأوكرانية", "Ukrainian Hryvnia", "هريفنيا", "UAH"),
    "BYN": ("الروبل البيلاروسي", "Belarusian Ruble", "روبل بيلاروسي", "BYN"),
    "DZD": ("الدينار الجزائري", "Algerian Dinar", "دينار جزائري", "DZD"),
}
CODES = list(CUR)
NOTE_ONLY = {"JPY", "CHF", "GEL", "AZN", "KRW", "UZS", "KGS", "AMD", "CZK", "UAH", "BYN", "DZD"}

MOVE_ALERT_PCT = 1.0     # إشعار إذا تحرك الدرهم أكثر من ١٪ مقابل العملة عن إغلاق أمس
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

now = datetime.datetime.utcnow() + datetime.timedelta(hours=4)   # وقت الإمارات
today = now.strftime("%Y-%m-%d")
DAY = [today]   # يوم السوق من المصدر نفسه (يُضبط في main)
PENDING = []    # push messages of the last build


def get(url, kind="json", tries=3):
    """GET with retries (2 s, 6 s backoff). 404 is final (a dated file that does not exist yet)."""
    if requests is None:
        return None
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=25)
            if r.status_code == 200:
                return r.json() if kind == "json" else r.text
            print("HTTP", r.status_code, url)
            if r.status_code == 404:
                return None
        except Exception as e:
            print("fetch failed", url, e)
        if i < tries - 1:
            time.sleep(2 + 4 * i)
    return None


# ================= المصدر الثاني المستقل: أسعار البنك المركزي الأوروبي المرجعية (للتحقق فقط، لا تُنشر) =================
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
XCHECK_TOL = 0.025     # الفرق المقبول بين المصدرين (توقيت النشر مختلف: منتصف الليل مقابل ١٦:٠٠ بتوقيت فرانكفورت)
JUMP_CHECKED = 0.03    # قفزة يومية تحتاج موافقة المصدر الثاني
JUMP_UNCHECKED = 0.10  # قفزة يومية لعملة بلا مصدر ثانٍ: تُحجز حتى تتأكد


def parse_ecb(xml):
    """ECB daily XML → (date, {CODE: units per 1 AED})."""
    if not xml:
        return None, {}
    m = re.search(r"time=['\"](\d{4}-\d{2}-\d{2})['\"]", xml)
    per_eur = {c: float(v) for c, v in re.findall(r"currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([\d.]+)['\"]", xml)}
    if "USD" not in per_eur or not m:
        return None, {}
    aed_per_eur = per_eur["USD"] * AED_PER_USD
    out = {c: v / aed_per_eur for c, v in per_eur.items()}
    out["EUR"] = 1 / aed_per_eur
    return m.group(1), out


STABLE_DAYS = 3        # a held currency whose new level stays put (±2 %) for 3 source days is accepted (real devaluation)


def cross_check(rates, old_r, held_since, ref, today_s, seen=None):
    """Returns (rates to publish, held {code: since}, report, seen {code: new value last seen}).
    Never invents a number: a doubtful currency keeps its last published value. ref = {CODE: per AED} from the
    second provider (may be empty). Only the ECB-less currencies can be accepted after STABLE_DAYS stable days."""
    out, held, devs, seen_out = dict(rates), {}, {}, {}
    for c, v in rates.items():
        if not isinstance(v, (int, float)) or v <= 0 or c == "USD":
            continue
        o = (old_r or {}).get(c)
        jump = abs(v / o - 1) if o else 0.0
        if c in ref:
            dev = abs(v / ref[c] - 1)
            devs[c] = round(dev * 100, 2)
            doubtful = jump > JUMP_CHECKED and dev > XCHECK_TOL
        else:
            doubtful = jump > JUMP_UNCHECKED
        if doubtful and o:
            since = (held_since or {}).get(c) or today_s
            last_seen = (seen or {}).get(c)
            try:
                days = (datetime.date.fromisoformat(today_s) - datetime.date.fromisoformat(since)).days
            except Exception:
                days = 0
            if c not in ref and days >= STABLE_DAYS and last_seen and abs(v / last_seen - 1) < 0.02:
                print("accept", c, o, "->", v, "stable for", days, "days")
                continue
            out[c] = o
            held[c] = since
            seen_out[c] = v
            print("hold", c, o, "->", v, "jump", round(jump * 100, 1), "% ref dev", devs.get(c))
    worst = max(devs.items(), key=lambda kv: kv[1]) if devs else (None, None)
    report = {"ref": "second-provider", "n": len(devs), "max_dev_pct": worst[1], "max_dev_code": worst[0],
              "over_tol": sorted(c for c, d in devs.items() if d > XCHECK_TOL * 100)}
    return out, held, report, seen_out


def r5(v):
    # ٥ أرقام مهمة تكفي (مثلاً 24.123 أو 7654.3 أو 0.27229)
    return float(f"{v:.5g}")


def good(rates):
    return rates and all(isinstance(rates.get(c), (int, float)) and rates[c] > 0 for c in ("INR", "PKR", "PHP", "USD"))


# ================= الأسعار: مصدر مفتوح الترخيص (CC0) يتحدّث مرة يوميًا =================
# pages.dev أولًا (أحدث)، ثم jsDelivr احتياطًا كما يطلب المشروع. لا er-api ولا Yahoo (شروطهما تمنع إعادة النشر).
CRYPTO = ["BTC", "ETH", "USDT", "USDC", "SOL"]
SOURCES = [
    "https://latest.currency-api.pages.dev/v1/currencies/aed.min.json",
    "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/aed.min.json",
]


def day_url(day):
    return [f"https://{day}.currency-api.pages.dev/v1/currencies/aed.min.json",
            f"https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@{day}/v1/currencies/aed.min.json"]


def latest():
    """يرجع (أسعار العملات لكل درهم، العملات الرقمية لكل درهم، تاريخ المصدر نفسه). الأحدث تاريخًا يفوز"""
    best = None
    for url in SOURCES:
        j = get(url)
        try:
            r = {k.upper(): v for k, v in j["aed"].items()}
            day = str(j["date"])[:10]
            datetime.datetime.strptime(day, "%Y-%m-%d")
            if good(r) and (best is None or day > best[2]):
                best = ({c: r5(r[c]) for c in CODES if c in r}, {c: r[c] for c in CRYPTO if r.get(c)}, day)
        except Exception:
            pass
    return best if best else (None, None, None)


def live_coin(sym):
    """سعر لحظي للبيتكوين والإيثيريوم (الاستخدام التجاري مسموح، بلا مفتاح)"""
    j = get(f"https://api.gold-api.com/price/{sym}")
    try:
        v = float(j["price"])
        return v if v > 0 else None
    except Exception:
        return None


def sane(new, old_r):
    """حارس مثل بوت الوقود: لا ننشر قفزات غير معقولة (أكثر من ٣٠٪ في نصف العملات الرئيسية أو أكثر)"""
    keys = ["INR", "PKR", "PHP", "BDT", "EGP", "USD", "EUR", "GBP", "SAR"]
    for k in keys:
        v = new.get(k)
        if not isinstance(v, (int, float)) or v <= 0:
            print("guard: missing", k); return False
    if abs(new["USD"] * AED_PER_USD - 1) > 0.01:
        print("guard: AED/USD peg broken", new["USD"]); return False
    checked = wild = 0
    for k in keys:
        a, b = (old_r or {}).get(k), new.get(k)
        if a and b:
            checked += 1
            if abs(b - a) / a > 0.30:
                wild += 1; print("guard: jump", k, a, "->", b)
    return checked == 0 or wild * 2 < checked


# ================= تاريخ الأسعار (أول مرة نجيب سنة من Yahoo) =================
def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def dated(day):
    for url in day_url(day):
        j = get(url)
        try:
            return j["aed"]
        except Exception:
            pass
    return None


def backfill():
    """تاريخ أول مرة: من نفس المصدر المفتوح يومًا بيوم (١٢٠ يومًا)"""
    rows = []
    for k in range(120, 0, -1):
        day = (now - datetime.timedelta(days=k)).strftime("%Y-%m-%d")
        r = dated(day)
        if not r:
            continue
        rows.append([day] + [r5(r[c.lower()]) if r.get(c.lower()) else None for c in CODES])
    return rows


def fill_history(d, codes, rates):
    """عملات جديدة ما لها تاريخ: من المصدر المفتوح يومًا بيوم"""
    got = {}
    rest = list(codes)
    if rest:
        for k in range(1, 121):
            day = (now - datetime.timedelta(days=k)).strftime("%Y-%m-%d")
            r = dated(day)
            try:
                for c in rest:
                    v = r.get(c.lower())
                    if v:
                        got.setdefault(c, {})[day] = r5(v)
            except Exception:
                pass
    # نوحّد مع سعر اليوم (عشان ما يطلع فرق كبير وهمي) ونحطها في الجدول
    for c in codes:
        series = got.get(c, {})
        if not series or not rates.get(c):
            print("no history for", c)
            continue
        i = CODES.index(c)
        ratio = rates[c] / series[max(series)]
        if abs(ratio - 1) <= 0.004:
            ratio = 1
        n = 0
        for r in d:
            if r[0] < DAY[0] and not r[1 + i] and r[0] in series:
                r[1 + i] = r5(series[r[0]] * ratio)
                n += 1
        print("history filled", c, n, "days, ratio", round(ratio, 4))


def main():
    rates, coins, src_day = latest()
    if not rates:
        print("No price source worked")
        sys.exit(0)  # نخلي الملف القديم كما هو
    src = "open-daily"
    asof = int(datetime.datetime.strptime(src_day, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp())
    DAY[0] = src_day
    print("source day", src_day, "INR", rates.get("INR"), "PKR", rates.get("PKR"))

    old = load("fx.json", {})
    checked_at = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

    def keep_old(reason):
        # لا ننشر أي رقم مشكوك فيه: الملف يبقى كما هو، ونسجّل فقط وقت الفحص وسبب الرفض (يراه الرقيب)
        print("guard:", reason, "- keeping the old file")
        if old and not DRY:
            old["checked_at"] = checked_at
            old["guard"] = {"at": checked_at, "reason": reason}
            json.dump(old, open("fx.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        sys.exit(0)

    # لا ننشر شيئًا غير متحقَّق منه، ولا نرجع لتاريخ سوق أقدم من المنشور
    if not sane(rates, old.get("r")):
        keep_old("rejected: implausible jump in the main currencies")
    if old.get("src_date") and src_day < old["src_date"]:
        keep_old(f"source day {src_day} older than published {old['src_date']}")

    # التحقق من مصدر ثانٍ مستقل، وحجز أي عملة مشكوك فيها على آخر قيمة متحقَّق منها
    ecb_day, ref = parse_ecb(get(ECB_URL, kind="text"))
    rates, held, xcheck, held_seen = cross_check(rates, old.get("r"), old.get("held_since"), ref, src_day, old.get("held_seen"))
    xcheck["ref_date"] = ecb_day
    print("cross-check", xcheck, "held", held)

    # العملات الرقمية (للاطلاع فقط في التطبيق): بالدولار + وقت
    crypto = {}
    for c, per_aed in (coins or {}).items():
        if per_aed and per_aed > 0:
            crypto[c] = float(f"{(1 / per_aed) / AED_PER_USD:.6g}")
    for sym in ("BTC", "ETH"):
        v = live_coin(sym)
        old_v = (old.get("crypto") or {}).get(sym) or crypto.get(sym)
        if v and (not old_v or abs(v - old_v) / old_v < 0.5):
            crypto[sym] = float(f"{v:.6g}")
    crypto_prev = (old.get("crypto") or {}).get("prev_close", {})
    if (old.get("crypto") or {}).get("day") and old["crypto"]["day"] != src_day:
        crypto_prev = {k: v for k, v in old["crypto"].items() if k in CRYPTO}
    crypto_block = dict(crypto)
    crypto_block.update({"at": int(datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).timestamp()), "day": src_day, "unit": "USD", "prev_close": crypto_prev})
    hist = load("fx_history.json", {"codes": CODES, "d": []})

    # لو تغيرت قائمة العملات نعيد ترتيب التاريخ
    if hist.get("codes") != CODES:
        oc = hist.get("codes", [])
        hist["d"] = [[r[0]] + [r[1 + oc.index(c)] if c in oc else None for c in CODES] for r in hist.get("d", [])]
        hist["codes"] = CODES

    if len(hist["d"]) < 30:
        rows = backfill()
        if rows:
            hist["d"] = rows

    # عملات جديدة (أو ناقصة) ما لها تاريخ كافي: نعبيه مرة وحدة
    missing = [c for i, c in enumerate(CODES)
               if c != "USD" and sum(1 for r in hist["d"] if r[1 + i]) < 20]
    if hist["d"] and missing:
        print("filling history for", missing)
        fill_history(hist["d"], missing, rates)

    # مرة وحدة: نوحّد التاريخ القديم (من Yahoo) مع مصدرنا اليومي، عشان ما يطلع فرق كبير وهمي
    # rows were once keyed by the bot day; a row after the source day is not a real market day
    d = sorted([r for r in hist["d"] if r[0] <= DAY[0]], key=lambda r: r[0])
    if not hist.get("calibrated"):
        for i, c in enumerate(CODES):
            now_v = rates.get(c)
            last = next((r[1 + i] for r in reversed(d) if r[0] < DAY[0] and r[1 + i]), None)
            if not now_v or not last:
                continue
            ratio = now_v / last
            if abs(ratio - 1) > 0.004:
                print("calibrate", c, round(ratio, 4))
                for r in d:
                    if r[0] < DAY[0] and r[1 + i]:
                        r[1 + i] = r5(r[1 + i] * ratio)
        hist["calibrated"] = True

    # سجل اليوم (نحدّث آخر سطر لو نفس اليوم)
    row = [DAY[0]] + [rates.get(c) for c in CODES]
    if d and d[-1][0] == DAY[0]:
        d[-1] = row
    else:
        d.append(row)
    hist["d"] = d[-800:]
    hist["note"] = "[date, then how much 1 AED buys of each currency in 'codes'] — daily"

    # إغلاق أمس = آخر يوم قبل اليوم
    prev_row = next((r for r in reversed(d) if r[0] < DAY[0]), None)
    prev = {}
    for i, c in enumerate(CODES):
        v = prev_row[1 + i] if prev_row else None
        prev[c] = v if v else rates.get(c)

    data = {
        "updated": now.strftime("%Y-%m-%d %H:%M"),   # وقت الإمارات (+04:00)، للتوافق مع النسخ القديمة
        "updated_ms": int(datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).timestamp() * 1000),
        "asof": asof,   # يوم سعر السوق من المصدر نفسه (ثوانٍ، منتصف الليل UTC)
        "src_date": src_day,   # تاريخ المصدر نفسه "YYYY-MM-DD"
        "source": src,
        "r": dict(rates, **{c: float(f"{v:.6g}") for c, v in (coins or {}).items()}),
        "crypto": crypto_block,
        "prev": dict(prev, **{c: float(f"{1 / (v * AED_PER_USD):.6g}") for c, v in crypto_prev.items() if isinstance(v, (int, float)) and v > 0}),
        "alerted": old.get("alerted", {}),
        "checked_at": checked_at,                        # آخر فحص ناجح (UTC)
        "verified": bool(ref) and not held,              # تحقّق مصدر ثانٍ ولا عملة محجوزة
        "held": sorted(held),                            # عملات أُبقيت على آخر قيمة متحقَّق منها
        "held_since": held,
        "held_seen": held_seen,                          # the unconfirmed new value, to accept a stable real move
        "xcheck": xcheck,
    }

    # ================= الإشعارات (لكل عملة موضوع خاص) =================
    messages = []
    alerted = data["alerted"]
    # 🌍 عملة كل دولة (العملة الأساسية في التطبيق): الإمارات قناتها fx_INR_ar، والباقي fx_SAR_INR_ar …
    BASES = {
        "AED": ("الدرهم", "درهم", "AED"), "SAR": ("الريال السعودي", "ريال", "SAR"),
        "KWD": ("الدينار الكويتي", "دينار", "KWD"), "QAR": ("الريال القطري", "ريال", "QAR"),
        "BHD": ("الدينار البحريني", "دينار", "BHD"), "OMR": ("الريال العماني", "ريال", "OMR"),
        "EGP": ("الجنيه المصري", "جنيه", "EGP"), "JOD": ("الدينار الأردني", "دينار", "JOD"),
        "IQD": ("الدينار العراقي", "دينار", "IQD"), "MAD": ("الدرهم المغربي", "درهم", "MAD"),
        "TND": ("الدينار التونسي", "دينار", "TND"),
    }
    CUR_ALL = dict(CUR)
    CUR_ALL["AED"] = ("الدرهم الإماراتي", "UAE Dirham", "درهم إماراتي", "AED")
    rates_all = dict(rates); rates_all["AED"] = 1.0
    prev_all = dict(prev); prev_all["AED"] = 1.0
    for base, (base_name_ar, base_unit_ar, base_en) in BASES.items():
        b_now, b_prev = rates_all.get(base), prev_all.get(base)
        if not b_now or not b_prev:
            continue
        pre = "" if base == "AED" else base + "_"
        akey = "" if base == "AED" else base + ":"
        for c in list(CODES) + ([] if base == "AED" else ["AED"]):
            if c == base or c not in CUR_ALL or c in NOTE_ONLY:
                continue
            if rates_all.get(c) is None or prev_all.get(c) is None:
                continue
            now_v, prev_v = rates_all[c] / b_now, prev_all[c] / b_prev
            if not now_v or not prev_v:
                continue
            pct = (now_v - prev_v) / prev_v * 100
            name_ar, name_en, unit_ar, unit_en = CUR_ALL[c]
            inv = now_v < 1   # العملات الأغلى من عملتنا نعرضها بالعكس
            shown = 1 / now_v if inv else now_v
            line_ar = f"١ {unit_ar} = {shown:,.2f} {base_unit_ar}" if inv else f"١ {base_unit_ar} = {shown:,.2f} {unit_ar}"
            line_en = f"1 {unit_en} = {base_en} {shown:,.2f}" if inv else f"1 {base_en} = {shown:,.2f} {unit_en}"

            direction = "up" if pct > 0 else "down"
            if abs(pct) >= MOVE_ALERT_PCT and alerted.get(akey + c) != DAY[0] + direction:
                alerted[akey + c] = DAY[0] + direction
                if pct > 0:
                    t_ar = f"ارتفع {base_name_ar} بنسبة {abs(pct):.1f}٪ مقابل {name_ar}"
                    b_ar = line_ar
                    t_en = f"{base_en} is up {abs(pct):.1f}% vs {name_en}"
                    b_en = line_en
                else:
                    t_ar = f"انخفض {base_name_ar} بنسبة {abs(pct):.1f}٪ مقابل {name_ar}"
                    b_ar = line_ar
                    t_en = f"{base_en} is down {abs(pct):.1f}% vs {name_en}"
                    b_en = line_en
                messages += [(f"fx_{pre}{c}_ar", t_ar, b_ar), (f"fx_{pre}{c}_en", t_en, b_en)]

            # ملخص الصبح الساعة ٩ (للي مشترك فيه)
            if 9 <= now.hour < 12 and alerted.get("daily_" + akey + c) != today:   # cron may skip 09:00
                alerted["daily_" + akey + c] = today
                ch_ar = (f"أعلى من الأمس بنسبة {abs(pct):.1f}٪" if pct > 0.05 else (f"أقل من الأمس بنسبة {abs(pct):.1f}٪" if pct < -0.05 else "دون تغيير عن الأمس"))
                ch_en = (f"up {abs(pct):.1f}% vs yesterday" if pct > 0.05 else (f"down {abs(pct):.1f}% vs yesterday" if pct < -0.05 else "no change vs yesterday"))
                messages += [
                    (f"fxd_{pre}{c}_ar", f"سعر {name_ar} صباح اليوم", f"{line_ar} • {ch_ar}"),
                    (f"fxd_{pre}{c}_en", f"{name_en} this morning", f"{line_en} • {ch_en}"),
                ]

    if DRY:
        print("dry run: would write", json.dumps({k: data[k] for k in ("src_date", "checked_at", "verified", "held", "xcheck")}, ensure_ascii=False), len(messages), "messages")
        return
    json.dump(data, open("fx.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(hist, open("fx_history.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("saved", len(rates), "currencies,", len(messages), "messages")

    PENDING[:] = messages   # sent only AFTER the commit has landed (a retry must never send twice)


def send(messages):
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(os.environ["FIREBASE_KEY"])
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    creds.refresh(Request())
    url = f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send"
    for topic, title, body in messages:
        r = requests.post(url, timeout=30, headers={"Authorization": "Bearer " + creds.token},
                          json={"message": {"topic": topic,
                                            "notification": {"title": title, "body": body},
                                            "android": {"priority": "HIGH", "notification": {"channel_id": "fx"}}}})
        print(topic, r.status_code, r.text[:200])


if __name__ == "__main__":
    if "--commit" in sys.argv:
        # idempotent: rebuild from the remote tip on every try (a dispatch checks out an older commit)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import botlib

        def build():
            PENDING.clear()
            try:
                main()
            except SystemExit:
                pass
            return True

        if botlib.commit_regen(["fx.json", "fx_history.json"], "Currency prices update", build, bot="fx-bot"):
            if PENDING and os.environ.get("FIREBASE_KEY") and botlib.ON_MAIN:
                send(PENDING)
        else:
            sys.exit(1)
    else:
        main()
        if PENDING and os.environ.get("FIREBASE_KEY") and not DRY:
            send(PENDING)
