# -*- coding: utf-8 -*-
"""
Fuel prices bot for the six GCC countries (rewritten 12 Dec 2026, P0 «الدقة والثقة»).

What it does on every tick:
  1. For each country whose announcement window is open and whose file is behind the expected period:
     read the price-setter's own page (where one exists, e.g. the Saudi retail list) + trusted news,
     extract the numbers, and publish ONLY when:
       - every number is inside the country's plausible range, and
       - no grade moves more than 15 % versus the file (bigger moves need a human), and
       - the same numbers come from 2 independent publishers
         (or from the price-setter itself when the numbers are unchanged = a pure period roll).
     Any doubt → no file change, no push, one GitHub Issue for a human.
  2. For every country: if the file already holds the expected current period, refresh `checked_at`
     (at most every CHECK_EVERY_H hours, so main does not fill with commits). A file that is behind
     is NOT refreshed, so the app turns amber honestly.
  3. Metadata written: period (YYYY-MM), effective_from, cadence (monthly/quarterly), quarter (KW),
     next_window, checked_at (ISO with Gulf offset), checked (date, for app 1.2). Old fields stay.

Modes:
  python3 scripts/auto_prices.py                 one tick (watchdog / heartbeat)
  python3 scripts/auto_prices.py --loop 330      keep ticking while a window is open (5 min hot, 15 min otherwise)
  python3 scripts/auto_prices.py --dry           no file writes, no git, no push, no issue (prints only)
No third-party name is ever written into a field the app displays.
"""
import argparse, datetime, html, json, os, re, subprocess, sys, time, urllib.parse

try:
    import requests
except ImportError:  # offline unit tests
    requests = None

UA = {"User-Agent": "Mozilla/5.0 (compatible; fuel-prices-bot/2.0)"}
AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
EN_QUARTERS = ["first quarter", "second quarter", "third quarter", "fourth quarter"]
KEYS = ["super98", "special95", "eplus91", "diesel"]
CHECK_EVERY_H = 3          # refresh checked_at at most every 3 h (the app turns amber after 3 days)
HOT_EVERY_S = 5 * 60       # tick every 5 min in the hot part of a window
WARM_EVERY_S = 15 * 60     # tick every 15 min in the rest of a window

COUNTRIES = {
    "AE": {"file": "prices.json", "name": "UAE", "ar": "الإمارات", "words": ["uae", "emirates"],
           "labels": [r"super\s*[\"“”'«»]?\s*98[\"“”'«»]?", r"special\s*[\"“”'«»]?\s*95[\"“”'«»]?",
                      r"e[\s\-]?plus(?:\s*[\"“”'«»]?\s*91[\"“”'«»]?)?", r"diesel"],
           "labels_ar": [r"سوبر\s*[\"“”'«»]?\s*98", r"خصوصي\s*[\"“”'«»]?\s*95", r"(?:إي|اي|ئي)\s*-?\s*بلس(?:\s*[\"“”'«»]?\s*91)?", r"ديزل"],
           "feeds": ["https://www.uaebarq.ae/ar/?s=%D8%A7%D9%84%D9%88%D9%82%D9%88%D8%AF&feed=rss2",
                     "https://www.uaebarq.ae/en/?s=fuel+prices&feed=rss2"],
           "milli": False, "days": "monthly_end", "tz": 4, "eff_day": 1},
    "SA": {"file": "prices_sa.json", "name": "Saudi Aramco gasoline", "ar": "السعودية", "words": ["saudi", "aramco", "ksa"],
           "labels": [None, r"(?:gasoline|petrol|octane)?\s*95", r"(?:gasoline|petrol|octane)?\s*91", r"diesel"],
           # the price-setter's own retail list (EN + AR = one publisher)
           "primary_pages": ["https://www.aramco.com/en/what-we-do/energy-products/retail-fuels",
                             "https://www.aramco.com/ar/what-we-do/energy-products/retail-fuels"],
           "primary_labels": [None, r"gasoline\s*95", r"gasoline\s*91", r"diesel"],
           "primary_labels_ar": [None, r"بنزين\s*95", r"بنزين\s*91", r"ديزل"],
           "milli": False, "days": "monthly_mid", "tz": 3, "eff_day": 11},
    "QA": {"file": "prices_qa.json", "name": "Qatar", "ar": "قطر", "words": ["qatar", "qatarenergy"],
           "labels": [None, r"super(?:\s*(?:grade|gasoline|petrol))?(?:\s*95)?", r"premium(?:\s*(?:grade|gasoline|petrol))?(?:\s*91)?", r"diesel"],
           "labels_ar": [None, r"(?:ال)?جازولين\s*95", r"(?:ال)?جازولين\s*91", r"(?:ال)?ديزل"],
           "milli": False, "days": "monthly_end", "tz": 3, "eff_day": 1},
    "OM": {"file": "prices_om.json", "name": "Oman", "ar": "عُمان", "words": ["oman", "muscat"],
           "labels": [None, r"m\s*95|95\s*octane|super", r"m\s*91|91\s*octane|regular", r"diesel"],
           "milli": True, "days": "monthly_end", "tz": 4, "eff_day": 1},
    "KW": {"file": "prices_kw.json", "name": "Kuwait", "ar": "الكويت", "words": ["kuwait", "knpc"],
           "labels": [r"ultra(?:\s*98)?", r"super(?:\s*95)?", r"premium(?:\s*91)?", r"diesel"],
           "milli": True, "days": "quarterly", "tz": 3, "eff_day": 1},
    "BH": {"file": "prices_bh.json", "name": "Bahrain", "ar": "البحرين", "words": ["bahrain"],
           "labels": [r"super(?:\s*98)?", r"mumtaz(?:\s*95)?", r"jayyid(?:\s*91)?", r"diesel"],
           "milli": True, "days": "any", "tz": 3, "eff_day": None},
}

# Publishers that ARE the price-setter or its official news agency.
PRIMARY = ("aramco.com", "wam.ae", "qna.org.qa", "bna.bh", "kuna.net.kw", "omannews.gov.om", "spa.gov.sa", "qatarenergy.qa")


# ===================================================================== time & periods
def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def local(cfg, now_utc):
    return now_utc + datetime.timedelta(hours=cfg["tz"])


def month_start(d):
    return datetime.date(d.year, d.month, 1)


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    return datetime.date(d.year + y, m + 1, 1)


def quarter_start(d):
    return datetime.date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def last_day(d):
    return add_months(month_start(d), 1) - datetime.timedelta(days=1)


def period_str(d):
    return f"{d.year:04d}-{d.month:02d}"


def ar_label(d):
    return f"{AR_MONTHS[d.month - 1]} {d.year}"


def file_period(data):
    """The period a file holds, as the first day of its month (None if unreadable)."""
    p = str(data.get("period", ""))
    m = re.match(r"^(\d{4})-(\d{2})$", p)
    if m:
        return datetime.date(int(m.group(1)), int(m.group(2)), 1)
    label = str(data.get("month", "")).translate(AR_DIGITS)
    for i, name in enumerate(AR_MONTHS):
        if label.startswith(name):
            y = re.search(r"(\d{4})", label)
            if y:
                return datetime.date(int(y.group(1)), i + 1, 1)
    return None


def target_month(cfg, now):
    """The period whose announcement we are waiting for now (local time), or None outside a window."""
    d = now.day
    kind = cfg["days"]
    today = now.date() if isinstance(now, datetime.datetime) else now
    if kind == "monthly_end":       # AE, QA, OM: last day of the month, effective the 1st
        if d >= 27:
            return add_months(month_start(today), 1)
        if d <= 3:
            return month_start(today)
        return None
    if kind == "monthly_mid":       # SA: retail list reviewed around the 10th, effective the 11th
        return month_start(today) if 9 <= d <= 15 else None
    if kind == "quarterly":         # KW: end of quarter / first days of the next one
        if now.month in (3, 6, 9, 12) and d >= 20:
            return add_months(month_start(today), 1)
        if now.month in (1, 4, 7, 10) and d <= 5:
            return month_start(today)
        return None
    # BH: around the 1st–2nd
    if d <= 5:
        return month_start(today)
    if d >= 27:
        return add_months(month_start(today), 1)
    return None


def expected_period(code, now):
    """The period the file must hold at local time `now` to be called current."""
    today = now.date() if isinstance(now, datetime.datetime) else now
    m = month_start(today)
    if code == "SA":
        return m if today.day >= 12 else add_months(m, -1)
    if code == "BH":
        return m if today.day >= 3 else add_months(m, -1)
    if code == "KW":
        q = quarter_start(today)
        return q if (today - q).days >= 5 else add_months(q, -3)
    return m  # AE, QA, OM: the new month's prices are announced before the 1st


def effective_from(code, cfg, period):
    if cfg.get("eff_day") is None:
        return None
    return datetime.date(period.year, period.month, cfg["eff_day"]).isoformat()


def next_window(code, now):
    today = now.date() if isinstance(now, datetime.datetime) else now
    if code in ("AE", "QA", "OM"):
        return last_day(today).isoformat()
    if code == "BH":
        return add_months(month_start(today), 1).isoformat()
    if code == "SA":
        d = datetime.date(today.year, today.month, 10)
        return (d if today.day < 10 else add_months(d, 1).replace(day=10)).isoformat()
    # KW: ~25th of the last month of the quarter
    q_end = add_months(quarter_start(today), 2)
    d = q_end.replace(day=25)
    if today > d:
        d = add_months(q_end, 3).replace(day=25)
    return d.isoformat()


def hot(code, cfg, now):
    """The busiest part of a window → tick every 5 min."""
    d, h = now.day, now.hour
    if cfg["days"] == "monthly_end":
        return (d == last_day(now.date()).day and h >= 10) or (d == 1 and h < 8)
    if cfg["days"] == "monthly_mid":
        return d in (10, 11)
    if cfg["days"] == "quarterly":
        return (now.month in (3, 6, 9, 12) and d >= last_day(now.date()).day - 2) or (now.month in (1, 4, 7, 10) and d <= 2)
    return d in (1, 2)


def active(code, cfg, data, now):
    """Window open AND the file has not caught up with the awaited period."""
    t = target_month(cfg, now)
    fp = file_period(data)
    return t is not None and (fp is None or fp < t)


# ===================================================================== fetching & parsing
def fetch(url):
    if requests is None:
        return ""
    try:
        r = requests.get(url, headers=UA, timeout=25)
        if r.status_code == 200:
            return r.text
        print("fetch", r.status_code, url)
    except Exception as e:
        print("fetch failed", url, type(e).__name__)
    return ""


def clean(text):
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text))


AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
BIDI = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"), None)
OTHER_GRADE = r"diesel|premium|super|special|e-?plus|ultra|gasoline\s*9|ديزل|ممتاز|سوبر|خاص|خصوصي|بلس|جازولين\s*9|بنزين\s*9"


def read_number(text, label, milli, cur):
    """First plausible number after the grade name (±40 % of the current price).
    Skips a match when another grade's name stands between the label and the number
    (Dec 2026: «Super and diesel remain unchanged at 2.05» once gave Qatar 95 the diesel price)."""
    if cur is None:
        return None
    for m in re.finditer(r"(?:" + label + r")([^0-9]{0,80}?)(\d{1,4}(?:\.\d{1,3})?)\s*(fils|baisa|baiza|bz|ريال|riyal|qr|sar|dhs|aed|kd|bd|omr)?",
                         text, flags=re.I):
        if re.search(OTHER_GRADE, m.group(1), flags=re.I):
            continue
        v = float(m.group(2))
        unit = (m.group(3) or "").lower()
        if milli and (unit in ("fils", "baisa", "baiza", "bz") or v >= 20):
            v = v / 1000.0
        v = round(v, 3)
        if not (cur * 0.6 <= v <= cur * 1.4):
            continue
        return v
    return None


def normalise(text):
    text = text.translate(AR_DIGITS).translate(BIDI)
    # «الجازولين 95 (سوبر) بـ 2.10»: a bracketed grade nickname without digits is noise
    return re.sub(r"\([^)0-9]{0,20}\)", " ", text)


def extract(cfg, text, current, labels=None):
    text = normalise(text)
    out = []
    for i, label in enumerate(labels or cfg["labels"]):
        if label is None:
            out.append(None)
            continue
        v = read_number(text, label, cfg["milli"], current[i])
        if v is None:
            return None
        out.append(v)
    g = [x for x in out[:3] if x is not None]
    if any(g[k] < g[k + 1] for k in range(len(g) - 1)):   # higher octane costs the same or more
        return None
    return out


def primary_page_month(text):
    """«Prices for the month of December 2026» / «أسعار المنتجات لشهر ديسمبر 2026» → date(2026, 12, 1)."""
    t = normalise(text)
    m = re.search(r"month of\s+(" + "|".join(EN_MONTHS) + r")\s+(\d{4})", t, flags=re.I)
    if m:
        return datetime.date(int(m.group(2)), [x.lower() for x in EN_MONTHS].index(m.group(1).lower()) + 1, 1)
    m = re.search(r"لشهر\s+(" + "|".join(AR_MONTHS) + r")\s+(\d{4})", t)
    if m:
        return datetime.date(int(m.group(2)), AR_MONTHS.index(m.group(1)) + 1, 1)
    return None


def primary_readings(cfg, target, current, pages=None):
    """Read the price-setter's own page. Returns [(prices, publisher, url)] only when the page states the awaited month."""
    out = []
    for url in cfg.get("primary_pages", []):
        text = clean(pages.get(url, "") if pages is not None else fetch(url))
        if not text:
            continue
        if primary_page_month(text) != target:
            print("primary page month", primary_page_month(text), "≠", target, url)
            continue
        for labels in (cfg.get("primary_labels"), cfg.get("primary_labels_ar")):
            if labels:
                p = extract(cfg, text, current, labels)
                if p:
                    out.append((p, publisher(url) or url, url))
                    break
    return out


TRUSTED = ("wam.ae", "emaratalyoum.com", "khaleejtimes.com", "gulfnews.com", "thenationalnews.com", "albayan.ae",
           "alkhaleej.ae", "alittihad.ae", "zawya.com", "gulfbusiness.com", "arabianbusiness.com", "argaam.com",
           "arabnews.com", "saudigazette.com.sa", "spa.gov.sa", "aramco.com", "aleqt.com", "alarabiya.net", "okaz.com.sa",
           "thepeninsulaqatar.com", "gulf-times.com", "qatar-tribune.com", "qna.org.qa", "qatarenergy.qa", "alsharq.com",
           "timesofoman.com", "omanobserver.om", "muscatdaily.com", "omannews.gov.om", "atheer.om",
           "kuwaittimes.com", "arabtimesonline.com", "kuna.net.kw", "alqabas.com", "aljarida.com",
           "gdnonline.com", "newsofbahrain.com", "bna.bh", "alayam.com", "reuters.com", "bloomberg.com",
           "uaebarq.ae", "cnbcarabia.com")


def publisher(url):
    """Trusted site id (wam.ae, argaam.com …) or None. AR/EN copies of one site = one publisher."""
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    for d in TRUSTED:
        if host == d or host.endswith("." + d):
            return d
    return None


def trusted(url):
    return publisher(url) is not None


def title_matches(cfg, title, en_name, target):
    tl = title.lower()
    if not any(w in tl for w in ("fuel", "petrol", "gasoline", "diesel")):
        return False
    if not any(w in tl for w in cfg["words"]):
        return False
    if en_name.lower() in tl:
        return True
    return cfg["days"] == "quarterly" and EN_QUARTERS[(target.month - 1) // 3] in tl and str(target.year) in tl


def news(cfg, en_name, target):
    queries = [f"{cfg['name']} fuel prices {en_name} {target.year}"]
    if cfg["days"] == "quarterly":
        queries.append(f"{cfg['name']} fuel prices {EN_QUARTERS[(target.month - 1) // 3]} {target.year}")
    found = []
    for query in queries:
        rss = fetch("https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote(query))
        rss += fetch("https://news.google.com/rss/search?hl=en-AE&gl=AE&ceid=AE:en&q=" + urllib.parse.quote(query + " when:3d"))
        for it in re.findall(r"<item>(.*?)</item>", rss, flags=re.S):
            title = html.unescape(re.sub(r"<.*?>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1]))
            link = html.unescape((re.search(r"<link>(.*?)</link>", it, re.S) or [None, ""])[1]).strip()
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
            if "url" in qs:
                link = qs["url"][0]
            src = (re.search(r'<source[^>]*url="([^"]+)"', it) or [None, ""])[1]
            if not (trusted(link) or trusted(src)):
                continue
            if title_matches(cfg, title, en_name, target):
                found.append((title, link, publisher(link) or publisher(src)))
    return found


def feed_items(cfg, ar_name, en_name):
    """Followed feeds (UAE Barq AR + EN = one publisher), last 3 days only."""
    found = []
    limit = utcnow() - datetime.timedelta(days=3)
    for url in cfg.get("feeds", []):
        for it in re.findall(r"<item>(.*?)</item>", fetch(url), flags=re.S):
            title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>|<.*?>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1])).translate(BIDI)
            link = html.unescape((re.search(r"<link>(.*?)</link>", it, re.S) or [None, ""])[1]).strip()
            pub = (re.search(r"<pubDate>(.*?)</pubDate>", it, re.S) or [None, ""])[1].strip()
            try:
                if datetime.datetime.strptime(pub[:25], "%a, %d %b %Y %H:%M:%S") < limit:
                    continue
            except ValueError:
                pass
            tl = title.lower()
            if any(w in tl for w in ("وقود", "الوقود", "البنزين", "الجازولين", "fuel", "petrol", "gasoline")) and (ar_name in title or en_name.lower() in tl):
                found.append((title, link, (urllib.parse.urlparse(url).hostname or "feed").lower()))
    return found


# ===================================================================== safety guard
MAX_JUMP = 0.15
MIN_SOURCES = 2
PLAUSIBLE = {   # [98, 95, 91, diesel] in local currency per litre; None = grade not published
    "AE": [(1.5, 6.0), (1.4, 6.0), (1.3, 6.0), (1.5, 6.5)],
    "SA": [None, (1.5, 4.0), (1.4, 4.0), (0.5, 3.5)],
    "QA": [None, (1.5, 3.5), (1.4, 3.5), (1.4, 3.5)],
    "OM": [None, (0.15, 0.5), (0.15, 0.5), (0.15, 0.7)],
    "KW": [(0.10, 0.50), (0.06, 0.30), (0.05, 0.25), (0.08, 0.30)],
    "BH": [(0.20, 0.60), (0.15, 0.45), (0.12, 0.40), (0.12, 0.45)],
}


def guard(code, prices, current):
    """Reason for rejection (text) or None when the numbers are sane."""
    for i, (v, old) in enumerate(zip(prices, current)):
        if v is None:
            continue
        rng = PLAUSIBLE.get(code, [None] * 4)[i]
        if rng and not (rng[0] <= v <= rng[1]):
            return f"{KEYS[i]}={v} outside plausible range {rng}"
        if old and abs(v / old - 1) > MAX_JUMP:
            return f"{KEYS[i]}: {old} -> {v} moves more than {int(MAX_JUMP * 100)}%"
    return None


def unchanged(prices, current):
    return all(v is None or c is None or abs(v - c) < 0.0005 for v, c in zip(prices, current))


def decide(code, readings, current):
    """readings: {tuple(prices): {"pubs": set, "link": str, "primary": bool}} → (prices|None, link|None, problems)."""
    ok, problems = [], []
    for p, r in sorted(readings.items(), key=lambda kv: -len(kv[1]["pubs"])):
        why = guard(code, list(p), current)
        enough = len(r["pubs"]) >= MIN_SOURCES or (r.get("primary") and unchanged(list(p), current))
        if why:
            problems.append(f"{list(p)} from {sorted(r['pubs'])}: rejected, {why}")
        elif not enough:
            problems.append(f"{list(p)} from {sorted(r['pubs'])}: one source only, waiting for a second")
        else:
            ok.append((list(p), r["link"]))
    if len(ok) > 1:
        problems.append("two confirmed readings disagree; nothing published")
        return None, None, problems
    if ok:
        return ok[0][0], ok[0][1], problems
    return None, None, problems


# ===================================================================== files
def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, data, compact=False):
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")


def iso_local(cfg, now_local):
    return now_local.strftime("%Y-%m-%dT%H:%M:%S") + f"+{cfg['tz']:02d}:00"


def parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s)).astimezone(datetime.timezone.utc).replace(tzinfo=None)
    except Exception:
        return None


def stamp(code, cfg, data, now_utc, force=False):
    """Refresh checked_at + metadata if the file holds the expected period. Returns True when the dict changed."""
    now = local(cfg, now_utc)
    fp = file_period(data)
    if fp is None or fp < expected_period(code, now):
        return False   # behind: never pretend it was checked
    last = parse_iso(data.get("checked_at", ""))
    if not force and last and (now_utc - last) < datetime.timedelta(hours=CHECK_EVERY_H):
        return False
    data["period"] = period_str(fp)
    data["cadence"] = "quarterly" if cfg["days"] == "quarterly" else "monthly"
    if cfg["days"] == "quarterly":
        data["quarter"] = f"{fp.year}-Q{(fp.month - 1) // 3 + 1}"
    if "effective_from" not in data and effective_from(code, cfg, fp):
        data["effective_from"] = effective_from(code, cfg, fp)
    data["next_window"] = next_window(code, now)
    data["checked_at"] = iso_local(cfg, now)
    data["checked"] = now.strftime("%Y-%m-%d")   # app 1.2 reads this
    return True


def new_file(code, cfg, data, prices, current, target, link, now_utc):
    now = local(cfg, now_utc)
    label = ar_label(target)
    out = {"month": label, "source": link}
    for k, v, old in zip(KEYS, prices, current):
        if v is not None:
            out[k] = v
            if old is not None:
                out["prev_" + k] = old
    drop = set(KEYS) | {"verified", "checked", "checked_at", "source", "month", "period", "effective_from",
                        "announced_at", "unverified", "unverified_grades", "next_window", "quarter", "cadence", "last_confirmed"}
    for k, v in data.items():   # keep extra fields (e.g. OM diesel_card, AE poll_closed)
        if k not in drop and not k.startswith("prev_"):
            out[k] = v
    out["verified"] = True
    out["period"] = period_str(target)
    eff = effective_from(code, cfg, target)
    if eff:
        out["effective_from"] = eff
    out["announced_at"] = iso_local(cfg, now)
    stamp(code, cfg, out, now_utc, force=True)
    return out


def history_add(path, period, prices):
    hist = load(path, None) or {"note": "Verified periods only. p = [super98, special95, eplus91, diesel], null = grade not published.", "months": []}
    months = [m for m in hist.get("months", []) if m.get("m") != period]
    months.append({"m": period, "p": prices})
    months.sort(key=lambda m: m["m"])
    hist["months"] = months
    return hist


# ===================================================================== side effects (skipped in --dry)
def gh(*args):
    try:
        return subprocess.run(["gh", *args, "--repo", os.environ.get("REPO", "")], capture_output=True, text=True)
    except FileNotFoundError:
        print("gh not installed")
        return subprocess.CompletedProcess(args, 1, "", "")


def open_issue(code, cfg, label, problems, found):
    title = f"مراجعة يدوية: أسعار الوقود في {cfg['ar']} ({label})"
    lst = gh("issue", "list", "--state", "all", "--search", title, "--json", "title")
    if title in (lst.stdout or ""):
        return
    body = "لم يتمكن الروبوت من تأكيد الأرقام، فلم يُنشر شيء ولم يُرسل إشعار.\n"
    if problems:
        body += "\n" + "\n".join("- " + x for x in problems) + "\n"
    if found:
        body += "\nالأخبار:\n" + "\n".join(f"- [{a}]({b})" for a, b, _ in found[:6])
    body += f"\n\nبعد التأكد من مصدرين، عدّل `{cfg['file']}` يدويًا."
    gh("issue", "create", "--title", title, "--body", body)


def send_push(topic_prefix, title_ar, body_ar, title_en, body_en):
    key = os.environ.get("FIREBASE_KEY")
    if not key:
        print("no firebase key")
        return
    from google.oauth2 import service_account
    from google.auth.transport.requests import Request
    info = json.loads(key)
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    creds.refresh(Request())
    url = f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send"
    for lang, t, b in (("ar", title_ar, body_ar), ("en", title_en, body_en)):
        r = requests.post(url, timeout=30, headers={"Authorization": "Bearer " + creds.token},
                          json={"message": {"topic": f"{topic_prefix}{lang}", "notification": {"title": t, "body": b},
                                            "android": {"priority": "HIGH"}}})
        print("push", topic_prefix + lang, r.status_code)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def commit_push(files, msg):
    git("config", "user.name", "prices-bot")
    git("config", "user.email", "prices-bot@users.noreply.github.com")
    git("add", "--", *files)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return True
    git("commit", "-m", msg)
    for attempt in range(4):
        git("pull", "--rebase", "-q")
        if git("push", "-q").returncode == 0:
            return True
        time.sleep(5 + 10 * attempt)
    print("push failed after retries")
    return False


def notify(changed):
    for code, cfg, label, prices, current in changed:
        if code == "AE":
            gh("workflow", "run", "notify.yml")
            continue
        up = any(v is not None and o is not None and v > o for v, o in zip(prices, current))
        down = any(v is not None and o is not None and v < o for v, o in zip(prices, current))
        word_ar = "ارتفعت" if up and not down else ("انخفضت" if down and not up else ("دون تغيير" if not up and not down else "تغيّرت"))
        word_en = "up" if up and not down else ("down" if down and not up else ("unchanged" if not up and not down else "changed"))
        en_label = EN_MONTHS[AR_MONTHS.index(label.split()[0])] + " " + label.split()[1]
        send_push(f"prices_{code.lower()}_", f"أسعار الوقود لشهر {label} {word_ar}", "افتح التطبيق لمعرفة تكلفة تعبئة خزانك",
                  f"{en_label} fuel prices are {word_en}", "Open the app to see your full-tank cost")


# ===================================================================== one tick
def check_country(code, cfg, now_utc, dry):
    """Returns (file_changed, change_tuple_or_None, history_tuple_or_None)."""
    data = load(cfg["file"], None)
    if data is None:
        print(code, "no file")
        return False, None, None
    now = local(cfg, now_utc)
    current = [data.get(k) for k in KEYS]
    if active(code, cfg, data, now):
        target = target_month(cfg, now)
        ar_name, en_name = AR_MONTHS[target.month - 1], EN_MONTHS[target.month - 1]
        label = ar_label(target)
        readings = {}
        for p, pub, link in primary_readings(cfg, target, current):
            r = readings.setdefault(tuple(p), {"pubs": set(), "link": link, "primary": False})
            r["pubs"].add(pub)
            r["primary"] = r["primary"] or pub in PRIMARY
        direct = feed_items(cfg, ar_name, en_name)
        found = direct + news(cfg, en_name, target)
        print(code, label, "news:", [f[2] for f in found[:8]])
        for title, link, pub in found[:12]:
            text = clean(title + " " + fetch(link))
            for labels in (cfg["labels"], cfg.get("labels_ar")):
                if not labels:
                    continue
                p = extract(cfg, text, current, labels)
                # a followed feed must show at least one change (else it is last month's story)
                if p and (title, link, pub) in direct and unchanged(p, current):
                    p = None
                if p:
                    r = readings.setdefault(tuple(p), {"pubs": set(), "link": link, "primary": False})
                    r["pubs"].add(pub or link)
                    r["primary"] = r["primary"] or (pub in PRIMARY)
                    break
        print(code, "readings:", {k: sorted(v["pubs"]) for k, v in readings.items()})
        prices, link, problems = decide(code, readings, current)
        if prices:
            out = new_file(code, cfg, data, prices, current, target, link, now_utc)
            print(code, "NEW", label, prices, "from", current)
            if not dry:
                save(cfg["file"], out)
            return True, (code, cfg, label, prices, current), (period_str(target), prices)
        # doubt = a rejected or conflicting reading, or the new period started and nothing was confirmed.
        # (one source waiting for a second is normal for a few minutes after an announcement: no issue yet)
        doubt = any("rejected" in p or "disagree" in p for p in problems)
        late = (13 <= now.day <= 15) if cfg["days"] == "monthly_mid" else ((3 if code == "BH" else 2) <= now.day <= 5)
        if (doubt or late) and not dry:
            open_issue(code, cfg, label, problems, found)
        elif problems:
            print(code, "doubt:", problems)
    if stamp(code, cfg, data, now_utc):
        print(code, "checked_at", data["checked_at"], "period", data["period"])
        if not dry:
            save(cfg["file"], data)
        return True, None, None
    print(code, "no change (file period", file_period(data), ", expected", expected_period(code, now), ")")
    return False, None, None


def tick(now_utc, dry):
    files, changed = [], []
    for code, cfg in COUNTRIES.items():
        try:
            touched, change, hist = check_country(code, cfg, now_utc, dry)
        except Exception as e:   # one country must never stop the others
            print(code, "error", type(e).__name__, e)
            continue
        if touched:
            files.append(cfg["file"])
        if change:
            changed.append(change)
        if hist and not dry:
            path = f"history_{code.lower()}.json"
            save(path, history_add(path, *hist), compact=True)
            files.append(path)
            if code == "AE":
                save("history.json", history_add("history.json", *hist), compact=True)
                files.append("history.json")
    if dry or not files:
        return changed
    msg = ("Fuel prices: " + ", ".join(c[0] + " " + c[2] for c in changed)) if changed else "Fuel data: checked_at"
    if commit_push(files, msg) and changed:
        notify(changed)
    return changed


def any_active(now_utc):
    out = []
    for code, cfg in COUNTRIES.items():
        data = load(cfg["file"], {}) or {}
        now = local(cfg, now_utc)
        if active(code, cfg, data, now):
            out.append((code, hot(code, cfg, now)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, help="keep ticking up to N minutes while a window is open")
    ap.add_argument("--dry", action="store_true", help="no writes, no git, no push, no issue")
    args = ap.parse_args(argv)
    dry = args.dry or bool(os.environ.get("DRY_RUN"))
    end = time.time() + args.loop * 60
    while True:
        if args.loop and not dry:
            git("pull", "--rebase", "-q")
        tick(utcnow(), dry)
        act = any_active(utcnow())
        print("active windows:", act or "none")
        if not args.loop or not act:
            break
        wait = HOT_EVERY_S if any(h for _, h in act) else WARM_EVERY_S
        if time.time() + wait > end:
            break
        time.sleep(wait)
    chain = "yes" if args.loop and any_active(utcnow()) else "no"
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"chain={chain}\n")
    print("chain:", chain)


if __name__ == "__main__":
    main()
