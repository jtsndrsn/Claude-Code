"""Fade trades split by price vs session VWAP (08:30 CT to entry) at entry. vwap_dist_t is signed by trade
direction, so price-above-VWAP = vwap_dist_t * dir > 0."""
import pandas as pd, numpy as np
for f in 'AB':
    t = pd.read_csv(f'trades_setup{f}_with_context.csv')
    dirn = np.where(t.side == 'L', 1, -1); raw = t.vwap_dist_t * dirn
    t['vwap'] = np.select([t.vwap_dist_t.isna(), raw > 0], ['no VWAP yet (08:30 entry)', 'price ABOVE VWAP'], 'price BELOW VWAP')
    t['yr'] = t.date.str[:4]; t['Side'] = t.side.map({'L': 'Long', 'S': 'Short'})
    g = t.groupby(['Side', 'vwap']).agg(n=('net', 'size'), net=('net', 'sum'), avg=('net', 'mean'), win=('win', 'mean'))
    g['win'] = (g.win * 100).round(0); g[['net', 'avg']] = g[['net', 'avg']].round(0)
    y = t.groupby(['Side', 'vwap', 'yr']).net.sum().round(0).unstack()
    print('Setup', f); print(g.join(y).to_string()); print()
