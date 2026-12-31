#!/usr/bin/env python3
"""Air Lab forecast verification.

Runs every hour from GitHub Actions:
  * obs:   saves the latest station measurement for every place (ARSO, OSMER) to data/obs-YYYY-MM.csv
  * fc:    once a day (first run at or after 6:00 local time) saves each model's daily forecast for the next 3 days
  * score: compares forecasts with the measured days and writes results.json

Only the standard library is used, so the workflow needs no installs.
"""
import csv, datetime as dt, html, json, os, re, sys, urllib.request, zoneinfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
TZ = zoneinfo.ZoneInfo("Europe/Ljubljana")
FC_HOUR_LOCAL = 6
UA = {"User-Agent": "AirLab-verification/1.0 (personal, github.com/jackobgrom-droid/airlab-tocnost)"}
MODELS = ["best_match", "ecmwf_ifs", "icon_seamless"]   # Open-Meteo; GeoSphere 1 km is fetched directly
NAMES = {"best_match": "Open-Meteo (privzeto)", "ecmwf_ifs": "ECMWF IFS 9 km", "icon_seamless": "DWD ICON", "geosphere": "GeoSphere 1 km"}
OBS_FIELDS = ["ts_utc", "place", "t", "gust", "rr12", "src_time"]
FC_FIELDS = ["issued", "place", "model", "date", "lead", "tmin", "tmax", "precip", "gust"]


def get(url, timeout=40):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def num(s):
    try:
        return float(str(s).replace(",", "."))
    except (TypeError, ValueError):
        return None


def append(path, fields, rows):
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def read(prefix):
    rows = []
    if not os.path.isdir(DATA):
        return rows
    for name in sorted(os.listdir(DATA)):
        if name.startswith(prefix) and name.endswith(".csv"):
            with open(os.path.join(DATA, name), encoding="utf-8") as f:
                rows += list(csv.DictReader(f))
    return rows


# ---------------- observations ----------------

def arso(station):
    x = get(f"https://meteo.arso.gov.si/uploads/probase/www/observ/surface/text/sl/observationAms_{station}_latest.xml")
    g = lambda t: (re.search(rf"<{t}>([^<]*)</{t}>", x) or [None, None])[1]
    # tp_12h_acc: precipitation of the 12 h ending at validEnd
    return {"t": num(g("t")), "gust": num(g("ffmax_val_kmh")), "rr12": num(g("tp_12h_acc")), "src_time": g("validEnd")}


_osmer_cache = None


def osmer(station):
    global _osmer_cache
    if _osmer_cache is None:
        _osmer_cache = get("https://www.meteo.fvg.it/stazioni.php?ln=")
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", _osmer_cache, re.S):
        c = [html.unescape(re.sub(r"<[^>]+>", "", v)).strip() for v in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
        # stazione, ora(CET), cielo, precip.mm, temp, umidità, vento dir, vento km/h, vento max km/h, ...
        if len(c) >= 9 and c[0] == station:
            return {"t": num(c[4]), "gust": num(c[8]), "rr1": num(c[3]), "src_time": c[1]}
    raise ValueError(f"OSMER station {station} not found")


def obs(places, now):
    rows, seen = [], {(r["place"], r["src_time"]) for r in read(f"obs-{now:%Y-%m}")}
    for p in places:
        try:
            o = arso(p["obs"]["id"]) if p["obs"]["src"] == "arso" else osmer(p["obs"]["id"])
        except Exception as e:
            print(f"obs {p['id']}: {e}", file=sys.stderr)
            continue
        if p["obs"]["src"] == "arso":
            src_time, rr = o["src_time"], o["rr12"]
        else:   # OSMER: local station hour, last hour's rain marked "1h:"
            loc = now.astimezone(TZ)
            st = dt.datetime.strptime(f"{loc:%Y-%m-%d} {o['src_time']}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
            if st > loc + dt.timedelta(minutes=10):
                st -= dt.timedelta(days=1)
            src_time, rr = st.astimezone(dt.timezone.utc).strftime("%d.%m.%Y %H:%M UTC"), f"1h:{o['rr1']}"
        if (p["id"], src_time) in seen or o["t"] is None:
            continue
        rows.append({"ts_utc": f"{now:%Y-%m-%dT%H:%M}", "place": p["id"], "t": o["t"], "gust": o["gust"], "rr12": rr, "src_time": src_time})
    append(os.path.join(DATA, f"obs-{now:%Y-%m}.csv"), OBS_FIELDS, rows)
    print(f"obs: {len(rows)} new rows")


# ---------------- forecasts ----------------

def local_hours(times_utc_or_local, local=True):
    for s in times_utc_or_local:
        d = dt.datetime.fromisoformat(s[:16])
        yield d if local else d.replace(tzinfo=dt.timezone.utc).astimezone(TZ).replace(tzinfo=None)


def daily(times, t, pr, gu, dates, utc=False, accum_hour_end=False):
    """Daily tmin/tmax/gust over the local day; precipitation over 06–06 UTC (the window ARSO's two 12 h sums cover)."""
    out = {}
    for d in dates:
        out[d] = {"t": [], "g": [], "p": 0.0, "np": 0}
    for i, h in enumerate(local_hours(times, local=not utc)):
        hu = h.replace(tzinfo=TZ).astimezone(dt.timezone.utc)
        key = h.strftime("%Y-%m-%d")
        if key in out and t[i] is not None:
            out[key]["t"].append(t[i])
            if gu and gu[i] is not None:
                out[key]["g"].append(gu[i])
        # hour covered by this precipitation value (accumulations end at the timestamp)
        start = hu - dt.timedelta(hours=1) if accum_hour_end else hu
        pday = (start - dt.timedelta(hours=6)).strftime("%Y-%m-%d")
        if pday in out and pr and pr[i] is not None:
            out[pday]["p"] += pr[i]
            out[pday]["np"] += 1
    res = {}
    for d, v in out.items():
        if len(v["t"]) >= 22 and v["np"] >= 22:
            res[d] = {"tmin": round(min(v["t"]), 1), "tmax": round(max(v["t"]), 1), "precip": round(v["p"], 1),
                      "gust": round(max(v["g"]), 0) if v["g"] else ""}
    return res


def forecasts(places, now):
    today = now.astimezone(TZ).date()
    dates = [(today + dt.timedelta(days=k)).isoformat() for k in (1, 2, 3)]
    issued = today.isoformat()
    if any(r["issued"] == issued for r in read(f"fc-{now:%Y-%m}")):
        print("fc: already saved today")
        return
    lat = ",".join(str(p["lat"]) for p in places)
    lon = ",".join(str(p["lon"]) for p in places)
    ele = ",".join(str(p["elev"]) for p in places)
    rows = []
    for m in MODELS:
        try:
            js = json.loads(get(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&elevation={ele}"
                                f"&hourly=temperature_2m,precipitation,wind_gusts_10m&models={m}&timezone=Europe%2FLjubljana&forecast_days=5"))
        except Exception as e:
            print(f"fc {m}: {e}", file=sys.stderr)
            continue
        js = js if isinstance(js, list) else [js]
        for p, j in zip(places, js):
            h = j.get("hourly") or {}
            d = daily(h.get("time", []), h.get("temperature_2m", []), h.get("precipitation", []), h.get("wind_gusts_10m", []), dates,
                      accum_hour_end=True)   # Open-Meteo precipitation: sum of the preceding hour
            for k, date in enumerate(dates):
                if date in d:
                    rows.append({"issued": issued, "place": p["id"], "model": m, "date": date, "lead": k + 1, **d[date]})
    try:
        ll = "&".join(f"lat_lon={p['lat']},{p['lon']}" for p in places)
        gs = json.loads(get(f"https://dataset.api.hub.geosphere.at/v1/timeseries/forecast/nwp-v2-1h-1km?parameters=2t,tp,10fg&{ll}"))
        ts = [s[:16] for s in gs["timestamps"]]
        for p, f in zip(places, gs["features"]):
            par = f["properties"]["parameters"]
            # shortcut: 2 m temperature at the 1 km cell's mean height, not corrected to the station's height
            d = daily(ts, par["2t"]["data"], par["tp"]["data"], [None if v is None else v * 3.6 for v in par["10fg"]["data"]],
                      dates, utc=True, accum_hour_end=True)
            for k, date in enumerate(dates):
                if date in d:
                    rows.append({"issued": issued, "place": p["id"], "model": "geosphere", "date": date, "lead": k + 1, **d[date]})
    except Exception as e:
        print(f"fc geosphere: {e}", file=sys.stderr)
    append(os.path.join(DATA, f"fc-{now:%Y-%m}.csv"), FC_FIELDS, rows)
    print(f"fc: {len(rows)} rows")


# ---------------- scoring ----------------

def observed_days(rows):
    """Measured local days: tmin/tmax/gust from the hourly samples, precipitation from two 12 h sums (06 and 18 UTC)."""
    by = {}
    for r in rows:
        ts = dt.datetime.fromisoformat(r["ts_utc"]).replace(tzinfo=dt.timezone.utc)
        loc = ts.astimezone(TZ)
        v = by.setdefault((r["place"], loc.strftime("%Y-%m-%d")), {"t": [], "g": [], "h": set()})
        t, g = num(r["t"]), num(r["gust"])
        if t is not None:
            v["t"].append(t)
            v["h"].add(loc.hour)
        if g is not None:
            v["g"].append(g)
        try:
            e = dt.datetime.strptime(r["src_time"], "%d.%m.%Y %H:%M UTC").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        rr = r["rr12"]
        if rr.startswith("1h:"):                      # OSMER: hourly amounts ending at e, summed over 06–06 UTC
            a = num(rr[3:])
            day = (e - dt.timedelta(hours=7)).strftime("%Y-%m-%d")
            if a is not None:
                by.setdefault((r["place"], day), {"t": [], "g": [], "h": set()}).setdefault("p1h", {})[e.strftime("%H")] = a
        else:                                         # ARSO: 12 h sums ending within 40 min after 06 and 18 UTC
            a = num(rr)
            for end in (6, 18):
                e0 = e.replace(hour=end, minute=0)
                if a is not None and dt.timedelta(0) <= e - e0 <= dt.timedelta(minutes=40):
                    # shortcut: assumes tp_12h_acc is the 12 h ending at validEnd; a sum ending at 06:30 shifts the window by 30 min
                    day = (e0 - dt.timedelta(hours=6 if end == 18 else 30)).strftime("%Y-%m-%d")
                    by.setdefault((r["place"], day), {"t": [], "g": [], "h": set()}).setdefault("p12", {}).setdefault(end, a)
    out = {}
    for k, v in by.items():
        if len(v["h"]) < 20:                          # too many missing hours to trust min/max
            continue
        o = {"tmin": min(v["t"]), "tmax": max(v["t"]), "gust": max(v["g"]) if v["g"] else None, "precip": None}
        if "p12" in v and len(v["p12"]) == 2:
            o["precip"] = round(sum(v["p12"].values()), 1)
        elif "p1h" in v and len(v["p1h"]) >= 22:
            o["precip"] = round(sum(v["p1h"].values()), 1)
        out[k] = o
    return out


def score(places, now):
    obs_days = observed_days(read("obs-"))
    fc = read("fc-")
    cutoff = (now.astimezone(TZ).date() - dt.timedelta(days=30)).isoformat()
    acc = {}
    daily_rows = []
    for r in fc:
        o = obs_days.get((r["place"], r["date"]))
        if not o:
            continue
        for win in ("30", "all"):
            if win == "30" and r["date"] < cutoff:
                continue
            a = acc.setdefault((r["place"], r["model"], r["lead"], win), {"n": 0, "tmax": [], "tmin": [], "gust": [], "wet": [0, 0]})
            a["n"] += 1
            a["tmax"].append(num(r["tmax"]) - o["tmax"])
            a["tmin"].append(num(r["tmin"]) - o["tmin"])
            if o["gust"] is not None and num(r["gust"]) is not None:
                a["gust"].append(num(r["gust"]) - o["gust"])
            if o["precip"] is not None and num(r["precip"]) is not None:
                a["wet"][0] += (num(r["precip"]) >= 1) == (o["precip"] >= 1)
                a["wet"][1] += 1
        daily_rows.append({**r, "obs_tmin": o["tmin"], "obs_tmax": o["tmax"], "obs_precip": o["precip"], "obs_gust": o["gust"]})
    mae = lambda xs: round(sum(abs(x) for x in xs) / len(xs), 2) if xs else None
    bias = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    res = {"updated": now.strftime("%Y-%m-%dT%H:%MZ"), "models": NAMES, "places": {p["id"]: {"name": p["name"], "station": p["obs"]["name"]} for p in places},
           "scores": []}
    for (pl, m, lead, win), a in sorted(acc.items()):
        res["scores"].append({"place": pl, "model": m, "lead": int(lead), "window": win, "n": a["n"],
                              "tmax_mae": mae(a["tmax"]), "tmax_bias": bias(a["tmax"]), "tmin_mae": mae(a["tmin"]), "tmin_bias": bias(a["tmin"]),
                              "gust_mae": mae(a["gust"]), "wet_hit": round(100 * a["wet"][0] / a["wet"][1]) if a["wet"][1] else None, "wet_n": a["wet"][1]})
    res["latest"] = sorted(daily_rows, key=lambda r: (r["date"], r["place"], r["model"]))[-200:]
    with open(os.path.join(ROOT, "results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"score: {len(res['scores'])} score rows, {len(obs_days)} measured days")


if __name__ == "__main__":
    places = json.load(open(os.path.join(ROOT, "places.json"), encoding="utf-8"))
    now = dt.datetime.now(dt.timezone.utc)
    what = sys.argv[1:] or ["obs", "fc", "score"]
    if "obs" in what:
        obs(places, now)
    if "fc" in what and (now.astimezone(TZ).hour >= FC_HOUR_LOCAL or "force" in what):   # once per local day, after 6:00
        forecasts(places, now)
    if "score" in what:
        score(places, now)
