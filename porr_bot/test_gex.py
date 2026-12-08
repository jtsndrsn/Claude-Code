import unittest
from datetime import date

import gex

TODAY = date(2026, 11, 30)


def opt(t, k, oi, iv=0.25, exp="2026-12-18"):
    return {"symbol": f"Q{t[0]}{k}", "type": t, "strike": k, "expiry": exp, "open_interest": oi, "iv": iv}


class TestGex(unittest.TestCase):
    def test_live_lines_buckets_and_reprices_like_the_full_chain(self):
        chain = [opt("CALL", 610, 30000, 0.20, "2026-11-30"), opt("PUT", 610, 1000, 0.22, "2026-11-30"),
                 opt("PUT", 590, 25000, 0.30, "2026-12-04"), opt("CALL", 605, 8000, 0.18, "2026-12-18"),
                 opt("PUT", 700, 9999, 0.3)]                       # outside +/-4%: left out
        txt = gex.live_lines(chain, 600.0, 41.0, TODAY)
        head, body = txt.split("\n")
        self.assertEqual(head, "lvb=41.000000|0|-1|4|18")
        self.assertEqual(body, "lv=590:0/0/0~0/0/0~0/25000/30.0~0/0/0|605:0/0/0~0/0/0~0/0/0~8000/0/18.0|"
                               "610:30000/1000/20.1~0/0/0~0/0/0~0/0/0")
        # re-pricing from the compact data (what the TradingView script does) matches the full chain closely
        b_days = [0, None, 4, 18]
        def total(px):
            t = 0.0
            for row in body[3:].split("|"):
                k, cells = row.split(":")
                for b, c in enumerate(cells.split("~")):
                    cc, pp, iv = (float(x) for x in c.split("/"))
                    if cc + pp == 0:
                        continue
                    g = gex.bs_gamma(px, float(k), (b_days[b] + 0.25) / 365, iv / 100)
                    t += (cc - pp) * g * 100 * px * px * 0.01
            return t
        for px in (590.0, 600.0, 612.0):
            full = gex.total_gex_at(chain[:4], px, TODAY)
            self.assertAlmostEqual(total(px) / full, 1.0, delta=0.03)

    def test_gamma_peaks_at_the_money(self):
        g = [gex.bs_gamma(600, k, 18 / 365, 0.25) for k in (560, 600, 640)]
        self.assertGreater(g[1], g[0]); self.assertGreater(g[1], g[2])

    def test_walls_and_regime(self):
        chain = [opt("CALL", 615, 50000), opt("CALL", 605, 5000), opt("PUT", 585, 40000), opt("PUT", 595, 3000)]
        r = gex.levels(chain, 600.0, nq=24600.0, today=TODAY)
        self.assertEqual(r["call_wall"], 615); self.assertEqual(r["put_wall"], 585)
        self.assertAlmostEqual(r["ratio"], 41.0)
        self.assertEqual(r["call_wall_nq"], 615 * 41.0)

    def test_flip_between_put_and_call_concentration(self):
        # puts dominate below 600, calls above -> negative gamma low, positive high, flip near 600
        chain = [opt("CALL", 620, 30000), opt("PUT", 580, 30000)]
        r = gex.levels(chain, 600.0, today=TODAY)
        self.assertIsNotNone(r["gamma_flip"])
        self.assertTrue(585 < r["gamma_flip"] < 615)
        below = gex.total_gex_at(chain, 585, TODAY); above = gex.total_gex_at(chain, 615, TODAY)
        self.assertLess(below, 0); self.assertGreater(above, 0)

    def test_quoted_gamma_is_used_and_zero_oi_skipped(self):
        chain = [dict(opt("CALL", 600, 1000), gamma=0.01), opt("PUT", 600, 0)]
        p = gex.profile(chain, 600.0, TODAY)
        self.assertAlmostEqual(p[600.0]["call"], 0.01 * 1000 * 100 * 600 * 600 * 0.01)
        self.assertEqual(p[600.0]["put"], 0.0)

    def test_expired_options_dropped_after_close(self):
        from datetime import datetime
        chain = [opt("CALL", 600, 90000, exp="2026-11-30"), opt("CALL", 620, 1000), opt("PUT", 580, 1000)]
        morning = gex.levels(chain, 600.0, today=TODAY, now=datetime(2026, 11, 30, 7, 0, tzinfo=gex.CT))
        evening = gex.levels(chain, 600.0, today=TODAY, now=datetime(2026, 11, 30, 16, 0, tzinfo=gex.CT))
        self.assertEqual(morning["call_wall"], 600)     # today's expiry still trading in the morning
        self.assertEqual(evening["call_wall"], 620)     # expired after 15:00 CT -> ignored
        self.assertEqual(len(gex.live_options([opt("CALL", 600, 1, exp="2026-11-27")], TODAY)), 0)

    def test_retry_on_rate_limit(self):
        import unittest.mock as um
        calls = []
        def f():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("HTTP Status: 429, Code: TOO_MANY_REQUESTS")
            return "ok"
        with um.patch("gex.time.sleep") as sl:
            self.assertEqual(gex._with_retry(f), "ok")
            self.assertEqual([c.args[0] for c in sl.call_args_list], [5.0, 10.0])
        with self.assertRaises(ValueError):
            gex._with_retry(lambda: (_ for _ in ()).throw(ValueError("other error")))

    def test_summary_and_log(self):
        import os, tempfile
        r = gex.levels([opt("CALL", 610, 1000), opt("PUT", 590, 1000)], 600.0, nq=24600.0, today=TODAY)
        self.assertIn("call wall 610", gex.summary(r))
        self.assertEqual(gex.paste_line(r), f"date=2026-11-30, time={r['time_ct']}, call=25010, flip=" + gex.paste_line(r).split("flip=")[1].split(",")[0] + ", put=24190")
        self.assertIn(", call=610", gex.paste_line(r, use_nq=False))
        h = gex.heat_line(r, use_nq=False, band=0.05)
        self.assertTrue(h.startswith("gex=590:-") and "|610:+" in h)
        self.assertEqual(gex.heat_line(r, mode="oi", use_nq=False), "oi=590:0/1000|610:1000/0")
        path = os.path.join(tempfile.mkdtemp(), "g.csv")
        gex.append_log(path, r, "QQQ"); gex.append_log(path, r, "QQQ")
        self.assertEqual(len(open(path).read().strip().splitlines()), 3)

    def test_history_line_prefers_pre_open_run(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "g.csv")
        with open(path, "w") as fh:
            fh.write(",".join(gex.LOG_FIELDS) + "\n")
            fh.write("2026-12-01,07:02,QQQ,600,24600,positive,1,610,590,600,25010.1,24190,24600.3,9\n")
            fh.write("2026-12-01,16:10,QQQ,600,24600,positive,1,611,589,601,25051,24149,24641,9\n")   # after close: ignored
            fh.write("2026-12-01,07:02,NVDA,150,,positive,1,160,140,150,,,,9\n")
            fh.write("2026-12-02,07:01,QQQ,600,24600,negative,-1,612,588,,25092,24108,,9\n")      # no flip
        self.assertEqual(gex.history_line(path), "hist=2026-12-01:25010/24600.25/24190|2026-12-02:25092//24108")
        self.assertEqual(gex.history_line(None), "hist=")


if __name__ == "__main__":
    unittest.main()
