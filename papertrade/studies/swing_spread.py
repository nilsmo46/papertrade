"""Hedged swing NIFTY options: deep ITM long + short OTM, same monthly expiry, at REAL NSE closing prices.

    .venv/bin/python papertrade/studies/swing_spread.py

The user's "hedge and go": buy a deep ITM option in the signal's direction and sell an OTM option of the
same type (bull call spread long, bear put spread short), so the short leg's premium pays for time decay.
Same data, signals, contract rules and roll as swing_itm.py; only the position changes:
- Long leg k x 100 points ITM (k = 5, 10), short leg h x 100 points OTM (h = 1, 3, 5), both vs that day's
  spot, both on the monthly expiry with >= 10 days left, rolled together at <= 5 days left.
- "naked" rows are the long leg alone, so each spread is compared with the unhedged trade it hedges.
- Costs: 3 points per side on the ITM leg, 1.5 on the OTM leg, plus kotak_neo charges on both legs.
- Margin for the short leg isn't modelled; a hedged spread needs roughly its max loss, a few Rs 10K a lot.
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from papertrade.charges import round_trip  # noqa: E402
from papertrade.studies.swing_itm import LOT, chains, pick, price, rules, spot, summary  # noqa: E402

ITM, OTM = (5, 10), (1, 3, 5)
COST_ITM, COST_OTM = 3.0, 1.5


def otm(ch, day, s, side, h, expiry):
    """Strike h x 100 points out of the money: rebuild via pick() from the other side of spot."""
    return pick(ch, day, s + side * (2 * h * 100), side, h + 1, expiry) if h else None


def run(sig: pd.Series, ch: dict, sp: pd.Series, k: int, h: int) -> pd.DataFrame:
    days = sorted(d for d in ch if d in sp.index)
    want = sig.shift(1).reindex(days).fillna(0)
    trades, pos = [], None

    def close(day, px_l, px_s, why):
        gross = (px_l - pos["el"]) - 2 * COST_ITM
        ch_ = round_trip("OPT", pos["el"] * LOT, px_l * LOT, "kotak_neo")
        if pos["s"]:
            gross += (pos["es"] - px_s) - 2 * COST_OTM
            ch_ += round_trip("OPT", px_s * LOT, pos["es"] * LOT, "kotak_neo")
        trades.append({"side": pos["side"], "entry_day": pos["day"], "exit_day": day, "entry": pos["el"] - pos["es"],
                       "pts": gross - ch_ / LOT, "why": why})

    for day in days:
        c_, s, w = ch[day], float(sp[day]), int(want[day])
        if pos:
            pl = price(c_, pos["l"]) or pos["ll"]
            ps = (price(c_, pos["s"]) or pos["ls"]) if pos["s"] else 0.0
            pos["ll"], pos["ls"] = pl, ps
            roll = (pos["l"][0] - day).days <= 5
            if w != pos["side"] or roll:
                close(day, pl, ps, "roll" if roll and w == pos["side"] else "signal")
                pos = None
        if w != 0 and pos is None:
            lc = pick(c_, day, s, w, k)
            pl = price(c_, lc) if lc else None
            sc = otm(c_, day, s, w, h, lc[0]) if lc else None
            ps = price(c_, sc) if sc else 0.0
            if pl and (not h or (sc and ps)):
                pos = {"l": lc, "s": sc, "side": w, "el": pl, "es": ps, "ll": pl, "ls": ps, "day": day}
    return pd.DataFrame(trades)


def main() -> int:
    ch, sp = chains(), spot()
    sp.index = pd.to_datetime(sp.index).normalize()
    days = sorted(d for d in ch if d in sp.index)
    rows = []
    for name, sig in rules(sp).items():
        for k in ITM:
            for h in (0, *OTM):
                rows.append(summary(run(sig, ch, sp, k, h),
                                    f"{name} | {k * 100} ITM " + (f"- {h * 100} OTM" if h else "naked")))
    pd.set_option("display.width", 250)
    print(f"Hedged swing NIFTY, real bhavcopy closes, {days[0].date()} .. {days[-1].date()}, "
          f"Rs per 1 lot of {LOT}, after costs (avg_prem = net debit)\n")
    print(pd.DataFrame(rows).fillna("").to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
