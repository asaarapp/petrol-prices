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

Month-end round (12 Dec 2026, PLAN: _store/petrol-monthend-2026-12-12/PLAN.md):
  • Watch windows per country (CALENDAR below). Hot part = 2-min ticks, rest of a window = 5 min,
    and 1 min for up to 60 min after an early trigger (a news item seen, not yet confirmed).
  • Official channels read every tick: WAM's own public Telegram preview (AE), QNA RSS (QA), ONA RSS (OM),
    the Aramco retail-fuel page (SA). News search (Google/Bing RSS) at most every 10 min per country.
  • Publish rule: the official source alone, OR 2 independent publishers agreeing; a move > 15 % needs
    the official source + 1 more, or 3 independent publishers. Plausible ranges + octane order are hard.
  • Every file carries its period end to end: period, effective_from, valid_until, period_label_ar/en.
  • Push only after the commit landed AND raw.githubusercontent.com serves the new period (old app
    versions read that URL); the push carries data {cc, period, sha} for the app to fetch by commit.
  • --simulate FIXTURE: a fake month change through the whole pipeline in a temp folder (no git, no push,
    no issue). Fake prices can never reach users.

Reliability round (16 Dec 2026), every point checked against the real pages of Oct–Dec 2026:
  • WAM's Telegram post is a headline + a link: the numbers are in the wam.ae story, so the link is followed.
  • aramco.com prints the value ABOVE the name («2.18 Gasoline 91»): the table is read in the layout it has.
  • An octane in brackets or with the word octane («Jayyid (91)», «Ultra (98-octane)», «Super Gasoline (95)») is
    not a price; a number followed by % is not a price; «0.247 dinar for Mumtaz» (price first) is skipped.
  • A move over 40 % can be read (second pass inside the plausible range); it still needs the stricter proof.
  • Search results are dated: stories older than 4 days, of another year, previews («will prices drop?») and
    lists identical to the file from a news site before the announcement day are never a source.
  • The owner is told earlier (20:00 on the announcement day), and when a push or a commit failed.

Modes:
  python3 scripts/auto_prices.py                 one tick (watchdog / heartbeat)
  python3 scripts/auto_prices.py --loop 330      keep ticking while a window is open (2 / 5 min, 1 min after a trigger)
  python3 scripts/auto_prices.py --dry           no file writes, no git, no push, no issue (prints only)
  python3 scripts/auto_prices.py --simulate scripts/fixtures/monthend_jan2027.json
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
HOT_EVERY_S = 2 * 60       # tick every 2 min in the hot part of a window
WARM_EVERY_S = 5 * 60      # tick every 5 min in the rest of a window
TRIGGER_EVERY_S = 60       # 1 min while a news trigger is waiting for the official confirmation
TRIGGER_FOR_S = 60 * 60    # how long a trigger keeps the 1-min pace
NEWS_EVERY_S = 10 * 60     # search engines (Google/Bing RSS) at most every 10 min per country
CDN_WAIT_S = 7 * 60        # push only after raw.githubusercontent.com serves the new period (max-age 300)
NEWS_MAX_AGE_D = 4         # a search result older than this is last month's (or last year's) story
PAGE_CACHE_S = 10 * 60     # a story page is fetched at most every 10 min (listing pages are never cached)
HELD_ALERT_S = 20 * 60     # the official source is read but the rule still holds it: tell the owner after 20 min
RAW = "https://raw.githubusercontent.com/asaarapp/petrol-prices/"

# Arabic search words for WAM's Telegram preview search. The Oct and Nov 2026 headlines said «الجازولين والديزل»
# without «الوقود», so both words are searched (and the latest posts are read too).
_Q_FUEL = urllib.parse.quote("الوقود")
_Q_GASOLINE = urllib.parse.quote("الجازولين")

COUNTRIES = {
    "AE": {"file": "prices.json", "name": "UAE", "ar": "الإمارات", "words": ["uae", "emirates"],
           "labels": [r"super\s*[\"“”'«»]?\s*98[\"“”'«»]?", r"special\s*[\"“”'«»]?\s*95[\"“”'«»]?",
                      r"e[\s\-]?plus(?:\s*[\"“”'«»]?\s*91[\"“”'«»]?)?", r"diesel"],
           "labels_ar": [r"سوبر\s*[\"“”'«»]?\s*98", r"خصوصي\s*[\"“”'«»]?\s*95", r"(?:إي|اي|ئي)\s*-?\s*بلس(?:\s*[\"“”'«»]?\s*91)?", r"ديزل"],
           # official: WAM's own public Telegram channel preview (posts 09:49–12:07 UAE time on the last day,
           # Oct 2024–Nov 2026). A post = headline + link to the wam.ae story that lists the prices.
           "official": [{"url": "https://t.me/s/WAMNEWS_AR", "kind": "telegram", "pub": "wam.ae"},   # latest posts
                        {"url": "https://t.me/s/WAMNEWS_AR?q=" + _Q_GASOLINE, "kind": "telegram", "pub": "wam.ae"},
                        {"url": "https://t.me/s/WAMNEWS_AR?q=" + _Q_FUEL, "kind": "telegram", "pub": "wam.ae"}],
           "official_works": True,   # an unchanged list is taken from the official source only
           "feeds": ["https://www.uaebarq.ae/ar/?s=%D8%A7%D9%84%D9%88%D9%82%D9%88%D8%AF&feed=rss2",
                     "https://www.uaebarq.ae/en/?s=fuel+prices&feed=rss2",
                     "https://www.khaleejtimes.com/stories.rss",
                     "https://gulfnews.com/stories.rss"],
           "milli": False, "days": "monthly_end", "tz": 4, "eff_day": 1},
    "SA": {"file": "prices_sa.json", "name": "Saudi Aramco gasoline", "ar": "السعودية", "words": ["saudi", "aramco", "ksa"],
           "labels": [None, r"(?:gasoline|petrol|octane)?\s*95", r"(?:gasoline|petrol|octane)?\s*91", r"diesel"],
           # the price-setter's own retail list (EN + AR = one publisher); lists 91, 95, 98, diesel, kerosene
           "primary_pages": ["https://www.aramco.com/en/what-we-do/energy-products/retail-fuels",
                             "https://www.aramco.com/ar/what-we-do/energy-products/retail-fuels"],
           "primary_labels": [r"gasoline\s*98", r"gasoline\s*95", r"gasoline\s*91", r"diesel"],
           "primary_labels_ar": [r"بنزين\s*98", r"بنزين\s*95", r"بنزين\s*91", r"ديزل"],
           # extra products read from the price-setter's page only: key → (EN label, AR label, plausible range)
           "extras": {"kerosene": (r"kerosene", r"(?:ال)?كيروسين", (0.5, 3.0))},
           # Dec 2026 list was live on the 1st (station posts 1 Dec 11:40); older pattern = 10th/11th.
           # The bot watches both and dates the list by the day it was first seen (see effective_from()).
           "official_works": True,
           "milli": False, "days": "monthly_sa", "tz": 3, "eff_day": 1},
    "QA": {"file": "prices_qa.json", "name": "Qatar", "ar": "قطر", "words": ["qatar", "qatarenergy"],
           # QNA wrote «gasoline 95 (Super)» in Feb 2026 and «Super Gasoline (95)» in Nov 2026: both are read
           "labels": [None, r"(?:gasoline|petrol)\s*95|super(?:[\s\-]*(?:grade|gasoline|petrol))?(?:\s*95)?",
                      r"(?:gasoline|petrol)\s*91|premium(?:[\s\-]*(?:grade|gasoline|petrol))?(?:\s*91)?", r"diesel"],
           "labels_ar": [None, r"(?:ال)?(?:جازولين|بنزين)\s*95|(?:ال)?(?:جازولين|بنزين)\s+(?:ال)?سوبر",
                         r"(?:ال)?(?:جازولين|بنزين)\s*91|(?:ال)?(?:جازولين|بنزين)\s+(?:ال)?ممتاز", r"(?:ال)?ديزل"],
           "official": [{"url": "https://qna.org.qa/en/Pages/RSS-Feeds/Economy-Local", "kind": "rss", "pub": "qna.org.qa"},
                        {"url": "https://qna.org.qa/ar/Pages/RSS-Feeds/Economy-Local", "kind": "rss", "pub": "qna.org.qa"}],
           "official_works": True,
           "milli": False, "days": "monthly_end", "tz": 3, "eff_day": 1},
    "OM": {"file": "prices_om.json", "name": "Oman", "ar": "عُمان", "words": ["oman", "muscat"],
           "labels": [None, r"m\s*95|95\s*octane|super", r"m\s*91|91\s*octane|regular", r"diesel"],
           # ONA answers 403 to every robot (checked 16 Dec 2026): Oman is confirmed by 2 news publishers
           "official": [{"url": "https://omannews.gov.om/rss.ona", "kind": "rss", "pub": "omannews.gov.om"}],
           # no official channel a robot may read (see NO_OFFICIAL_CHANNEL): the state-owned daily's feed is followed
           "feeds": ["https://www.omanobserver.om/rssFeed/1"],
           "milli": True, "days": "monthly_end", "tz": 4, "eff_day": 1},
    "KW": {"file": "prices_kw.json", "name": "Kuwait", "ar": "الكويت", "words": ["kuwait", "knpc"],
           # «Ultra (98-octane) … Premium (91-octane) … Special (95-octane)» (the Dec 2025 decision as published)
           "labels": [r"ultra(?:\s*98)?", r"(?:super|special)(?:\s*95)?", r"premium(?:\s*91)?", r"diesel"],
           # KUNA's site is a script app whose API robots.txt forbids; The Times Kuwait published the Jul 2026 decision
           # the same morning («Kuwait raises price of Ultra Gasoline by 50 fils for three months», 1 Jul 07:42)
           "feeds": ["https://timeskuwait.com/feed/"],
           "milli": True, "days": "quarterly", "tz": 3, "eff_day": 1},
    "BH": {"file": "prices_bh.json", "name": "Bahrain", "ar": "البحرين", "words": ["bahrain"],
           # «Jayyid (91): BD0.235 … Mumtaz (95): BD0.277 … Super (98): BD0.410» (bna.bh answers 403 to robots)
           "labels": [r"super(?:\s*98)?", r"mumtaz(?:\s*95)?", r"jayyid(?:\s*91)?", r"diesel"],
           "feeds": ["https://www.newsofbahrain.com/rss"],
           "milli": True, "days": "any", "tz": 3, "eff_day": None},
}
for _code, _cfg in COUNTRIES.items():
    _cfg["code"] = _code

# Announcement calendar (verified 12 and 16 Dec 2026 on the published stories). Local time of the country.
CALENDAR = {
    "AE": "monthly: last day of the month (WAM story 09:49–11:56, Telegram post up to 12:07), effective the 1st",
    "QA": "monthly: last day of the month (QatarEnergy via QNA, from the early morning), effective the 1st",
    "OM": "monthly: around the last day; petrol is capped and often not announced at all, effective the 1st",
    "SA": "monthly: Dec 2026 list live on the 1st; older pattern 10th/11th, both watched",
    "BH": "monthly since 2025: committee on the 1st (Dec 2026: 1 Dec 15:08), effective the 2nd",
    "KW": "quarterly: about 3 days before the quarter (29 Dec 2025 for Q1 2026), effective the 1st of the quarter",
}

# Bahrain, Oman, Kuwait: checked 16 Dec 2026, there is NO official channel a robot can read, so these three are
# confirmed by two independent publishers. Do not «fix» this by adding a Telegram channel that only carries the
# agency's name: t.me/bna_ar is a crypto-signals channel, t.me/bna_bh a private person, t.me/bnaarabic (2023),
# t.me/omannews (2024) and t.me/kunanews (2020) are abandoned, and none is linked from the agency's site.
# t.me/KNPCofficial is real but silent since Apr 2025 and never carried prices. bna.bh, omannews.gov.om,
# moo.gov.bh, mem.gov.om, nss.gov.om and bapcoenergies.com answer robots with 403 / a captcha.
NO_OFFICIAL_CHANNEL = ("BH", "OM", "KW")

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


def form_year(month, now):
    """Year of a month typed without its year (the owner's form): the one nearest to today, from 6 months back
    to 5 months ahead. «يناير» typed on 31 Dec 2026 → 2027; «ديسمبر» typed on 2 Jan 2027 → 2026."""
    return min((now.year - 1, now.year, now.year + 1),
               key=lambda y: abs((y - now.year) * 12 + month - now.month + 0.5))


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
    if kind == "monthly_sa":        # SA: list for the new month seen on the 1st (Dec 2026); old 10th/11th pattern too
        if d >= 27:
            return add_months(month_start(today), 1)
        if d <= 15:
            return month_start(today)
        return None
    if kind == "monthly_mid":       # (legacy) retail list reviewed around the 10th, effective the 11th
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


def effective_from(code, cfg, period, seen=None):
    """First day the prices apply. `seen` = local date the new list was first confirmed (for SA and BH,
    whose day is not fixed): SA seen on the 9th–15th of its month → the 11th (old pattern), else the 1st;
    BH → the 2nd of its month when the list is seen by then (every 2026 list was announced on the 1st and
    took effect on the 2nd), else the day it was seen."""
    if code == "SA" and seen is not None and seen.year == period.year and seen.month == period.month and 9 <= seen.day <= 15:
        return datetime.date(period.year, period.month, 11).isoformat()
    if cfg.get("eff_day") is None:
        if seen is None:
            return None
        return max(seen, period + datetime.timedelta(days=1)).isoformat()
    return datetime.date(period.year, period.month, cfg["eff_day"]).isoformat()


def valid_until(code, cfg, period):
    """Last day of the period when it is fixed in advance (monthly AE/QA/OM, quarterly KW); None = until the next list."""
    if cfg["days"] == "monthly_end":
        return last_day(period).isoformat()
    if cfg["days"] == "quarterly":
        return last_day(add_months(quarter_start(period), 2)).isoformat()
    return None


AR_QUARTERS = ["الربع الأول", "الربع الثاني", "الربع الثالث", "الربع الرابع"]


def _ar_day(iso):
    d = datetime.date.fromisoformat(iso)
    return f"{d.day} {AR_MONTHS[d.month - 1]} {d.year}"


def _en_day(iso):
    d = datetime.date.fromisoformat(iso)
    return f"{d.day} {EN_MONTHS[d.month - 1]} {d.year}"


def period_labels(cfg, period, eff):
    """Formal Arabic + English label: «أسعار شهر يناير 2027، سارية من 1 يناير 2027»."""
    if cfg["days"] == "quarterly":
        q = (period.month - 1) // 3
        first, last = AR_MONTHS[q * 3], AR_MONTHS[q * 3 + 2]
        ar = f"أسعار {AR_QUARTERS[q]} {period.year} ({first} إلى {last})"
        en = f"Prices for Q{q + 1} {period.year} ({EN_MONTHS[q * 3]} to {EN_MONTHS[q * 3 + 2]})"
    else:
        ar = f"أسعار شهر {ar_label(period)}"
        en = f"Prices for {EN_MONTHS[period.month - 1]} {period.year}"
    if eff:
        ar += f"، سارية من {_ar_day(eff)}"
        en += f", effective {_en_day(eff)}"
    return ar, en


def next_window(code, now):
    today = now.date() if isinstance(now, datetime.datetime) else now
    if code in ("AE", "QA", "OM", "SA"):
        return last_day(today).isoformat()
    if code == "BH":
        return add_months(month_start(today), 1).isoformat()
    # KW: ~25th of the last month of the quarter
    q_end = add_months(quarter_start(today), 2)
    d = q_end.replace(day=25)
    if today > d:
        d = add_months(q_end, 3).replace(day=25)
    return d.isoformat()


def hot(code, cfg, now):
    """The busiest part of a window → tick every 5 min."""
    d, h = now.day, now.hour
    if cfg["days"] == "monthly_end":   # WAM/QNA post in the morning of the last day; keep hot until noon on the 1st
        return (d == last_day(now.date()).day and h >= 6) or (d == 1 and h < 12)
    if cfg["days"] == "monthly_sa":
        return (d == last_day(now.date()).day and h >= 12) or d == 1 or d in (10, 11)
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
    """GET → text, or "" (never raises). Works without `requests` too (a failed pip install must not stop the bot)."""
    try:
        if requests is None:
            import urllib.request
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        r = requests.get(url, headers=UA, timeout=(10, 25))
        if r.status_code == 200:
            if "charset" not in r.headers.get("content-type", "").lower():
                return r.content.decode("utf-8", "replace")   # no charset given: Arabic pages are UTF-8, not Latin-1
            return r.text
        print("fetch", r.status_code, url)
    except Exception as e:
        print("fetch failed", url, type(e).__name__)
    return ""


PAGE_CACHE = {}   # story url → (epoch, text)


def fetch_cached(url, ttl=PAGE_CACHE_S):
    """A story page (not a listing): fetched at most every `ttl` seconds, so a tick stays short."""
    if SIM is not None:
        return fetch(url)
    hit = PAGE_CACHE.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    text = fetch(url)
    if text:
        if len(PAGE_CACHE) > 300:
            PAGE_CACHE.clear()
        PAGE_CACHE[url] = (time.time(), text)
    return text


def clean(text):
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text))


AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
BIDI = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"), None)
OTHER_GRADE = (r"diesel|premium|super|special|e-?plus|ultra|mumtaz|jayyid|\bm\s?9[15]\b|gasoline\s*9|"
               r"ديزل|ممتاز|سوبر|خاص|خصوصي|بلس|جازولين\s*9|بنزين\s*9")
_SUB_UNITS = ("fils", "baisa", "baisas", "baiza", "baizas", "bz", "halala", "halalas", "فلس", "فلسا", "فلساً", "هللة", "بيسة")   # 1/1000 or 1/100 of the currency
_DEC_COMMA = re.compile(r"[,،٬]\d+")     # «2,05»: a decimal comma; reading «2» would be a wrong price
_NUM = re.compile(r"(\d{1,4}(?:\.\d{1,3})?)(?:\s*(fils|bai[sz]as?|bz|halalas?|فلسا?ً?|هللة|بيسة|ريال|riyal|qr|sar|dhs|aed|kd|bd|omr))?", re.I)
_PERCENT = re.compile(r"\s*(?:%|٪|per\s?cent|في\s+الم[ئا]ة|بالم[ئا]ة)", re.I)
_OCTANE_WORD = r"(?:octane|ron\b|أوكتان|اوكتان)"
# «0.247 dinar for Mumtaz (95)»: the price stands BEFORE its grade, so the number after the name is the next grade's
_PRICE_FIRST = re.compile(r"(?:dinars?|fils|bai[sz]as?|riyals?|dirhams?|lit(?:re|er))\s+for\s+(?:the\s+)?$", re.I)


def _octane(text, n):
    """The number is the grade's octane, not a price: «(95)», «"98"», «91-octane», «octane 95»."""
    if n.group(1) not in ("91", "95", "98") or n.group(2):
        return False
    before = text[max(0, n.start() - 12):n.start()].rstrip()
    after = text[n.end(1):n.end(1) + 12].lstrip()
    if re.match(r"-?\s*" + _OCTANE_WORD, after, flags=re.I) or re.search(_OCTANE_WORD + r"$", before, flags=re.I):
        return True
    return before[-1:] in tuple("([«\"“'") and after[:1] in tuple(")]»\"”'")


def read_number(text, label, milli, cur, rng=None):
    """The number that follows the grade name: first a value within ±40 % of the current price; if there is
    none, a value inside the country's plausible range (a move over 40 %, as Oman diesel 0.258 → 0.444 in
    Dec 2026; decide() then asks for the stricter proof of a big move).
    Never a price: a number after another grade's name (Dec 2026: «Super and diesel remain unchanged at 2.05»
    once gave Qatar 95 the diesel price), an octane («Jayyid (91)», «Ultra (98-octane)»: the next number is
    read instead), a percentage, and the number after a grade whose price was written before its name."""
    if cur is None and rng is None:
        return None
    found = []
    for m in re.finditer(r"(?:" + label + r")", text, flags=re.I):
        if _PRICE_FIRST.search(text[max(0, m.start() - 24):m.start()]):
            continue
        pos, n = m.end(), None
        for _ in range(4):
            n = _NUM.search(text, pos, m.end() + 100)
            if n is None or n.start() - m.end() > 80:
                n = None
                break
            comma = _DEC_COMMA.match(text, n.end(1))
            # not a price, read the next number: an octane, a decimal comma, and an amount in fils/halalas where
            # prices are written in whole currency («rises by 4 fils to Dh4.28»)
            if not (_octane(text, n) or comma
                    or (not milli and (n.group(2) or "").lower() in _SUB_UNITS)):
                break
            pos, n = (comma.end() if comma else n.end(1)), None
        if n is None:
            continue
        if re.search(OTHER_GRADE, text[m.end():n.start()], flags=re.I):
            continue
        if _PERCENT.match(text, n.end(1)):
            continue
        v = float(n.group(1))
        unit = (n.group(2) or "").lower()
        if milli and (unit in _SUB_UNITS or v >= 20):
            v = v / 1000.0
        found.append(round(v, 3))
    windows = ([(cur * 0.6, cur * 1.4)] if cur is not None else []) + ([tuple(rng)] if rng is not None else [])
    for lo, hi in windows:
        for v in found:
            if lo <= v <= hi:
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
        rng = PLAUSIBLE.get(cfg.get("code"), [None] * 4)[i]
        v = read_number(text, label, cfg["milli"], current[i], rng)
        if v is None:
            if current[i] is None:   # a grade the file does not carry yet is optional
                out.append(None)
                continue
            return None
        out.append(v)
    if all(x is None for x in out):
        return None
    g = [x for x in out[:3] if x is not None]
    if any(g[k] < g[k + 1] for k in range(len(g) - 1)):   # higher octane costs the same or more
        return None
    return out


def primary_heading(text):
    """«Prices for the month of December 2026» / «أسعار المنتجات لشهر ديسمبر 2026» in normalised text →
    (date(2026, 12, 1), index right after the heading), or (None, 0)."""
    m = re.search(r"month of\s+(" + "|".join(EN_MONTHS) + r")\s+(\d{4})", text, flags=re.I)
    if m:
        return datetime.date(int(m.group(2)), [x.lower() for x in EN_MONTHS].index(m.group(1).lower()) + 1, 1), m.end()
    m = re.search(r"لشهر\s+(" + "|".join(AR_MONTHS) + r")\s+(\d{4})", text)
    if m:
        return datetime.date(int(m.group(2)), AR_MONTHS.index(m.group(1)) + 1, 1), m.end()
    return None, 0


def primary_page_month(text):
    """The month the price-setter's page states, as the first day of that month (None if it states none)."""
    return primary_heading(normalise(text))[0]


_TNUM = r"(?<![\d.])(\d{1,3}(?:\.\d{1,3})?)(?![\d.])"


def table_layout(seg, labels):
    """How the price table under the month heading is written: True = the value stands before its name
    («2.18 Gasoline 91», aramco.com since at least Nov 2026), False = after it («Gasoline 91 2.18»),
    None = none of these names is in the table. Decided by what comes first under the heading."""
    names = [m.start() for m in (re.search(l, seg, flags=re.I) for l in labels if l) if m]
    num = re.search(_TNUM, seg)
    if not names or not num:
        return None
    return num.start() < min(names)


def table_prices(seg, labels, value_first):
    """One number per name, read in the table's own layout (the number must touch the name)."""
    out = []
    for l in labels:
        m = None
        if l:
            pat = (_TNUM + r"\s{0,3}(?:" + l + r")(?!\d)") if value_first else (r"(?:" + l + r")\s{0,3}[:\-–]?\s{0,3}" + _TNUM)
            m = re.search(pat, seg, flags=re.I)
        out.append(float(m.group(1)) if m else None)
    return out


def primary_readings(cfg, target, current, pages=None, extras_cur=None):
    """Read the price-setter's own page. Returns [(prices, publisher, url, extras)] only when the page states
    the awaited month and its table gives every grade the file carries, inside the plausible range and in
    octane order (a table read in the wrong layout breaks that order, so it can never be published)."""
    out = []
    for url in cfg.get("primary_pages", []):
        text = normalise(clean(pages.get(url, "") if pages is not None else fetch(url)))
        if not text:
            continue
        month, end = primary_heading(text)
        if month != target:
            print("primary page month", month, "≠", target, url)
            continue
        seg = text[end:end + 500]
        for lang, labels in enumerate((cfg.get("primary_labels"), cfg.get("primary_labels_ar"))):
            if not labels:
                continue
            value_first = table_layout(seg, labels)
            if value_first is None:
                continue
            p = table_prices(seg, labels, value_first)
            if all(v is None for v in p) or any(v is None and c is not None for v, c in zip(p, current)) or hard_guard(cfg["code"], p):
                print("primary page table not readable", p, url)
                continue
            extras = {}
            for key, spec in (cfg.get("extras") or {}).items():
                v = table_prices(seg, [spec[lang]], value_first)[0]
                if v is not None and spec[2][0] <= v <= spec[2][1]:
                    extras[key] = v
            out.append((p, publisher(url) or url, url, extras))
            break
    return out


def mentions_target(text, target):
    """The text names the awaited month (Arabic or English), so it is not last month's story."""
    t = normalise(text)
    return AR_MONTHS[target.month - 1] in t or EN_MONTHS[target.month - 1].lower() in t.lower()


FUEL_WORDS = ("وقود", "البنزين", "الجازولين", "الديزل", "fuel", "petrol", "gasoline", "diesel")


def telegram_posts(page, max_age_h=72, now_utc=None):
    """Public Telegram channel preview (t.me/s/...) → [(utc datetime, text, post url, links in the text)], newest last."""
    now_utc = now_utc or utcnow()
    out = []
    for block in re.split(r'class="tgme_widget_message_wrap', page)[1:]:
        tm = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        body = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, flags=re.S)
        link = re.search(r'class="tgme_widget_message_date"[^>]*href="([^"]+)"', block)
        if not (tm and body):
            continue
        at = parse_iso(tm.group(1))
        if at is None or (now_utc - at) > datetime.timedelta(hours=max_age_h) or at > now_utc + datetime.timedelta(minutes=5):
            continue
        hrefs = [html.unescape(h) for h in re.findall(r'href="(https?://[^"]+)"', body.group(1))]
        out.append((at, clean(body.group(1).replace("<br/>", " ").replace("<br>", " ")), link.group(1) if link else "", hrefs))
    return out


def rss_date(pub):
    """RSS pubDate («Tue, 01 Dec 2026 12:08:00 GMT», «… +0400», «… Z») → naive UTC datetime, or None."""
    pub = (pub or "").strip()
    try:
        when = datetime.datetime.strptime(pub[:25].strip(), "%a, %d %b %Y %H:%M:%S")
    except ValueError:
        return None
    off = re.search(r"([+-])(\d{2}):?(\d{2})\s*$", pub)
    if off:
        sign = 1 if off.group(1) == "+" else -1
        when -= sign * datetime.timedelta(hours=int(off.group(2)), minutes=int(off.group(3)))
    return when


def rss_items(xml, max_age_h=72, now_utc=None):
    """RSS → [(title, link, description)] for items of the last `max_age_h` hours (undated items kept)."""
    now_utc = now_utc or utcnow()
    out = []
    for it in re.findall(r"<item[^>]*>(.*?)</item>", xml, flags=re.S):
        def tag(name):
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", it, re.S)
            return html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
        when = rss_date(tag("pubDate"))
        if when is not None and (now_utc - when) > datetime.timedelta(hours=max_age_h):
            continue
        out.append((clean(tag("title")).translate(BIDI), tag("link"), clean(tag("description"))))
    return out


def official_items(src, now_utc=None):
    """Fuel posts of one official channel → [(text, link)]. Telegram: the post + the agency's own story it
    links to (WAM posts «headline + wam.ae/a/…»; the prices are in the story). RSS: title + summary + story."""
    page = fetch(src["url"])
    items = []
    if not page:
        return items
    if src["kind"] == "telegram":
        for _, text, link, hrefs in telegram_posts(page, now_utc=now_utc):
            if any(w in text.lower() for w in FUEL_WORDS):
                own = [h for h in hrefs if publisher(h) == src["pub"]][:2]
                items.append((text, link or src["url"], own))
    else:
        for title, link, desc in rss_items(page, now_utc=now_utc):
            if any(w in (title + " " + desc).lower() for w in FUEL_WORDS):
                items.append((title + " " + desc, link or src["url"], [link] if link else []))
    return items


def official_readings(cfg, target, current, now_utc=None):
    """The price-setter or its official news agency on a machine-readable channel (every tick).
    Returns [(prices, publisher, url)] for posts that name the awaited month and carry all grades."""
    out, seen = [], set()
    for src in cfg.get("official", []):
        for text, link, follow in official_items(src, now_utc):
            if link in seen:      # the same post from the search page and the latest-posts page
                continue
            seen.add(link)
            for h in follow:
                text += " " + clean(fetch_cached(h))
            if not mentions_target(text, target):
                continue
            for labels in (cfg.get("labels_ar"), cfg["labels"]):
                if not labels:
                    continue
                p = extract(cfg, text, current, labels)
                if p:
                    out.append((p, src["pub"], link))
                    break
    return out


TRUSTED = ("wam.ae", "emaratalyoum.com", "khaleejtimes.com", "gulfnews.com", "thenationalnews.com", "albayan.ae",
           "alkhaleej.ae", "alittihad.ae", "zawya.com", "gulfbusiness.com", "arabianbusiness.com", "argaam.com",
           "arabnews.com", "saudigazette.com.sa", "spa.gov.sa", "aramco.com", "aleqt.com", "alarabiya.net", "okaz.com.sa",
           "thepeninsulaqatar.com", "gulf-times.com", "qatar-tribune.com", "qna.org.qa", "qatarenergy.qa", "alsharq.com",
           "timesofoman.com", "omanobserver.om", "muscatdaily.com", "omannews.gov.om", "atheer.om",
           "kuwaittimes.com", "arabtimesonline.com", "timeskuwait.com", "kuna.net.kw", "alqabas.com", "aljarida.com",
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


# A story that guesses the next prices («Will petrol rates drop in January?») lists the CURRENT prices: never a source.
PREVIEW = re.compile(r"\?|؟|expected|likely|forecast|predict|ahead of|set to announce|to be announced|هل |توقع|مرتقب", re.I)
_YEAR = r"(?<!\d)((?:19|20|21)\d{2})(?!\d)"
ITEM = {}   # story link → {"when": utc datetime or None, "loose": the title names no month}


def period_months(cfg, target):
    """Month numbers of the awaited period (3 for a quarter)."""
    return [add_months(target, i).month for i in range(3 if cfg["days"] == "quarterly" else 1)]


def title_year_ok(cfg, title, target):
    """A title that carries a year carries the right one: «January 2026» is never the awaited January 2027
    (a year-old story found again by a search engine); any other year in it («31 Dec 2026») is the awaited
    one or the year of the month before."""
    t = title.translate(AR_DIGITS)
    years = {int(y) for y in re.findall(_YEAR, t)}
    if years and not (years & {target.year, add_months(target, -1).year}):
        return False
    for m in period_months(cfg, target):
        for name in (EN_MONTHS[m - 1], AR_MONTHS[m - 1]):
            if any(int(y) != target.year for y in re.findall(re.escape(name) + r"\s*,?\s*" + _YEAR, t, flags=re.I)):
                return False
    return True


def url_year_stale(url, now_utc):
    """A dated address of another year (…/2025-12/31/…, date=30/11/2025) = an old story, whatever the search
    engine says about its date."""
    years = {int(y) for y in re.findall(_YEAR, urllib.parse.unquote(url or ""))}
    near = {(now_utc + datetime.timedelta(days=d)).year for d in (-40, 0, 40)}
    return bool(years) and not (years & near)


def title_matches(cfg, title, en_name, target, fresh=False):
    """A news title about this country's fuel prices for the awaited period. `fresh` (the search engine dates
    the story in the last days) also accepts a title that names no month at all («Bahrain announces new fuel
    prices»); the story text must then name the awaited month and year (check_country)."""
    tl = title.lower()
    if not any(w in tl for w in ("fuel", "petrol", "gasoline", "diesel")):
        return False
    if not any(w in tl for w in cfg["words"]):
        return False
    if PREVIEW.search(title) or not title_year_ok(cfg, title, target):
        return False
    named = [m for m in range(1, 13) if re.search(r"\b" + EN_MONTHS[m - 1].lower() + r"\b", tl) or AR_MONTHS[m - 1] in title]
    if any(m in period_months(cfg, target) for m in named):
        return True
    if cfg["days"] == "quarterly" and EN_QUARTERS[(target.month - 1) // 3] in tl and str(target.year) in tl:
        return True
    return fresh and not named


def news(cfg, en_name, target, now_utc=None):
    """Search engines (Bing/Google news RSS) → [(title, link, publisher)] from trusted publishers only.
    Never a source: a story older than NEWS_MAX_AGE_D days (Bing has no date filter: on 16 Dec 2026 it still
    returned the 29 Dec 2025 Kuwait story), a dated address of another year, a preview."""
    now_utc = now_utc or utcnow()
    queries = [f"{cfg['name']} fuel prices {en_name} {target.year}", f"{cfg['name']} fuel prices {en_name}"]
    if cfg["days"] == "quarterly":
        queries.append(f"{cfg['name']} fuel prices {EN_QUARTERS[(target.month - 1) // 3]} {target.year}")
    found, seen = [], set()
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
            if link in seen or not (trusted(link) or trusted(src)):
                continue
            when = rss_date((re.search(r"<pubDate>(.*?)</pubDate>", it, re.S) or [None, ""])[1])
            if when is None:      # an undated result cannot be told from last year's story: never a source
                continue
            if (now_utc - when) > datetime.timedelta(days=NEWS_MAX_AGE_D):
                continue
            if url_year_stale(link, now_utc):
                continue
            if title_matches(cfg, title, en_name, target, fresh=when is not None):
                seen.add(link)
                found.append((title, link, publisher(link) or publisher(src)))
                ITEM[link] = {"when": when, "loose": not title_matches(cfg, title, en_name, target)}
    return found


def feed_items(cfg, ar_name, en_name, now_utc=None, target=None):
    """Followed feeds (one publisher per site, AR + EN copies = one), last 3 days only, previews left out.
    With `target`, a dated title about this country's fuel prices that names no month («Kuwait raises price of
    Ultra Gasoline by 50 fils for three months») is kept as «loose»: its text must name the month and the year."""
    found = []
    limit = (now_utc or utcnow()) - datetime.timedelta(days=3)
    for url in cfg.get("feeds", []):
        for it in re.findall(r"<item>(.*?)</item>", fetch(url), flags=re.S):
            title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>|<.*?>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1])).translate(BIDI)
            link = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", (re.search(r"<link>(.*?)</link>", it, re.S) or [None, ""])[1])).strip()
            when = rss_date((re.search(r"<pubDate>(.*?)</pubDate>", it, re.S) or [None, ""])[1])
            if when is not None and when < limit:
                continue
            tl = title.lower()
            if PREVIEW.search(title):
                continue
            named = ar_name in title or en_name.lower() in tl
            loose = (not named and target is not None and when is not None
                     and title_matches(cfg, title, en_name, target, fresh=True))
            if loose or (named and any(w in tl for w in ("وقود", "الوقود", "البنزين", "الجازولين", "fuel", "petrol", "gasoline"))):
                found.append((title, link, publisher(link) or publisher(url) or (urllib.parse.urlparse(url).hostname or "feed").lower()))
                ITEM[link] = {"when": when, "loose": loose}
    return found


def announced_since(cfg, target):
    """First local day an announcement of the awaited period can be dated: the day before a month starts
    (AE/QA/OM last day, BH the 1st), five days before a quarter (KW)."""
    return target - datetime.timedelta(days=5 if cfg["days"] == "quarterly" else 1)


def unchanged_ok(cfg, link, target):
    """May a NEWS story whose numbers all equal the file's be counted? Only where no official channel can be
    read (OM, BH, KW), and only when the story is dated on or after the announcement day: a preview or last
    month's story repeats the current prices, and two of them would «confirm» a month nobody announced."""
    if cfg.get("official_works"):
        return False
    when = (ITEM.get(link) or {}).get("when")
    return when is not None and (when + datetime.timedelta(hours=cfg["tz"])).date() >= announced_since(cfg, target)


# ===================================================================== safety guard
MAX_JUMP = 0.15
MIN_SOURCES = 2
SETTER_BOTH_PAGES_OK = True   # big move: the price-setter's EN + AR tables agreeing = official + 1 (see decide())
BOTH_MAX_JUMP = 0.35           # … up to a 35 % move; above that even the price-setter's two pages wait for a publisher
PLAUSIBLE = {   # [98, 95, 91, diesel] in local currency per litre; None = grade not published
    "AE": [(1.5, 6.0), (1.4, 6.0), (1.3, 6.0), (1.5, 6.5)],
    "SA": [(2.0, 6.0), (1.5, 4.0), (1.4, 4.0), (0.5, 3.5)],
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


def hard_guard(code, prices):
    """Never publishable: a number outside the country's plausible range, or higher octane cheaper."""
    for i, v in enumerate(prices):
        rng = PLAUSIBLE.get(code, [None] * 4)[i]
        if v is not None and rng and not (rng[0] <= v <= rng[1]):
            return f"{KEYS[i]}={v} outside plausible range {rng}"
    g = [x for x in prices[:3] if x is not None]
    if any(g[k] < g[k + 1] for k in range(len(g) - 1)):
        return "higher octane is cheaper"
    return None


def big_moves(prices, current):
    return [f"{KEYS[i]} {old} -> {v}" for i, (v, old) in enumerate(zip(prices, current))
            if v is not None and old and abs(v / old - 1) > MAX_JUMP]


def compatible(a, b):
    """Two readings agree on every grade both carry (at least 2 in common)."""
    common = [(x, y) for x, y in zip(a, b) if x is not None and y is not None]
    return len(common) >= 2 and all(abs(x - y) < 0.0005 for x, y in common)


def decide(code, readings, current, unverified=()):
    """readings: {tuple(prices): {"pubs": set, "link": str, "primary": bool, "both": bool}} → (prices|None, link|None, problems).

    Rule (owner, 12 Dec 2026): publish when the official source states it, OR 2 independent publishers agree.
    A grade moving more than 15 % needs the official source + 1 more publisher, or 3 publishers.
    Readings that agree on their common grades support each other (a news story without 98 supports the
    price-setter's full list). Every grade of the published list needs that support on its own; a grade the
    file does not carry yet and nobody confirms is left out, a grade the file carries blocks publishing.

    16 Dec 2026: (a) "both" = the price-setter's own table read with the same numbers on its English AND its
    Arabic page (aramco.com): that counts as the official source + 1 for a big move, because nobody else
    reports the monthly Saudi list (98 moved 5.09 → 3.89 in Dec 2026 and would have waited for days).
    (b) `unverified` = grades whose number in the file is itself flagged unconfirmed (Kuwait 98): a move
    measured against an unconfirmed number says nothing, so the normal rule (official, or 2 publishers) applies."""
    problems, ok = [], []
    items = [(list(p), r) for p, r in readings.items()]
    for p, r in items:
        why = hard_guard(code, p)
        if why:
            problems.append(f"{p} from {sorted(r['pubs'])}: rejected, {why}")
            continue
        support = [(q, s) for q, s in items if compatible(p, q) and not hard_guard(code, q)] or [(p, r)]
        out, waiting = list(p), []
        for i, v in enumerate(p):
            if v is None:
                continue
            pubs = set().union(*[s["pubs"] for q, s in support if q[i] is not None and abs(q[i] - v) < 0.0005])
            official = any(s.get("primary") for q, s in support if q[i] is not None and abs(q[i] - v) < 0.0005)
            both = (SETTER_BOTH_PAGES_OK and bool(current[i]) and abs(v / current[i] - 1) <= BOTH_MAX_JUMP
                    and any(s.get("both") for q, s in support if q[i] is not None and abs(q[i] - v) < 0.0005))
            big = bool(current[i]) and abs(v / current[i] - 1) > MAX_JUMP and KEYS[i] not in unverified
            enough = ((official and (len(pubs) >= 2 or both)) or len(pubs) >= 3) if big else (official or len(pubs) >= MIN_SOURCES)
            if not enough:
                if current[i] is None:
                    out[i] = None          # new grade, not confirmed: leave it out
                else:
                    waiting.append(KEYS[i] + (" (move over 15 %: needs the official source + 1, or 3 publishers)" if big else ""))
        # a list that is silent about a grade the file carries (a news story without Saudi 98) is never published
        # on its own: new_file() would drop that grade from the app. It still supports a complete list.
        waiting += [KEYS[i] + " (not in this list)" for i, v in enumerate(p) if v is None and current[i] is not None]
        all_pubs = set().union(*[s["pubs"] for _, s in support])
        if waiting or all(v is None for v in out):
            problems.append(f"{p} from {sorted(all_pubs)}: waiting for confirmation of {', '.join(waiting) or 'all grades'}")
            continue
        ok.append((out, r["link"], r.get("primary", False)))
    # one answer only: the most complete list; any confirmed list that disagrees with it = conflict
    ok.sort(key=lambda x: (-sum(v is not None for v in x[0]), not x[2]))
    if ok and any(not compatible(ok[0][0], o[0]) for o in ok[1:]):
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
    vu = valid_until(code, cfg, fp)
    if vu:
        data["valid_until"] = vu
    else:
        data.pop("valid_until", None)
    data["period_label_ar"], data["period_label_en"] = period_labels(cfg, fp, data.get("effective_from"))
    data["next_window"] = next_window(code, now)
    data["checked_at"] = iso_local(cfg, now)
    data["checked"] = now.strftime("%Y-%m-%d")   # app 1.2 reads this
    return True


def new_file(code, cfg, data, prices, current, target, link, now_utc, extras=None):
    now = local(cfg, now_utc)
    label = ar_label(target)
    out = {"month": label, "source": link}
    for k, v, old in zip(KEYS, prices, current):
        if v is not None:
            out[k] = v
            if old is not None:
                out["prev_" + k] = old
    for k, v in (extras or {}).items():   # SA kerosene: from the new list
        out[k] = v
        if data.get(k) is not None:
            out["prev_" + k] = data[k]
    for k in (cfg.get("extras") or {}):   # never dropped: check_country() does not publish a list without it; if
        if k not in out and data.get(k) is not None:   # one arrives here anyway, the last confirmed value stays
            out[k] = data[k]
    drop = set(KEYS) | set(cfg.get("extras") or {}) | {"valid_until", "period_label_ar", "period_label_en", "verified", "checked", "checked_at", "source", "month", "period", "effective_from",
                        "announced_at", "unverified", "unverified_grades", "next_window", "quarter", "cadence", "last_confirmed"}
    for k, v in data.items():   # keep extra fields (e.g. OM diesel_card, AE poll_closed)
        if k not in drop and not k.startswith("prev_"):
            out[k] = v
    out["verified"] = True
    out["period"] = period_str(target)
    eff = effective_from(code, cfg, target, seen=now.date())
    if eff:
        out["effective_from"] = eff
    out["announced_at"] = iso_local(cfg, now)
    stamp(code, cfg, out, now_utc, force=True)
    return out


def history_add(path, period, prices, eff=None):
    hist = load(path, None) or {"note": "Verified periods only. p = [super98, special95, eplus91, diesel], null = grade not published.", "months": []}
    months = [m for m in hist.get("months", []) if m.get("m") != period]
    months.append({"m": period, "p": prices, **({"e": eff} if eff else {})})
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


ISSUES_SWEPT = set()   # countries whose resolved fuel issues were already swept in this run


def resolved_issue(code, cfg, fp, title):
    """True when an open fuel issue title belongs to this country and to period fp or one of the 11 before it."""
    mine = (f"مراجعة يدوية: أسعار الوقود في {cfg['ar']} (", f"⛽ {code} ")
    if code == "AE":
        mine += ("\U0001f514 أسعار ",)   # legacy UAE title of the old bot
    return title.startswith(mine) and any(ar_label(add_months(fp, -i)) in title for i in range(12))


def close_resolved_issues(code, cfg, data):
    """Issues only for real problems: once a country's file holds the confirmed expected period, close its
    open fuel review issues for that period or an older one (new and legacy titles). Once per country per run."""
    if SIM is not None or code in ISSUES_SWEPT or not os.environ.get("REPO"):
        return
    fp = file_period(data)
    if fp is None or data.get("verified") is False:
        return
    ISSUES_SWEPT.add(code)
    r = gh("issue", "list", "--state", "open", "--limit", "100", "--json", "number,title")
    try:
        issues = json.loads(r.stdout or "[]")
    except ValueError:
        return
    for i in issues:
        if resolved_issue(code, cfg, fp, i.get("title", "")):
            gh("issue", "close", str(i["number"]), "--comment",
               f"أُكِّدت أسعار {ar_label(fp)} ونُشرت في التطبيق، فأُغلقت هذه المراجعة تلقائيًا.")
            print(code, "closed resolved issue", i["number"])


LANG_TOPICS = ["ar", "en", "hi", "ml", "ur", "tl", "bn"]   # the apps' 7 languages (fuel_{cc}_{lang})
FUEL_AR = [("super98", "سوبر 98"), ("special95", "خصوصي 95"), ("eplus91", "إي بلس 91"), ("diesel", "ديزل")]
FUEL_EN = [("super98", "Super 98"), ("special95", "Special 95"), ("eplus91", "E-Plus 91"), ("diesel", "Diesel")]
# Each country's own grade names, exactly as the apps show them (Country.kt FUEL_SETS / Country.swift).
GRADE_NAMES = {
    "AE": {"super98": ("سوبر 98", "Super 98"), "special95": ("خصوصي 95", "Special 95"), "eplus91": ("إي بلس 91", "E-Plus 91"), "diesel": ("ديزل", "Diesel")},
    "SA": {"super98": ("بنزين 98", "Gasoline 98"), "special95": ("بنزين 95", "Gasoline 95"), "eplus91": ("بنزين 91", "Gasoline 91"), "diesel": ("ديزل", "Diesel")},
    "KW": {"super98": ("ألترا 98", "Ultra 98"), "special95": ("سوبر 95", "Super 95"), "eplus91": ("ممتاز 91", "Premium 91"), "diesel": ("ديزل", "Diesel")},
    "QA": {"special95": ("سوبر 95", "Super 95"), "eplus91": ("ممتاز 91", "Premium 91"), "diesel": ("ديزل", "Diesel")},
    "BH": {"super98": ("سوبر 98", "Super 98"), "special95": ("ممتاز 95", "Mumtaz 95"), "eplus91": ("جيد 91", "Jayyid 91"), "diesel": ("ديزل", "Diesel")},
    "OM": {"special95": ("ممتاز 95", "M95"), "eplus91": ("عادي 91", "M91"), "diesel": ("ديزل", "Diesel")},
}
# Oman with the subsidy-card price: the public diesel line is named as the app names it.
OM_DIESEL_NO_CARD = ("ديزل دون بطاقة الدعم", "Diesel without subsidy card")


def grade_names(code, key, out):
    """(Arabic, English) name of a grade for a country, as in the apps; UAE names only as the last fallback."""
    if code == "OM" and key == "diesel" and out.get("diesel_card") is not None:
        return OM_DIESEL_NO_CARD
    return GRADE_NAMES.get(code, {}).get(key) or dict(zip([k for k, _ in FUEL_AR], zip([n for _, n in FUEL_AR], [n for _, n in FUEL_EN])))[key]


def push_messages(code, cfg, out, current, sha=""):
    """FCM v1 messages for one new list. Conditions, so a phone on both the new (fuel_ae_ar) and the
    legacy (prices_ar) topic gets ONE message. Other languages get the English text on their own topic
    (only phones that are not also on the legacy English topic, which already got it).
    Data {cc, period, effective_from, sha, file}: the app fetches the file at that commit (no CDN wait)."""
    cc = code.lower()
    legacy = (lambda l: f"prices_{l}") if code == "AE" else (lambda l: f"prices_{cc}_{l}")
    period = out["period"]
    dec = 3 if cfg["milli"] else 2
    up = down = 0
    ar_parts, en_parts = [], []
    for k, _ in FUEL_AR:
        n_ar, n_en = grade_names(code, k, out)
        v = out.get(k)
        if v is None:
            continue
        old = current[KEYS.index(k)]
        arrow = ""
        if old is not None and v < old - 1e-9:
            arrow, down = " ▼", down + 1
        elif old is not None and v > old + 1e-9:
            arrow, up = " ▲", up + 1
        ar_parts.append(f"{n_ar}: {v:.{dec}f}" + arrow)   # Latin digits, as in the apps (12 Dec)
        en_parts.append(f"{n_en}: {v:.{dec}f}{arrow}")
    t = datetime.date.fromisoformat(period + "-01")
    eff = out.get("effective_from")
    word_ar = "انخفضت" if down and not up else ("ارتفعت" if up and not down else ("دون تغيير" if not up and not down else "صدرت"))
    word_en = "down" if down and not up else ("up" if up and not down else ("unchanged" if not up and not down else "out"))
    head_ar = f"أسعار الوقود لشهر {ar_label(t)} {word_ar}"
    head_en = f"{EN_MONTHS[t.month - 1]} {t.year} fuel prices are {word_en}"
    tail_ar = f" (سارية من {_ar_day(eff)})" if eff else ""
    tail_en = f" (effective {_en_day(eff)})" if eff else ""
    data = {"type": "fuel", "cc": code, "period": period, "effective_from": eff or "", "sha": sha, "file": cfg["file"]}
    android = {"priority": "HIGH", "notification": {"channel_id": "prices", "tag": f"fuel_{cc}"}}
    apns = {"headers": {"apns-priority": "10"}, "payload": {"aps": {"sound": "default", "thread-id": f"fuel_{cc}"}}}
    msgs = [
        {"condition": f"'fuel_{cc}_ar' in topics || '{legacy('ar')}' in topics",
         "notification": {"title": head_ar, "body": " • ".join(ar_parts) + tail_ar}},
        {"condition": f"'fuel_{cc}_en' in topics || '{legacy('en')}' in topics",
         "notification": {"title": head_en, "body": " • ".join(en_parts) + tail_en}},
    ]
    for lang in LANG_TOPICS[2:]:
        msgs.append({"condition": f"'fuel_{cc}_{lang}' in topics && !('{legacy('en')}' in topics)",
                     "notification": {"title": head_en, "body": " • ".join(en_parts) + tail_en}})
    for m in msgs:
        m.update({"data": data, "android": android, "apns": apns})
    return msgs


def send_messages(msgs):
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
    for m in msgs:
        for attempt in range(3):
            try:
                r = requests.post(url, timeout=30, headers={"Authorization": "Bearer " + creds.token}, json={"message": m})
                print("push", m["condition"], r.status_code)
                if r.status_code < 500:
                    break
            except Exception as e:
                print("push failed", type(e).__name__)
            time.sleep(3 + 5 * attempt)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def commit_push(files, msg):
    """Commit + push; returns the pushed commit sha ('' on failure)."""
    git("config", "user.name", "prices-bot")
    git("config", "user.email", "prices-bot@users.noreply.github.com")
    git("add", "--", *files)
    if git("diff", "--cached", "--quiet").returncode == 0:
        return git("rev-parse", "HEAD").stdout.strip() or "same"
    git("commit", "-m", msg)
    for attempt in range(4):
        if git("pull", "--rebase", "-q").returncode != 0:
            git("rebase", "--abort")           # never leave a half-done rebase behind
        if git("push", "-q").returncode == 0:
            return git("rev-parse", "HEAD").stdout.strip() or "pushed"
        time.sleep(5 + 10 * attempt)
    print("push failed after retries; back to the remote state, the next tick reads the sources again")
    # Without this the new file would stay in the runner only: the next tick would see «already January»,
    # stop watching, and neither the commit nor the push to phones would ever happen in this run.
    git("rebase", "--abort")
    if git("fetch", "-q", "origin").returncode == 0:
        git("reset", "-q", "--hard", "@{upstream}")
    else:   # no network at all: drop our own commit, or a later «checked_at» commit would carry the new prices
        git("reset", "-q", "--hard", "HEAD~1")   # to the app without the notification to phones
    return ""


def wait_cdn(file, period, limit_s=CDN_WAIT_S):
    """Old app versions read raw.githubusercontent.com/…/main/<file> (cached up to 5 min).
    Wait until it serves the new period, so a push never opens an app that still shows last month."""
    end = time.time() + limit_s
    while time.time() < end:
        try:
            if json.loads(fetch(RAW + "main/" + file) or "{}").get("period") == period:
                return True
        except ValueError:
            pass
        time.sleep(20)
    print("CDN still old after", limit_s, "s; sending anyway (the push carries the commit sha)")
    return False


def alert(title, body):
    """One GitHub issue for the owner (deduplicated by title, open or closed). Never raises."""
    try:
        lst = gh("issue", "list", "--state", "all", "--search", title, "--json", "title")
        if title not in (lst.stdout or ""):
            gh("issue", "create", "--title", title, "--body", body)
    except Exception as e:
        print("alert failed", type(e).__name__, e)


def notify(changed, sha):
    """Push to phones, one country after the other. A failure (FCM down, key problem) never stops the bot and
    never hides: the prices are already published, and the owner gets one issue."""
    for code, cfg, label, prices, current, out in changed:
        try:
            wait_cdn(cfg["file"], out["period"])
            send_messages(push_messages(code, cfg, out, current, sha))
        except Exception as e:
            print(code, "push to phones failed", type(e).__name__, e)
            alert(f"تنبيه: لم يُرسل إشعار أسعار الوقود في {cfg['ar']} ({label})",
                  f"نُشرت أسعار {label} في الملف `{cfg['file']}` (الإيداع {sha})، لكن إرسال الإشعار إلى الهواتف فشل: "
                  f"{type(e).__name__}.\n\nالأسعار ظاهرة في التطبيق. لإعادة الإرسال يدويًا راجع صفحة Actions.")


# ===================================================================== simulation (dry run of a month change)
class Sim:
    """--simulate: a fixture serves every URL; files live in a temp folder; git/push/issues are recorded only."""
    def __init__(self, fixture):
        self.fx = fixture
        self.pages = {}
        self.commits, self.pushes, self.issues = [], [], []


SIM = None


def sim_fetch(url):
    for key, text in SIM.pages.items():
        if url == key or (key.endswith("*") and url.startswith(key[:-1])):
            return text
    return ""


# ===================================================================== one tick
LAST_NEWS = {}     # code → utc time of the last search-engine query (throttle)
TRIGGERS = {}      # code → utc time an unconfirmed reading or news item was first seen (1-min pace)
SEEN = {}          # code → readings and story links already seen in this run


def late_for(code, cfg, now, found):
    """Time to ask a human: the window is ending and nothing was confirmed."""
    d, h = now.day, now.hour
    if cfg["days"] == "monthly_sa":
        return (4 <= d <= 15 and bool(found)) or 13 <= d <= 15   # others report the new list, we cannot confirm
    if cfg["days"] == "monthly_mid":
        return 13 <= d <= 15
    last = last_day(now.date()).day
    if code == "BH":                      # announced on the 1st (15:08 on 1 Dec 2026), in force on the 2nd
        return (d == 2 and h >= 12) or 3 <= d <= 5
    if cfg["days"] == "monthly_end":      # announced on the last day (AE by 12:07, QA in the morning): tell the
        return (d == last and h >= 20) or 1 <= d <= 5   # owner that evening, 4 h before the prices take effect
    if cfg["days"] == "quarterly":        # KW: decided about 3 days before the quarter
        return (now.month in (3, 6, 9, 12) and d == last and h >= 20) or (now.month in (1, 4, 7, 10) and d <= 5)
    return 2 <= d <= 5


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
        readings, extras = {}, {}

        def add(p, pub, link, primary):
            r = readings.setdefault(tuple(p), {"pubs": set(), "link": link, "primary": False})
            r["pubs"].add(pub)
            if primary and not r["primary"]:
                r["link"] = link
            r["primary"] = r["primary"] or primary

        extras_cur = {k: data.get(k) for k in (cfg.get("extras") or {})}
        own = primary_readings(cfg, target, current, extras_cur=extras_cur)
        for p, pub, link, ex in own:
            add(p, pub, link, pub in PRIMARY)
            extras = extras or ex
        for key, r in readings.items():      # the same table on two pages of the price-setter (EN + AR)
            r["both"] = len({link for p, pub, link, ex in own if tuple(p) == key and pub in PRIMARY}) >= 2
        for p, pub, link in official_readings(cfg, target, current, now_utc):
            add(p, pub, link, True)
        direct = feed_items(cfg, ar_name, en_name, now_utc, target)
        searched = []
        if SIM is not None or (now_utc - LAST_NEWS.get(code, datetime.datetime.min)).total_seconds() >= NEWS_EVERY_S:
            LAST_NEWS[code] = now_utc
            searched = news(cfg, en_name, target, now_utc)
        found = direct + searched
        print(code, label, "news:", [f[2] for f in found[:8]])
        for title, link, pub in found[:12]:
            text = clean(title + " " + fetch_cached(link))
            # the story must name the awaited month; one whose title names no month must name the year too
            if not any(mentions_target(text, add_months(target, i)) for i in range(len(period_months(cfg, target)))):
                continue
            if (ITEM.get(link) or {}).get("loose") and str(target.year) not in normalise(text):
                continue
            for labels in (cfg["labels"], cfg.get("labels_ar")):
                if not labels:
                    continue
                p = extract(cfg, text, current, labels)
                # numbers identical to the file's: from the official publisher, or (where there is no official
                # channel) from a story dated on the announcement day; else it is a preview / last month's story
                if p and unchanged(p, current) and pub not in PRIMARY and not unchanged_ok(cfg, link, target):
                    print(code, "unchanged list from", pub, "not counted (no dated announcement)")
                    p = None
                if p:
                    add(p, pub or link, link, pub in PRIMARY)
                    break
        print(code, "readings:", {k: sorted(v["pubs"]) for k, v in readings.items()})
        prices, link, problems = decide(code, readings, current, unverified=tuple(data.get("unverified_grades") or ()))
        lost = [k for k in (cfg.get("extras") or {}) if data.get(k) is not None and k not in extras]
        if prices and lost:   # the file carries kerosene, this list does not: wait for the price-setter's own table
            problems.append(f"{prices}: waiting for {', '.join(lost)} from the price-setter's table")
            prices = None
        if prices:
            TRIGGERS.pop(code, None)
            out = new_file(code, cfg, data, prices, current, target, link, now_utc, extras=extras)
            print(code, "NEW", label, prices, extras or "", "from", current)
            if not dry:
                save(cfg["file"], out)
            return True, (code, cfg, label, prices, current, out), (period_str(target), prices, out.get("effective_from"))
        # early trigger: poll the official channels every minute for a while. Armed by something NEW only (a
        # story that sits in a feed for days must not keep the 1-min pace, nor block it on the real day).
        sig = set(readings) | {f[1] for f in found}
        new = sig - SEEN.setdefault(code, set())
        SEEN[code] |= sig
        if new and (code not in TRIGGERS or (now_utc - TRIGGERS[code]).total_seconds() >= TRIGGER_FOR_S):
            TRIGGERS[code] = now_utc
            print(code, "early trigger: polling official channels every", TRIGGER_EVERY_S, "s")
        # doubt = a rejected or conflicting reading, or the window is ending and nothing was confirmed.
        # (one source waiting for a second is normal for a few minutes after an announcement: no issue yet)
        doubt = any("rejected" in p or "disagree" in p for p in problems)
        # the official source is read, yet the rule holds it (a move over 15 % without a second publisher):
        # after 20 min this needs the owner, not more waiting
        if any(r["primary"] for r in readings.values()) and (now_utc - TRIGGERS.get(code, now_utc)).total_seconds() >= HELD_ALERT_S:
            doubt = True
        if (doubt or late_for(code, cfg, now, found)) and not dry:
            open_issue(code, cfg, label, problems, found)
        elif problems:
            print(code, "doubt:", problems)
    if not dry and file_period(data) and file_period(data) >= expected_period(code, now):
        close_resolved_issues(code, cfg, data)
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
            if SIM is not None:
                raise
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
    if SIM is not None:
        SIM.commits.append({"at": now_utc.isoformat() + "Z", "files": sorted(set(files)), "msg": msg})
        for code, cfg, label, prices, current, out in changed:
            SIM.pushes.extend(push_messages(code, cfg, out, current, "SIMULATED"))
        return changed
    sha = commit_push(files, msg)
    if sha and changed:
        notify(changed, sha)
    elif changed:   # the new prices are read and confirmed but could not be saved: the owner must know now
        alert("تنبيه: تعذّر حفظ أسعار الوقود",
              "قرأ الروبوت أسعاراً جديدة مؤكدة (" + "، ".join(c[1]["ar"] + " " + c[2] for c in changed) + ") لكن تعذّر حفظها في المستودع "
              "(فشل git push بعد 4 محاولات). سيعيد المحاولة في الدورة القادمة. إن تكرر هذا التنبيه فأدخل الأسعار يدوياً من نموذج update-prices.")
    return changed


def any_active(now_utc):
    out = []
    for code, cfg in COUNTRIES.items():
        data = load(cfg["file"], {}) or {}
        now = local(cfg, now_utc)
        if active(code, cfg, data, now):
            out.append((code, hot(code, cfg, now)))
    return out


def pace(act, now_utc):
    """Seconds to the next tick: 1 min after a trigger, 2 min in a hot window, 5 min otherwise."""
    codes = {c for c, _ in act}
    if any(c in codes and (now_utc - t).total_seconds() < TRIGGER_FOR_S for c, t in TRIGGERS.items()):
        return TRIGGER_EVERY_S
    return HOT_EVERY_S if any(h for _, h in act) else WARM_EVERY_S


def simulate(path, out_dir=None):
    """Run a fixture (scripts/fixtures/*.json) through the whole pipeline in a temp folder.
    Returns (ok, report). Never touches git, FCM, issues or the real files."""
    import shutil, tempfile
    global SIM, fetch, open_issue
    fixture = load(path)
    root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    work = tempfile.mkdtemp(prefix="fuel-sim-")
    for cfg in COUNTRIES.values():
        for name in (cfg["file"], f"history_{cfg['code'].lower()}.json"):
            if os.path.exists(os.path.join(root, name)):
                shutil.copy(os.path.join(root, name), work)
    shutil.copy(os.path.join(root, "history.json"), work)
    for name, content in (fixture.get("files") or {}).items():   # start state (whole file), independent of today's data
        save(os.path.join(work, name), content)
    real = (fetch, open_issue, os.getcwd(), os.environ.pop("FIREBASE_KEY", None))
    SIM = Sim(fixture)
    LAST_NEWS.clear()
    TRIGGERS.clear()
    ITEM.clear()
    PAGE_CACHE.clear()
    SEEN.clear()
    fetch = sim_fetch
    def sim_issue(code, cfg, label, problems, found):   # same dedup as the real one: one issue per country + period
        if not any(i["country"] == code and i["label"] == label for i in SIM.issues):
            SIM.issues.append({"country": code, "label": label, "problems": problems})
    open_issue = sim_issue
    report = {"fixture": fixture.get("name"), "steps": []}
    ok = True
    try:
        os.chdir(work)
        for step in fixture["steps"]:
            SIM.pages = step.get("pages", {})
            now_utc = parse_iso(step["at"])
            n_commits, n_pushes, n_issues = len(SIM.commits), len(SIM.pushes), len(SIM.issues)
            changed = tick(now_utc, False)
            act = any_active(now_utc)
            row = {"at": step["at"], "note": step.get("note", ""), "published": [c[0] + " " + c[5]["period"] for c in changed],
                   "pushes": len(SIM.pushes) - n_pushes, "issues": [i["country"] for i in SIM.issues[n_issues:]],
                   "next_tick_s": pace(act, now_utc) if act else None}
            exp = step.get("expect", {})
            for key in ("published", "pushes", "issues", "next_tick_s"):
                if key in exp and exp[key] != row[key]:
                    row.setdefault("FAIL", []).append(f"{key}: expected {exp[key]}, got {row[key]}")
            for name, fields in (exp.get("files") or {}).items():
                d = load(name, {}) or {}
                for k, v in fields.items():
                    if d.get(k) != v:
                        row.setdefault("FAIL", []).append(f"{name}.{k}: expected {v!r}, got {d.get(k)!r}")
            ok = ok and "FAIL" not in row
            report["steps"].append(row)
            print("SIM", json.dumps(row, ensure_ascii=False))
        report["pushes"] = SIM.pushes
        report["issues"] = SIM.issues
        report["files"] = {cfg["file"]: load(cfg["file"]) for cfg in COUNTRIES.values()}
    finally:
        os.chdir(real[2])
        fetch, open_issue = real[0], real[1]
        if real[3] is not None:
            os.environ["FIREBASE_KEY"] = real[3]
        SIM = None
        shutil.rmtree(work, ignore_errors=True)
    report["ok"] = ok
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        save(os.path.join(out_dir, os.path.basename(path).replace(".json", ".report.json")), report)
    return ok, report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, help="keep ticking up to N minutes while a window is open")
    ap.add_argument("--dry", action="store_true", help="no writes, no git, no push, no issue")
    ap.add_argument("--simulate", nargs="*", help="fixture files: a fake month change through the pipeline (temp folder only)")
    ap.add_argument("--out", default=None, help="folder for the simulation reports")
    args = ap.parse_args(argv)
    if args.simulate is not None:
        results = [simulate(p, args.out)[0] for p in args.simulate]
        print("SIMULATION", "PASSED" if all(results) else "FAILED")
        sys.exit(0 if all(results) else 1)
    dry = args.dry or bool(os.environ.get("DRY_RUN"))
    end = time.time() + args.loop * 60
    while True:
        if args.loop and not dry:
            git("pull", "--rebase", "-q")
        tick(utcnow(), dry)
        act = any_active(utcnow())
        print("active windows:", act or "none")
        if not args.loop or not act or dry:   # a dry run is one tick: it never loops or chains
            break
        wait = pace(act, utcnow())
        if time.time() + wait > end:
            break
        time.sleep(wait)
    chain = "yes" if args.loop and not dry and any_active(utcnow()) else "no"
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"chain={chain}\n")
    print("chain:", chain)


if __name__ == "__main__":
    main()
