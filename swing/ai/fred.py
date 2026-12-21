"""Indicateurs macro officiels de la Réserve fédérale de Saint-Louis (FRED).

Deux modes :
  - avec FRED_API_KEY (clé gratuite sur fred.stlouisfed.org) : API officielle ;
  - sans clé : téléchargement CSV public (fredgraph.csv).
Note : depuis la session cloud de développement, le site FRED coupait la connexion ;
ce module a été testé sur des exemples de données et doit être vérifié depuis le PC.

Les chiffres sont calculés par le code (variations, inflation sur 12 mois, signal de Sahm),
jamais par l'IA.
"""

from __future__ import annotations

import io
import os
from datetime import date

import pandas as pd

from .llm import ai_dir

SERIES = {
    "DFF": "Taux directeur effectif de la Fed (%)",
    "DGS2": "Taux à 2 ans (%)",
    "DGS10": "Taux à 10 ans (%)",
    "T10Y2Y": "Écart 10 ans - 2 ans (points)",
    "UNRATE": "Taux de chômage (%)",
    "CPIAUCSL": "Indice des prix (CPI)",
    "ICSA": "Inscriptions hebdomadaires au chômage",
    "BAMLH0A0HYM2": "Écart de crédit haut rendement (points)",
}


def parse_fredgraph_csv(text: str, series_id: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    date_col = df.columns[0]
    val_col = series_id if series_id in df.columns else df.columns[-1]
    s = pd.to_numeric(df[val_col], errors="coerce")  # FRED utilise « . » pour une valeur manquante
    s.index = pd.to_datetime(df[date_col])
    return s.dropna().rename(series_id)


def parse_api_json(payload: dict, series_id: str) -> pd.Series:
    obs = payload.get("observations") or []
    s = pd.Series({pd.Timestamp(o["date"]): pd.to_numeric(o.get("value"), errors="coerce") for o in obs})
    return s.dropna().sort_index().rename(series_id)


def fetch(series_id: str, session=None) -> pd.Series:
    import requests

    get = (session or requests).get
    key = os.environ.get("FRED_API_KEY")
    if key:
        r = get("https://api.stlouisfed.org/fred/series/observations",
                params={"series_id": series_id, "api_key": key, "file_type": "json",
                        "observation_start": "2015-01-01"}, timeout=20)
        r.raise_for_status()
        return parse_api_json(r.json(), series_id)
    r = get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series_id}, timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (swing-research)"})
    r.raise_for_status()
    return parse_fredgraph_csv(r.text, series_id)


def load_all(fetch_fn=fetch) -> tuple[dict[str, pd.Series], list[str]]:
    """Télécharge les séries ; en cas d'échec, utilise la dernière copie en cache."""
    cache = ai_dir() / "fred"
    cache.mkdir(exist_ok=True)
    out, errors = {}, []
    for sid in SERIES:
        path = cache / f"{sid}.csv"
        try:
            s = fetch_fn(sid)
            s.to_frame().to_csv(path)
        except Exception as exc:
            errors.append(f"{sid} : {type(exc).__name__}")
            if not path.exists():
                continue
            s = pd.read_csv(path, index_col=0, parse_dates=True).iloc[:, 0]
        out[sid] = s
    return out, errors


def _chg(s: pd.Series, days: int) -> float | None:
    past = s[s.index <= s.index[-1] - pd.Timedelta(days=days)]
    return None if past.empty else float(s.iloc[-1] - past.iloc[-1])


def indicators(data: dict[str, pd.Series]) -> dict:
    """Indicateurs dérivés, calculés par le code."""
    ind: dict = {}
    for sid, s in data.items():
        if s.empty:
            continue
        ind[sid] = {"valeur": float(s.iloc[-1]), "date": s.index[-1].date().isoformat(),
                    "var_3m": _chg(s, 91), "var_12m": _chg(s, 365)}
    cpi = data.get("CPIAUCSL")
    if cpi is not None and len(cpi) > 13:
        ind["inflation_12m"] = float(cpi.iloc[-1] / cpi.iloc[-13] - 1) * 100
    un = data.get("UNRATE")
    if un is not None and len(un) > 15:
        # Règle de Sahm : moyenne 3 mois du chômage ≥ plus bas des 12 mois précédents + 0,5 point
        avg3 = un.rolling(3).mean()
        ind["sahm"] = float(avg3.iloc[-1] - avg3.iloc[-13:-1].min())
    curve = data.get("T10Y2Y")
    if curve is not None and not curve.empty:
        ind["courbe_inversee"] = bool(curve.iloc[-1] < 0)
    return ind


def summary_text(data: dict[str, pd.Series], errors: list[str] | None = None) -> str:
    if not data:
        return "(indicateurs FRED indisponibles)"
    ind = indicators(data)
    lines = []
    for sid, label in SERIES.items():
        if sid not in ind:
            continue
        v = ind[sid]
        if sid == "CPIAUCSL":
            continue
        parts = [f"{label} : {v['valeur']:,.2f} au {v['date']}"]
        if v["var_3m"] is not None:
            parts.append(f"sur 3 mois {v['var_3m']:+,.2f}")
        if v["var_12m"] is not None:
            parts.append(f"sur 12 mois {v['var_12m']:+,.2f}")
        lines.append(" | ".join(parts))
    if "inflation_12m" in ind:
        lines.append(f"Inflation sur 12 mois (CPI) : {ind['inflation_12m']:.1f} %")
    if "sahm" in ind:
        flag = " → SIGNAL DE RÉCESSION (règle de Sahm ≥ 0,5)" if ind["sahm"] >= 0.5 else ""
        lines.append(f"Indicateur de Sahm : {ind['sahm']:+.2f} point{flag}")
    if ind.get("courbe_inversee"):
        lines.append("Courbe des taux INVERSÉE (10 ans < 2 ans)")
    if errors:
        lines.append(f"(séries non mises à jour aujourd'hui : {', '.join(errors)})")
    lines.insert(0, f"Données FRED au {date.today().isoformat()} :")
    return "\n".join(lines)
