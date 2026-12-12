# -*- coding: utf-8 -*-
"""
Daily Brent card (oil.json) from public-domain data only (12 Dec 2026).

Source: U.S. Energy Information Administration, Europe Brent Spot Price FOB (series RBRTE, daily),
read through FRED (DCOILBRENTEU, same EIA numbers) with the EIA file itself as a cross-check / fallback.
EIA data is U.S. government work in the public domain: no licence fee, no redistribution limit.
(EIA asks for a courtesy citation, not a legal requirement.) No commercial quote feed is used.

Guards: value must be 10–250 USD; a move of more than 25 % versus the last published value is not
published (exit 1 → the run shows red and a human looks). The `date` field is the last trading day
in the data (EIA publishes with a lag of a few days); the app shows that date.
"""
import csv, datetime, io, json, sys, time, urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; fuel-prices-bot/2.0)"}
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCOILBRENTEU"
EIA_XLS = "https://www.eia.gov/dnav/pet/hist_xls/RBRTEd.xls"
MAX_MOVE = 0.25


def get(url, binary=False):
    req = urllib.request.Request(url, headers=UA)
    data = urllib.request.urlopen(req, timeout=40).read()
    return data if binary else data.decode("utf-8", "replace")


def parse_fred(text):
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if len(r) < 2:
            continue
        try:
            rows.append((datetime.date.fromisoformat(r[0].strip()), float(r[1])))
        except ValueError:   # header line and "." for holidays
            continue
    return rows


def parse_eia_xls(blob):
    import xlrd  # only on the runner
    book = xlrd.open_workbook(file_contents=blob)
    sh = book.sheet_by_name("Data 1")
    rows = []
    for i in range(sh.nrows):
        a, b = sh.cell_value(i, 0), sh.cell_value(i, 1)
        if isinstance(a, float) and isinstance(b, float):
            y, m, d, *_ = xlrd.xldate_as_tuple(a, book.datemode)
            rows.append((datetime.date(y, m, d), b))
    return rows


def sane(rows):
    return [(d, v) for d, v in rows if 10 < v < 250]


def build(rows):
    rows = sorted(sane(rows))[-400:]
    last_d, last_v = rows[-1]
    prev_v = rows[-2][1]
    cur_m = (last_d.year, last_d.month)
    prev_m = (cur_m[0] - 1, 12) if cur_m[1] == 1 else (cur_m[0], cur_m[1] - 1)
    cur = [v for d, v in rows if (d.year, d.month) == cur_m]
    prv = [v for d, v in rows if (d.year, d.month) == prev_m]
    cur_avg = sum(cur) / len(cur)
    prev_avg = sum(prv) / len(prv) if prv else cur_avg
    pct = (cur_avg - prev_avg) / prev_avg * 100
    trend = "flat" if abs(pct) < 1 else ("up" if pct > 0 else "down")
    return {
        "date": last_d.isoformat(),
        "source": "EIA",            # internal id, never shown as a claim; public-domain series RBRTE
        "series": "RBRTE",
        "brent": round(last_v, 2),
        "change": round(last_v - prev_v, 2),
        "month_avg": round(cur_avg, 2),
        "prev_month_avg": round(prev_avg, 2),
        "pct": round(pct, 1),
        "trend": trend,
        "strength": "strong" if abs(pct) >= 5 else "mild",
        "days": len(cur),
        "history": [round(v, 2) for d, v in rows if (d.year, d.month) == cur_m],
    }


def cross_check(a, b):
    """Same day in both series must agree within 1 %. Returns a note (or None)."""
    da, db = dict(a), dict(b)
    common = sorted(set(da) & set(db))
    if not common:
        return "no common day"
    d = common[-1]
    if abs(da[d] / db[d] - 1) > 0.01:
        return f"{d}: {da[d]} vs {db[d]}"
    return None


def main(path="oil.json"):
    fred, eia = [], []
    for attempt in range(3):
        try:
            fred = parse_fred(get(FRED))
            if len(fred) > 30:
                break
        except Exception as e:
            print("FRED failed:", type(e).__name__, e)
        time.sleep(10)
    try:
        eia = parse_eia_xls(get(EIA_XLS, binary=True))
    except Exception as e:
        print("EIA file failed:", type(e).__name__, e)
    rows = fred if len(fred) > 30 else eia
    if len(rows) <= 30:
        raise SystemExit("no oil data from either copy of the EIA series")
    if fred and eia:
        note = cross_check(fred, eia)
        if note:
            print("WARNING FRED vs EIA differ:", note)
        # prefer whichever copy has the newer last day
        if eia and max(eia)[0] > max(fred)[0]:
            rows = eia
    out = build(rows)
    out["checked_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")   # watchdog freshness
    try:
        old = json.load(open(path, encoding="utf-8"))
    except Exception:
        old = {}
    if old.get("brent") and old.get("source") == "EIA" and abs(out["brent"] / old["brent"] - 1) > MAX_MOVE:
        raise SystemExit(f"refusing: brent {old['brent']} -> {out['brent']} (> {int(MAX_MOVE * 100)} %)")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
        f.write("\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(*sys.argv[1:])
