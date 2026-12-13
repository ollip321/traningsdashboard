"""Räknar fram parametrar ur rådatan: belastning, återhämtning och loppprognoser."""
import math
import statistics
from datetime import date, datetime, timedelta

RUN_TYPES = {"running", "trail_running", "treadmill_running", "track_running",
             "indoor_running", "street_running", "virtual_run", "ultra_run"}

TARGETS = [("5 km", 5000), ("10 km", 10000), ("Halvmara", 21097.5), ("Maraton", 42195)]
SPLITS = {"fastestSplit_5000": 5000, "fastestSplit_10000": 10000,
          "fastestSplit_21098": 21097.5, "fastestSplit_42195": 42195}


def d(s):
    return date.fromisoformat(s[:10])


def gdate(obj):
    """Google-datum {year, month, day} -> date."""
    return date(obj["year"], obj["month"], obj["day"])


def local_dt(iso, offset):
    off = int(float(str(offset or "0s").rstrip("s") or 0))
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).replace(tzinfo=None) + timedelta(seconds=off)


def clock_min(dt):
    """Minuter efter 18:00, så att läggtider runt midnatt hamnar i följd (22:30 = 270, 00:30 = 390)."""
    return ((dt.hour - 18) % 24) * 60 + dt.minute


def sleep_wake_date(interval):
    """Lokalt datum då man vaknade: civilEndTime om det finns, annars endTime + endUtcOffset."""
    civ = (interval.get("civilEndTime") or {}).get("date")
    if civ:
        return gdate(civ)
    end = interval.get("endTime")
    if not end:
        return None
    off = int(float(str(interval.get("endUtcOffset", "0s")).rstrip("s") or 0))
    t = datetime.fromisoformat(end.replace("Z", "+00:00")) + timedelta(seconds=off)
    return t.date()


def iv_ok(v):
    iv = v.get("interval") or {}
    return bool(iv.get("startTime") and iv.get("endTime"))


def num(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def sd(xs):
    xs = [x for x in xs if x is not None]
    return statistics.stdev(xs) if len(xs) > 2 else None


# --------------------------------------------------------------------------- #
# 1. Slå ihop källorna till en rad per dag
# --------------------------------------------------------------------------- #
def merge_daily(raw):
    days = {}

    def row(day):
        return days.setdefault(day.isoformat(), {"date": day.isoformat()})

    # Garmin-dagsammanfattningar (vilopuls, steg, stress)
    for s in raw.get("garmin_daily", []):
        if not s.get("calendarDate"):
            continue
        r = row(d(s["calendarDate"]))
        hr = s.get("heartRate") or {}
        r["rhr_garmin"] = num(hr.get("restingValue"))
        r["stress"] = num((s.get("stress") or {}).get("avgLevel"))
        mv = s.get("movement") or {}
        r["steps"] = num(mv.get("steps") or mv.get("totalSteps"))

    for s in raw.get("garmin_sleep", []):
        if not s.get("calendarDate") or not s.get("sleepTimeSeconds"):
            continue
        r = row(d(s["calendarDate"]))
        r["sleep_garmin"] = s["sleepTimeSeconds"] / 60
        r["deep_garmin"] = (s.get("deepSleepSeconds") or 0) / 60
        r["rem_garmin"] = (s.get("remSleepSeconds") or 0) / 60
        r["light_garmin"] = (s.get("lightSleepSeconds") or 0) / 60

    for s in raw.get("garmin_hrv", []):
        if s.get("calendarDate") and s.get("lastNightAvg"):
            row(d(s["calendarDate"]))["hrv_garmin"] = num(s["lastNightAvg"])

    for s in raw.get("garmin_vo2", []):
        g = (s or {}).get("generic") or {}
        if g.get("calendarDate") and (g.get("vo2MaxPreciseValue") or g.get("vo2MaxValue")):
            row(d(g["calendarDate"]))["vo2max"] = num(g.get("vo2MaxPreciseValue") or g.get("vo2MaxValue"))

    # Google Health / Fitbit Air
    for p in raw.get("gh_hrv", []):
        v = p.get("dailyHeartRateVariability") or {}
        if v.get("date"):
            row(gdate(v["date"]))["hrv_fitbit"] = num(v.get("averageHeartRateVariabilityMilliseconds"))
    for p in raw.get("gh_rhr", []):
        v = p.get("dailyRestingHeartRate") or {}
        if v.get("date"):
            row(gdate(v["date"]))["rhr_fitbit"] = num(v.get("beatsPerMinute"))
    for p in raw.get("gh_resp", []):
        v = p.get("dailyRespiratoryRate") or {}
        if v.get("date"):
            row(gdate(v["date"]))["resp"] = num(v.get("breathsPerMinute"))
    for p in raw.get("gh_temp", []):
        v = p.get("dailySleepTemperatureDerivations") or {}
        if v.get("date") and v.get("nightlyTemperatureCelsius") is not None and v.get("baselineTemperatureCelsius") is not None:
            row(gdate(v["date"]))["temp_dev"] = round(num(v["nightlyTemperatureCelsius"]) - num(v["baselineTemperatureCelsius"]), 2)
    for p in raw.get("gh_sleep", []):
        v = p.get("sleep") or {}
        meta = v.get("metadata") or {}
        if meta.get("nap"):
            continue
        summ = v.get("summary") or {}
        wake = sleep_wake_date(v.get("interval") or {})
        if not wake or summ.get("minutesAsleep") is None:
            continue
        r = row(wake)
        if meta.get("mainSleep", True) and iv_ok(v):
            iv = v["interval"]
            r["bed_min"] = clock_min(local_dt(iv["startTime"], iv.get("startUtcOffset")))
            r["wake_min"] = clock_min(local_dt(iv["endTime"], iv.get("endUtcOffset")))
            inbed = num(summ.get("minutesInSleepPeriod"))
            if inbed:
                r["efficiency"] = round(100 * num(summ["minutesAsleep"]) / inbed, 1)
        r["sleep_fitbit"] = (r.get("sleep_fitbit") or 0) + num(summ["minutesAsleep"])
        for st in summ.get("stagesSummary") or []:
            key = {"DEEP": "deep_fitbit", "REM": "rem_fitbit", "LIGHT": "light_fitbit"}.get(st.get("type"))
            if key:
                r[key] = (r.get(key) or 0) + (num(st.get("minutes")) or 0)

    for p in raw.get("gh_sleep_hr", []):
        try:
            w = local_dt(p["end"], p.get("endUtcOffset")).date()
        except (KeyError, ValueError):
            continue
        r = row(w)
        r["sleep_hr"], r["sleep_hr_low"] = p.get("avg"), p.get("low")

    # Välj bästa källa per parameter (Fitbit Air bärs dygnet runt -> föredras för sömn/HRV/vilopuls)
    for r in days.values():
        # Bara Fitbit Air: Garmins "vilopuls" mäts dagtid när klockan inte bärs på natten och blir
        # i snitt ~30 slag för hög. Dagar utan Fitbit-värde använder rest_hr från inställningarna.
        r["rhr"] = r.get("rhr_fitbit")
        r["hrv"] = r.get("hrv_fitbit") or r.get("hrv_garmin")
        if r.get("sleep_fitbit"):
            r["sleep"], r["deep"], r["rem"], r["light"] = (r["sleep_fitbit"], r.get("deep_fitbit"),
                                                          r.get("rem_fitbit"), r.get("light_fitbit"))
        elif r.get("sleep_garmin"):
            r["sleep"], r["deep"], r["rem"], r["light"] = (r["sleep_garmin"], r.get("deep_garmin"),
                                                          r.get("rem_garmin"), r.get("light_garmin"))
    return days


# --------------------------------------------------------------------------- #
# 2. Träningsbelastning
# --------------------------------------------------------------------------- #
def trimp(duration_min, avg_hr, rest_hr, max_hr, sex):
    """Banisters TRIMP (1991)."""
    if not (duration_min and avg_hr and rest_hr and max_hr) or max_hr <= rest_hr:
        return None
    hrr = max(0.0, min(1.0, (avg_hr - rest_hr) / (max_hr - rest_hr)))
    k = (0.86, 1.67) if sex == "female" else (0.64, 1.92)
    return duration_min * hrr * k[0] * math.exp(k[1] * hrr)


def activity_rows(raw, days, cfg):
    acts = []
    observed_max = max([a.get("maxHR") or 0 for a in raw.get("garmin_activities", [])] + [0])
    max_hr = cfg.get("max_hr") or (observed_max if observed_max > 150 else 195)
    fitbit_hr = {x["activityId"]: x for x in raw.get("gh_act_hr", [])}
    for a in raw.get("garmin_activities", []):
        if not a.get("startTimeLocal"):
            continue
        day = a["startTimeLocal"][:10]
        typ = (a.get("activityType") or {}).get("typeKey", "other")
        rest = (days.get(day) or {}).get("rhr") or cfg.get("rest_hr") or 55
        dur = (a.get("movingDuration") or a.get("duration") or 0) / 60
        avg_hr, hr_src = a.get("averageHR"), "garmin"
        if not avg_hr and a.get("activityId") in fitbit_hr:
            avg_hr, hr_src = fitbit_hr[a["activityId"]]["avg"], "fitbit"
        t = trimp(dur, avg_hr, rest, max_hr, cfg.get("sex", "male"))
        if not avg_hr:
            hr_src = None
        acts.append({
            "id": a.get("activityId"), "date": day, "name": a.get("activityName") or typ,
            "type": typ, "run": typ in RUN_TYPES,
            "km": round((a.get("distance") or 0) / 1000, 2), "min": round(dur, 1),
            "avg_hr": avg_hr, "hr_src": hr_src, "trimp": round(t, 1) if t else None,
            "garmin_load": a.get("activityTrainingLoad"),
            "aerobic_te": a.get("aerobicTrainingEffect"),
            "pace": (dur / ((a.get("distance") or 0) / 1000)) if a.get("distance") else None,
            "splits": {k: a.get(k) for k in SPLITS if a.get(k)},
            "race": ((a.get("eventType") or {}).get("typeKey") == "race"),
        })
    acts.sort(key=lambda x: x["date"])
    return acts, max_hr


def load_series(acts, start, end):
    load = {}
    for a in acts:
        v = a["trimp"] if a["trimp"] is not None else (a["garmin_load"] or 0)
        load[a["date"]] = load.get(a["date"], 0) + v
    k7, k42 = 1 - math.exp(-1 / 7), 1 - math.exp(-1 / 42)
    atl = ctl = 0.0
    out, window = [], []
    cur = start
    while cur <= end:
        key = cur.isoformat()
        l = load.get(key, 0.0)
        tsb = ctl - atl  # form = gårdagens fitness - gårdagens trötthet
        atl += k7 * (l - atl)
        ctl += k42 * (l - ctl)
        window.append(l)
        acute = sum(window[-7:])
        chronic = sum(window[-28:]) / 4
        out.append({"date": key, "load": round(l, 1), "atl": round(atl, 1), "ctl": round(ctl, 1),
                    "tsb": round(tsb, 1),
                    "acwr": round(acute / chronic, 2) if len(window) >= 28 and chronic > 0 else None})
        cur += timedelta(days=1)
    return out


# --------------------------------------------------------------------------- #
# 3. Återhämtning: rullande medel jämfört med egen baslinje
# --------------------------------------------------------------------------- #
def recovery_series(days, start, end):
    keys, cur = [], start
    while cur <= end:
        keys.append(cur.isoformat())
        cur += timedelta(days=1)
    get = lambda k, f: (days.get(k) or {}).get(f)
    out = []
    for i, k in enumerate(keys):
        def roll(field, n, transform=lambda x: x):
            vals = [get(keys[j], field) for j in range(max(0, i - n + 1), i + 1)]
            vals = [transform(v) for v in vals if v]
            return vals
        ln = lambda x: math.log(x)
        hrv7, hrv60 = roll("hrv", 7, ln), roll("hrv", 60, ln)
        rhr7, rhr60 = roll("rhr", 7), roll("rhr", 60)
        sl7, sl60 = roll("sleep", 7), roll("sleep", 60)
        r = {"date": k, "hrv": get(k, "hrv"), "rhr": get(k, "rhr"), "sleep": get(k, "sleep"),
             "deep": get(k, "deep"), "rem": get(k, "rem"), "light": get(k, "light"),
             "resp": get(k, "resp"), "temp_dev": get(k, "temp_dev"), "vo2max": get(k, "vo2max"),
             "sleep_hr": get(k, "sleep_hr"), "sleep_hr_low": get(k, "sleep_hr_low"),
             "bed": get(k, "bed_min"), "wake": get(k, "wake_min"), "eff": get(k, "efficiency")}
        sh7, sh60 = roll("sleep_hr", 7), roll("sleep_hr", 60)
        if len(sh7) >= 3 and len(sh60) >= 14:
            r["sleep_hr7"] = round(mean(sh7), 1)
            r["sleep_hr_base"] = round(mean(sh60), 1)
        b14 = roll("bed_min", 14)
        w14 = roll("wake_min", 14)
        if len(b14) >= 7:
            r["bed14"], r["bed_sd"] = round(mean(b14)), round(sd(b14) or 0)
            r["wake14"], r["wake_sd"] = round(mean(w14)), round(sd(w14) or 0)
        # HRV enligt Plews m.fl.: 7-dagars snitt av ln(RMSSD) mot normalintervall (60 d, ±0,5 SD)
        if len(hrv7) >= 3 and len(hrv60) >= 14:
            m, s = mean(hrv60), sd(hrv60)
            r["hrv7"] = round(math.exp(mean(hrv7)), 1)
            r["hrv_lo"] = round(math.exp(m - 0.5 * s), 1)
            r["hrv_hi"] = round(math.exp(m + 0.5 * s), 1)
            r["hrv_z"] = round((mean(hrv7) - m) / s, 2) if s else 0
        if len(rhr7) >= 3 and len(rhr60) >= 14:
            m, s = mean(rhr60), sd(rhr60)
            r["rhr7"] = round(mean(rhr7), 1)
            r["rhr_base"] = round(m, 1)
            r["rhr_z"] = round((mean(rhr7) - m) / s, 2) if s else 0
        if len(sl7) >= 3 and len(sl60) >= 14:
            m, s = mean(sl60), sd(sl60)
            r["sleep7"] = round(mean(sl7))
            r["sleep_z"] = round((mean(sl7) - m) / s, 2) if s else 0
        # Egen sammanvägning (inte ett validerat mått): hög HRV, låg vilopuls och bra sömn = högt
        parts = [r.get("hrv_z"), -r["rhr_z"] if "rhr_z" in r else None, r.get("sleep_z")]
        parts = [p for p in parts if p is not None]
        if parts:
            r["readiness"] = int(max(0, min(100, round(60 + 15 * sum(parts) / len(parts)))))
        out.append(r)
    return out


# --------------------------------------------------------------------------- #
# 4. Loppprognoser
# --------------------------------------------------------------------------- #
def riegel(t1, d1, d2, k=1.06):
    return t1 * (d2 / d1) ** k


def daniels_time(vdot, dist_m):
    """Löser Daniels/Gilberts ekvationer: vilken tid ger denna VDOT på distansen?"""
    def needed(t):
        v = dist_m / t
        vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v
        pct = 0.8 + 0.1894393 * math.exp(-0.012778 * t) + 0.2989558 * math.exp(-0.1932605 * t)
        return vo2 / pct
    lo, hi = 5.0, 600.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if needed(mid) > vdot:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2 * 60


def best_efforts(acts, upto, window_days=90):
    since = (upto - timedelta(days=window_days)).isoformat()
    best = []
    for a in acts:
        if not a["run"] or not (since < a["date"] <= upto.isoformat()):
            continue
        for k, dist in SPLITS.items():
            t = a["splits"].get(k)
            if t:
                best.append((t, dist, a["date"], a["name"]))
        if a["km"] >= 3 and a["min"]:  # hela passet (lätta pass ger långsamma prognoser och väljs bort)
            best.append((a["min"] * 60, a["km"] * 1000, a["date"], a["name"]))
    return best


def predictions(acts, recovery, today):
    eff = best_efforts(acts, today)
    vo2 = next((r["vo2max"] for r in reversed(recovery) if r.get("vo2max")), None)
    rows = []
    for label, dist in TARGETS:
        cands = [(riegel(t, d0, dist), d0, dt, nm) for t, d0, dt, nm in eff if d0 >= 3000]
        best = min(cands, key=lambda c: c[0]) if cands else None
        rows.append({
            "label": label, "dist": dist,
            "riegel": round(best[0]) if best else None,
            "basis": f"{best[1] / 1000:.1f} km {best[2]}" if best else None,
            "daniels": round(daniels_time(vo2, dist)) if vo2 else None,
        })
    # Trend: veckovis marathonprognos (bästa insatser senaste 90 d)
    trend = []
    if acts:
        cur = d(acts[0]["date"]) + timedelta(days=28)
        while cur <= today:
            e = [(riegel(t, d0, 42195)) for t, d0, _, _ in best_efforts(acts, cur) if d0 >= 3000]
            v = next((r["vo2max"] for r in reversed(recovery) if r["date"] <= cur.isoformat() and r.get("vo2max")), None)
            trend.append({"date": cur.isoformat(), "riegel": round(min(e)) if e else None,
                          "daniels": round(daniels_time(v, 42195)) if v else None})
            cur += timedelta(days=7)
    return {"rows": rows, "vo2max": vo2, "trend": trend}


def sleep_insights(recovery, acts, days=90):
    """Enkla jämförelser i din egen data. Visas bara när det finns tillräckligt många nätter."""
    rec = [r for r in recovery[-days:] if r.get("sleep")]
    out = []
    def cmp(label, a, b, field, unit, fmt="{:.0f}", nmin=6):
        va = [x[field] for x in a if x.get(field) is not None]
        vb = [x[field] for x in b if x.get(field) is not None]
        if len(va) >= nmin and len(vb) >= nmin:
            out.append({"text": label, "a": fmt.format(mean(va)), "b": fmt.format(mean(vb)),
                        "unit": unit, "na": len(va), "nb": len(vb)})
    by = {r["date"]: r for r in recovery}
    nxt = lambda r: by.get((d(r["date"]) + timedelta(days=1)).isoformat())
    # Läggtid: före eller efter din median
    beds = sorted(r["bed"] for r in rec if r.get("bed") is not None)
    if len(beds) >= 14:
        med = beds[len(beds) // 2]
        early = [r for r in rec if r.get("bed") is not None and r["bed"] <= med]
        late = [r for r in rec if r.get("bed") is not None and r["bed"] > med]
        cmp(f"Sömnlängd när du lägger dig före / efter {clock_str(med)}", early, late, "sleep", "min")
        cmp(f"HRV efter tidig / sen läggning (median {clock_str(med)})", early, late, "hrv", "ms")
        cmp("Sömnpuls efter tidig / sen läggning", early, late, "sleep_hr", "slag/min", "{:.1f}")
    # Träningsdag eller inte
    run_days = {a["date"] for a in acts if a["run"]}
    trained = [nxt(r) for r in rec if r["date"] in run_days and nxt(r)]
    rest = [nxt(r) for r in rec if r["date"] not in run_days and nxt(r)]
    cmp("Sömnlängd natten efter löppass / vilodag", trained, rest, "sleep", "min", nmin=4)
    cmp("Sömnpuls natten efter löppass / vilodag", trained, rest, "sleep_hr", "slag/min", "{:.1f}", nmin=4)
    # Helg mot vardag (vaknar fre/lör/sön = natt efter fre/lör)
    wk = [r for r in rec if d(r["date"]).weekday() < 5]
    we = [r for r in rec if d(r["date"]).weekday() >= 5]
    cmp("Läggtid vardag / helg", wk, we, "bed", "", "{}")
    for o in out:
        if o["unit"] == "" and o["text"].startswith("Läggtid"):
            o["a"], o["b"] = clock_str(float(o["a"])), clock_str(float(o["b"]))
    return out


def clock_str(minutes_after_18):
    t = (18 * 60 + int(round(minutes_after_18))) % (24 * 60)
    return f"{t // 60:02d}:{t % 60:02d}"


def plan_status(plan, acts, recovery, today):
    """Matchar planerade löppass mot Garmin-pass samma dag och ger ett dagsråd."""
    if not plan:
        return None
    run_km = {}
    for a in acts:
        if a["run"]:
            run_km[a["date"]] = run_km.get(a["date"], 0) + a["km"]
    out = []
    for s in plan.get("sessions", []):
        s = dict(s)
        done = round(run_km.get(s["date"], 0), 1)
        s["done_km"] = done or None
        if s["type"] == "Vila":
            s["status"] = "rest"
        elif s["type"] == "Styrka":
            s["status"] = "done" if s.get("checked") else "manual"
        elif s["km"] and done >= 0.8 * s["km"]:
            s["status"] = "done"
        elif s["km"] and done >= 0.5 * s["km"]:
            s["status"] = "partial"
        elif s["date"] < today.isoformat():
            s["status"] = "missed"
        else:
            s["status"] = "todo"
        out.append(s)
    # Råd för idag utifrån återhämtningen
    last = next((r for r in reversed(recovery) if r.get("readiness") is not None), None)
    today_s = next((s for s in out if s["date"] == today.isoformat()), None)
    advice = None
    if today_s and today_s["type"] not in ("Vila", "Styrka") and last:
        low_hrv = last.get("hrv7") and last.get("hrv_lo") and last["hrv7"] < last["hrv_lo"]
        high_rhr = last.get("rhr7") and last.get("rhr_base") and last["rhr7"] > last["rhr_base"] + 3
        hard = today_s["type"] in ("Tempo", "Fartlek", "Långpass")
        if last["readiness"] < 40 or (low_hrv and high_rhr):
            advice = ("warn", "Tydliga tecken på dålig återhämtning. Byt till vila eller 20–30 min mycket lugnt.")
        elif hard and (last["readiness"] < 52 or low_hrv or high_rhr):
            advice = ("caution", "Återhämtningen är lite under din normal. Kör passet lugnt i stället, utan fartdelar.")
        else:
            advice = ("ok", "Återhämtningen ser normal ut. Kör passet som planerat.")
    return {"sessions": out, "races": plan.get("races", []), "advice": advice}


def weekly_km(acts):
    weeks = {}
    for a in acts:
        dt = d(a["date"])
        wk = (dt - timedelta(days=dt.weekday())).isoformat()
        w = weeks.setdefault(wk, {"week": wk, "run_km": 0.0, "other_min": 0.0, "n": 0})
        if a["run"]:
            w["run_km"] += a["km"]
        else:
            w["other_min"] += a["min"]
        w["n"] += 1
    return [dict(w, run_km=round(w["run_km"], 1), other_min=round(w["other_min"])) for w in sorted(weeks.values(), key=lambda w: w["week"])]


# --------------------------------------------------------------------------- #
def compute(raw, cfg, today=None, plan=None):
    today = today or date.today()
    days = merge_daily(raw)
    acts, max_hr = activity_rows(raw, days, cfg)
    dates = [d(k) for k in days] + [d(a["date"]) for a in acts]
    start = min(dates) if dates else today - timedelta(days=30)
    load = load_series(acts, start, today)
    rec = recovery_series(days, start, today)
    return {
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "today": today.isoformat(), "max_hr": max_hr,
        "load": load, "recovery": rec, "activities": acts[-60:][::-1],
        "weeks": weekly_km(acts), "pred": predictions(acts, rec, today),
        "sleep_insights": sleep_insights(rec, acts),
        "plan": plan_status(plan, acts, rec, today),
        "sources": {"garmin": bool(raw.get("garmin_activities") or raw.get("garmin_daily")),
                    "fitbit": bool(raw.get("gh_hrv") or raw.get("gh_sleep") or raw.get("gh_rhr"))},
    }
