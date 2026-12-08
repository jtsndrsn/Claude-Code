"""Daily gamma exposure (GEX) levels for the Nasdaq-100, mapped to MNQ/NQ prices.

GEX per contract = gamma x open interest x 100 x spot^2 x 1%   (dollars of delta change per 1% move)
Convention (the usual public one, not known data): dealers are LONG calls and SHORT puts, so call GEX
counts positive and put GEX negative.

Levels
  call wall   strike with the largest positive net GEX (calls)      -> resistance / magnet
  put wall    strike with the largest negative net GEX (puts)       -> support
  gamma flip  underlying price where total GEX crosses zero, found by re-pricing every option's
              gamma (Black-Scholes, its own implied vol) on a grid of hypothetical prices
  regime      total GEX at the current price: positive = dealers dampen moves (mean reversion),
              negative = dealers chase moves (trends / breakouts)

Option levels are converted to NQ prices with the ratio NQ / underlying at the time of the run.

Usage
  python gex.py --from-json chain.json --spot 600.12 --nq 26850 [--log gex_log.csv]
  python gex.py --webull --underlying QQQ [--days 21 --band 0.06] [--log /var/data/gex_log.csv]
     (Webull market-data access: WB_KEY / WB_SECRET env vars, optional WB_HOST and WB_FUTURES=MNQZ6
      for the NQ conversion; check access first with wb_check.py)
chain.json: list of {"symbol", "type": "CALL"|"PUT", "strike", "expiry": "YYYY-MM-DD",
                     "open_interest", "iv" (decimal), "gamma" (optional)}
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
RATE = 0.04            # risk-free rate used for re-pricing gamma (small effect on gamma)


def bs_gamma(spot: float, strike: float, years: float, iv: float, rate: float = RATE) -> float:
    if spot <= 0 or strike <= 0 or iv <= 0:
        return 0.0
    years = max(years, 1.0 / (365 * 24))          # expiring today: floor at one hour
    sd = iv * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / sd
    return math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (spot * sd)


def _years(expiry: str, today: date) -> float:
    # options stop trading at 15:00 CT; count the rest of today as a fraction of a day
    days = (date.fromisoformat(expiry) - today).days
    return (days + 0.25) / 365.0


def _gex(o: dict, spot: float, gamma: float) -> float:
    sign = 1.0 if o["type"] == "CALL" else -1.0
    return sign * gamma * float(o["open_interest"]) * 100.0 * spot * spot * 0.01


def profile(options: list[dict], spot: float, today: date) -> dict:
    """GEX by strike at the current price (uses the quoted gamma when present)."""
    by_strike: dict[float, dict] = {}
    for o in options:
        if not o.get("open_interest"):
            continue
        g = o.get("gamma")
        if g in (None, "", 0) and o.get("iv"):
            g = bs_gamma(spot, float(o["strike"]), _years(o["expiry"], today), float(o["iv"]))
        if not g:
            continue
        k = float(o["strike"]); x = _gex(o, spot, float(g))
        s = by_strike.setdefault(k, {"call": 0.0, "put": 0.0, "call_oi": 0.0, "put_oi": 0.0})
        side = "call" if o["type"] == "CALL" else "put"
        s[side] += x
        s[side + "_oi"] += float(o["open_interest"])
    return by_strike


def total_gex_at(options: list[dict], price: float, today: date) -> float:
    t = 0.0
    for o in options:
        if o.get("open_interest") and o.get("iv"):
            g = bs_gamma(price, float(o["strike"]), _years(o["expiry"], today), float(o["iv"]))
            t += _gex(o, price, g)
    return t


def gamma_flip(options: list[dict], spot: float, today: date, span: float = 0.10, steps: int = 200) -> float | None:
    """Price closest to spot where total GEX changes sign (linear interpolation between grid points)."""
    lo, hi = spot * (1 - span), spot * (1 + span)
    grid = [lo + (hi - lo) * i / steps for i in range(steps + 1)]
    vals = [total_gex_at(options, p, today) for p in grid]
    best = None
    for (p0, v0), (p1, v1) in zip(zip(grid, vals), zip(grid[1:], vals[1:])):
        if v0 == 0 or (v0 < 0) != (v1 < 0):
            p = p0 if v0 == 0 else p0 + (p1 - p0) * (-v0) / (v1 - v0)
            if best is None or abs(p - spot) < abs(best - spot):
                best = p
    return best


def live_options(options: list[dict], today: date, now: datetime | None = None) -> list[dict]:
    """Drop expired contracts: expiry before `today`, or today's expiry once options stop trading (15:00 CT).
    After the close, today's expiring options have huge gamma at the money and would pin both walls to the
    closing price."""
    now = now or datetime.now(CT)
    after_close = now.date() > today or (now.date() == today and now.timetz().replace(tzinfo=None) >= datetime(2000, 1, 1, 15, 0).time())
    keep = []
    for o in options:
        e = date.fromisoformat(o["expiry"])
        if e > today or (e == today and not after_close):
            keep.append(o)
    return keep


def levels(options: list[dict], spot: float, nq: float | None = None, today: date | None = None,
           now: datetime | None = None) -> dict:
    today = today or datetime.now(CT).date()
    options = live_options(options, today, now)
    prof = profile(options, spot, today)
    if not prof:
        raise ValueError("no usable options (need open_interest and gamma or iv)")
    net = {k: v["call"] + v["put"] for k, v in prof.items()}
    call_wall = max(prof, key=lambda k: prof[k]["call"])
    put_wall = min(prof, key=lambda k: prof[k]["put"])
    total = sum(net.values())
    flip = gamma_flip(options, spot, today)
    ratio = (nq / spot) if nq else None
    conv = (lambda x: round(x * ratio * 4) / 4 if (ratio and x is not None) else None)
    return {
        "date": today.isoformat(), "time_ct": (now or datetime.now(CT)).astimezone(CT).strftime("%H:%M"), "spot": spot, "nq": nq, "ratio": round(ratio, 6) if ratio else None,
        "total_gex_bn": round(total / 1e9, 3), "regime": "positive" if total > 0 else "negative",
        "call_wall": call_wall, "put_wall": put_wall, "gamma_flip": round(flip, 2) if flip else None,
        "call_wall_nq": conv(call_wall), "put_wall_nq": conv(put_wall), "gamma_flip_nq": conv(flip),
        "contracts": sum(1 for o in options if o.get("open_interest")),
        "top_strikes": sorted(((k, round(v / 1e9, 3)) for k, v in net.items()), key=lambda kv: -abs(kv[1]))[:5],
        "strikes": {k: dict(v, net=net[k]) for k, v in sorted(prof.items())},
        "live": live_lines(options, spot, ratio, today),
    }


# ---------------------------------------------------------------------------- Webull fetch
def _quiet_sdk() -> None:
    """The Webull SDK logs every rate-limit retry as a full ERROR dump (with masked headers); keep it quiet."""
    import logging
    for name in ("webull", "webull.core", "webull.core.client", "webull.core.http"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


def _with_retry(call, tries: int = 8, first_wait: float = 5.0):
    """Webull answers HTTP 429 TOO_MANY_REQUESTS when requests come too fast: wait and retry (3, 6, 12, 24, 30 s...)."""
    wait = first_wait
    for i in range(tries):
        try:
            return call()
        except Exception as e:
            if "TOO_MANY_REQUESTS" not in str(e) and "429" not in str(e) or i == tries - 1:
                raise
            time.sleep(wait)
            wait = min(wait * 2, 60.0)


def fetch_webull_chain(underlying: str = "QQQ", days: int = 21, band: float = 0.06,
                       key: str | None = None, secret: str | None = None, host: str | None = None,
                       pause: float = 1.7) -> tuple[list[dict], float]:
    """Option chain (expiries within `days`, strikes within +/- band of spot) with OI, IV and gamma.
    Needs a Webull key with US stock/option market-data access (verify with wb_check.py)."""
    from webull.core.client import ApiClient
    from webull.data.data_client import DataClient
    _quiet_sdk()
    api = ApiClient(key or os.environ["WB_KEY"], secret or os.environ["WB_SECRET"], "us")
    if host or os.environ.get("WB_HOST"):
        api.add_endpoint("us", host or os.environ["WB_HOST"])
    dc = DataClient(api)
    snap = None
    for cat in (("US_ETF", "US_STOCK") if underlying in ("QQQ", "SPY", "IWM", "DIA") else ("US_STOCK", "US_ETF")):
        try:
            snap = _with_retry(lambda: dc.market_data.get_snapshot(underlying, cat).json())
            if snap:
                break
        except Exception:
            continue
    q = snap[0] if isinstance(snap, list) else snap
    spot = float(q["price"])
    try:                                   # before the open the last trade can be stale: prefer the quote mid
        bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
        if bid > 0 and ask > 0 and ask - bid < 0.01 * spot:
            spot = (bid + ask) / 2
    except (TypeError, ValueError):
        pass
    today = datetime.now(CT).date()
    contracts, last = [], None
    while True:
        # end_date is an UPPER bound on expiry (checked against Webull 2026-11-30)
        r = _with_retry(lambda: dc.instrument.get_option_contracts(
            underlying_symbols=underlying, end_date=(today + timedelta(days=days)).isoformat(),
            strike_price_gte=f"{spot*(1-band):.0f}", strike_price_lte=f"{spot*(1+band):.0f}",
            page_size=1000, last_instrument_id=last).json())
        page = r if isinstance(r, list) else r.get("data", [])
        contracts += [c for c in page if (date.fromisoformat(c["expiration_date"]) - today).days <= days]
        if len(page) < 1000:
            break
        last = page[-1]["instrument_id"]; time.sleep(pause)
    meta = {c["symbol"]: c for c in contracts}
    out = []
    syms = list(meta)
    for i in range(0, len(syms), 20):
        batch = ",".join(syms[i:i + 20])
        rows = _with_retry(lambda: dc.option_market_data.get_option_snapshot(batch, "US_OPTION").json())
        for s in (rows if isinstance(rows, list) else rows.get("data", [])):
            c = meta.get(s["symbol"])
            if not c:
                continue
            out.append({"symbol": s["symbol"], "type": c["option_type"], "strike": float(c["strike_price"]),
                        "expiry": c["expiration_date"], "open_interest": float(s.get("open_interest") or 0),
                        "iv": float(s.get("imp_vol") or 0) or None, "gamma": float(s.get("gamma") or 0) or None})
        time.sleep(pause)
    return out, spot


def fetch_webull_futures_price(symbol: str, key: str | None = None, secret: str | None = None,
                               host: str | None = None) -> float:
    from webull.core.client import ApiClient
    from webull.data.data_client import DataClient
    _quiet_sdk()
    api = ApiClient(key or os.environ["WB_KEY"], secret or os.environ["WB_SECRET"], "us")
    if host or os.environ.get("WB_HOST"):
        api.add_endpoint("us", host or os.environ["WB_HOST"])
    r = _with_retry(lambda: DataClient(api).futures_market_data.get_futures_snapshot(symbol, "US_FUTURES").json())
    return float((r[0] if isinstance(r, list) else r)["price"])


def run_webull(underlying: str = "QQQ", futures_symbol: str | None = None, days: int = 21, band: float = 0.06,
               key: str | None = None, secret: str | None = None, host: str | None = None) -> dict:
    """Fetch the chain (and the futures price for the NQ conversion) and return the levels."""
    chain, spot = fetch_webull_chain(underlying, days, band, key, secret, host)
    nq = fetch_webull_futures_price(futures_symbol, key, secret, host) if futures_symbol else None
    return levels(chain, spot, nq)


# ---------------------------------------------------------------------------- output
LOG_FIELDS = ["date", "time_ct", "underlying", "spot", "nq", "regime", "total_gex_bn", "call_wall", "put_wall",
              "gamma_flip", "call_wall_nq", "put_wall_nq", "gamma_flip_nq", "contracts"]


def append_log(path: str, res: dict, underlying: str) -> None:
    new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_FIELDS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(dict(res, underlying=underlying, time_ct=datetime.now(CT).strftime("%H:%M")))


def history_line(log_path: str, underlying: str = "QQQ", max_days: int = 260) -> str:
    """Past daily levels for the GEX Levels indicator: hist=YYYY-MM-DD:call/flip/put|... (NQ prices).
    One entry per day from the log: the last run at or before 08:30 CT (the pre-open levels), else that day's last run."""
    if not log_path or not os.path.exists(log_path):
        return "hist="
    days = {}
    with open(log_path, newline="") as fh:
        for r in csv.DictReader(fh):
            if (r.get("underlying") or "").upper() != underlying.upper() or not r.get("call_wall_nq"):
                continue
            pre = (r.get("time_ct") or "99:99") <= "08:30"
            old = days.get(r["date"])
            if old is None or pre or not old[0]:
                days[r["date"]] = (pre, r)
    q = lambda v: f"{round(float(v) * 4) / 4:.2f}".rstrip("0").rstrip(".") if v not in (None, "") else ""
    out = [f"{d}:{q(r['call_wall_nq'])}/{q(r.get('gamma_flip_nq'))}/{q(r['put_wall_nq'])}"
           for d, (_, r) in sorted(days.items())[-max_days:]]
    return "hist=" + "|".join(out)


def live_lines(options: list[dict], spot: float, ratio: float | None, today: date, band: float = 0.04) -> str:
    """Data for the GEX Levels indicator's live heatmap: the script re-prices every strike's gamma from the live
    futures price (Black-Scholes with each option's 07:00 implied vol), so GEX, walls and flip move with price.
    Open interest is fixed for the day, so this is all it needs. Expiries are grouped into 4 buckets
    (today, 1-2 days, 3-7 days, 8+ days); each bucket's days = open-interest-weighted average.
      lvb=<ratio NQ/QQQ>|<days b0>|<days b1>|<days b2>|<days b3>
      lv=<QQQ strike>:<calls>/<puts>/<iv %>~... (4 buckets per strike)|..."""
    def bucket(d: int) -> int:
        return 0 if d <= 0 else 1 if d <= 2 else 2 if d <= 7 else 3
    cells: dict[float, list] = {}
    bw = [[0.0, 0.0] for _ in range(4)]                 # per bucket: sum(oi * days), sum(oi)
    for o in options:
        oi, iv = float(o.get("open_interest") or 0), float(o.get("iv") or 0)
        k = float(o["strike"])
        if oi <= 0 or iv <= 0 or abs(k / spot - 1) > band:
            continue
        d = (date.fromisoformat(o["expiry"]) - today).days
        b = bucket(d)
        c = cells.setdefault(k, [[0.0, 0.0, 0.0, 0.0] for _ in range(4)])[b]   # calls, puts, sum(iv*oi), sum(oi)
        c[0 if o["type"] == "CALL" else 1] += oi
        c[2] += iv * oi; c[3] += oi
        bw[b][0] += d * oi; bw[b][1] += oi
    if not cells:
        return ""
    days = [f"{w[0] / w[1]:.2f}".rstrip("0").rstrip(".") if w[1] else "-1" for w in bw]
    head = f"lvb={ratio or 1:.6f}|" + "|".join(days)
    fmt = lambda x: f"{x:.2f}".rstrip("0").rstrip(".")
    rows = []
    for k in sorted(cells):
        parts = [f"{c[0]:.0f}/{c[1]:.0f}/{(c[2] / c[3] * 100) if c[3] else 0:.1f}" if c[3] else "0/0/0" for c in cells[k]]
        rows.append(f"{fmt(k)}:" + "~".join(parts))
    return head + "\nlv=" + "|".join(rows)


def save_profile(directory: str, res: dict, underlying: str) -> str:
    """Save the day's full per-strike profile (levels + every strike's call/put GEX and OI) as JSON.
    One file per day and ticker: <directory>/<date>_<TICKER>.json (a re-run the same day overwrites it)."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{res['date']}_{underlying.upper()}.json")
    doc = {k: v for k, v in res.items() if k not in ("strikes", "text")}
    doc.update(underlying=underlying.upper(), saved_ct=datetime.now(CT).strftime("%Y-%m-%d %H:%M"),
               units={"gex": "$ per 1% move, dealers long calls / short puts", "oi": "contracts"},
               strikes=[{"strike": k, "call_gex": round(v["call"]), "put_gex": round(v["put"]), "net_gex": round(v["net"]),
                         "call_oi": round(v.get("call_oi", 0)), "put_oi": round(v.get("put_oi", 0)),
                         **({"strike_nq": round(k * res["ratio"] * 4) / 4} if res.get("ratio") else {})}
                        for k, v in sorted(res.get("strikes", {}).items())])
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=1)
    return path


def paste_line(res: dict, use_nq: bool = True) -> str:
    """One line for the 'GEX Levels' TradingView indicator's paste box (NQ prices when available)."""
    conv = use_nq and res.get("ratio")
    px = (lambda x: round(x * res["ratio"] * 4) / 4) if conv else (lambda x: x)
    fmt = lambda x: f"{px(x):.2f}".rstrip("0").rstrip(".")
    parts = [f"date={res['date']}"] + ([f"time={res['time_ct']}"] if res.get("time_ct") else []) + [f"call={fmt(res['call_wall'])}"]
    if res.get("gamma_flip"):
        parts.append(f"flip={fmt(res['gamma_flip'])}")
    parts.append(f"put={fmt(res['put_wall'])}")
    walls = {res["call_wall"], res["put_wall"]}
    extra = [k for k, _ in res.get("top_strikes", []) if k not in walls][:4]
    if extra:
        parts.append("extra=" + "|".join(fmt(k) for k in extra))
    return ", ".join(parts)


def heat_line(res: dict, mode: str = "gex", use_nq: bool = True, band: float = 0.05, max_strikes: int = 60) -> str:
    """Strike-by-strike values for the GEX Levels indicator's heatmap (paste after the levels line).
    mode "gex": net GEX per strike in $ millions per 1% move (gex=price:value|...)
    mode "oi":  call and put open interest per strike (oi=price:calls/puts|...)
    Strikes within +/- band of spot; if more than max_strikes, the largest ones are kept."""
    conv = use_nq and res.get("ratio")
    px = (lambda x: round(x * res["ratio"] * 4) / 4) if conv else (lambda x: x)
    fmt = lambda x: f"{px(x):.2f}".rstrip("0").rstrip(".")
    rows = [(k, v) for k, v in res.get("strikes", {}).items() if abs(k / res["spot"] - 1) <= band]
    if mode == "oi":
        rows = sorted(rows, key=lambda kv: -(kv[1]["call_oi"] + kv[1]["put_oi"]))[:max_strikes]
        body = "|".join(f"{fmt(k)}:{v['call_oi']:.0f}/{v['put_oi']:.0f}" for k, v in sorted(rows))
        return "oi=" + body
    rows = sorted(rows, key=lambda kv: -abs(kv[1]["net"]))[:max_strikes]
    body = "|".join(f"{fmt(k)}:{v['net'] / 1e6:+.0f}" for k, v in sorted(rows))
    return "gex=" + body


def pine_text(res: dict, max_strikes: int = 40) -> str:
    """The full data block for the GEX Levels indicator (levels line + net GEX heatmap + OI heatmap), NQ prices."""
    lines = [paste_line(res), heat_line(res, max_strikes=max_strikes), heat_line(res, "oi", max_strikes=max_strikes)]
    if res.get("live"):
        lines.append(res["live"])
    return "\n".join(lines)


def pine_from_profile(doc: dict) -> str:
    """Rebuild pine_text from a saved per-strike profile JSON (save_profile), e.g. after a bridge restart."""
    res = dict(doc)
    res["strikes"] = {float(s["strike"]): {"call": s["call_gex"], "put": s["put_gex"], "net": s["net_gex"],
                                          "call_oi": s["call_oi"], "put_oi": s["put_oi"]} for s in doc.get("strikes", [])}
    return pine_text(res)


def summary(res: dict, underlying: str = "QQQ") -> str:
    nq = lambda k: f" (NQ {res[k + '_nq']:,.2f})" if res.get(k + "_nq") else ""
    flip = f"{res['gamma_flip']:,.2f}{nq('gamma_flip')}" if res.get("gamma_flip") else "none within +/-10%"
    return (f"GEX {res['date']} {underlying} {res['spot']:,.2f}: {res['regime']} gamma ({res['total_gex_bn']:+.2f} bn $/1%)\n"
            f"  call wall {res['call_wall']:,.2f}{nq('call_wall')} | put wall {res['put_wall']:,.2f}{nq('put_wall')} | "
            f"gamma flip {flip}\n"
            f"  paste into the GEX Levels indicator: {paste_line(res)}\n"
            f"  heatmap (add after it, same box): {heat_line(res, max_strikes=40)}, {heat_line(res, 'oi', max_strikes=40)}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-json"); ap.add_argument("--webull", action="store_true")
    ap.add_argument("--underlying", default="QQQ"); ap.add_argument("--spot", type=float)
    ap.add_argument("--nq", type=float, help="current NQ/MNQ price, to convert levels")
    ap.add_argument("--days", type=int, default=21); ap.add_argument("--band", type=float, default=0.06)
    ap.add_argument("--date", help="valuation date YYYY-MM-DD (default today CT)")
    ap.add_argument("--log", help="append the result to this CSV")
    a = ap.parse_args(argv)
    if a.webull:
        chain, spot = fetch_webull_chain(a.underlying, a.days, a.band)
        if a.nq is None and os.environ.get("WB_FUTURES"):
            a.nq = fetch_webull_futures_price(os.environ["WB_FUTURES"])
    elif a.from_json:
        chain, spot = json.load(open(a.from_json)), a.spot
        if spot is None:
            ap.error("--spot is required with --from-json")
    else:
        ap.error("use --from-json or --webull")
    today = date.fromisoformat(a.date) if a.date else None
    as_of = datetime.combine(today, datetime.min.time().replace(hour=7), CT) if today else None   # --date = that morning
    res = levels(chain, spot, a.nq, today, as_of)
    print(summary(res, a.underlying))
    print("  biggest strikes (net bn $/1%):", ", ".join(f"{k:g}: {v:+.2f}" for k, v in res["top_strikes"]))
    if a.log:
        append_log(a.log, res, a.underlying)
    return res


if __name__ == "__main__":
    main()
