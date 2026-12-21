"""Poche « Peter Lynch » : croissance à prix raisonnable (GARP), à partir des comptes officiels (SEC).

Règles (traduction en chiffres de principes exposés par Peter Lynch dans « One Up on Wall Street ») :
  - bénéfice par action (BPA) positif sur les 3 derniers exercices publiés ;
  - croissance annuelle du BPA entre 10 % et 50 % (calculée sur 2 ans, dans un même rapport annuel) ;
  - PEG = PER / croissance (en %) inférieur à 1 ;
  - dettes à long terme / fonds propres < 1 (fonds propres positifs) ;
  - stocks qui n'augmentent pas plus vite que les ventes (+10 points de tolérance), si l'entreprise a des stocks.
Sélection : les 10 PEG les plus bas, 2 par secteur au maximum, à parts égales, revue chaque trimestre.

Données : SEC EDGAR « companyfacts » (gratuit). Chaque chiffre porte sa date de PUBLICATION :
à une date donnée, on n'utilise que ce qui était publié à cette date (pas de regard vers le futur).
La SEC exige un en-tête User-Agent avec un contact : variable SEC_USER_AGENT dans .env
(ex. « Prénom Nom adresse@email.com »).

Divisions d'actions : les cours Yahoo sont corrigés de toutes les divisions jusqu'à aujourd'hui,
pas le BPA publié à l'époque. Le PER est donc calculé avec le cours non corrigé des divisions
postérieures à la publication.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .data import data_dir
from .universe import STOCKS, group_of

EPS = ["EarningsPerShareDiluted", "EarningsPerShareBasic"]
REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
           "RevenueFromContractWithCustomerIncludingAssessedTax"]
DEBT = ["LongTermDebtNoncurrent", "LongTermDebt"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
INVENTORY = ["InventoryNet"]

MIN_GROWTH, MAX_GROWTH = 0.10, 0.50
MAX_PEG = 1.0
MAX_DEBT_EQUITY = 1.0
INVENTORY_TOLERANCE = 0.10
TOP_N = 10
MAX_PER_SECTOR = 2


# ---------------------------------------------------------------- données SEC

def sec_dir() -> Path:
    p = data_dir() / "sec"
    (p / "facts").mkdir(parents=True, exist_ok=True)
    return p


def sec_user_agent() -> str:
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua or "@" not in ua:
        raise RuntimeError("SEC_USER_AGENT manquant ou sans e-mail dans .env (ex. SEC_USER_AGENT=Prénom Nom adresse@email.com)")
    return ua


def _sec_get(url: str, session=None):
    import requests

    get = (session or requests).get
    for attempt in range(3):
        r = get(url, headers={"User-Agent": sec_user_agent(), "Accept-Encoding": "gzip, deflate"}, timeout=30)
        if r.status_code != 429:
            break
        time.sleep(2 * (attempt + 1))
    r.raise_for_status()
    time.sleep(0.15)  # la SEC demande au plus 10 requêtes par seconde
    return r


def ticker_to_cik(session=None, max_age_days: int = 30) -> dict[str, int]:
    path = sec_dir() / "company_tickers.json"
    if not path.exists() or time.time() - path.stat().st_mtime > max_age_days * 86400:
        path.write_text(_sec_get("https://www.sec.gov/files/company_tickers.json", session).text, encoding="utf-8")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {v["ticker"].upper().replace(".", "-"): int(v["cik_str"]) for v in raw.values()}


def company_facts(cik: int, session=None, max_age_days: int = 7) -> dict:
    path = sec_dir() / "facts" / f"CIK{cik:010d}.json"
    if not path.exists() or time.time() - path.stat().st_mtime > max_age_days * 86400:
        r = _sec_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", session)
        path.write_text(r.text, encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- extraction point-in-time

def annual_facts(facts: dict, concepts: list[str], unit: str, flow: bool) -> pd.DataFrame:
    """Valeurs annuelles publiées dans les rapports 10-K, toutes versions confondues.

    flow=True : chiffres d'exercice (BPA, ventes) → durée d'environ un an.
    flow=False : chiffres de bilan (dette, fonds propres, stocks) → valeur à une date.
    Si plusieurs concepts existent pour une même date de fin, le premier de la liste l'emporte.
    """
    rows = []
    gaap = facts.get("facts", {}).get("us-gaap", {})
    for rank, concept in enumerate(concepts):
        for f in gaap.get(concept, {}).get("units", {}).get(unit, []):
            if not str(f.get("form", "")).startswith("10-K") or "filed" not in f or "end" not in f:
                continue
            if flow:
                if "start" not in f:
                    continue
                days = (pd.Timestamp(f["end"]) - pd.Timestamp(f["start"])).days
                if not 330 <= days <= 400:
                    continue
            rows.append({"end": pd.Timestamp(f["end"]), "val": float(f["val"]), "filed": pd.Timestamp(f["filed"]),
                         "accn": f.get("accn", ""), "rank": rank})
    if not rows:
        return pd.DataFrame(columns=["end", "val", "filed", "accn", "rank"])
    df = pd.DataFrame(rows)
    best = df.groupby("end")["rank"].transform("min")
    return df[df["rank"] == best].drop(columns="rank").sort_values(["end", "filed"])


def as_of(df: pd.DataFrame, when: pd.Timestamp) -> pd.DataFrame:
    """Dernière version publiée au plus tard à `when`, pour chaque date de fin."""
    known = df[df["filed"] <= when]
    if known.empty:
        return known
    return known.sort_values("filed").groupby("end").tail(1).sort_values("end")


@dataclass
class Metrics:
    eps: float
    eps_growth: float          # croissance annuelle (0.20 = 20 %)
    pe: float
    peg: float
    debt_equity: float | None
    inv_minus_sales: float | None
    filed: pd.Timestamp


def metrics_at(facts: dict, when: pd.Timestamp, price_adj: float, split_factor_after) -> Metrics | None:
    """Indicateurs Lynch connus à la date `when`.

    split_factor_after(date) : produit des ratios de division d'action survenues APRÈS cette date.
    """
    eps_all = annual_facts(facts, EPS, "USD/shares", flow=True)
    eps_known = eps_all[eps_all["filed"] <= when]
    if eps_known.empty:
        return None
    # Dernier rapport annuel publié, et les exercices qu'il présente (même base de calcul)
    last_accn = eps_known.sort_values("filed").iloc[-1]["accn"]
    filed = eps_known.sort_values("filed").iloc[-1]["filed"]
    rep = eps_known[eps_known["accn"] == last_accn].sort_values("end")
    if len(rep) < 3:
        return None
    e0, e2 = float(rep["val"].iloc[-3]), float(rep["val"].iloc[-1])
    if min(rep["val"].iloc[-3:]) <= 0:
        return None
    growth = (e2 / e0) ** 0.5 - 1.0
    price = price_adj * split_factor_after(filed)  # cours exprimé dans la base du BPA publié
    pe = price / e2
    peg = pe / (growth * 100.0) if growth > 0 else math.inf

    de = None
    debt, eq = as_of(annual_facts(facts, DEBT, "USD", flow=False), when), as_of(annual_facts(facts, EQUITY, "USD", flow=False), when)
    if not eq.empty:
        equity = float(eq["val"].iloc[-1])
        d = float(debt["val"].iloc[-1]) if not debt.empty else 0.0
        de = d / equity if equity > 0 else math.inf

    inv_gap = None
    inv = as_of(annual_facts(facts, INVENTORY, "USD", flow=False), when)
    rev = as_of(annual_facts(facts, REVENUE, "USD", flow=True), when)
    if len(inv) >= 2 and len(rev) >= 2 and inv["val"].iloc[-2] > 0 and rev["val"].iloc[-2] > 0:
        inv_g = inv["val"].iloc[-1] / inv["val"].iloc[-2] - 1.0
        rev_g = rev["val"].iloc[-1] / rev["val"].iloc[-2] - 1.0
        inv_gap = float(inv_g - rev_g)
    return Metrics(e2, growth, pe, peg, de, inv_gap, filed)


def passes(m: Metrics) -> bool:
    if not (MIN_GROWTH <= m.eps_growth <= MAX_GROWTH):
        return False
    if not (0 < m.peg < MAX_PEG):
        return False
    if m.debt_equity is None or m.debt_equity >= MAX_DEBT_EQUITY:
        return False
    if m.inv_minus_sales is not None and m.inv_minus_sales > INVENTORY_TOLERANCE:
        return False
    return True


# ---------------------------------------------------------------- divisions d'actions

def split_factor_fn(splits: pd.Series):
    """Renvoie f(date) = produit des ratios de division survenues strictement après `date`."""
    s = splits[splits > 0] if splits is not None else pd.Series(dtype=float)
    if s.empty:
        return lambda d: 1.0
    s.index = pd.to_datetime(s.index).tz_localize(None) if getattr(s.index, "tz", None) else pd.to_datetime(s.index)

    def f(d):
        later = s[s.index > pd.Timestamp(d)]
        return float(np.prod(later.values)) if len(later) else 1.0
    return f


def load_splits(tickers: list[str], max_age_days: int = 30) -> dict[str, pd.Series]:
    path = sec_dir() / "splits.json"
    cache = {}
    if path.exists() and time.time() - path.stat().st_mtime < max_age_days * 86400:
        cache = json.loads(path.read_text())
    missing = [t for t in tickers if t not in cache]
    if missing:
        import yfinance as yf

        for t in missing:
            try:
                s = yf.Ticker(t).splits
                cache[t] = {str(pd.Timestamp(k).date()): float(v) for k, v in s.items()}
            except Exception:
                cache[t] = {}
        path.write_text(json.dumps(cache))
    return {t: pd.Series({pd.Timestamp(k): v for k, v in cache.get(t, {}).items()}, dtype=float) for t in tickers}


def load_raw_close(tickers: list[str], start: str = "2008-01-01") -> pd.DataFrame:
    """Cours de clôture corrigés des divisions mais PAS des dividendes (pour un PER juste)."""
    path = sec_dir() / "raw_close.csv"
    if path.exists() and time.time() - path.stat().st_mtime < 86400:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        if set(tickers) <= set(df.columns):
            return df[tickers]
    import yfinance as yf

    raw = yf.download(tickers, start=start, auto_adjust=False, progress=False, threads=False, group_by="column")
    close = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw[["Close"]].rename(columns={"Close": tickers[0]})
    close.index = pd.to_datetime(close.index).tz_localize(None)
    close.to_csv(path)
    return close


# ---------------------------------------------------------------- sélection

def quarter_ends(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    s = pd.Series(index, index=index)
    q = s.groupby([index.year, index.quarter]).max()
    return pd.DatetimeIndex(q.values)


def select(when: pd.Timestamp, facts_by_ticker: dict[str, dict], raw_close: pd.DataFrame,
           splits: dict[str, pd.Series]) -> tuple[dict[str, float], pd.DataFrame]:
    rows = []
    for t, facts in facts_by_ticker.items():
        if t not in raw_close or when not in raw_close.index:
            continue
        px = raw_close.at[when, t]
        if pd.isna(px) or px <= 0:
            continue
        m = metrics_at(facts, when, float(px), split_factor_fn(splits.get(t)))
        if m is None:
            continue
        rows.append({"ticker": t, "secteur": group_of(t), "peg": m.peg, "per": m.pe, "croissance": m.eps_growth,
                     "dette_fp": m.debt_equity, "stocks_vs_ventes": m.inv_minus_sales, "retenu": passes(m)})
    table = pd.DataFrame(rows)
    if table.empty:
        return {}, table
    chosen, per_sector = [], {}
    for _, r in table[table["retenu"]].sort_values("peg").iterrows():
        if len(chosen) >= TOP_N:
            break
        if per_sector.get(r["secteur"], 0) >= MAX_PER_SECTOR:
            continue
        per_sector[r["secteur"]] = per_sector.get(r["secteur"], 0) + 1
        chosen.append(r["ticker"])
    weights = {t: 1.0 / TOP_N for t in chosen}  # parts égales ; le reste en cash s'il y a moins de 10 candidats
    return weights, table


def lynch_weights(dates, facts_by_ticker, raw_close, splits, columns) -> pd.DataFrame:
    rows = {}
    for d in dates:
        w, _ = select(d, facts_by_ticker, raw_close, splits)
        rows[d] = pd.Series(w, dtype=float).reindex(columns).fillna(0.0)
    return pd.DataFrame(rows).T


def stock_universe() -> list[str]:
    return [t for v in STOCKS.values() for t in v]


def load_facts(tickers: list[str], session=None, progress=None) -> tuple[dict[str, dict], list[str]]:
    ciks = ticker_to_cik(session)
    out, missing = {}, []
    for i, t in enumerate(tickers, 1):
        cik = ciks.get(t)
        if cik is None:
            missing.append(t)
            continue
        try:
            out[t] = company_facts(cik, session)
        except Exception:
            missing.append(t)
        if progress:
            progress(i, len(tickers))
    return out, missing
