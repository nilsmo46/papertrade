"""NSE corporate events: board-meeting calendar (results dates) and company
announcements (orders, acquisitions, buybacks, ...). Public NSE endpoints, no
login. Past months are cached on disk; the current month is refetched.

    from papertrade.news import results_calendar, announcements, latest_announcements

Every announcement carries `ts` (exchange dissemination time, IST naive) so a
backtest can only react to it from the first bar after it was public.
"""

from __future__ import annotations

import json
import logging
import time as _time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from .core import CACHE_DIR

log = logging.getLogger("papertrade.news")
API = "https://www.nseindia.com/api"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/124 Safari/537.36", "Accept": "application/json,text/xml,*/*",
           "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/"}

# announcement `desc` -> event kind used by strategies; anything else is ignored
KINDS = {
    "Bagging/Receiving orders/contracts": "ORDER_WIN",
    "Bagging/Receiving of orders/contracts": "ORDER_WIN",
    "Awarding of order(s)/contract(s)": "ORDER_WIN",
    "Acquisition": "ACQUISITION",
    "Buyback": "BUYBACK",
    "Credit Rating": "CREDIT_RATING",
    "Amalgamation/Merger": "MERGER",
    "Outcome Board Meeting": "BOARD_OUTCOME",
    "Financial Result Updates": "RESULTS",
    "Press Release": "PRESS_RELEASE",
}

_session: requests.Session | None = None


def _get(url: str, retries: int = 3):
    global _session
    for attempt in range(retries):
        try:
            if _session is None:
                _session = requests.Session()
                _session.headers.update(HEADERS)
            r = _session.get(url, timeout=40)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            log.warning("NSE fetch failed (%s), retry %d: %s", url[:80], attempt + 1, e)
            _session = None
            _time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"NSE fetch failed: {url}")


def _months(start: date, end: date):
    a = start.replace(day=1)
    while a <= end:
        b = (a + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        yield a, b
        a = b + timedelta(days=1)


def _cached(name: str, a: date, b: date, fetch) -> list[dict]:
    """Cache per period; the period containing today is never trusted from disk."""
    p = CACHE_DIR / "nse" / f"{name}_{a}_{b}.json"
    if p.exists() and b < date.today():
        return json.loads(p.read_text())
    rows = fetch()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows))
    _time.sleep(1.0)  # be polite to NSE
    return rows


def results_calendar(start: date, end: date) -> pd.DataFrame:
    """Board meetings whose purpose includes financial results: symbol, date."""
    rows = []
    for a, b in _months(start, end):
        url = f"{API}/event-calendar?index=equities&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"
        rows += _cached("events", a, b, lambda: _get(url).json())
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=["symbol", "date", "purpose"])
    df = df[df["purpose"].str.contains("Financial Results", na=False)].copy()
    df["date"] = pd.to_datetime(df["date"], format="%d-%b-%Y").dt.date
    df = df[(df["date"] >= start) & (df["date"] <= end)]
    return df[["symbol", "date", "purpose"]].drop_duplicates(["symbol", "date"]).reset_index(drop=True)


def _weeks(start: date, end: date):
    a = start - timedelta(days=start.weekday())  # Monday-anchored, so any range reuses the cache
    while a <= end:
        b = a + timedelta(days=6)
        yield a, b
        a = b + timedelta(days=1)


def announcements(start: date, end: date) -> pd.DataFrame:
    """Company announcements of the kinds in KINDS: symbol, ts, kind, desc, text.
    The cache keeps every announcement (text only for KINDS), so new kinds need no refetch."""
    out = []
    for a, b in _weeks(start, end):
        url = f"{API}/corporate-announcements?index=equities&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"

        def fetch():
            return [{"symbol": x["symbol"], "ts": x.get("exchdisstime") or x["an_dt"], "desc": x.get("desc") or "",
                     "text": (x.get("attchmntText") or "")[:300] if x.get("desc") in KINDS else ""}
                    for x in _get(url).json()]

        out += _cached("annall", a, b, fetch)
    df = pd.DataFrame(out, columns=["symbol", "ts", "desc", "text"])
    df["kind"] = df["desc"].map(KINDS)
    df = df.dropna(subset=["kind"])
    if df.empty:
        return df
    df["ts"] = pd.to_datetime(df["ts"], format="%d-%b-%Y %H:%M:%S")
    df = df[(df["ts"].dt.date >= start) & (df["ts"].dt.date <= end)]
    return df.drop_duplicates().sort_values("ts").reset_index(drop=True)


def latest_announcements(day: date | None = None) -> pd.DataFrame:
    """Today's announcements so far (the live feed); same columns as announcements()."""
    day = day or date.today()
    return announcements(day, day)


def reaction_session(ts: datetime, sessions: list[date]) -> date | None:
    """First session whose *close* came after the news: same day if out before
    15:30, else the next session. Strategies act on that session's close."""
    d = ts.date() if ts.time() < datetime.strptime("15:30", "%H:%M").time() else ts.date() + timedelta(days=1)
    return next((s for s in sessions if s >= d), None)


def bulk_deals(start: date, end: date) -> pd.DataFrame:
    """NSE bulk deals (>= 0.5 % of equity in one session, disclosed after the close):
    symbol, date, client, side, qty, price."""
    out = []
    for a, b in _weeks(start, end):
        url = f"{API}/historicalOR/bulk-block-short-deals?optionType=bulk_deals&from={a:%d-%m-%Y}&to={b:%d-%m-%Y}"

        def fetch():
            return [{"symbol": x["BD_SYMBOL"], "date": x["BD_DT_DATE"], "client": x["BD_CLIENT_NAME"],
                     "side": x["BD_BUY_SELL"], "qty": x["BD_QTY_TRD"], "price": x["BD_TP_WATP"]}
                    for x in _get(url).json().get("data", [])]

        out += _cached("bulk", a, b, fetch)
    df = pd.DataFrame(out, columns=["symbol", "date", "client", "side", "qty", "price"])
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"], format="%d-%b-%Y").dt.date
    return df[(df["date"] >= start) & (df["date"] <= end)].drop_duplicates().reset_index(drop=True)
