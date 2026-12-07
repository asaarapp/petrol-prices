# -*- coding: utf-8 -*-
"""
⛽ الروبوت التلقائي لأسعار البترول (كل دول الخليج)
- يتابع برق الإمارات مباشرة (عربي وإنجليزي)، وبعدها أخبار Bing و Google
- يقرا الأرقام ويتأكد إنها منطقية (قريبة من الشهر اللي قبل ±٤٠٪ ومرتبة)
- إذا سليمة: يحدّث ملف الدولة + يرسل إشعار لأهلها
- إذا شك: يفتح Issue (تنبيه) لسعيد يشيّك بعينه
"""
import datetime, html, json, os, re, subprocess, sys, urllib.parse

import requests

UA = {"User-Agent": "Mozilla/5.0 (compatible; fuel-prices-bot/1.0)"}
AR_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
KEYS = ["super98", "special95", "eplus91", "diesel"]

# لكل دولة: الملف، كلمات البحث، أسماء الأنواع (للقراءة من الخبر)، العملة، ومتى تعلن
COUNTRIES = {
    "AE": {"file": "prices.json", "name": "UAE", "words": ["uae", "emirates"],
           # نص وام الرسمي يحط الرقم بين علامات تنصيص: Super “98”: AED3.28
           "labels": [r"super\s*[\"“”'«»]?\s*98[\"“”'«»]?", r"special\s*[\"“”'«»]?\s*95[\"“”'«»]?",
                      r"e[\s\-]?plus(?:\s*[\"“”'«»]?\s*91[\"“”'«»]?)?", r"diesel"],
           # 📰 برق الإمارات ينزل خبر وام بالعربي قبل الإنجليزي بنص ساعة إلى ساعة (ديسمبر ٢٠٢٦: ١٢:٠٢ عربي، ١٢:٢٠ وام إنجليزي)
           "labels_ar": [r"سوبر\s*[\"“”'«»]?\s*98", r"خصوصي\s*[\"“”'«»]?\s*95", r"(?:إي|اي|ئي)\s*-?\s*بلس(?:\s*[\"“”'«»]?\s*91)?", r"ديزل"],
           # بحث برق كـ RSS (الخبر يبقى فيه، مب مثل الصفحة الرئيسية اللي تتغير كل دقايق)
           "feeds": ["https://www.uaebarq.ae/ar/?s=%D8%A7%D9%84%D9%88%D9%82%D9%88%D8%AF&feed=rss2",
                     "https://www.uaebarq.ae/en/?s=fuel+prices&feed=rss2"],
           "milli": False, "days": "monthly_end", "tz": 4},
    "SA": {"file": "prices_sa.json", "name": "Saudi Aramco gasoline", "words": ["saudi", "aramco", "ksa"],
           "labels": [None, r"(?:gasoline|petrol|octane)?\s*95", r"(?:gasoline|petrol|octane)?\s*91", r"diesel"],
           "milli": False, "days": "monthly_mid", "tz": 3},
    "QA": {"file": "prices_qa.json", "name": "Qatar", "words": ["qatar", "qatarenergy"],
           "labels": [None, r"super(?:\s*(?:grade|gasoline|petrol))?(?:\s*95)?", r"premium(?:\s*(?:grade|gasoline|petrol))?(?:\s*91)?", r"diesel"],
           "milli": False, "days": "monthly_end", "tz": 3},
    "OM": {"file": "prices_om.json", "name": "Oman", "words": ["oman", "muscat"],
           "labels": [None, r"m\s*95|95\s*octane|super", r"m\s*91|91\s*octane|regular", r"diesel"],
           "milli": True, "days": "monthly_end", "tz": 4},
    "KW": {"file": "prices_kw.json", "name": "Kuwait", "words": ["kuwait", "knpc"],
           "labels": [r"ultra(?:\s*98)?", r"super(?:\s*95)?", r"premium(?:\s*91)?", r"diesel"],
           "milli": True, "days": "quarterly", "tz": 3},
    "BH": {"file": "prices_bh.json", "name": "Bahrain", "words": ["bahrain"],
           "labels": [r"super(?:\s*98)?", r"mumtaz(?:\s*95)?", r"jayyid(?:\s*91)?", r"diesel"],
           "milli": True, "days": "any", "tz": 3},
}


def fetch(url):
    try:
        r = requests.get(url, headers=UA, timeout=25)
        if r.status_code == 200:
            return r.text
    except Exception as e:
        print("fetch failed", url, e)
    return ""


def clean(text):
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text))


def target_month(cfg, now):
    """الشهر اللي ننتظر أسعاره الحين (أو None إذا مب وقت إعلان)."""
    d = now.day
    kind = cfg["days"]
    if kind == "monthly_end":
        if d >= 27:
            return (now.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        if d <= 3:
            return now.replace(day=1)
        return None
    if kind == "monthly_mid":   # أرامكو: حوالي يوم ١٠-١١ من الشهر
        return now.replace(day=1) if 9 <= d <= 14 else None
    if kind == "quarterly":     # الكويت: آخر الربع (مارس، يونيو، سبتمبر، ديسمبر)
        if now.month in (3, 6, 9, 12) and d >= 25:
            return (now.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        if now.month in (1, 4, 7, 10) and d <= 3:
            return now.replace(day=1)
        return None
    return now.replace(day=1) if d <= 5 or d >= 27 else None   # البحرين: نشيّك أول وآخر الشهر


def read_number(text, label, milli, cur):
    """يدوّر على كل مرة ينذكر فيها اسم النوع، وياخذ أول رقم معقول بعده (قريب من السعر الحالي).
    ليش مب أول رقم وبس؟ لأن العنوان مثل «diesel prices for December 2026» يعطي 2026 (ديسمبر ٢٠٢٦ صار كذا وتأخر التحديث).
    ونفضّل الرقم اللي يختلف عن السعر الحالي (المقالات تذكر الجديد وجنبه القديم). الدينار/الريال العماني: الفلس/البيسة ← /١٠٠٠."""
    if cur is None:
        return None
    same = None
    for m in re.finditer(r"(?:" + label + r")([^0-9]{0,80}?)(\d{1,4}(?:\.\d{1,3})?)\s*(fils|baisa|baiza|bz|ريال|riyal|qr|sar|dhs|aed|kd|bd|omr)?",
                         text, flags=re.I):
        # الرقم لازم يكون للنوع نفسه: لو بين الاسم والرقم ذُكر نوع ثاني (مثل «super … and diesel … 2.05») نتجاهله.
        # (ديسمبر ٢٠٢٦: قطر ٩٥ انقرأ سعر الديزل لأن الخبر قال «Super and diesel remain unchanged»)
        if re.search(r"diesel|premium|super|special|e-?plus|gasoline\s*9|ديزل|ممتاز|سوبر|خاص|بلس", m.group(1), flags=re.I):
            continue
        v = float(m.group(2))
        unit = (m.group(3) or "").lower()
        if milli and (unit in ("fils", "baisa", "baiza", "bz") or v >= 20):
            v = v / 1000.0
        v = round(v, 3)
        # لازم يكون قريب من السعر الحالي (±٤٠٪)، وإلا مب سعر
        if not (cur * 0.6 <= v <= cur * 1.4):
            continue
        if abs(v - cur) > 0.0005:
            return v
        if same is None:
            same = v
    return same


AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")


def extract(cfg, text, current, labels=None):
    text = text.translate(AR_DIGITS)
    out = []
    for i, label in enumerate(labels or cfg["labels"]):
        if label is None:
            out.append(None)
            continue
        v = read_number(text, label, cfg["milli"], current[i])
        if v is None:
            return None
        out.append(v)
    # ترتيب منطقي: الأعلى أوكتان أغلى (أو يساوي)
    g = [x for x in out[:3] if x is not None]
    if any(g[k] < g[k + 1] for k in range(len(g) - 1)):
        return None
    return out


def news(cfg, en_name, year):
    query = f"{cfg['name']} fuel prices {en_name} {year}"
    # مصدرين: أخبار Bing + أخبار Google (تلقط خبر وام بسرعة)
    rss = fetch("https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote(query))
    rss += fetch("https://news.google.com/rss/search?hl=en-AE&gl=AE&ceid=AE:en&q=" + urllib.parse.quote(query + " when:3d"))
    found = []
    for it in re.findall(r"<item>(.*?)</item>", rss, flags=re.S):
        title = html.unescape(re.sub(r"<.*?>", "", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1]))
        link = html.unescape((re.search(r"<link>(.*?)</link>", it, re.S) or [None, ""])[1]).strip()
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
        if "url" in qs:
            link = qs["url"][0]
        tl = title.lower()
        # أمان: نقبل الخبر بس من مواقع أخبار رسمية/معروفة (عشان ما أحد يحط صفحة مزيفة بأسعار غلط تنرسل للكل)
        src = (re.search(r'<source[^>]*url="([^"]+)"', it) or [None, ""])[1]
        if not (trusted(link) or trusted(src)):
            continue
        if (("fuel" in tl or "petrol" in tl or "gasoline" in tl or "diesel" in tl)
                and en_name.lower() in tl and any(w in tl for w in cfg["words"])):
            found.append((title, link))
    return found


TRUSTED = ("wam.ae", "emaratalyoum.com", "khaleejtimes.com", "gulfnews.com", "thenationalnews.com", "albayan.ae",
           "alkhaleej.ae", "alittihad.ae", "zawya.com", "gulfbusiness.com", "arabianbusiness.com", "argaam.com",
           "arabnews.com", "saudigazette.com.sa", "spa.gov.sa", "aramco.com", "aleqt.com", "alarabiya.net", "okaz.com.sa",
           "thepeninsulaqatar.com", "gulf-times.com", "qatar-tribune.com", "qna.org.qa", "qatarenergy.qa", "alsharq.com",
           "timesofoman.com", "omanobserver.om", "muscatdaily.com", "omannews.gov.om", "atheer.om",
           "kuwaittimes.com", "arabtimesonline.com", "kuna.net.kw", "alqabas.com", "aljarida.com",
           "gdnonline.com", "newsofbahrain.com", "bna.bh", "alayam.com", "reuters.com", "bloomberg.com")


def trusted(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in TRUSTED)


BIDI = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩"), None)


def feed_items(cfg, ar_name, en_name):
    """أخبار الوقود من مواقع نتابعها مباشرة (برق الإمارات عربي وإنجليزي): آخر ٣ أيام بس."""
    found = []
    limit = datetime.datetime.utcnow() - datetime.timedelta(days=3)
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
                found.append((title, link))
    return found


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


def gh(*args):
    return subprocess.run(["gh", *args, "--repo", os.environ.get("REPO", "")], capture_output=True, text=True)


def main():
    changed = []
    for code, cfg in COUNTRIES.items():
        now = datetime.datetime.utcnow() + datetime.timedelta(hours=cfg["tz"])
        t = target_month(cfg, now)
        if t is None:
            continue
        ar_name, en_name = AR_MONTHS[t.month - 1], EN_MONTHS[t.month - 1]
        label = f"{ar_name} {t.year}"
        try:
            data = json.load(open(cfg["file"], encoding="utf-8"))
        except Exception:
            print(code, "no file")
            continue
        if data.get("month") == label:
            print(code, "already", label)
            continue
        current = [data.get(k) for k in KEYS]
        # أول شي المواقع اللي نتابعها مباشرة (أسرع)، بعدها أخبار Bing و Google
        direct = feed_items(cfg, ar_name, en_name)
        found = direct + news(cfg, en_name, t.year)
        print(code, "news:", found[:4])
        prices, source = None, None
        for title, link in found[:6]:
            text = clean(title + " " + fetch(link)).translate(BIDI)
            for labels in (cfg["labels"], cfg.get("labels_ar")):
                if not labels:
                    continue
                p = extract(cfg, text, current, labels)
                # من المواقع المباشرة: لازم يتغير سعر واحد على الأقل (عشان ما ناخذ خبر الشهر اللي فات)
                if p and (title, link) in direct and all(v is None or c is None or abs(v - c) < 0.0005 for v, c in zip(p, current)):
                    p = None
                if p:
                    prices, source = p, link
                    break
            if prices:
                break
        if not prices:
            if found and code != "AE":
                # لقينا خبر بس ما قدرنا نقرا الأرقام بثقة: تنبيه لسعيد
                title = f"⛽ {code} أسعار {label}: شيّك بعينك"
                lst = gh("issue", "list", "--state", "all", "--search", title, "--json", "title")
                if title not in (lst.stdout or ""):
                    body = "الروبوت لقى الخبر بس ما تأكد من الأرقام:\n" + "\n".join(f"- [{a}]({b})" for a, b in found[:3])
                    body += f"\n\nعدّل الملف `{cfg['file']}` بيدك."
                    gh("issue", "create", "--title", title, "--body", body)
            continue

        # ✅ نحدّث الملف
        out = {"month": label, "source": source}
        for k, v, old in zip(KEYS, prices, current):
            if v is not None:
                out[k] = v
                if old is not None:
                    out["prev_" + k] = old
        if "poll_closed" in data:
            out["poll_closed"] = data["poll_closed"]
        with open(cfg["file"], "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)

        # الإمارات: نحدّث تاريخ الأسعار بعد
        if code == "AE":
            key = f"{t.year}-{t.month:02d}"
            try:
                hist = json.load(open("history.json", encoding="utf-8"))
                months = [m for m in hist.get("months", []) if m.get("m") != key]
                months.append({"m": key, "p": prices})
                months.sort(key=lambda m: m["m"])
                hist["months"] = months
                with open("history.json", "w", encoding="utf-8") as f:
                    json.dump(hist, f, ensure_ascii=False, separators=(",", ":"))
            except Exception as e:
                print("history failed", e)
        changed.append((code, cfg, label, prices, current))

    if not changed:
        print("nothing to update")
        return
    if os.environ.get("DRY_RUN"):
        # 🧪 تجربة: نطبع اللي لقيناه بس، بدون حفظ ولا إشعارات
        for code, cfg, label, prices, current in changed:
            print("DRY_RUN would update", code, label, prices, "from", current)
        return
    subprocess.run(["git", "config", "user.name", "prices-bot"])
    subprocess.run(["git", "config", "user.email", "prices-bot@users.noreply.github.com"])
    subprocess.run(["git", "add", "-A", "prices.json", "history.json"] + [c["file"] for c in COUNTRIES.values()])
    subprocess.run(["git", "commit", "-m", "Auto update fuel prices: " + ", ".join(c[0] for c in changed)])
    subprocess.run(["git", "pull", "--rebase"])
    subprocess.run(["git", "push"])

    for code, cfg, label, prices, current in changed:
        if code == "AE":
            gh("workflow", "run", "notify.yml")   # إشعار الإمارات المعتاد
            continue
        up = any(v is not None and o is not None and v > o for v, o in zip(prices, current))
        down = any(v is not None and o is not None and v < o for v, o in zip(prices, current))
        word_ar = "ارتفعت 📈" if up and not down else ("انخفضت 📉" if down and not up else ("بدون تغيير" if not up and not down else "تغيّرت"))
        word_en = "up 📈" if up and not down else ("down 📉" if down and not up else ("unchanged" if not up and not down else "changed"))
        send_push(f"prices_{code.lower()}_", f"⛽ أسعار {label} {word_ar}", "افتح التطبيق وشوف كم تكلّفك التعبئة",
                  f"⛽ {EN_MONTHS[AR_MONTHS.index(label.split()[0])]} fuel prices are {word_en}", "Open the app to see your full-tank cost")


if __name__ == "__main__":
    main()
