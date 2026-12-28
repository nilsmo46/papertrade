"""Summarise the day-1 ideas sweep: python papertrade/studies/ideas_report.py bt_ideas"""
import pandas as pd, json, sys
d=f"papertrade/ledger/backtests/{sys.argv[1] if len(sys.argv)>1 else 'bt_ideas'}"
t=pd.DataFrame([json.loads(l) for l in open(f"{d}/backtest/trades.jsonl")])
eq=pd.DataFrame([json.loads(l) for l in open(f"{d}/backtest/equity.jsonl")]).drop_duplicates(["date","strategy"],keep="last")
st=json.load(open(f"{d}/state.json"))
rows=[]
for s,acct in st["accounts"].items():
    g=t[t.strategy==s]; e=eq[eq.strategy==s].sort_values("date").set_index("date").equity
    cap=acct["capital"]; fin=e.iloc[-1]; dd=((e-e.cummax())/e.cummax()).min()*100
    y={yr:(e[e.index.str[:4]==yr].iloc[-1]/(e[e.index.str[:4]<yr].iloc[-1] if (e.index.str[:4]<yr).any() else cap)-1)*100 for yr in ("2024","2025","2026")}
    pct=(g.exit/g.entry-1)*100; earn=g.meta.map(lambda m:m.get("why","").startswith("results"))
    rows.append(dict(cap=s.split("_")[1],idea=s.split("s7t15_")[-1],trades=len(g),earn_trades=int(earn.sum()),
      win=round((g.net_pnl>0).mean()*100),avg_trade=round(pct.mean(),2),
      avg_earn=round(pct[earn].mean(),2) if earn.any() else None,profit=int(fin-cap),ret=round((fin/cap-1)*100,1),
      dd=round(dd,1),y24=round(y["2024"],1),y25=round(y["2025"],1),y26=round(y["2026"],1)))
pd.set_option("display.width",250); print(pd.DataFrame(rows).to_string(index=False))
