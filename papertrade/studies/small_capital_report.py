"""Summarise a small-capital backtest: python papertrade/studies/small_capital_report.py bt_small_gap"""
import pandas as pd, json, glob, sys, numpy as np
lab=sys.argv[1]
base=glob.glob(f"papertrade/ledger/backtests/{lab}/**/trades.jsonl",recursive=True)[0]
t=pd.DataFrame([json.loads(l) for l in open(base)])
eq=pd.DataFrame([json.loads(l) for l in open(base.replace("trades","equity"))]).drop_duplicates(["date","strategy"],keep="last")
st=json.load(open(f"papertrade/ledger/backtests/{lab}/state.json"))
rows=[]
for s,acct in st["accounts"].items():
    g=t[t.strategy==s]; e=eq[eq.strategy==s].sort_values("date").set_index("date").equity
    cap=acct["capital"]; fin=e.iloc[-1]
    dd=((e-e.cummax())/e.cummax()).min()*100
    y={yr:(e[e.index.str[:4]==yr].iloc[-1]/ (e[e.index.str[:4]<yr].iloc[-1] if (e.index.str[:4]<yr).any() else cap)-1)*100 for yr in ("2024","2025","2026")}
    parts=s.split("_"); w=g[g.net_pnl>0]; l=g[g.net_pnl<=0]
    rows.append(dict(capital=parts[1],slots=parts[2][1:],exit=parts[3],trades=len(g),win=round(len(w)/max(len(g),1)*100),
        avg_win=int(w.net_pnl.mean()) if len(w) else 0,avg_loss=int(l.net_pnl.mean()) if len(l) else 0,
        charges=int(acct["charges"]),final=int(fin),ret=round((fin/cap-1)*100,1),cagr=round(((fin/cap)**(1/2.9)-1)*100,1),
        dd=round(dd,1),y24=round(y["2024"],1),y25=round(y["2025"],1),y26=round(y["2026"],1)))
r=pd.DataFrame(rows); order={"base":0,"s5t15":1,"s7t15":2,"s7t20":3,"s7t25":4,"s10t20":5,"s10t25":6}
r=r.sort_values(["capital","slots","exit"],key=lambda c:c.map(order) if c.name=="exit" else c)
pd.set_option("display.width",250); print(r.to_string(index=False))
