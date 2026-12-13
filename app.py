#!/usr/bin/env python3
"""Träningsdashboard för Garmin + Fitbit Air (Google Health).

Kommandon:
  python app.py login-google      Logga in mot Google Health (en gång, sedan ca var 7:e dag i testläge)
  python app.py sync              Hämta ny data från Garmin och Google Health
  python app.py sync --days 365   Hämta längre historik
  python app.py dashboard         Bygg dashboard.html och öppna den
  python app.py demo              Bygg en dashboard med påhittad data (för att testa)
  python app.py                   = sync + dashboard
"""
import argparse
import json
import time
import math
import os
import pathlib
import random
import sys
import webbrowser
from datetime import date, datetime, timedelta

import metrics
import sources

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
RAW = os.path.join(HERE, "data", "raw.json")
OUT = os.path.join(HERE, "dashboard.html")
TEMPLATE = os.path.join(HERE, "dashboard_template.html")

def _gkey(x, field):
    """Google-dagsvärden: namnet om det finns, annars datumet."""
    d = (x.get(field) or {}).get("date")
    if x.get("name"):
        return x["name"]
    if d:
        return f"{d['year']}-{d['month']:02d}-{d['day']:02d}"
    return json.dumps(x, sort_keys=True)  # sista utväg: hela posten


# Hur posterna identifieras när ny data slås ihop med gammal
KEYS = {
    "garmin_activities": lambda x: x.get("activityId"),
    "garmin_daily": lambda x: x.get("calendarDate"),
    "garmin_sleep": lambda x: x.get("calendarDate"),
    "garmin_hrv": lambda x: x.get("calendarDate"),
    "garmin_vo2": lambda x: ((x or {}).get("generic") or {}).get("calendarDate"),
    "gh_hrv": lambda x: _gkey(x, "dailyHeartRateVariability"),
    "gh_rhr": lambda x: _gkey(x, "dailyRestingHeartRate"),
    "gh_resp": lambda x: _gkey(x, "dailyRespiratoryRate"),
    "gh_temp": lambda x: _gkey(x, "dailySleepTemperatureDerivations"),
    "gh_sleep_hr": lambda x: x.get("name"),
    "gh_act_hr": lambda x: x.get("activityId"),
    "gh_sleep": lambda x: x.get("name") or (x.get("sleep") or {}).get("interval", {}).get("startTime"),
}


def load_config():
    if not os.path.exists(CONFIG):
        sys.exit("Hittar ingen config.json. Kopiera config.example.json till config.json och fyll i dina nycklar.")
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


def load_raw():
    if os.path.exists(RAW):
        with open(RAW, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_raw(raw):
    os.makedirs(os.path.dirname(RAW), exist_ok=True)
    with open(RAW, "w", encoding="utf-8") as f:
        json.dump(raw, f)


def merge(raw, key, new):
    keyf = KEYS[key]
    existing = {keyf(x): x for x in raw.get(key, []) if keyf(x)}
    for x in new or []:
        if x and keyf(x):
            existing[keyf(x)] = x
    raw[key] = list(existing.values())


def last_date(raw):
    ds = [x.get("calendarDate") for x in raw.get("garmin_daily", []) if x.get("calendarDate")]
    return date.fromisoformat(max(ds)) if ds else None


def step(label, fn):
    try:
        res = fn()
        print(f"  ✓ {label}: {len(res) if res is not None else 0} poster")
        return res
    except Exception as e:  # en trasig källa ska inte stoppa resten
        print(f"  ✗ {label}: {e}")
        return []


def sync(days):
    cfg = load_config()
    raw = load_raw()
    end = date.today()
    prev = last_date(raw)
    start = prev - timedelta(days=3) if (prev and days is None) else end - timedelta(days=days or 180)
    print(f"Hämtar {start} – {end}")

    if cfg.get("garmin_api_key"):
        print("Garmin:")
        g = sources.Garmin(cfg["garmin_api_key"])
        merge(raw, "garmin_activities", step("aktiviteter", lambda: g.activities(start, end)))
        merge(raw, "garmin_daily", step("dagsammanfattningar", lambda: g.daily_summaries(start, end)))
        merge(raw, "garmin_sleep", step("sömn", lambda: g.sleep(start, end)))
        merge(raw, "garmin_hrv", step("HRV", lambda: g.hrv(start, end)))
        merge(raw, "garmin_vo2", step("VO2max", lambda: g.vo2max(start, end)))
    else:
        print("Garmin: ingen garmin_api_key i config.json – hoppar över")

    gc = cfg.get("google") or {}
    if gc.get("client_id"):
        print("Google Health (Fitbit Air):")
        h = sources.GoogleHealth(gc["client_id"], gc.get("client_secret", ""))
        merge(raw, "gh_hrv", step("HRV", lambda: h.daily_hrv(start, end)))
        merge(raw, "gh_rhr", step("vilopuls", lambda: h.daily_resting_hr(start, end)))
        merge(raw, "gh_sleep", step("sömn", lambda: h.sleep(start, end)))
        merge(raw, "gh_resp", step("andningsfrekvens", lambda: h.daily_respiratory_rate(start, end)))
        merge(raw, "gh_temp", step("hudtemperatur", lambda: h.sleep_temperature(start, end)))
        merge(raw, "gh_sleep_hr", step("sömnpuls", lambda: sleep_heart_rates(h, raw)))
        merge(raw, "gh_act_hr", step("pass-puls från Fitbit", lambda: activity_heart_rates(h, raw)))
    else:
        print("Google Health: inget client_id i config.json – hoppar över")

    raw["last_sync"] = datetime.now().isoformat(timespec="minutes")
    print("Sparat totalt: " + ", ".join(f"{k} {len(raw.get(k, []))}" for k in KEYS))
    save_raw(raw)
    print("Sparat i data/raw.json")


def sleep_heart_rates(h, raw, max_nights=120):
    """Snitt- och lågpuls under varje huvudsömn som inte redan är beräknad."""
    done = {x["name"] for x in raw.get("gh_sleep_hr", [])}
    cutoff = (date.today() - timedelta(days=max_nights)).isoformat()
    out = []
    for p in raw.get("gh_sleep", []):
        v = p.get("sleep") or {}
        iv = v.get("interval") or {}
        name = p.get("name")
        if not name or name in done or (v.get("metadata") or {}).get("nap"):
            continue
        if not iv.get("startTime") or iv["startTime"][:10] < cutoff:
            continue
        pts = h.heart_rate(iv["startTime"], iv["endTime"])
        bpm = sorted(float(x["heartRate"]["beatsPerMinute"]) for x in pts
                     if (x.get("heartRate") or {}).get("beatsPerMinute"))
        if len(bpm) < 30:
            continue
        out.append({"name": name, "start": iv["startTime"], "end": iv["endTime"],
                    "endUtcOffset": iv.get("endUtcOffset", "0s"), "n": len(bpm),
                    "avg": round(sum(bpm) / len(bpm), 1),
                    "low": bpm[max(0, int(len(bpm) * 0.05) - 1)]})  # 5:e percentilen, robust mot enstaka dippar
    return out


def activity_heart_rates(h, raw, max_days=45):
    """Puls från Fitbit under Garmin-pass som saknar egen puls (klockan mätte ingen puls)."""
    done = {x["activityId"] for x in raw.get("gh_act_hr", [])}
    cutoff = (date.today() - timedelta(days=max_days)).isoformat()
    out = []
    for a in raw.get("garmin_activities", []):
        aid, start = a.get("activityId"), a.get("startTimeGMT")
        if a.get("averageHR") or not aid or aid in done or not start or start[:10] < cutoff:
            continue
        t0 = datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S")
        t1 = t0 + timedelta(seconds=a.get("duration") or 0)
        iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        pts = h.heart_rate(iso(t0), iso(t1))
        bpm = sorted(float(x["heartRate"]["beatsPerMinute"]) for x in pts
                     if (x.get("heartRate") or {}).get("beatsPerMinute"))
        if len(bpm) < 5:
            continue  # försök igen nästa synk (Fitbit kan synka senare)
        out.append({"activityId": aid, "n": len(bpm), "avg": round(sum(bpm) / len(bpm), 1),
                    "max": bpm[-1]})
    return out


MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "maj": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "okt": 10, "nov": 11, "dec": 12}


def _sheet_date(txt, ref):
    """'8 dec.' / '2026-12-08' / '8/12' -> date, året väljs närmast ref."""
    import re
    t = (txt or "").strip().lower()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.match(r"(\d{1,2})\s*([a-zåäö]{3})", t) or re.match(r"(\d{1,2})[/.](\d{1,2})", t)
    if not m:
        return None
    d = int(m[1])
    mo = MONTHS.get(m[2]) if not m[2].isdigit() else int(m[2])
    if not mo:
        return None
    cands = [date(y, mo, d) for y in (ref.year - 1, ref.year, ref.year + 1)]
    return min(cands, key=lambda c: abs((c - ref).days))


def plan_from_sheet(url, base):
    """Läser fliken Plan (publicerad som CSV) och gör om den till samma format som plan.json."""
    import csv, io, urllib.request
    with urllib.request.urlopen(url, timeout=30) as r:
        text = r.read().decode("utf-8")
    rows = list(csv.reader(io.StringIO(text)))
    hdr_i = next(i for i, r in enumerate(rows) if r and r[0].strip().lower() == "datum")
    hdr = [h.strip().lower() for h in rows[hdr_i]]
    col = lambda *names: next((hdr.index(n) for n in names if n in hdr), None)
    ci = {"date": 0, "type": col("pass"), "desc": col("upplägg"), "min": col("min"),
          "km": col("km plan", "km"), "pulse": col("puls"), "checked": col("klart (styrka)", "klart")}
    num = lambda v: float(v.replace(",", ".").replace("\u2009", "").strip()) if v and v.strip() else None
    ref = date.today()
    sessions = []
    for r in rows[hdr_i + 1:]:
        get = lambda k: (r[ci[k]].strip() if ci[k] is not None and ci[k] < len(r) else "")
        d = _sheet_date(get("date"), ref)
        if not d or not get("type"):
            continue
        mn, km = num(get("min")), num(get("km"))
        sessions.append({"date": d.isoformat(), "type": get("type"), "desc": get("desc") or None,
                         "min": int(mn) if mn else None, "km": km, "pulse": get("pulse") or None,
                         "checked": get("checked").lower() in ("ja", "yes", "x", "true", "sant", "✓")})
    if not sessions:
        raise ValueError("inga pass hittades i arket")
    sessions.sort(key=lambda s: s["date"])
    return {"races": (base or {}).get("races", []), "sessions": sessions, "source": "sheet"}


def load_plan():
    p = os.path.join(HERE, "plan.json")
    base = None
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            base = json.load(f)
    url = os.environ.get("PLAN_CSV_URL")
    if not url and os.path.exists(CONFIG):
        try:
            with open(CONFIG, encoding="utf-8") as f:
                url = json.load(f).get("plan_csv_url")
        except Exception:
            url = None
    if url:
        try:
            plan = plan_from_sheet(url, base)
            print(f"  Plan från Google-arket: {len(plan['sessions'])} pass")
            return plan
        except Exception as e:
            print(f"  ! Kunde inte läsa planen från arket ({e}) – använder plan.json")
    return base


def build(raw, cfg, today=None, demo=False, open_browser=True):
    result = metrics.compute(raw, cfg, today, plan=load_plan())
    result["demo"] = demo
    result["generated_ts"] = int(time.time())
    # Synka nu-knappen: bara när GitHub Actions bygger (token finns då som secret och hamnar
    # enbart i den krypterade sidan)
    if os.environ.get("DISPATCH_TOKEN") and os.environ.get("GITHUB_REPOSITORY"):
        result["sync"] = {"repo": os.environ["GITHUB_REPOSITORY"], "workflow": "sync.yml",
                          "ref": os.environ.get("GITHUB_REF_NAME") or "main", "token": os.environ["DISPATCH_TOKEN"]}
    with open(TEMPLATE, encoding="utf-8") as f:
        html = f.read()
    html = html.replace("/*__DATA__*/null", json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Dashboard sparad: {OUT}")
    if open_browser:
        webbrowser.open(pathlib.Path(OUT).as_uri())
    return result


# --------------------------------------------------------------------------- #
# Demo-data, så att man kan se hur det ser ut innan nycklarna är på plats
# --------------------------------------------------------------------------- #
def demo_raw(n_days=240, seed=4):
    rnd = random.Random(seed)
    today = date.today()
    raw = {k: [] for k in KEYS}
    fitness = 0.0
    aid = 1000
    for i in range(n_days):
        day = today - timedelta(days=n_days - 1 - i)
        ds = day.isoformat()
        wk = i // 7
        build_phase = 1 + 0.6 * min(1, i / 180) - (0.35 if wk % 4 == 3 else 0)
        fatigue = 0.0
        plan = {0: None, 1: "tempo", 2: "easy", 3: "intervals", 4: None, 5: "easy", 6: "long"}[day.weekday()]
        if plan and rnd.random() > 0.08:
            km = {"easy": 8, "tempo": 10, "intervals": 9, "long": 18}[plan] * build_phase * rnd.uniform(0.85, 1.1)
            pace = {"easy": 5.6, "tempo": 4.55, "intervals": 4.7, "long": 5.45}[plan] - fitness * 0.25
            hr = {"easy": 142, "tempo": 168, "intervals": 165, "long": 148}[plan] + rnd.randint(-4, 4)
            dur = km * pace * 60
            a = {"activityId": aid, "activityName": {"easy": "Lugnt pass", "tempo": "Tempo", "intervals": "Intervaller", "long": "Långpass"}[plan],
                 "startTimeLocal": ds + " 17:30:00", "activityType": {"typeKey": "running"},
                 "distance": km * 1000, "duration": dur, "movingDuration": dur, "averageHR": hr,
                 "maxHR": hr + 18, "eventType": {"typeKey": "training"}}
            if km >= 5:
                p5 = pace - (0.35 if plan in ("tempo", "intervals") else 0.1)
                a["fastestSplit_5000"] = 5 * p5 * 60
            if km >= 10 and plan == "tempo":
                a["fastestSplit_10000"] = 10 * (pace - 0.12) * 60
            raw["garmin_activities"].append(a)
            aid += 1
            fatigue = 1 if plan in ("intervals", "long") else 0.4
        if day.weekday() == 3 and rnd.random() < 0.5:
            raw["garmin_activities"].append({"activityId": aid, "activityName": "Styrka", "startTimeLocal": ds + " 07:00:00",
                                             "activityType": {"typeKey": "strength_training"}, "duration": 2700,
                                             "averageHR": 118, "maxHR": 150})
            aid += 1
        if wk == 30 and day.weekday() == 6:  # ett 10 km-lopp
            t = 10 * (4.35 - fitness * 0.25) * 60
            raw["garmin_activities"].append({"activityId": aid, "activityName": "Midnattsloppet", "startTimeLocal": ds + " 10:00:00",
                                             "activityType": {"typeKey": "running"}, "distance": 10000, "duration": t,
                                             "movingDuration": t, "averageHR": 178, "maxHR": 192,
                                             "fastestSplit_5000": t / 2 - 8, "fastestSplit_10000": t,
                                             "eventType": {"typeKey": "race"}})
            aid += 1
        fitness = min(1.2, fitness + 0.006)
        rhr = 52 - 4 * fitness / 1.2 + 2.5 * fatigue + rnd.gauss(0, 1.3)
        hrv = 58 + 12 * fitness / 1.2 - 7 * fatigue + rnd.gauss(0, 5)
        sleep = rnd.gauss(445, 35) - (40 if day.weekday() == 4 else 0)
        raw["garmin_daily"].append({"calendarDate": ds, "heartRate": {"restingValue": round(rhr + 1)},
                                    "stress": {"avgLevel": rnd.randint(18, 40)}, "movement": {"steps": rnd.randint(6000, 15000)}})
        g = {"year": day.year, "month": day.month, "day": day.day}
        raw["gh_rhr"].append({"name": f"rhr{ds}", "dailyRestingHeartRate": {"date": g, "beatsPerMinute": str(round(rhr))}})
        raw["gh_hrv"].append({"name": f"hrv{ds}", "dailyHeartRateVariability": {"date": g, "averageHeartRateVariabilityMilliseconds": round(hrv, 1)}})
        raw["gh_resp"].append({"name": f"resp{ds}", "dailyRespiratoryRate": {"date": g, "breathsPerMinute": round(rnd.gauss(14.5, 0.4), 1)}})
        raw["gh_temp"].append({"name": f"temp{ds}", "dailySleepTemperatureDerivations": {"date": g, "nightlyTemperatureCelsius": 34 + rnd.gauss(0, 0.25), "baselineTemperatureCelsius": 34}})
        deep, rem = sleep * rnd.uniform(0.13, 0.2), sleep * rnd.uniform(0.18, 0.25)
        raw["gh_sleep"].append({"name": f"sleep{ds}", "sleep": {
            "interval": {"civilEndTime": {"date": g}}, "metadata": {"nap": False, "mainSleep": True},
            "summary": {"minutesAsleep": str(round(sleep)), "stagesSummary": [
                {"type": "DEEP", "minutes": str(round(deep))}, {"type": "REM", "minutes": str(round(rem))},
                {"type": "LIGHT", "minutes": str(round(sleep - deep - rem))}]}}})
        if i % 3 == 0:
            raw["garmin_vo2"].append({"generic": {"calendarDate": ds, "vo2MaxPreciseValue": round(50 + 4 * fitness / 1.2 + rnd.gauss(0, 0.3), 1)}})
    return raw


def main():
    try:  # Windows-terminalen klarar annars inte ✓ och å/ä/ö
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", default="all",
                   choices=["all", "sync", "dashboard", "login-google", "demo"])
    p.add_argument("--days", type=int, help="hur många dagar bakåt som ska hämtas")
    p.add_argument("--no-open", action="store_true", help="öppna inte webbläsaren")
    a = p.parse_args()

    if a.command == "demo":
        build(demo_raw(), {"max_hr": 195, "sex": "male"}, demo=True, open_browser=not a.no_open)
        return
    if a.command == "login-google":
        cfg = load_config()
        gc = cfg.get("google") or {}
        sources.GoogleHealth(gc["client_id"], gc.get("client_secret", "")).login()
        return
    if a.command in ("all", "sync"):
        sync(a.days)
    if a.command in ("all", "dashboard"):
        raw = load_raw()
        if not raw:
            sys.exit("Ingen data ännu. Kör först:  python app.py sync")
        build(raw, load_config(), open_browser=not a.no_open)


if __name__ == "__main__":
    main()
