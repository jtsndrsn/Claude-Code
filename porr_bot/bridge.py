"""TradingView -> Webull bridge.

TradingView runs the PORR strategy (it has the market data) and sends an alert whenever it wants an
order placed, moved or cancelled. This server receives those alerts (webhook) and mirrors them on
Webull. Webull is the source of truth for fills: when an entry fills, the bridge itself places the
TP (limit) and SL (stop) from the ACTUAL fill price, cancels the other entry, and logs the trade.

Alert messages (JSON, sent by strategies/porr.pine with "Webhook bridge" enabled):
  {"pass": "...", "id": "...", "action": "place",  "tag": "Long", "side": "BUY", "type": "LIMIT"|"STOP",
   "price": 26840.25, "qty": 10, "tp": 500, "sl": 100, "be_trig": 100, "be_off": 50, "use_be": true}
  {"pass": "...", "id": "...", "action": "cancel", "tag": "Long"}
  {"pass": "...", "id": "...", "action": "breakeven", "tag": "Long"}
  {"pass": "...", "id": "...", "action": "flatten"}

Safety rules (independent of TradingView):
  * wrong/missing passphrase -> ignored; duplicate alert id -> ignored
  * never more than one position; a second entry fill is closed immediately
  * quantity capped by max_contracts_cap
  * at the trade-window end (default 11:00 CT) everything is cancelled and flattened, alert or not

Run:  python bridge.py --config config.toml        (env BRIDGE_PASSPHRASE + Webull keys, see README)
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import logging
import os
import threading
import time as _time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from engine import Fill

log = logging.getLogger("porr.bridge")
ENTRY_TAGS = ("Long", "Short", "Flip Long", "Flip Short", "BO Long", "BO Short")


@dataclass
class Pos:
    tag: str
    dir: int
    qty: int
    entry: float
    tp_id: str | None
    sl_id: str | None
    sl_price: float
    intent: dict
    entry_ts: datetime
    be_done: bool = False


class Bridge:
    def __init__(self, broker, passphrase: str, tick: float = 0.25, max_qty: int = 1,
                 trade_log: str = "trades.csv", tz: str = "America/Chicago", trade_end: time = time(11, 0),
                 state_path: str | None = None, notify=None):
        self.broker, self.passphrase, self.tick, self.max_qty = broker, passphrase, tick, max_qty
        self.trade_log, self.tz, self.trade_end = trade_log, ZoneInfo(tz), trade_end
        self.state_path = state_path
        self.notify = notify or (lambda subject, body: log.warning("NOTIFY %s: %s", subject, body))
        self.lock = threading.RLock()
        self.working: dict[str, tuple[str, dict]] = {}       # tag -> (order_id, intent)
        self.pos: Pos | None = None
        self.seen: set[str] = set()
        self.eod_done_for = None
        self.last_alert: datetime | None = None
        self.heartbeat_for = None
        self.silence_warned_for = None
        self.events: deque = deque(maxlen=300)              # (time, text) for the status page
        self.mode = "Webull paper"
        self.symbol = ""
        self.gex_job = None                                 # optional callable -> levels dict (gex.py), run once each morning
        self.gex_for = None
        self.gex_last: dict | None = None
        self.gex_log: str | None = None
        self.gex_dir: str | None = None                      # per-strike JSON files, one per day and ticker
        # VIX-drop days, gamma-flip rule decided here (v3.8): the script sends its breakout orders with the matching
        # fade order attached ("alt"); below today's flip the breakouts are placed, above it the fades.
        self.day_mode: dict = {}                             # {"date": "YYYY-MM-DD", "mode": "bo"|"fade", "why": str}
        self.tag_map: dict[str, str] = {}                    # script tag (BO Long) -> placed tag (Short) in fade mode
        self.pending: dict[str, dict] = {}                   # fade-mode orders that arrived while in a position
        self.price_fn = None                                 # callable -> current futures price (bridge-side breakeven)
        self.be_poll_s = 5.0
        self._last_px_check = None
        self._best = None
        # daily safety flatten (default 14:50 CT, weekdays): cancel every open order on the symbol and close
        # whatever position Webull shows, tracked by the bridge or not (e.g. a manual or leftover position)
        self.flat_time = time(14, 50)
        self.flat_done_for = None
        self._flat_step = None                               # (next step, at) while the flatten runs

    def _ev(self, text: str) -> None:
        self.events.append((self.now(), text))

    # ------------------------------------------------------------------ state on disk (restart recovery)
    def save(self) -> None:
        if not self.state_path:
            return
        p = self.pos
        st = {"working": {t: [oid, it] for t, (oid, it) in self.working.items()},
              "pos": None if p is None else {"tag": p.tag, "dir": p.dir, "qty": p.qty, "entry": p.entry, "tp_id": p.tp_id,
                                             "sl_id": p.sl_id, "sl_price": p.sl_price, "intent": p.intent,
                                             "entry_ts": p.entry_ts.isoformat(), "be_done": p.be_done},
              "eod_done_for": self.eod_done_for.isoformat() if self.eod_done_for else None,
              "day_mode": self.day_mode, "tag_map": self.tag_map, "pending": self.pending,
              "gex_last": {k: v for k, v in (self.gex_last or {}).items() if k != "strikes"} or None}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(st, fh)
        os.replace(tmp, self.state_path)

    def restore(self) -> None:
        """Load the saved state after a restart and reconcile it with Webull."""
        if not self.state_path or not os.path.exists(self.state_path):
            self._check_untracked_position(); return
        with open(self.state_path) as fh:
            st = json.load(fh)
        for tag, (oid, it) in st.get("working", {}).items():
            self.working[tag] = (oid, it); self.broker.adopt(oid, tag, it["side"], it["qty"])
        today = self.now().date().isoformat()
        if (st.get("day_mode") or {}).get("date") == today:
            self.day_mode = st["day_mode"]; self.tag_map = st.get("tag_map", {}); self.pending = st.get("pending", {})
        if (st.get("gex_last") or {}).get("date") == today:
            self.gex_last = st["gex_last"]
        if st.get("eod_done_for"):
            self.eod_done_for = datetime.fromisoformat(st["eod_done_for"]).date() if "T" in st["eod_done_for"] else \
                datetime.strptime(st["eod_done_for"], "%Y-%m-%d").date()
        q = st.get("pos")
        if q:
            self.pos = Pos(q["tag"], q["dir"], q["qty"], q["entry"], q["tp_id"], q["sl_id"], q["sl_price"], q["intent"],
                           datetime.fromisoformat(q["entry_ts"]), q["be_done"])
            exit_side = "SELL" if q["dir"] > 0 else "BUY"
            for oid, tg in ((q["tp_id"], "TP"), (q["sl_id"], "SL")):
                if oid: self.broker.adopt(oid, tg, exit_side, q["qty"])
            # make sure the stop is still working on Webull; if not (and we still hold the position) re-place it
            try:
                open_ids = self.broker.open_order_ids()
                net = self.broker.net_position()
                if q["sl_id"] not in open_ids and (net is None or abs(net) > 0):
                    for _ in range(3):                       # let a missed exit fill show up first
                        for f in self.broker.poll_fills(): self.on_fill(f)
                    if self.pos is not None and self.pos.sl_id not in self.broker.open_order_ids():
                        p = self.pos
                        p.sl_id = self.broker.place_stop("SL", exit_side, p.qty, p.sl_price)
                        self.notify("PORR bridge: stop re-placed after restart",
                                    f"{p.tag} {p.qty} @ {p.entry}: stop was missing on Webull, re-placed at {p.sl_price}.")
            except Exception as e:
                self.notify("PORR bridge: CHECK POSITION", f"Restart recovery could not verify orders on Webull: {e}")
        log.warning("state restored: position=%s working=%s", self.pos and self.pos.tag, list(self.working))
        self.save()

    def _check_untracked_position(self) -> None:
        try:
            net = self.broker.net_position()
            if net:
                self.notify("PORR bridge: UNTRACKED POSITION",
                            f"Webull shows {net} contracts but the bridge has no saved state. Check the account now.")
        except Exception:
            log.exception("could not read positions")

    # ------------------------------------------------------------------ helpers
    def _r(self, px: float) -> float:
        return round(round(px / self.tick) * self.tick, 10)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    # ------------------------------------------------------------------ alerts
    def handle(self, msg: dict) -> str:
        if not self.passphrase or msg.get("pass") != self.passphrase:
            log.warning("rejected alert (bad passphrase)")
            self._ev("Rejected an alert: wrong passphrase")
            return "forbidden"
        mid = str(msg.get("id", ""))
        with self.lock:
            if mid and mid in self.seen:
                return "duplicate"
            if mid:
                self.seen.add(mid)
                if len(self.seen) > 5000: self.seen = set(list(self.seen)[-2000:])
            act = msg.get("action")
            self.last_alert = self.now()
            log.info("alert %s", {k: v for k, v in msg.items() if k != "pass"})
            res = ("unknown action" if act not in ("place", "cancel", "breakeven", "flatten") else
                   self._place(msg) if act == "place" else self._cancel(msg.get("tag")) if act == "cancel" else
                   self._breakeven(msg.get("tag")) if act == "breakeven" else self._flatten_all("EOD"))
            self.save()
            if act == "place":
                self._ev(f"Alert: place {msg.get('tag')} {msg.get('side')} {msg.get('type')} @ {msg.get('price')} -> {res}")
            elif act in ("cancel", "breakeven"):
                self._ev(f"Alert: {act} {msg.get('tag')} -> {res}")
            else:
                self._ev(f"Alert: {act} -> {res}")
            return res

    def _decide_day(self, m: dict) -> str:
        """VIX-drop day: breakouts below today's gamma flip, fades above it. No flip for today -> breakouts."""
        today = self.now().date().isoformat()
        if self.day_mode.get("date") == today:
            return self.day_mode["mode"]
        g = self.gex_last if self.gex_last and self.gex_last.get("date") == today else None
        flip = (g or {}).get("gamma_flip_nq")
        try:
            spot = float(m.get("spot"))
        except (TypeError, ValueError):
            spot = None
        if flip and spot is not None:
            mode = "bo" if spot < flip else "fade"
            why = f"price {spot:,.2f} {'below' if mode == 'bo' else 'at/above'} gamma flip {flip:,.2f}"
        else:
            mode, why = "bo", "no gamma flip for today (GEX job off or failed)"
        self.day_mode = {"date": today, "mode": mode, "why": why}
        self.tag_map, self.pending = {}, {}
        msg = f"VIX-drop day: {why} -> {'BREAKOUTS' if mode == 'bo' else 'FADES instead of breakouts'}"
        self._ev(msg); log.info(msg)
        return mode

    def _place(self, m: dict) -> str:
        tag = m.get("tag")
        if tag not in ENTRY_TAGS: return "bad tag"
        alt = m.get("alt")
        if isinstance(alt, dict) and m.get("vix_day") and self._decide_day(m) == "fade":
            if not alt.get("allowed", True):
                self._cancel(tag)
                return f"skipped: {alt.get('tag')} not allowed today (fade mode)"
            self.tag_map[tag] = alt["tag"]
            m = {**m, **{k: v for k, v in alt.items() if k != "allowed"}, "mapped_from": tag, "bridge_be": True}
            m.pop("alt", None)
            tag = m["tag"]
            if self.pos is not None:
                self.pending[tag] = m
                return f"pending: {tag} (in a position)"
        if self.pos is not None: return "ignored: in a position"
        if self.now().time() >= self.trade_end: return "ignored: after trade window"
        qty = max(1, min(int(m.get("qty", 1)), self.max_qty))
        side, otype, px = m["side"], m["type"], self._r(float(m["price"]))
        old = self.working.get(tag)
        if old and old[1].get("price") == px and old[1].get("type") == otype:
            return "unchanged"
        if old:
            self.broker.cancel(old[0])
        oid = (self.broker.place_limit(tag, side, qty, px) if otype == "LIMIT"
               else self.broker.place_stop(tag, side, qty, px))
        self.working[tag] = (oid, {**m, "price": px, "qty": qty})
        return "placed"

    def _cancel(self, tag) -> str:
        tag = self.tag_map.get(tag, tag)
        self.pending.pop(tag, None)
        old = self.working.pop(tag, None)
        if old:
            self.broker.cancel(old[0]); return "cancelled"
        return "nothing to cancel"

    def _breakeven(self, tag) -> str:
        p = self.pos
        if p is None or p.be_done or (tag and tag != p.tag) or not p.intent.get("use_be", True):
            return "ignored"
        new_stop = self._r(p.entry + p.dir * float(p.intent.get("be_off", 0)) * self.tick)
        if (p.sl_price - new_stop) * p.dir >= 0:            # never loosen the stop
            return "ignored: stop already tighter"
        self.broker.replace_stop(p.sl_id, new_stop)
        p.sl_price, p.be_done = new_stop, True
        log.info("breakeven: stop moved to %s", new_stop)
        self._ev(f"Breakeven: stop moved to {new_stop}")
        return "moved"

    def _flatten_all(self, why: str) -> str:
        for tag in list(self.working):
            self._cancel(tag)
        if self.pos is not None:
            p = self.pos
            for oid in (p.tp_id, p.sl_id):
                if oid: self.broker.cancel(oid)
            p.tp_id = p.sl_id = None
            self.broker.place_market("EOD", "SELL" if p.dir > 0 else "BUY", p.qty)
            log.warning("flatten (%s)", why)
            self._ev(f"Flatten ({why}): closing {p.tag} at market")
        return "flattened"

    # ------------------------------------------------------------------ fills (Webull = truth)
    def on_fill(self, f: Fill) -> None:
        with self.lock:
            if f.tag in ENTRY_TAGS:
                self._on_entry(f)
            elif f.tag in ("TP", "SL", "EOD") and self.pos is not None:
                self._on_exit(f)
            self.save()

    def _on_entry(self, f: Fill) -> None:
        w = self.working.pop(f.tag, None)
        intent = w[1] if w else {}
        if self.pos is not None:
            log.error("second entry %s filled while in a position: closing it", f.tag)
            self.broker.place_market("EXTRA", "SELL" if f.side == "BUY" else "BUY", f.qty)
            return
        for tag in list(self.working):                     # manual OCA
            self._cancel(tag)
        d = 1 if f.side == "BUY" else -1
        tp, sl = float(intent.get("tp", 100)), float(intent.get("sl", 100))
        exit_side = "SELL" if d > 0 else "BUY"
        sl_px = self._r(f.price - d * sl * self.tick)
        tp_id = self.broker.place_limit("TP", exit_side, f.qty, self._r(f.price + d * tp * self.tick))
        sl_id = self.broker.place_stop("SL", exit_side, f.qty, sl_px)
        self.pos = Pos(f.tag, d, f.qty, f.price, tp_id, sl_id, sl_px, intent, f.ts or self.now())
        log.info("filled %s %s @ %s -> TP %s / SL %s ticks", f.tag, f.qty, f.price, tp, sl)
        self._ev(f"FILLED {f.tag} {f.qty} @ {f.price}: TP {self._r(f.price + d * tp * self.tick)}, SL {sl_px}")

    def _on_exit(self, f: Fill) -> None:
        p = self.pos
        for oid in (p.tp_id, p.sl_id):
            if oid and oid != f.order_id: self.broker.cancel(oid)
        ticks = (f.price - p.entry) * p.dir / self.tick
        kind = "SL" if f.tag == "SL" else f.tag
        log.info("exit %s %s @ %s (%+.0f ticks)", p.tag, kind, f.price, ticks)
        self._ev(f"EXIT {p.tag} {kind} @ {f.price} ({ticks:+.0f} ticks)")
        if self.trade_log:
            new = not os.path.exists(self.trade_log)
            with open(self.trade_log, "a", newline="") as fh:
                w = csv.writer(fh)
                if new: w.writerow(["entry_time", "exit_time", "tag", "dir", "qty", "entry", "exit", "exit_type", "pnl_ticks"])
                w.writerow([p.entry_ts, f.ts or self.now(), p.tag, p.dir, p.qty, p.entry, f.price, kind, round(ticks, 2)])
        self.pos = None
        self._best = None
        if kind != "EOD":                                   # fade mode: arm the other side the script sent meanwhile
            for t, m in list(self.pending.items()):
                if t == p.tag:
                    continue
                self.pending.pop(t, None)
                res = self._place(m)
                self._ev(f"Re-armed {t} after exit -> {res}")
            self.pending.clear()

    # ------------------------------------------------------------------ housekeeping loop
    def _bridge_breakeven(self, now) -> None:
        """Fade-mode positions: the script's breakeven alerts follow its breakout position, so the bridge moves
        the stop itself once price has run be_trig ticks in favor (checked every be_poll_s seconds)."""
        p = self.pos
        if p is None or p.be_done or not p.intent.get("bridge_be") or not p.intent.get("use_be", True) or not self.price_fn:
            return
        if self._last_px_check and (now - self._last_px_check).total_seconds() < self.be_poll_s:
            return
        self._last_px_check = now
        try:
            px = float(self.price_fn())
        except Exception:
            return
        self._best = px if self._best is None else (max(self._best, px) if p.dir > 0 else min(self._best, px))
        if (self._best - p.entry) * p.dir >= float(p.intent.get("be_trig", 0)) * self.tick:
            with self.lock:
                if self.pos is p and not p.be_done:
                    self._breakeven(p.tag); self.save()

    def tick_loop_once(self) -> None:
        for f in self.broker.poll_fills():
            self.on_fill(f)
        now = self.now()
        self._bridge_breakeven(now)
        with self.lock:
            if now.time() >= self.trade_end and self.eod_done_for != now.date() and now.weekday() < 5:
                self._flatten_all("trade window end")
                self.eod_done_for = now.date()
                self.save()
        self._safety_flatten(now)
        # morning checks (weekdays): GEX levels from 07:00 (Webull allows ~35 requests/min, about 2 min per ticker),
        # "I'm up" at 08:20, a warning if no alerts by 08:40
        if now.weekday() < 5:
            if self.gex_job and self.gex_for != now.date() and time(7, 0) <= now.time() < self.trade_end:
                self.gex_for = now.date()
                threading.Thread(target=self._run_gex, daemon=True).start()
            if now.time() >= time(8, 20) and self.heartbeat_for != now.date() and now.time() < self.trade_end:
                self.heartbeat_for = now.date()
                g = self.gex_last if self.gex_last and self.gex_last.get("date") == now.date().isoformat() else None
                self.notify("PORR bridge: up and waiting", f"{now:%Y-%m-%d %H:%M} CT - connected, "
                            f"position: {self.pos.tag if self.pos else 'none'}, working orders: {list(self.working) or 'none'}."
                            + (f"\n\n{g['text']}" if g and g.get("text") else ""))
            start = now.replace(hour=8, minute=0, second=0, microsecond=0)
            if now.time() >= time(8, 40) and now.time() < self.trade_end and self.silence_warned_for != now.date() \
                    and (self.last_alert is None or self.last_alert < start):
                self.silence_warned_for = now.date()
                self.notify("PORR bridge: NO ALERTS from TradingView",
                            "No TradingView alert has arrived since 08:00 CT. Check that the TradingView alert is active "
                            "and the chart is open/connected. The bridge will still flatten at the window end.")


    def _safety_flatten(self, now) -> None:
        """Three steps a few seconds apart, so a closing order's fill shows on Webull before the next read:
        1) cancel all open orders + close the tracked position, 2) close any remaining (untracked) position,
        3) check Webull is flat and email the result."""
        if self._flat_step is None:
            if now.weekday() >= 5 or self.flat_done_for == now.date() or not (self.flat_time <= now.time() < time(16, 0)):
                return
            self.flat_done_for = now.date()
            with self.lock:
                self._flatten_all("daily safety flatten")
                try:
                    for oid in self.broker.open_order_ids():
                        self.broker.cancel(oid)
                except Exception as e:
                    log.exception("safety flatten: open orders")
                    self._ev(f"Safety flatten: could not list open orders ({e})")
                self.save()
            self._flat_step = (2, now + timedelta(seconds=20))
            return
        step, at = self._flat_step
        if now < at:
            return
        try:
            net = self.broker.net_position()
        except Exception as e:
            net, err = None, e
        else:
            err = None
        if step == 2:
            if net:
                side = "SELL" if net > 0 else "BUY"
                self.broker.place_market("FLAT", side, abs(int(net)))
                self._ev(f"Safety flatten: Webull showed {net:+g} contracts, {side} {abs(int(net))} at market")
                self._flat_step = (3, now + timedelta(seconds=20))
                self._flat_closed = net
            else:
                self._flat_step = None
                self._ev("Safety flatten: account flat" if net is not None else f"Safety flatten: position unknown ({err})")
                if net is None:
                    self.notify("PORR bridge: CHECK POSITION", f"Daily safety flatten could not read the Webull position ({err}). "
                                "Check the account and flatten by hand if needed.")
            return
        self._flat_step = None
        if net == 0:
            self._ev("Safety flatten: account flat")
            self.notify("PORR bridge: safety flatten closed a position",
                        f"{now:%Y-%m-%d %H:%M} CT - Webull had {self._flat_closed:+g} contracts the bridge was not managing; "
                        "closed at market. The account is now flat.")
        else:
            self.notify("PORR bridge: CHECK POSITION", f"{now:%Y-%m-%d %H:%M} CT - the safety flatten sent a market order but "
                        f"Webull still shows {net if net is not None else 'an unknown number of'} contracts. Flatten by hand now.")


def _run_gex_impl(b: "Bridge") -> None:
    """Runs the GEX job (one result, or a list: first = the NQ/QQQ one shown in the email and status page)."""
    try:
        import gex
        out = b.gex_job()
        results = out if isinstance(out, list) else [out]
        texts = []
        for i, res in enumerate(results):
            und = res.get("underlying", "QQQ")
            if res.get("error"):
                texts.append(f"GEX {und}: failed - {res['error'][:120]}")
                continue
            res["text"] = gex.summary(res, und)
            if und == "QQQ" and res.get("ratio"):
                res["pine"] = gex.pine_text(res)            # served at /levels for the daily chart update
            if b.gex_log:
                gex.append_log(b.gex_log, res, und)
            if b.gex_dir:
                gex.save_profile(b.gex_dir, res, und)
            texts.append(res["text"])
        main = next((r for r in results if not r.get("error")), None)
        if main:
            main["text"] = "\n".join(texts)
            b.gex_last = main
        for t in texts:
            b._ev(t.split("\n")[0])
            log.info(t)
    except Exception as e:                                   # never let the GEX job disturb trading
        log.exception("GEX job failed")
        b._ev(f"GEX levels failed: {str(e)[:160]}")


Bridge._run_gex = _run_gex_impl


def status_html(b: Bridge, tick_value: float = 0.5, comm_per_side: float = 0.74) -> str:
    """Read-only status page: position, working orders, today's trades and P&L, recent events."""
    from report import load_trades, summarize
    e = html.escape
    now = b.now()
    money = lambda v: f'<span class="{"pos" if v >= 0 else "neg"}">{"+" if v >= 0 else "-"}${abs(v):,.2f}</span>'
    with b.lock:
        p = b.pos
        working = [(t, it) for t, (_, it) in b.working.items()]
        events = [ev for ev in b.events if ev[0].date() == now.date()]
    if p is None:
        pos = "<p class='muted'>Flat (no position)</p>"
    else:
        tp = b._r(p.entry + p.dir * float(p.intent.get("tp", 0)) * b.tick)
        pos = (f"<table><tr><th>Trade</th><th>Side</th><th>Qty</th><th>Entry</th><th>Target</th><th>Stop</th></tr>"
               f"<tr><td>{e(p.tag)}</td><td>{'Long' if p.dir > 0 else 'Short'}</td><td>{p.qty}</td><td>{p.entry}</td>"
               f"<td>{tp}</td><td>{p.sl_price}{' (breakeven)' if p.be_done else ''}</td></tr></table>"
               f"<p class='muted'>Entered {p.entry_ts:%H:%M:%S}</p>")
    if working:
        rows = "".join(f"<tr><td>{e(str(t))}</td><td>{e(str(it.get('side')))}</td><td>{e(str(it.get('type')))}</td>"
                       f"<td>{e(str(it.get('price')))}</td><td>{e(str(it.get('qty')))}</td></tr>" for t, it in working)
        orders = f"<table><tr><th>Order</th><th>Side</th><th>Type</th><th>Price</th><th>Qty</th></tr>{rows}</table>"
    else:
        orders = "<p class='muted'>None</p>"
    s = summarize(load_trades(b.trade_log), now.date(), tick_value, comm_per_side) if b.trade_log else None
    if s and s["day"]:
        rows = "".join(f"<tr><td>{str(r['entry_time'])[11:16]}-{str(r['exit_time'])[11:16]}</td><td>{e(r['tag'])}</td>"
                       f"<td>{e(r['entry'])} &rarr; {e(r['exit'])}</td><td>{e(r['exit_type'])}</td><td>{money(net)}</td></tr>"
                       for r, net in s["day"])
        trades = f"<table><tr><th>Time</th><th>Trade</th><th>Entry &rarr; exit</th><th>Exit</th><th>P&amp;L</th></tr>{rows}</table>"
    else:
        trades = "<p class='muted'>No closed trades today</p>"
    pnl = (f"<div class='kpis'><div><small>Today</small>{money(s['today'])}</div><div><small>Week</small>{money(s['week'])}</div>"
           f"<div><small>Month</small>{money(s['month'])}</div></div>") if s else ""
    ev = "".join(f"<li><span class='muted'>{t:%H:%M:%S}</span> {e(x)}</li>" for t, x in reversed(events[-60:])) \
        or "<li class='muted'>Nothing yet today</li>"
    last = f"{b.last_alert:%H:%M:%S}" if b.last_alert and b.last_alert.date() == now.date() else "none today"
    g = b.gex_last if b.gex_last and b.gex_last.get("date") == now.date().isoformat() else None
    gexblk = (f"<h2>Gamma exposure (GEX)</h2><p>{e(g['text']).replace(chr(10), '<br>')}</p>" if g and g.get("text") else "")
    dm = b.day_mode if b.day_mode.get("date") == now.date().isoformat() else None
    if dm:
        gexblk += (f"<p><b>VIX-drop day:</b> {e(dm['why'])} &rarr; "
                   f"{'breakouts' if dm['mode'] == 'bo' else 'fades instead of breakouts'}</p>")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="15">
<title>PORR Bridge Status</title><style>
:root{{--bg:#fff;--fg:#1a1a1a;--mute:#6b6b6b;--line:#e3e3e3;--pos:#137333;--neg:#c5221f;--card:#f6f6f6}}
@media (prefers-color-scheme: dark){{:root{{--bg:#121212;--fg:#ececec;--mute:#9a9a9a;--line:#2c2c2c;--pos:#5bd17a;--neg:#ff6b61;--card:#1c1c1c}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:16px;max-width:760px}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:22px 0 8px;text-transform:uppercase;letter-spacing:.04em;color:var(--mute)}}
table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}}
th{{font-weight:600;font-size:13px;color:var(--mute)}} .muted{{color:var(--mute)}} .pos{{color:var(--pos);font-weight:600}} .neg{{color:var(--neg);font-weight:600}}
.kpis{{display:flex;gap:10px}} .kpis div{{flex:1;background:var(--card);border-radius:8px;padding:10px 12px;font-size:18px}}
.kpis small{{display:block;font-size:12px;color:var(--mute)}} ul{{list-style:none;padding:0;margin:0}} li{{padding:4px 0;border-bottom:1px solid var(--line)}}
</style></head><body>
<h1>PORR bridge</h1>
<p class="muted">{e(b.mode)}{(" &middot; " + e(b.symbol)) if b.symbol else ""} &middot; {now:%a %b %d, %H:%M:%S} CT &middot; last alert: {last} &middot; refreshes every 15 s</p>
<h2>P&amp;L (net of commission)</h2>{pnl}
{gexblk}<h2>Position</h2>{pos}
<h2>Working orders</h2>{orders}
<h2>Today's trades</h2>{trades}
<h2>Today's activity</h2><ul>{ev}</ul>
</body></html>"""


def levels_text(b: Bridge) -> str | None:
    """Today's GEX Levels data block (+ a hist= line of past days' levels from the log)."""
    today = _levels_today(b)
    if not today:
        return None
    try:
        import gex
        return today + "\n" + gex.history_line(b.gex_log)
    except Exception:
        log.exception("GEX history line failed")
        return today


def _levels_today(b: Bridge) -> str | None:
    """Today's block: from the 07:00 run, or rebuilt from the saved QQQ profile after a restart."""
    g = b.gex_last or {}
    if g.get("pine"):
        return g["pine"]
    if g.get("date") and b.gex_dir:
        path = os.path.join(b.gex_dir, f"{g['date']}_QQQ.json")
        if os.path.exists(path):
            try:
                import gex
                with open(path) as fh:
                    doc = json.load(fh)
                if doc.get("ratio"):
                    g["pine"] = gex.pine_from_profile(doc)
                    return g["pine"]
            except Exception:
                log.exception("could not rebuild /levels from %s", path)
    return None


def gex_files_response(b: Bridge, path: str, query: str) -> tuple[str, bytes | None]:
    """/gex: list of saved GEX files (log CSV + per-strike JSON per day); /gex/<name>: download one."""
    import re
    files = {}
    if b.gex_log and os.path.exists(b.gex_log):
        files[os.path.basename(b.gex_log)] = b.gex_log
    if b.gex_dir and os.path.isdir(b.gex_dir):
        for n in sorted(os.listdir(b.gex_dir), reverse=True):
            if n.endswith(".json"):
                files[n] = os.path.join(b.gex_dir, n)
    name = path[len("/gex/"):] if path.startswith("/gex/") else ""
    if name:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", name) or name not in files:
            return "text/plain", None
        with open(files[name], "rb") as fh:
            return ("text/csv" if name.endswith(".csv") else "application/json"), fh.read()
    q = ("?" + query) if query else ""
    items = "".join(f'<li><a href="/gex/{html.escape(n)}{html.escape(q)}">{html.escape(n)}</a></li>' for n in files) \
        or "<li>Nothing saved yet</li>"
    return "text/html; charset=utf-8", (f"<!doctype html><meta charset='utf-8'><title>GEX history</title>"
                                       f"<body style='font:15px system-ui;padding:16px'><h1>GEX history</h1><ul>{items}</ul></body>").encode()


def make_handler(bridge: Bridge):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0) or 0)
            try:
                msg = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
                res = bridge.handle(msg)
                code = 403 if res == "forbidden" else 200
            except Exception as e:                          # never crash the server on a bad alert
                log.exception("bad alert"); res, code = f"error: {e}", 400
            self.send_response(code); self.send_header("Content-Type", "text/plain"); self.end_headers()
            self.wfile.write(res.encode())

        def do_GET(self):
            u = urlparse(self.path)
            if u.path.rstrip("/") == "/status":
                key = os.environ.get("STATUS_KEY")
                if key and parse_qs(u.query).get("key", [""])[0] != key:
                    self.send_response(403); self.send_header("Content-Type", "text/plain"); self.end_headers()
                    self.wfile.write(b"forbidden"); return
                body = status_html(bridge).encode()
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store"); self.end_headers()
                self.wfile.write(body); return
            if u.path.rstrip("/") == "/levels":                # public: today's GEX data block for the chart
                body = levels_text(bridge)
                self.send_response(200 if body else 404); self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store"); self.end_headers()
                self.wfile.write((body or "no levels yet").encode()); return
            if u.path.rstrip("/") == "/gex" or u.path.startswith("/gex/"):
                key = os.environ.get("STATUS_KEY")
                if key and parse_qs(u.query).get("key", [""])[0] != key:
                    self.send_response(403); self.send_header("Content-Type", "text/plain"); self.end_headers()
                    self.wfile.write(b"forbidden"); return
                ctype, body = gex_files_response(bridge, u.path, u.query)
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", ctype); self.end_headers()
                self.wfile.write(body if body is not None else b"not found"); return
            p = bridge.pos                                  # "/": health check (JSON)
            body = json.dumps({"ok": True, "position": None if p is None else {"tag": p.tag, "dir": p.dir, "entry": p.entry},
                               "working": list(bridge.working)})
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a): pass
    return H


def main() -> None:
    import sys
    from run import load_config
    from broker import WebullBroker
    ap = argparse.ArgumentParser(description="PORR TradingView -> Webull bridge")
    ap.add_argument("--config", required=True)
    ap.add_argument("--port", type=int, default=None)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg, raw = load_config(a.config)
    wb, br = raw.get("webull", {}), raw.get("bridge", {})
    pw = os.environ.get("BRIDGE_PASSPHRASE")
    if not pw: sys.exit("Set the BRIDGE_PASSPHRASE environment variable (same text as in the TradingView script).")
    sandbox = str(os.environ.get("WEBULL_SANDBOX", wb.get("sandbox", True))).lower() in ("1", "true", "yes")
    wb["sandbox"] = sandbox
    if sandbox:
        k, s = os.environ.get("WEBULL_PAPER_APP_KEY"), os.environ.get("WEBULL_PAPER_APP_SECRET")
        acct = os.environ.get("WEBULL_PAPER_ACCOUNT_ID") or wb.get("paper_account_id")
        log.warning("BRIDGE -> WEBULL PAPER account")
    else:
        k, s = os.environ.get("WEBULL_APP_KEY"), os.environ.get("WEBULL_APP_SECRET")
        acct = os.environ.get("WEBULL_ACCOUNT_ID") or wb.get("account_id")
        log.warning("BRIDGE -> LIVE ACCOUNT - REAL ORDERS")
    if not k or not s: sys.exit("Webull key/secret environment variables are not set (see README).")
    symbol = os.environ.get("PORR_SYMBOL", cfg.symbol)
    max_qty = int(os.environ.get("PORR_MAX_CONTRACTS", cfg.max_contracts_cap))
    data_dir = os.environ.get("DATA_DIR", ".")
    os.makedirs(data_dir, exist_ok=True)
    trade_log = os.path.join(data_dir, os.path.basename(cfg.trade_log))
    email = dict(raw.get("email", {}))
    if os.environ.get("EMAIL_TO"):                         # Render: email settings from environment
        email.update(enabled=True, to=os.environ["EMAIL_TO"], **{"from": os.environ.get("EMAIL_FROM", os.environ["EMAIL_TO"])})
    def notify(subject, body):
        log.warning("%s: %s", subject, body)
        if email.get("enabled"):
            from report import send_email
            try: send_email(email, subject, body)
            except Exception: log.exception("notify email failed")
    broker = WebullBroker(k, s, acct, symbol, sandbox=sandbox, order_events=wb.get("order_events", False))
    bridge = Bridge(broker, pw, cfg.tick, max_qty, trade_log, br.get("tz", "America/Chicago"), cfg.trade_end,
                    state_path=os.path.join(data_dir, "bridge_state.json"), notify=notify)
    bridge.mode = ("Webull paper" if sandbox else "LIVE ACCOUNT")
    def futures_price():                                    # for the bridge-side breakeven in fade mode
        import gex
        return gex.fetch_webull_futures_price(symbol, os.environ.get("WEBULL_DATA_APP_KEY") or k,
                                              os.environ.get("WEBULL_DATA_APP_SECRET") or s,
                                              os.environ.get("WEBULL_DATA_HOST") or ("api.sandbox.webull.com" if sandbox else "api.webull.com"))
    bridge.price_fn = futures_price
    if str(os.environ.get("GEX_ENABLED", "")).lower() in ("1", "true", "yes"):
        import gex
        gk = os.environ.get("WEBULL_DATA_APP_KEY") or k
        gs = os.environ.get("WEBULL_DATA_APP_SECRET") or s
        gh = os.environ.get("WEBULL_DATA_HOST") or ("api.sandbox.webull.com" if sandbox else "api.webull.com")
        tickers = [t.strip().upper() for t in os.environ.get("GEX_TICKERS", os.environ.get("GEX_UNDERLYING", "QQQ")).split(",") if t.strip()]
        def gex_job():
            out = []
            for t in tickers:                                # QQQ levels are also converted to the traded NQ contract
                try:
                    res = gex.run_webull(t, symbol if t == "QQQ" else None, key=gk, secret=gs, host=gh)
                    res["underlying"] = t
                except Exception as e:
                    log.exception("GEX %s failed", t)
                    res = {"underlying": t, "error": str(e)}
                out.append(res)
            return out
        bridge.gex_job = gex_job
        bridge.gex_log = os.path.join(data_dir, "gex_log.csv")
        bridge.gex_dir = os.path.join(data_dir, "gex")
    bridge.symbol = symbol
    bridge.restore()
    port = a.port or int(os.environ.get("PORT", br.get("port", 80)))
    srv = ThreadingHTTPServer((br.get("host", "0.0.0.0"), port), make_handler(bridge))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("listening on port %s", port)
    last_report = None
    while True:
        try:
            bridge.tick_loop_once()
            now = bridge.now()
            if bridge.eod_done_for == now.date() and bridge.pos is None and last_report != now.date() and \
                    now.time() >= (datetime.combine(now.date(), cfg.trade_end) + timedelta(minutes=5)).time():
                from report import daily_report
                daily_report(trade_log, email, now.date(), "Webull paper (bridge)" if sandbox else "LIVE (bridge)")
                last_report = now.date()
        except Exception:
            log.exception("loop error (continuing)")
        _time.sleep(float(br.get("poll_seconds", 2.5)))


if __name__ == "__main__":
    main()
