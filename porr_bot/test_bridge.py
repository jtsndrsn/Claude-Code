import os, tempfile, unittest
from datetime import datetime, time
from zoneinfo import ZoneInfo
from broker import PaperBroker
from bridge import Bridge, make_handler, status_html

CT = ZoneInfo("America/Chicago")
T0 = datetime(2026, 11, 10, 9, 0, tzinfo=CT)

class FakeClockBridge(Bridge):
    clock = T0
    def now(self): return self.clock

def mk(**kw):
    log = os.path.join(tempfile.mkdtemp(), "t.csv")
    b = FakeClockBridge(PaperBroker(0.25), "pw", max_qty=10, trade_log=log, **kw)
    return b, log

def px(b, p):
    b.broker.on_price(b.clock, p, gap=False); b.tick_loop_once()

PLACE_LONG = dict(pass_="pw")
def place(b, tag="Long", side="BUY", typ="LIMIT", price=1000, mid="1", **kw):
    m = {"pass": "pw", "id": mid, "action": "place", "tag": tag, "side": side, "type": typ, "price": price,
         "qty": 10, "tp": 20, "sl": 20, "be_trig": 8, "be_off": 4, "use_be": True}
    m.update(kw); return b.handle(m)

class BridgeTest(unittest.TestCase):
    def test_passphrase_and_duplicates(self):
        b, _ = mk()
        self.assertEqual(b.handle({"pass": "bad", "action": "flatten"}), "forbidden")
        self.assertEqual(place(b), "placed")
        self.assertEqual(place(b), "duplicate")
        self.assertEqual(place(b, mid="2"), "unchanged")
        self.assertEqual(place(b, mid="3", price=999), "placed")      # moved

    def test_fill_places_tp_sl_from_actual_fill_and_cancels_other_side(self):
        b, log = mk()
        place(b); place(b, tag="Short", side="SELL", price=1010, mid="2")
        b.broker.on_price(b.clock, 1003, gap=False)
        px(b, 999.75)                                   # long limit 1000 fills (1 tick through)
        self.assertEqual(b.pos.tag, "Long"); self.assertNotIn("Short", b.working)
        px(b, 1005.25)                                  # TP 20 ticks = 1005
        self.assertIsNone(b.pos)
        row = open(log).read().splitlines()[1].split(",")
        self.assertEqual((row[2], row[7], float(row[6])), ("Long", "TP", 1005.0))

    def test_breakeven_and_stop_out(self):
        b, log = mk()
        place(b); b.broker.on_price(b.clock, 1003, gap=False); px(b, 999.75)
        self.assertEqual(b.handle({"pass": "pw", "id": "be", "action": "breakeven", "tag": "Long"}), "moved")
        self.assertEqual(b.pos.sl_price, 1001.0)                      # entry 1000 + 4 ticks
        px(b, 1002); px(b, 1000.75)
        self.assertIsNone(b.pos)
        self.assertIn("SL", open(log).read())

    def test_no_new_entries_while_in_position_and_eod_flatten(self):
        b, log = mk()
        place(b); b.broker.on_price(b.clock, 1003, gap=False); px(b, 999.75)
        self.assertEqual(place(b, tag="Short", side="SELL", price=1010, mid="9"), "ignored: in a position")
        b.clock = T0.replace(hour=11, minute=0)
        px(b, 1001); px(b, 1001)
        self.assertIsNone(b.pos)
        self.assertIn("EOD", open(log).read())

    def test_breakout_stop_entry(self):
        b, _ = mk()
        place(b, tag="BO Long", typ="STOP", price=1010, tp=40, sl=60)
        b.broker.on_price(b.clock, 1005, gap=False); px(b, 1010.25)
        self.assertEqual((b.pos.tag, b.pos.entry), ("BO Long", 1010))

    def test_qty_cap(self):
        b, _ = mk(); b.max_qty = 1
        place(b); self.assertEqual(b.working["Long"][1]["qty"], 1)

    def test_save_restore_replaces_missing_stop(self):
        d = tempfile.mkdtemp(); st = os.path.join(d, "state.json")
        b, log = mk(state_path=st)
        place(b); b.broker.on_price(b.clock, 1003, gap=False); px(b, 999.75)
        self.assertTrue(os.path.exists(st))
        notes = []
        b2 = FakeClockBridge(PaperBroker(0.25), "pw", max_qty=10, trade_log=log, state_path=st,
                             notify=lambda s, m: notes.append(s))
        b2.restore()                                   # fresh broker has no orders -> stop re-placed
        self.assertEqual((b2.pos.tag, b2.pos.entry, b2.pos.sl_price), ("Long", 1000, 995.0))
        self.assertTrue(any("re-placed" in n for n in notes))
        b2.broker.on_price(b2.clock, 1000, gap=False); px(b2, 994.75)
        self.assertIsNone(b2.pos)
        self.assertIn("SL", open(log).read())

    def test_heartbeat_and_silence_warning(self):
        notes = []
        b, _ = mk(notify=lambda s, m: notes.append(s))
        b.clock = T0.replace(hour=8, minute=21); b.tick_loop_once(); b.tick_loop_once()
        self.assertEqual(notes, ["PORR bridge: up and waiting"])
        b.clock = T0.replace(hour=8, minute=41); b.tick_loop_once()
        self.assertIn("PORR bridge: NO ALERTS from TradingView", notes)
        n = len(notes); b.tick_loop_once(); self.assertEqual(len(notes), n)

    def test_gex_job_runs_once_and_goes_into_heartbeat(self):
        import threading as th
        notes = []; calls = []
        b, _ = mk(notify=lambda s, m: notes.append((s, m)))
        b.gex_log = os.path.join(tempfile.mkdtemp(), "gex.csv")
        def job():
            calls.append(1)
            return {"date": T0.date().isoformat(), "spot": 600.0, "nq": 24600.0, "regime": "positive", "total_gex_bn": 1.5,
                    "call_wall": 610.0, "put_wall": 590.0, "gamma_flip": 597.5, "call_wall_nq": 25010.0,
                    "put_wall_nq": 24190.0, "gamma_flip_nq": 24497.5, "contracts": 10, "top_strikes": [], "underlying": "QQQ"}
        b.gex_job = job
        b.clock = T0.replace(hour=8, minute=0); b.tick_loop_once(); self.assertEqual(calls, [])     # too early
        b.clock = T0.replace(hour=8, minute=6); b.tick_loop_once(); b.tick_loop_once()
        for t in th.enumerate():
            if t is not th.current_thread() and t.daemon: t.join(2)
        self.assertEqual(calls, [1])
        self.assertIn("call wall 610", b.gex_last["text"])
        self.assertTrue(os.path.exists(b.gex_log))
        b.clock = T0.replace(hour=8, minute=21); b.tick_loop_once()
        self.assertIn("call wall 610", notes[-1][1])
        self.assertIn("Gamma exposure", status_html(b))

    def test_gex_failure_does_not_break_the_loop(self):
        import threading as th
        b, _ = mk()
        b.gex_job = lambda: (_ for _ in ()).throw(RuntimeError("no market data permission"))
        b.clock = T0.replace(hour=8, minute=6); b.tick_loop_once()
        for t in th.enumerate():
            if t is not th.current_thread() and t.daemon: t.join(2)
        self.assertIsNone(b.gex_last)
        self.assertTrue(any("GEX levels failed" in x for _, x in b.events))
        b.clock = T0.replace(hour=8, minute=21); b.tick_loop_once()     # heartbeat still works

    def test_no_silence_warning_when_alerts_arrive(self):
        notes = []
        b, _ = mk(notify=lambda s, m: notes.append(s))
        b.clock = T0.replace(hour=8, minute=30); place(b)
        b.clock = T0.replace(hour=8, minute=45); b.tick_loop_once()
        self.assertNotIn("PORR bridge: NO ALERTS from TradingView", notes)

    def test_status_page(self):
        b, log = mk()
        place(b); b.broker.on_price(b.clock, 1003, gap=False); px(b, 999.75)      # long fills
        page = status_html(b)
        self.assertIn("Long", page); self.assertIn("1000", page); self.assertIn("FILLED", page)
        px(b, 1005.25)                                                             # TP
        page = status_html(b)
        self.assertIn("Flat", page); self.assertIn("EXIT Long TP", page); self.assertIn("+$", page)

    def test_status_page_http_and_key(self):
        import threading, urllib.request, urllib.error
        from http.server import ThreadingHTTPServer
        b, _ = mk()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(b))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            os.environ.pop("STATUS_KEY", None)
            self.assertIn("PORR bridge", urllib.request.urlopen(url + "/status").read().decode())
            self.assertIn('"ok": true', urllib.request.urlopen(url + "/").read().decode())
            os.environ["STATUS_KEY"] = "k1"
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(url + "/status")
            self.assertIn("PORR bridge", urllib.request.urlopen(url + "/status?key=k1").read().decode())
        finally:
            os.environ.pop("STATUS_KEY", None); srv.shutdown()

    def test_gex_multi_ticker_saves_profiles_and_serves_history(self):
        import threading, urllib.request, urllib.error, json as _j
        from http.server import ThreadingHTTPServer
        b, _ = mk()
        d = tempfile.mkdtemp(); b.gex_log = os.path.join(d, "gex_log.csv"); b.gex_dir = os.path.join(d, "gex")
        base = {"date": T0.date().isoformat(), "regime": "positive", "total_gex_bn": 1.0, "gamma_flip": 597.5,
                "contracts": 4, "top_strikes": [], "strikes": {590.0: {"call": 0.0, "put": -2e8, "net": -2e8, "call_oi": 0, "put_oi": 1000},
                                                               610.0: {"call": 3e8, "put": 0.0, "net": 3e8, "call_oi": 1500, "put_oi": 0}}}
        qqq = dict(base, underlying="QQQ", spot=600.0, nq=24600.0, ratio=41.0, call_wall=610.0, put_wall=590.0,
                   call_wall_nq=25010.0, put_wall_nq=24190.0, gamma_flip_nq=24497.5)
        nvda = dict(base, underlying="NVDA", spot=150.0, nq=None, ratio=None, call_wall=610.0, put_wall=590.0,
                    call_wall_nq=None, put_wall_nq=None, gamma_flip_nq=None)
        b.gex_job = lambda: [qqq, nvda, {"underlying": "TSLA", "error": "no data"}]
        b._run_gex()
        self.assertTrue(os.path.exists(os.path.join(b.gex_dir, f"{T0.date()}_QQQ.json")))
        prof = _j.load(open(os.path.join(b.gex_dir, f"{T0.date()}_NVDA.json")))
        self.assertEqual([s["strike"] for s in prof["strikes"]], [590.0, 610.0])
        self.assertEqual(prof["strikes"][1]["call_oi"], 1500)
        self.assertEqual(len(open(b.gex_log).read().strip().splitlines()), 3)     # header + QQQ + NVDA
        self.assertIn("GEX TSLA: failed", b.gex_last["text"])
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(b))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            os.environ.pop("STATUS_KEY", None)
            page = urllib.request.urlopen(url + "/gex").read().decode()
            self.assertIn("gex_log.csv", page); self.assertIn("_NVDA.json", page)
            body = urllib.request.urlopen(url + f"/gex/{T0.date()}_QQQ.json").read()
            self.assertEqual(_j.loads(body)["strikes"][0]["strike_nq"], 590.0 * 41.0)
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(url + "/gex/..%2Fsecret")
            os.environ["STATUS_KEY"] = "k1"
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(url + "/gex")
            self.assertIn("gex_log.csv", urllib.request.urlopen(url + "/gex?key=k1").read().decode())
        finally:
            os.environ.pop("STATUS_KEY", None); srv.shutdown()

if __name__ == "__main__":
    unittest.main()
