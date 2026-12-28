"""Index and F&O research on 19 years of daily NIFTY / BANKNIFTY / India VIX.

    python -m papertrade fno-research [--start 2008-03-03] [--split 2019-01-01] [--fo-start 2023-01-02]

Two questions, both on long history so a result can be checked across regimes:

1. Index timing. Calendar (turn of month, weekday), overnight vs intraday,
   trend filters, RSI(2) dips, VIX spikes. Each is a 0/1 position on the
   index and is costed twice: as NIFTY futures and as a NIFTY ETF in delivery.
2. Volatility premium. Weekly short straddle / strangle / iron condor (and the
   long straddle a buyer holds), priced with Black-Scholes at India VIX. Marked
   to model at each close, so a stop can only trigger on closes.
3. The same structures at REAL closing prices from NSE F&O bhavcopies (2023 on),
   expiry to expiry. This is the test that counts; 2 only shows the long history.

Caveats:
- India VIX is a 30-day IV. Real weekly ATM IV differs and put skew is ignored,
  so every option result is also run at 0.8x and 0.9x VIX. If an edge needs
  1.0x it isn't there.
- Weekly NIFTY options only exist from 2019. Earlier years test the premium
  itself, on a modelled 7-day option.
"""

from __future__ import annotations

import argparse
import io
import logging
import math
import time as _time
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

from experiment import market_data as md

from . import news
from .charges import round_trip
from .core import CACHE_DIR, LEDGER_ROOT

log = logging.getLogger("papertrade.fno")
OUT_ROOT = LEDGER_ROOT / "research"
LOT = 65  # NIFTY lot (NSE, 2026) used for the rupee cost math only; P&L is reported per lot and in points
STEP = 50  # NIFTY strike interval
SLIP_FUT = 0.0001  # per side
SLIP_ETF = 0.0002  # per side, NIFTYBEES-style ETF
SLIP_OPT = 0.5  # index points per leg per side
FUT_NOTIONAL = 15e5


def _cost_side(kind: str) -> float:
    """Charges + slippage per side, as a fraction of notional."""
    if kind == "fut":
        return round_trip("FUT", FUT_NOTIONAL, FUT_NOTIONAL) / FUT_NOTIONAL / 2 + SLIP_FUT
    return round_trip("CNC", 1e5, 1e5) / 1e5 / 2 + SLIP_ETF


# ---------------------------------------------------------------- data

def load(start: date, end: date) -> pd.DataFrame:
    """One frame per session: NIFTY OHLC, BANKNIFTY close, VIX close."""
    n = md.benchmark("^NSEI", start - timedelta(days=400), end)
    b = md.benchmark("^NSEBANK", start - timedelta(days=400), end)
    v = md.benchmark("^INDIAVIX", start - timedelta(days=400), end)
    df = pd.DataFrame({"o": n["Open"], "h": n["High"], "l": n["Low"], "c": n["Close"]}).astype(float)
    df["bank"] = b["Close"].astype(float).reindex(df.index)
    df["vix"] = v["Close"].astype(float).reindex(df.index).ffill()
    df = df.dropna(subset=["o", "c"])
    return df[df.index >= pd.Timestamp(start - timedelta(days=400))]


def _rsi(c, n):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def _bhav_day(d: date) -> pd.DataFrame:
    """NIFTY index futures + options from one NSE F&O bhavcopy (both file formats),
    cached as a small csv per day: expiry, strike, type (CE/PE/FUT), close, settle,
    volume, oi."""
    p = CACHE_DIR / "nse" / "fo" / f"nifty_{d}.csv"
    if p.exists():
        return pd.read_csv(p, parse_dates=["expiry"])
    if d >= date(2024, 7, 8):  # UDiFF format
        url = f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    else:
        mon, day = f"{d:%b}".upper(), f"{d:%d%b%Y}".upper()
        url = f"https://nsearchives.nseindia.com/content/historical/DERIVATIVES/{d:%Y}/{mon}/fo{day}bhav.csv.zip"
    z = zipfile.ZipFile(io.BytesIO(news._get(url, retries=2).content))
    raw = pd.read_csv(z.open(z.namelist()[0]))
    if "TckrSymb" in raw:
        r = raw[(raw.TckrSymb == "NIFTY") & raw.FinInstrmTp.isin(["IDO", "IDF"])]
        df = pd.DataFrame({"expiry": pd.to_datetime(r.XpryDt), "strike": r.StrkPric.fillna(0),
                           "type": np.where(r.FinInstrmTp == "IDF", "FUT", r.OptnTp), "close": r.ClsPric,
                           "settle": r.SttlmPric, "volume": r.TtlTradgVol, "oi": r.OpnIntrst})
    else:
        r = raw[(raw.SYMBOL == "NIFTY") & raw.INSTRUMENT.isin(["OPTIDX", "FUTIDX"])]
        df = pd.DataFrame({"expiry": pd.to_datetime(r.EXPIRY_DT, format="%d-%b-%Y"), "strike": r.STRIKE_PR,
                           "type": np.where(r.INSTRUMENT == "FUTIDX", "FUT", r.OPTION_TYP), "close": r.CLOSE,
                           "settle": r.SETTLE_PR, "volume": r.CONTRACTS, "oi": r.OPEN_INT})
    df = df[df.expiry <= pd.Timestamp(d) + pd.Timedelta(days=40)]  # near expiries only: keeps the cache small
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(p, index=False)
    _time.sleep(0.5)
    return df


def nifty_fo(sessions: list[date]) -> dict[date, pd.DataFrame]:
    out = {}
    for i, d in enumerate(sessions):
        try:
            out[d] = _bhav_day(d)
        except Exception as e:
            log.warning("bhavcopy %s unavailable: %s", d, e)
        if i % 50 == 0:
            log.info("bhavcopy %d / %d (%s)", i, len(sessions), d)
    return out


# ---------------------------------------------------------------- 1. index timing

def _state(enter: pd.Series, leave: pd.Series, hold: int | None = None) -> pd.Series:
    """Position at each close from entry/exit conditions known at that close."""
    out, on, age = [], False, 0
    for e, x in zip(enter.to_numpy(), leave.to_numpy()):
        if on:
            age += 1
            if x or (hold and age >= hold):
                on = False
        elif e:
            on, age = True, 0
        out.append(on)
    return pd.Series(out, index=enter.index)


def timing_rules(df: pd.DataFrame, px: str = "c") -> dict[str, pd.Series]:
    """name -> position held over the NEXT session (decided at today's close)."""
    c = df[px]
    sma5, sma50, sma200 = c.rolling(5).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    rsi2 = _rsi(c, 2)
    month = df.index.to_period("M")
    pos_in_month = pd.Series(1, index=df.index).groupby(month).cumsum()
    left_in_month = pd.Series(1, index=df.index)[::-1].groupby(month[::-1]).cumsum()[::-1]
    vix = df["vix"]
    rules = {
        "buy_hold": pd.Series(True, index=df.index),
        # hold sessions -1, +1, +2, +3 (Lakonishok-Smidt): in from the close of day -2
        "turn_of_month": (left_in_month == 2) | (left_in_month == 1) | (pos_in_month <= 2),
        "rest_of_month": ~((left_in_month == 2) | (left_in_month == 1) | (pos_in_month <= 2)),
        "above_sma200": c > sma200,
        "sma50_over_200": sma50 > sma200,
        "rsi2_dip": _state((rsi2 < 10) & (c > sma200), c > sma5, hold=10),
        "rsi2_dip_any_trend": _state(rsi2 < 10, c > sma5, hold=10),
        "vix_spike_20d": _state(vix / vix.shift(5) - 1 > 0.25, pd.Series(False, index=df.index), hold=20),
        "vix_top_decile_20d": _state(vix >= vix.rolling(250).quantile(0.9), pd.Series(False, index=df.index),
                                     hold=20),
    }
    return {k: v.fillna(False).astype(bool) for k, v in rules.items()}


def _curve_stats(r: pd.Series, pos: pd.Series, split: pd.Timestamp) -> dict:
    eq = (1 + r).cumprod()
    yrs = len(r) / 248

    def cagr(x):
        return round(((1 + x).prod() ** (248 / max(len(x), 1)) - 1) * 100, 1)

    yearly = r.groupby(r.index.year).apply(lambda x: (1 + x).prod() - 1)
    return {"CAGR_%": round((eq.iloc[-1] ** (1 / yrs) - 1) * 100, 1),
            "max_dd_%": round(((eq - eq.cummax()) / eq.cummax()).min() * 100, 1),
            "sharpe": round(r.mean() / r.std() * math.sqrt(248), 2) if r.std() > 0 else np.nan,
            "exposure_%": round(pos.mean() * 100, 1), "IS_CAGR_%": cagr(r[r.index < split]),
            "OOS_CAGR_%": cagr(r[r.index >= split]), "years_up_%": round((yearly > 0).mean() * 100)}


def timing_table(df: pd.DataFrame, start: date, split: date) -> pd.DataFrame:
    """Each rule on NIFTY and BANKNIFTY, costed as futures and as an ETF. Cash earns 0."""
    rows = []
    sp = pd.Timestamp(split)
    for idx_name, px in (("NIFTY", "c"), ("BANKNIFTY", "bank")):
        ret = df[px].pct_change(fill_method=None)
        for name, pos in timing_rules(df, px).items():
            held = pos.shift().fillna(False).astype(bool)  # decided yesterday, earns today
            trades = held.astype(int).diff().abs().fillna(held.iloc[0])
            keep = df.index >= pd.Timestamp(start)
            day_edge = ret[held & keep].mean() - ret[keep].mean()
            for kind in ("fut", "etf"):
                r = (ret.where(held, 0.0) - trades * _cost_side(kind))[keep].fillna(0)
                rows.append({"index": idx_name, "rule": name, "as": kind, **_curve_stats(r, held[keep], sp),
                             "edge_bps_per_day": round(day_edge * 1e4, 1),
                             "switches_per_yr": round(trades[keep].sum() / (keep.sum() / 248), 1)})
    return pd.DataFrame(rows)


def session_effects(df: pd.DataFrame, start: date, split: date) -> pd.DataFrame:
    """Where NIFTY's return comes from: overnight (close->open) vs intraday
    (open->close), and by weekday. Mean bps per session with t-stats, IS and OOS."""
    d = df[df.index >= pd.Timestamp(start)]
    parts = {"overnight": d.o / d.c.shift() - 1, "intraday": d.c / d.o - 1, "close_to_close": d.c.pct_change()}
    rows = []
    for name, r in parts.items():
        r = r.dropna()
        groups = {"all": r, **{f"wd_{n}": r[r.index.weekday == i] for i, n in enumerate("Mon Tue Wed Thu Fri".split())}}
        for g, x in groups.items():
            for per, y in (("IS", x[x.index < pd.Timestamp(split)]), ("OOS", x[x.index >= pd.Timestamp(split)]),
                           ("all", x)):
                if len(y) > 20:
                    rows.append({"part": name, "group": g, "period": per, "n": len(y),
                                 "mean_bps": round(y.mean() * 1e4, 2),
                                 "t": round(y.mean() / (y.std() / math.sqrt(len(y))), 2),
                                 "win_%": round((y > 0).mean() * 100, 1)})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 2. volatility premium

def _ncdf(x):
    return 0.5 * (1 + np.vectorize(math.erf)(np.asarray(x, float) / math.sqrt(2)))


def bs(S, K, T, sigma, call: bool):
    """Black-Scholes, r = 0 (index futures-style forward)."""
    S, K = np.asarray(S, float), np.asarray(K, float)
    if T <= 0:
        return np.maximum(S - K, 0) if call else np.maximum(K - S, 0)
    sd = sigma * math.sqrt(T)
    d1 = (np.log(S / K) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    return S * _ncdf(d1) - K * _ncdf(d2) if call else K * _ncdf(-d2) - S * _ncdf(-d1)


# structure -> legs (sign, call?, strike offset in weekly sigmas). Sign -1 = sold.
STRUCTURES = {
    "short_straddle": [(-1, True, 0), (-1, False, 0)],
    "short_strangle_1sd": [(-1, True, 1), (-1, False, -1)],
    "iron_condor_1sd_2sd": [(-1, True, 1), (-1, False, -1), (1, True, 2), (1, False, -2)],
    "iron_fly_atm_1sd": [(-1, True, 0), (-1, False, 0), (1, True, 1), (1, False, -1)],
    "long_straddle": [(1, True, 0), (1, False, 0)],
}


def option_weeks(df: pd.DataFrame, start: date, structure: str, iv_mult=1.0, stop_mult=None, vix_filter=None,
                 hold=5) -> pd.DataFrame:
    """Non-overlapping weekly trades: open at a close, settle `hold` sessions later
    at that close (cash-settled at intrinsic). Strikes are rounded to 50."""
    d = df[df.index >= pd.Timestamp(start)]
    S, V, idx = d.c.to_numpy(), d.vix.to_numpy() / 100, d.index
    vix_ma = d.vix.rolling(20).mean().to_numpy() / 100
    rows = []
    for e in range(0, len(d) - hold, hold):
        if vix_filter == "vix_above_20d" and not V[e] > vix_ma[e]:
            continue
        if vix_filter == "vix_below_20d" and not V[e] <= vix_ma[e]:
            continue
        x = e + hold
        T0 = (idx[x] - idx[e]).days / 365
        iv = V[e] * iv_mult
        sd = S[e] * iv * math.sqrt(T0)
        legs = []
        for sign, call, off in STRUCTURES[structure]:
            K = max(STEP, round((S[e] + off * sd) / STEP) * STEP)
            legs.append((sign, call, K, float(bs(S[e], K, T0, iv, call))))
        credit = -sum(sg * p for sg, _, _, p in legs)  # > 0 for net sellers
        exit_i, reason = x, "EXPIRY"
        if stop_mult:
            for k in range(e + 1, x):
                T = (idx[x] - idx[k]).days / 365
                value = -sum(sg * float(bs(S[k], K, T, V[k] * iv_mult, call)) for sg, call, K, _ in legs)
                if value - credit >= stop_mult * abs(credit):  # cost to close exceeds credit by stop_mult x
                    exit_i, reason = k, "STOP"
                    break
        T = (idx[x] - idx[exit_i]).days / 365
        close_px = [float(bs(S[exit_i], K, T, V[exit_i] * iv_mult, call)) for _, call, K, _ in legs]
        pts = sum(sg * (cp - p) for (sg, _, _, p), cp in zip(legs, close_px))
        fees = sum(round_trip("OPT", LOT * (p if sg > 0 else cp), LOT * (cp if sg > 0 else p))
                   for (sg, _, _, p), cp in zip(legs, close_px))
        net_pts = pts - SLIP_OPT * len(legs) * 2 - fees / LOT  # both sides, even if left to expire
        wings = [K for sg, _, K, _ in legs if sg > 0]
        max_loss = None
        if structure.startswith("iron"):
            short_k = [K for sg, _, K, _ in legs if sg < 0]
            width = max(max(wings) - max(short_k), min(short_k) - min(wings))
            max_loss = width - credit
        margin_pts = max_loss if max_loss else 0.12 * S[e]  # unhedged sellers: ~12% of notional (SPAN + exposure)
        if structure == "long_straddle":
            margin_pts = -credit  # the premium paid
        rows.append({"structure": structure, "entry": idx[e].date(), "exit": idx[exit_i].date(), "spot": S[e],
                     "vix": V[e] * 100, "credit_pts": round(credit, 1), "move_%": round((S[x] / S[e] - 1) * 100, 2),
                     "net_pts": round(net_pts, 1), "rupees_per_lot": round(net_pts * LOT),
                     "capital_pts": round(margin_pts, 1), "ret_on_capital_%": round(net_pts / margin_pts * 100, 2),
                     "reason": reason})
    return pd.DataFrame(rows)


def vol_premium_table(df: pd.DataFrame, start: date, split: date) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows, allw = [], []
    for structure in STRUCTURES:
        for iv_mult in (0.8, 0.9, 1.0):
            for stop in (None, 1.0, 2.0):
                if structure == "long_straddle" and stop:
                    continue
                for vf in (None, "vix_above_20d", "vix_below_20d"):
                    if vf and (iv_mult != 0.9 or stop):
                        continue
                    w = option_weeks(df, start, structure, iv_mult, stop, vf)
                    w["iv_mult"], w["stop"], w["filter"] = iv_mult, stop or 0, vf or "-"
                    allw.append(w)
                    r = w["ret_on_capital_%"] / 100
                    is_, oos = w[w.entry < split], w[w.entry >= split]
                    eq = (1 + r).cumprod()
                    yearly = w.groupby(pd.to_datetime(w.entry).dt.year)["ret_on_capital_%"].sum()
                    rows.append({"structure": structure, "iv_mult": iv_mult, "stop_x_credit": stop or "-",
                                 "filter": vf or "-", "weeks": len(w), "win_%": round((w.net_pts > 0).mean() * 100, 1),
                                 "avg_pts": round(w.net_pts.mean(), 1), "avg_credit": round(w.credit_pts.mean(), 1),
                                 "worst_pts": round(w.net_pts.min(), 1),
                                 "avg_ret_on_cap_%": round(r.mean() * 100, 2),
                                 "t": round(r.mean() / (r.std() / math.sqrt(len(r))), 2),
                                 "IS_avg_%": round(is_["ret_on_capital_%"].mean(), 2),
                                 "OOS_avg_%": round(oos["ret_on_capital_%"].mean(), 2),
                                 "max_dd_%": round(((eq - eq.cummax()) / eq.cummax()).min() * 100, 1),
                                 "worst_week_%": round(r.min() * 100, 1),
                                 "years_up_%": round((yearly > 0).mean() * 100)})
    return pd.DataFrame(rows), pd.concat(allw, ignore_index=True)


def implied_vs_realised(df: pd.DataFrame, start: date) -> dict:
    """The raw premium: VIX-implied weekly move vs the realised one, no option model."""
    d = df[df.index >= pd.Timestamp(start)]
    implied = d.vix / 100 * math.sqrt(7 / 365)
    realised = (d.c.shift(-5) / d.c - 1).abs()
    ok = realised.notna()
    return {"weeks": int(ok.sum() // 5), "implied_move_%": round(implied[ok].mean() * 100, 2),
            "realised_abs_move_%": round(realised[ok].mean() * 100, 2),
            "mean_abs_move_if_normal_%": round(implied[ok].mean() * math.sqrt(2 / math.pi) * 100, 2),
            "share_weeks_realised_below_implied_%": round((realised[ok] < implied[ok]).mean() * 100, 1),
            "share_weeks_beyond_2x_implied_%": round((realised[ok] > 2 * implied[ok]).mean() * 100, 1)}


def real_option_weeks(df: pd.DataFrame, fo: dict[date, pd.DataFrame], structure: str, stop_mult=None,
                      offsets=(1.0, 2.0)) -> pd.DataFrame:
    """Expiry-to-expiry weekly trades at REAL NSE closing prices: open at the close
    of one weekly expiry day in the next weekly, settle at the index close on its
    expiry (NIFTY options settle on the closing index value). `offsets` are the
    short / long strike distances in weekly VIX sigmas for strangles and condors."""
    days = sorted(fo)
    spot = df["c"]
    rows = []
    expiries = sorted({e.date() for d in days for e in fo[d].expiry[fo[d].type != "FUT"]})
    for prev, E in zip(expiries, expiries[1:]):
        if prev not in fo or E not in fo or pd.Timestamp(prev) not in spot.index:
            continue
        chain = fo[prev][(fo[prev].expiry == pd.Timestamp(E)) & (fo[prev].type != "FUT")]
        if chain.empty:
            continue
        S0, vix = spot[pd.Timestamp(prev)], df.vix[pd.Timestamp(prev)] / 100
        T0 = (E - prev).days / 365
        sd = S0 * vix * math.sqrt(T0)
        strikes = np.sort(chain.strike.unique())

        def near(x):
            return float(strikes[np.argmin(np.abs(strikes - x))])

        sell, buy = offsets
        spec = {"short_straddle": [(-1, "CE", 0), (-1, "PE", 0)],
                "short_strangle": [(-1, "CE", sell), (-1, "PE", -sell)],
                "iron_condor": [(-1, "CE", sell), (-1, "PE", -sell), (1, "CE", buy), (1, "PE", -buy)],
                "iron_fly": [(-1, "CE", 0), (-1, "PE", 0), (1, "CE", sell), (1, "PE", -sell)],
                "long_straddle": [(1, "CE", 0), (1, "PE", 0)]}[structure]
        legs = []
        for sign, typ, off in spec:
            K = near(S0 + off * sd)
            q = chain[(chain.strike == K) & (chain.type == typ)]
            if q.empty or not q.volume.iloc[0] > 0:
                break
            legs.append((sign, typ, K, float(q.close.iloc[0])))
        if len(legs) != len(spec):
            continue
        credit = -sum(sg * p for sg, _, _, p in legs)
        exit_day, reason = E, "EXPIRY"
        if stop_mult:
            for d in (x for x in days if prev < x < E):
                book = fo[d][fo[d].expiry == pd.Timestamp(E)]
                px = [book[(book.strike == K) & (book.type == t)].close for _, t, K, _ in legs]
                if any(p.empty for p in px):
                    continue
                value = -sum(sg * float(p.iloc[0]) for (sg, _, _, _), p in zip(legs, px))
                if value - credit >= stop_mult * abs(credit):
                    exit_day, reason = d, "STOP"
                    break
        if reason == "EXPIRY":
            ST = spot[pd.Timestamp(E)]
            close_px = [max(ST - K, 0) if t == "CE" else max(K - ST, 0) for _, t, K, _ in legs]
        else:
            book = fo[exit_day][fo[exit_day].expiry == pd.Timestamp(E)]
            close_px = [float(book[(book.strike == K) & (book.type == t)].close.iloc[0]) for _, t, K, _ in legs]
        pts = sum(sg * (cp - p) for (sg, _, _, p), cp in zip(legs, close_px))
        fees = sum(round_trip("OPT", LOT * (p if sg > 0 else cp), LOT * (cp if sg > 0 else p))
                   for (sg, _, _, p), cp in zip(legs, close_px))
        net = pts - SLIP_OPT * len(legs) * 2 - fees / LOT
        if structure.startswith("iron"):
            shorts, longs = [K for sg, _, K, _ in legs if sg < 0], [K for sg, _, K, _ in legs if sg > 0]
            capital = max(max(longs) - max(shorts), min(shorts) - min(longs)) - credit
        elif structure == "long_straddle":
            capital = -credit
        else:
            capital = 0.12 * S0
        atm_model = float(bs(S0, near(S0), T0, vix, True) + bs(S0, near(S0), T0, vix, False))
        atm_real = sum(float(chain[(chain.strike == near(S0)) & (chain.type == t)].close.iloc[0]) for t in ("CE", "PE"))
        rows.append({"structure": structure, "entry": prev, "expiry": E, "spot": S0, "vix": round(vix * 100, 2),
                     "credit_pts": round(credit, 1), "net_pts": round(net, 1), "rupees_per_lot": round(net * LOT),
                     "capital_pts": round(capital, 1), "ret_on_capital_%": round(net / capital * 100, 2),
                     "reason": reason, "real_over_vix_model": round(atm_real / atm_model, 3)})
    return pd.DataFrame(rows)


def real_vol_table(df: pd.DataFrame, fo: dict, split: date) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows, allw = [], []
    for structure in ("short_straddle", "short_strangle", "iron_condor", "iron_fly", "long_straddle"):
        for stop in (None, 1.0, 2.0):
            if structure == "long_straddle" and stop:
                continue
            for offs in ((1.0, 2.0), (1.5, 2.5)) if structure in ("short_strangle", "iron_condor") else ((1.0, 2.0),):
                w = real_option_weeks(df, fo, structure, stop, offs)
                if w.empty:
                    continue
                w["stop"], w["offsets"] = stop or 0, f"{offs[0]}/{offs[1]}"
                allw.append(w)
                r = w["ret_on_capital_%"] / 100
                eq = (1 + r.clip(lower=-1)).cumprod()
                yearly = w.groupby(pd.to_datetime(w.entry).dt.year)["rupees_per_lot"].sum()
                rows.append({"structure": structure, "sd_short/long": f"{offs[0]}/{offs[1]}",
                             "stop_x_credit": stop or "-", "weeks": len(w),
                             "win_%": round((w.net_pts > 0).mean() * 100, 1), "avg_credit": round(w.credit_pts.mean(), 1),
                             "avg_net_pts": round(w.net_pts.mean(), 1), "worst_pts": round(w.net_pts.min(), 1),
                             "rs_per_lot_per_yr": round(w.rupees_per_lot.sum() / (len(w) / 52)),
                             "avg_capital_rs": round(w.capital_pts.mean() * LOT),
                             "avg_ret_on_cap_%": round(r.mean() * 100, 2),
                             "t": round(r.mean() / (r.std() / math.sqrt(len(r))), 2) if len(r) > 2 else np.nan,
                             "IS_avg_%": round(w[w.entry < split]["ret_on_capital_%"].mean(), 2),
                             "OOS_avg_%": round(w[w.entry >= split]["ret_on_capital_%"].mean(), 2),
                             "max_dd_%": round(((eq - eq.cummax()) / eq.cummax()).min() * 100, 1),
                             "rs_by_year": yearly.round().astype(int).to_dict(),
                             "real/vix_model": round(w.real_over_vix_model.median(), 3)})
    return pd.DataFrame(rows), pd.concat(allw, ignore_index=True) if allw else pd.DataFrame()


# ---------------------------------------------------------------- driver

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="papertrade fno-research")
    ap.add_argument("--start", type=date.fromisoformat, default=date(2008, 3, 3))
    ap.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1))
    ap.add_argument("--split", type=date.fromisoformat, default=date(2019, 1, 1))
    ap.add_argument("--fo-start", type=date.fromisoformat, default=date(2023, 1, 2),
                    help="first day of NSE F&O bhavcopies for the real-price option test (downloads ~1 MB/day)")
    ap.add_argument("--fo-split", type=date.fromisoformat, default=date(2025, 6, 1))
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("yfinance").setLevel(logging.ERROR)
    df = load(a.start, a.end)
    out = OUT_ROOT / f"fno_{a.start}_{a.end}"
    out.mkdir(parents=True, exist_ok=True)
    timing = timing_table(df, a.start, a.split)
    sessions = session_effects(df, a.start, a.split)
    vol, weeks = vol_premium_table(df, a.start, a.split)
    ivr = implied_vs_realised(df, a.start)
    sessions_fo = [d.date() for d in df.index if d.date() >= max(a.fo_start, a.start)]
    real, real_weeks = real_vol_table(df, nifty_fo(sessions_fo), a.fo_split)
    real.to_csv(out / "real_options.csv", index=False)
    real_weeks.to_csv(out / "real_option_weeks.csv", index=False)
    timing.to_csv(out / "timing.csv", index=False)
    sessions.to_csv(out / "sessions.csv", index=False)
    vol.to_csv(out / "vol_premium.csv", index=False)
    weeks.to_csv(out / "option_weeks.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_rows", 500):
        print("== Index timing (cash earns 0; fut = NIFTY futures costs, etf = delivery ETF costs)")
        print(timing.to_string(index=False))
        print("\n== Session effects (bps per session)")
        print(sessions[sessions.group.isin(["all"]) | (sessions.period == "all")].to_string(index=False))
        print("\n== Implied vs realised weekly move:", ivr)
        print("\n== Weekly option structures (ret on capital per week; capital = max loss or ~12% notional margin)")
        print(vol.to_string(index=False))
        print(f"\n== Weekly options at REAL NSE closing prices, {a.fo_start} on (rupees per lot of {LOT})")
        print(real.to_string(index=False))
    print(f"\nwritten to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
