import pandas as pd, numpy as np
exec(open(__file__.replace('mom_by_trend.py','ndx_daily.py')).read())
H='2024-09-02 2024-11-28 2024-12-25 2025-01-01 2025-01-09 2025-01-20 2025-02-17 2025-04-18 2025-05-26 2025-06-19 2025-07-04 2025-09-01 2025-11-27 2025-12-25 2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26'.split()
d=[str(x.date()) for x in pd.bdate_range('2024-08-01','2026-11-06') if str(x.date()) not in H]
s=pd.Series(c,index=d,dtype=float); e50=s.ewm(span=50,adjust=False).mean(); e20=s.ewm(span=20,adjust=False).mean()
assert s['2025-04-04']<17500 and s['2025-04-09']>19000
def trend(day):
    p=s.index[s.index<day][-1]; i=s.index.get_loc(p)
    up=s[p]>e50[p] and e50[p]>e50.iloc[i-5]; dn=s[p]<e50[p] and e50[p]<e50.iloc[i-5]
    return 'Uptrend' if up else 'Downtrend' if dn else 'Mixed'
R='/home/user/Claude-Code/research/'
for f in 'AB':
    t=pd.read_csv(R+f'trades_setup{f}_with_context.csv'); t=t[t.side=='L'].copy()
    t['trend']=t.date.map(trend); t['mom']=np.where((t.d_macd_hist>0)&(t.d_di_trend==1),'mom UP (skipped)','mom not up (kept)')
    t['yr']=t.date.str[:4]
    g=t.groupby(['trend','mom']).agg(n=('net','size'),net=('net','sum'),avg=('net','mean'),win=('win','mean')).round(0)
    g['win']=(t.groupby(['trend','mom']).win.mean()*100).round(0)
    print('Setup',f,'LONG fades'); print(g.to_string())
    print(t.groupby(['trend','mom','yr']).net.sum().round(0).unstack().to_string()); print()
    print(t.drop_duplicates('date').trend.value_counts().to_dict())
