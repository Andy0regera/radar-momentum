"""Prueba histórica de la señal NY del Flujo BTC (flow.py) y versiones más flexibles. Solo datos públicos.
Limitaciones: sin historial de Open Interest (el radar en vivo lo usa); el Coinbase Premium se aproxima con
velas de 1h del perpetuo de Hyperliquid, que solo guarda las últimas 5000 velas (~208 días)."""
import json, sys, time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import requests

NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "radar-momentum-backtest"}
DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 400
COST_PCT = 0.25   # costo ida y vuelta del radar para crypto (%)


def cb(gran, start, end):
    out, t = {}, start
    while t < end:
        e = min(end, t + gran * 300)
        iso = lambda x: datetime.fromtimestamp(x, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for _ in range(5):
            r = requests.get("https://api.exchange.coinbase.com/products/BTC-USD/candles",
                             params={"granularity": gran, "start": iso(t), "end": iso(e)}, headers=UA, timeout=30)
            if r.ok:
                break
            time.sleep(2)
        for x in r.json():
            out[int(x[0])] = {"t": int(x[0]), "o": float(x[3]), "h": float(x[2]), "l": float(x[1]), "c": float(x[4]), "v": float(x[5])}
        t = e
        time.sleep(0.25)
    return [out[k] for k in sorted(out)]


def hl_1h():
    end = int(time.time() * 1000)
    r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "candleSnapshot", "req": {
        "coin": "BTC", "interval": "1h", "startTime": end - 5000 * 3600 * 1000, "endTime": end}}, timeout=30, headers=UA)
    r.raise_for_status()
    return {int(c["t"]) // 1000: float(c["c"]) for c in r.json()}


def ema(vals, n):
    out = [None] * len(vals)
    if len(vals) < n:
        return out
    k = 2 / (n + 1); e = sum(vals[:n]) / n; out[n - 1] = e
    for i in range(n, len(vals)):
        e = vals[i] * k + e * (1 - k); out[i] = e
    return out


def rma(vals, n):
    out = [None] * len(vals); e = sum(vals[:n]) / n; out[n - 1] = e
    for i in range(n, len(vals)):
        e = (e * (n - 1) + vals[i]) / n; out[i] = e
    return out


def delta(b):
    rng = b["h"] - b["l"]
    return b["v"] * ((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng if rng > 0 else 0.0


def build(m15, h1, prem_h):
    c = [b["c"] for b in m15]
    e21, e50, e200 = ema(c, 21), ema(c, 50), ema(c, 200)
    tr = [m15[0]["h"] - m15[0]["l"]] + [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(m15, m15[1:])]
    atr = rma(tr, 14)
    d = [delta(b) for b in m15]
    v = [b["v"] for b in m15]
    hc = [b["c"] for b in h1]; h50, h200 = ema(hc, 50), ema(hc, 200)
    h_idx = {b["t"]: i for i, b in enumerate(h1)}
    rows = []
    j = -1
    for i in range(220, len(m15)):
        b = m15[i]
        # última vela 1h cerrada antes del cierre de esta vela de 15m
        while j + 1 < len(h1) and h1[j + 1]["t"] + 3600 <= b["t"] + 900:
            j += 1
        if j < 205 or h200[j] is None:
            continue
        flow, flow_prev = sum(d[i - 19:i + 1]), sum(d[i - 20:i])
        vol_avg = sum(v[i - 19:i + 1]) / 20
        vr = b["v"] / vol_avg if vol_avg else 0
        hk = h1[j]["t"]
        pr = [(h1[k]["c"] / prem_h[h1[k]["t"]] - 1) * 100 for k in range(max(0, j - 1), j + 1) if h1[k]["t"] in prem_h]
        prem = sum(pr) / len(pr) if pr else None
        up = b["c"] > e200[i] and e50[i] > e200[i]; dn = b["c"] < e200[i] and e50[i] < e200[i]
        low3 = min(x["l"] for x in m15[i - 2:i + 1]); high3 = max(x["h"] for x in m15[i - 2:i + 1])
        htf_up = hc[j] > h200[j] and h50[j] > h200[j]; htf_dn = hc[j] < h200[j] and h50[j] < h200[j]
        sl = [flow > 0 and flow > flow_prev, prem is not None and prem > 0, vr > 1 and b["c"] > b["o"]]
        ss = [flow < 0 and flow < flow_prev, prem is not None and prem < 0, vr > 1 and b["c"] < b["o"]]
        hour = datetime.fromtimestamp(b["t"], NY).hour
        sw_l = min(h1[k]["l"] for k in range(j - 3, j + 1)); sw_h = max(h1[k]["h"] for k in range(j - 3, j + 1))
        rows.append({"i": i, "t": b["t"], "price": b["c"], "open": b["o"], "e21": e21[i], "up": up, "dn": dn,
                     "pb_long": up and low3 <= e21[i], "rally_short": dn and high3 >= e21[i],
                     "htf_up": htf_up, "htf_dn": htf_dn, "score_l": sum(sl), "score_s": sum(ss), "has_prem": prem is not None,
                     "hour": hour, "atr": atr[i],
                     "stop_l": min(x["l"] for x in m15[i - 4:i + 1]) - atr[i] * 0.3,
                     "stop_s": max(x["h"] for x in m15[i - 4:i + 1]) + atr[i] * 0.3,
                     "sw_l": sw_l - atr[i] * 0.3, "sw_h": sw_h + atr[i] * 0.3})
    return rows


def resolve(m15, i, side, entry, stop, rr=3.0):
    R = abs(entry - stop)
    res, hit1 = None, False
    for b in m15[i + 1:]:
        if b["t"] - m15[i]["t"] > 24 * 3600:
            break
        if side == "long":
            if b["l"] <= stop:
                return ("loss", -1.0, hit1)
            if b["h"] >= entry + R:
                hit1 = True
            if b["h"] >= entry + rr * R:
                return ("win", rr, True)
        else:
            if b["h"] >= stop:
                return ("loss", -1.0, hit1)
            if b["l"] <= entry - R:
                hit1 = True
            if b["l"] <= entry - rr * R:
                return ("win", rr, True)
    last = m15[min(len(m15) - 1, i + 96)]["c"]
    r = (last - entry) / R if side == "long" else (entry - last) / R
    return ("flat", r, hit1)


def run(m15, rows, name, need, session, pullback=True, stop_mode="base", costs=(0.25,)):
    trades, last = [], -1e18
    for s in rows:
        if not s["has_prem"]:
            continue
        if not (session[0] <= s["hour"] < session[1]):
            continue
        for side in ("long", "short"):
            if side == "long":
                setup = s["pb_long"] if pullback else s["up"]
                ok = setup and s["price"] > s["open"] and s["score_l"] >= need and s["htf_up"]
                stop = {"base": s["stop_l"], "swing": min(s["sw_l"], s["stop_l"])}.get(stop_mode) \
                    or s["price"] - float(stop_mode) * s["atr"]
                risk = s["price"] - stop
            else:
                setup = s["rally_short"] if pullback else s["dn"]
                ok = setup and s["price"] < s["open"] and s["score_s"] >= need and s["htf_dn"]
                stop = {"base": s["stop_s"], "swing": max(s["sw_h"], s["stop_s"])}.get(stop_mode) \
                    or s["price"] + float(stop_mode) * s["atr"]
                risk = stop - s["price"]
            if not (ok and 0 < risk <= s["atr"] * (3.0 if stop_mode == "base" else 8.0)):
                continue
            if s["t"] - last < 150 * 60:
                continue
            last = s["t"]
            res, r, hit1 = resolve(m15, s["i"], side, s["price"], stop)
            trades.append({"t": s["t"], "side": side, "res": res, "r": r, "hit1": hit1,
                           "riskpct": risk / s["price"] * 100})
    n = len(trades)
    weeks = (rows[-1]["t"] - next(s["t"] for s in rows if s["has_prem"])) / (7 * 86400)
    if not n:
        print(f"{name:<44} 0 señales"); return
    w = sum(t["res"] == "win" for t in trades); l = sum(t["res"] == "loss" for t in trades)
    exp = sum(t["r"] for t in trades) / n
    h1 = sum(t["hit1"] for t in trades) / n * 100
    streak = cur = 0
    for t in trades:
        cur = cur + 1 if t["r"] < 0 else 0; streak = max(streak, cur)
    rp = sorted(t["riskpct"] for t in trades)[n // 2]
    cs = " · ".join(f"costo {c:.2f}% {sum(t['r'] - c / t['riskpct'] for t in trades) / n:+.2f}R" for c in costs)
    print(f"{name:<40} {n:>4} señ ({n / weeks:.1f}/sem) · stop medio {rp:.2f}% · +1R {h1:.0f}% · gana 3R {w}/{w + l} · "
          f"sin costo {exp:+.2f}R · {cs} · peor racha {streak}")


def main():
    end = int(time.time()) // 900 * 900
    start = end - DAYS * 86400
    m15 = cb(900, start - 230 * 900, end)
    h1 = cb(3600, start - 260 * 3600, end)
    prem_h = hl_1h()
    print(f"Velas 15m: {len(m15)} · 1h: {len(h1)} · perp HL 1h: {len(prem_h)}")
    rows = build(m15, h1, prem_h)
    pr = [s for s in rows if s["has_prem"]]
    print(f"Periodo con premium: {datetime.fromtimestamp(pr[0]['t'], NY):%Y-%m-%d} a {datetime.fromtimestamp(pr[-1]['t'], NY):%Y-%m-%d}")
    print("Puntos de flujo sin OI: máximo 3 (el radar en vivo usa 4 con OI).")
    C = (0.05, 0.10, 0.25)
    run(m15, rows, "A) Actual 7-11 NY, stop actual", 3, (7, 11), costs=C)
    run(m15, rows, "D) 3 AM-4 PM, stop actual", 3, (3, 16), costs=C)
    run(m15, rows, "G) 3 AM-4 PM, stop 2 ATR", 3, (3, 16), stop_mode="2", costs=C)
    run(m15, rows, "H) 3 AM-4 PM, stop 3 ATR", 3, (3, 16), stop_mode="3", costs=C)
    run(m15, rows, "I) 3 AM-4 PM, stop bajo el swing de 1H", 3, (3, 16), stop_mode="swing", costs=C)
    run(m15, rows, "J) 7-11 NY, stop 3 ATR", 3, (7, 11), stop_mode="3", costs=C)


if __name__ == "__main__":
    main()
