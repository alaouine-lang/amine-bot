"""Probabilités du marché de prédiction Kalshi (lecture seule, sans clé, API publique).

Sert de « consensus » pour l'agent Macro : ce que le marché anticipe pour la Fed,
l'inflation, l'emploi, la récession. Chaque jour, un instantané est enregistré dans
data/ai/kalshi.csv pour repérer les changements brusques d'anticipation (signal faible).

Prudence : ce sont des paris, pas des certitudes ; certains marchés ont peu de volume.
On n'utilise donc un prix que si l'écart achat/vente est raisonnable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

import pandas as pd

from .llm import ai_dir

API = "https://api.elections.kalshi.com/trade-api/v2"

# Séries suivies (vérifiées le 21/12/2026 : elles avaient des événements ouverts)
SERIES = {
    "KXFEDDECISION": "Décision de la Fed (prochaines réunions)",
    "KXFEDCUT": "Date de la prochaine baisse des taux",
    "KXRATECUTCOUNT": "Nombre de baisses de taux dans l'année",
    "KXCPIYOY": "Inflation annuelle (CPI)",
    "KXPAYROLLS": "Créations d'emplois",
    "KXECONSTATU3": "Taux de chômage",
    "KXNBERRECESSQ": "Début de la prochaine récession",
}
EVENTS_PER_SERIES = 2
MAX_SPREAD = 0.15
BIG_MOVE = 0.15  # 15 points de probabilité


@dataclass
class Market:
    series: str
    event: str
    event_title: str
    ticker: str
    label: str
    prob: float | None
    volume: float


def _f(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def market_prob(m: dict) -> float | None:
    """Probabilité implicite (0-1) : milieu de la fourchette si elle est serrée, sinon dernier prix échangé."""
    bid, ask, last = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars")), _f(m.get("last_price_dollars"))
    vol = _f(m.get("volume_fp")) or 0.0
    if bid is not None and ask is not None and ask > 0 and 0 <= ask - bid <= MAX_SPREAD:
        return round((bid + ask) / 2, 3)
    if last is not None and vol > 0:
        return round(last, 3)
    return None


def parse_events(payload: dict, series: str) -> list[Market]:
    out = []
    for e in payload.get("events") or []:
        for m in e.get("markets") or []:
            label = m.get("yes_sub_title") or m.get("subtitle") or m.get("title") or m.get("ticker", "")
            out.append(Market(series, e.get("event_ticker", ""), e.get("title", ""), m.get("ticker", ""),
                              str(label), market_prob(m), _f(m.get("volume_fp")) or 0.0))
    return out


def fetch_series(series: str, session=None, limit: int = EVENTS_PER_SERIES) -> list[Market]:
    import time

    import requests

    get = (session or requests).get
    params = {"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": limit}
    for attempt in range(3):
        r = get(f"{API}/events", params=params, timeout=15)
        if r.status_code != 429:  # 429 = trop de requêtes : on attend et on réessaie
            break
        time.sleep(2 * (attempt + 1))
    r.raise_for_status()
    return parse_events(r.json(), series)


def implied_median(markets: list[Market]) -> str | None:
    """Pour les marchés « Above X » : niveau où la probabilité passe sous 50 %."""
    pts = []
    for m in markets:
        mt = re.match(r"\s*Above\s+(-?[\d,\.]+)\s*(%?)", m.label, re.I)
        if mt and m.prob is not None:
            pts.append((float(mt.group(1).replace(",", "")), m.prob, mt.group(2)))
    if len(pts) < 3:
        return None
    pts.sort()
    above = [p for p in pts if p[1] >= 0.5]
    if not above:
        return f"sous {pts[0][0]:g}{pts[0][2]}"
    lvl = above[-1]
    return f"autour de {lvl[0]:g}{lvl[2]} ou un peu plus"


def snapshot(fetch=fetch_series) -> tuple[list[Market], list[str]]:
    markets, errors = [], []
    import time

    for i, s in enumerate(SERIES):
        if i and fetch is fetch_series:
            time.sleep(0.6)  # rester poli avec l'API publique
        try:
            markets += fetch(s)
        except Exception as exc:  # une série indisponible ne doit pas bloquer les autres
            errors.append(f"{s} : {type(exc).__name__}")
    if markets:
        rows = [{"date": date.today().isoformat(), "serie": m.series, "evenement": m.event, "marche": m.ticker,
                 "libelle": m.label, "proba": m.prob, "volume": m.volume} for m in markets]
        path = ai_dir() / "kalshi.csv"
        df = pd.DataFrame(rows)
        if path.exists():
            old = pd.read_csv(path)
            df = pd.concat([old[old["date"].astype(str) != date.today().isoformat()], df], ignore_index=True)
        df.to_csv(path, index=False)
    return markets, errors


def big_moves(history: pd.DataFrame, days: int = 5, threshold: float = BIG_MOVE) -> list[dict]:
    """Marchés dont la probabilité a bougé d'au moins `threshold` par rapport à il y a ~`days` jours."""
    if history.empty:
        return []
    h = history.dropna(subset=["proba"]).copy()
    h["date"] = pd.to_datetime(h["date"])
    last_day = h["date"].max()
    ref_days = h.loc[h["date"] <= last_day - pd.Timedelta(days=days), "date"]
    if ref_days.empty:
        return []
    ref_day = ref_days.max()
    now = h[h["date"] == last_day].set_index("marche")
    ref = h[h["date"] == ref_day].set_index("marche")
    common = now.index.intersection(ref.index)
    out = []
    for mk in common:
        d = float(now.at[mk, "proba"]) - float(ref.at[mk, "proba"])
        if abs(d) >= threshold:
            out.append({"marche": mk, "libelle": now.at[mk, "libelle"], "serie": now.at[mk, "serie"],
                        "avant": float(ref.at[mk, "proba"]), "maintenant": float(now.at[mk, "proba"]),
                        "depuis": ref_day.date().isoformat()})
    return sorted(out, key=lambda x: -abs(x["maintenant"] - x["avant"]))


MIN_SHOWN = 0.03


def is_informative(priced: list[Market]) -> bool:
    """Faux si l'événement est déjà tranché (une issue ≥ 97 %) ou si toutes les issues sont quasi nulles,
    sauf pour les marchés à seuils (« Above X »), où une issue à 100 % est normale."""
    if implied_median(priced):
        return True
    probs = [m.prob for m in priced]
    return max(probs) < 0.97 and max(probs) >= MIN_SHOWN * 2


def summary_text(markets: list[Market], moves: list[dict], max_lines_per_event: int = 8) -> str:
    """Texte compact pour l'agent Macro."""
    if not markets:
        return "(probabilités Kalshi indisponibles)"
    lines = []
    by_event: dict[str, list[Market]] = {}
    for m in markets:
        by_event.setdefault(m.event, []).append(m)
    for ev, ms in by_event.items():
        priced = [m for m in ms if m.prob is not None]
        if not priced or not is_informative(priced):
            continue
        lines.append(f"{SERIES.get(ms[0].series, ms[0].series)} — {ms[0].event_title}")
        med = implied_median(priced)
        if med:
            lines.append(f"  estimation implicite : {med}")
        shown = [m for m in priced if m.prob >= MIN_SHOWN] if not med else [m for m in priced if MIN_SHOWN <= m.prob <= 1 - MIN_SHOWN]
        top = sorted(shown, key=lambda m: -m.prob)[:max_lines_per_event] if not med else shown[:max_lines_per_event]
        lines += [f"  {m.label} : {m.prob:.0%}" for m in top]
    if moves:
        lines.append("CHANGEMENTS BRUSQUES D'ANTICIPATION :")
        lines += [f"  {mv['libelle']} ({mv['serie']}) : {mv['avant']:.0%} → {mv['maintenant']:.0%} depuis le {mv['depuis']}"
                  for mv in moves[:5]]
    return "\n".join(lines) or "(aucun marché Kalshi avec un prix fiable)"


def load_history() -> pd.DataFrame:
    path = ai_dir() / "kalshi.csv"
    return pd.read_csv(path) if path.exists() else pd.DataFrame()
