"""Bilan des agents IA : leurs avis ont-ils de la valeur ?

On compare chaque avis à ce que l'action a RÉELLEMENT fait ensuite, par rapport au S&P 500 :
  - Comité : les positions « vetoées » ou « en alerte » ont-elles fait moins bien que les
    positions confirmées ? Combien le portefeuille aurait-il gagné ou perdu en suivant les vetos ?
  - Actualités : les titres jugés négatifs ou à risque ont-ils ensuite moins bien fait que les autres ?

Règles : performance mesurée à partir de l'ouverture qui SUIT l'avis (pas d'avantage injuste),
et conclusion seulement à partir d'un nombre minimum d'observations.
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from .llm import ai_dir

MIN_OBS = 20            # en dessous, pas de conclusion
SENTIMENT_SCORE = {"tres_negatif": -2, "negatif": -1, "neutre": 0, "positif": 1, "tres_positif": 2}


def spearman(a: pd.Series, b: pd.Series) -> float:
    """Corrélation de rang (sans dépendre de scipy) : corrélation de Pearson des rangs."""
    if a.nunique() < 2 or b.nunique() < 2:
        return float("nan")
    return float(a.rank().corr(b.rank()))


def forward_return(df: pd.DataFrame, after: pd.Timestamp, days: int | None = None,
                   until: pd.Timestamp | None = None) -> tuple[float, pd.Timestamp, pd.Timestamp] | None:
    """Rendement de l'ouverture de la séance qui suit `after` jusqu'à la clôture `days` séances plus tard
    (ou jusqu'à la dernière séance ≤ `until`). None si les données manquent."""
    fut = df[df.index > after]
    if fut.empty:
        return None
    start_day, start_px = fut.index[0], float(fut["Open"].iloc[0])
    if until is not None:
        window = fut[fut.index <= until]
    else:
        window = fut.iloc[:days]
        if days is not None and len(window) < days:
            return None  # pas encore assez de recul
    if window.empty or start_px <= 0:
        return None
    end_day, end_px = window.index[-1], float(window["Close"].iloc[-1])
    return end_px / start_px - 1.0, start_day, end_day


def _excess(prices: dict[str, pd.DataFrame], ticker: str, after, days=None, until=None, bench="SPY"):
    if ticker not in prices or bench not in prices:
        return None
    r = forward_return(prices[ticker], pd.Timestamp(after), days, until)
    if r is None:
        return None
    ret, start, end = r
    b = forward_return(prices[bench], pd.Timestamp(after), until=end)
    if b is None:
        return None
    return ret, ret - b[0]


def evaluate_committee(committee: pd.DataFrame, prices: dict[str, pd.DataFrame]) -> dict:
    """Chaque décision est mesurée jusqu'au signal mensuel suivant (ou 21 séances au plus)."""
    if committee.empty:
        return {"n": 0}
    c = committee.copy()
    c["date_signal"] = pd.to_datetime(c["date_signal"])
    signals = sorted(c["date_signal"].unique())
    rows = []
    for _, r in c.iterrows():
        later = [s for s in signals if s > r["date_signal"]]
        until = pd.Timestamp(later[0]) if later else None
        res = _excess(prices, r["ticker"], r["date_signal"], days=None if until is not None else 21, until=until)
        if res is None:
            continue
        rows.append({"date_signal": r["date_signal"], "ticker": r["ticker"], "decision": r["decision"],
                     "poids": float(r.get("poids", 0) or 0), "rendement": res[0], "vs_spy": res[1]})
    df = pd.DataFrame(rows)
    if df.empty:
        return {"n": 0}
    groups = {}
    for dec, g in df.groupby("decision"):
        groups[dec] = {"n": len(g), "rendement_moyen": g["rendement"].mean(), "vs_spy_moyen": g["vs_spy"].mean(),
                       "bat_spy": float((g["vs_spy"] > 0).mean())}
    vetoed = df[df["decision"] == "veto_suggere"]
    # Suivre un veto = garder en cash la part prévue pour cette position : effet = -(poids × rendement)
    impact = float(-(vetoed["poids"] * vetoed["rendement"]).sum()) if not vetoed.empty else 0.0
    return {"n": len(df), "par_decision": groups, "impact_vetos": impact, "detail": df}


def evaluate_news(news: pd.DataFrame, prices: dict[str, pd.DataFrame], horizons=(5, 20)) -> dict:
    if news.empty:
        return {"n": 0}
    out = {"n": len(news), "horizons": {}}
    for h in horizons:
        rows = []
        for _, r in news.iterrows():
            res = _excess(prices, r["ticker"], r["date"], days=h)
            if res is None:
                continue
            rows.append({"sentiment": r.get("sentiment"), "score": SENTIMENT_SCORE.get(r.get("sentiment"), 0),
                         "risque": str(r.get("risque_majeur")) == "True", "vs_spy": res[1]})
        df = pd.DataFrame(rows)
        if df.empty:
            out["horizons"][h] = {"n": 0}
            continue
        by_sent = {s: {"n": len(g), "vs_spy_moyen": g["vs_spy"].mean()} for s, g in df.groupby("sentiment")}
        risk = df[df["risque"]]
        corr = spearman(df["score"], df["vs_spy"])
        out["horizons"][h] = {
            "n": len(df), "par_sentiment": by_sent, "correlation": corr,
            "risque_n": len(risk), "risque_vs_spy": float(risk["vs_spy"].mean()) if len(risk) else float("nan"),
            "autres_vs_spy": float(df.loc[~df["risque"], "vs_spy"].mean()) if (~df["risque"]).any() else float("nan"),
        }
    return out


def _p(x) -> str:
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.1f} %"


def report(committee_eval: dict, news_eval: dict) -> str:
    lines = [f"# Bilan des agents IA — {date.today().isoformat()}", "",
             f"Conclusions seulement à partir de {MIN_OBS} observations. Rendements mesurés à partir de "
             "l'ouverture qui suit l'avis, comparés au S&P 500 sur la même période.", ""]

    lines.append("## Comité (fin de mois)")
    if committee_eval.get("n", 0) == 0:
        lines.append("Aucune décision mesurable pour l'instant.")
    else:
        lines += ["| Décision | Nombre | Rendement moyen | Écart moyen vs SPY | Bat le SPY |", "|---|---|---|---|---|"]
        for dec, g in committee_eval["par_decision"].items():
            lines.append(f"| {dec} | {g['n']} | {_p(g['rendement_moyen'])} | {_p(g['vs_spy_moyen'])} | {g['bat_spy']:.0%} |")
        lines.append(f"\nEffet cumulé si les vetos avaient été suivis (part du capital) : **{_p(committee_eval['impact_vetos'])}**")
        n_veto = committee_eval["par_decision"].get("veto_suggere", {}).get("n", 0)
        if n_veto < MIN_OBS:
            lines.append(f"→ Seulement {n_veto} veto(s) : **trop peu pour conclure**.")
        else:
            conf = committee_eval["par_decision"].get("confirmer", {})
            veto = committee_eval["par_decision"]["veto_suggere"]
            useful = veto["vs_spy_moyen"] < conf.get("vs_spy_moyen", 0)
            lines.append("→ Les vetos ont repéré des positions plus faibles : le comité semble utile."
                         if useful else "→ Les positions vetoées n'ont pas fait moins bien : le comité n'apporte pas de valeur mesurable.")

    lines.append("\n## Actualités (chaque soir)")
    if news_eval.get("n", 0) == 0:
        lines.append("Aucune analyse d'actualité mesurable pour l'instant.")
    else:
        for h, res in news_eval["horizons"].items():
            if res.get("n", 0) == 0:
                lines.append(f"\n**À {h} séances** : pas encore assez de recul.")
                continue
            lines.append(f"\n**À {h} séances** ({res['n']} observations) — corrélation sentiment / performance : "
                         f"{res['correlation']:+.2f}" if not math.isnan(res["correlation"]) else
                         f"\n**À {h} séances** ({res['n']} observations)")
            lines += ["| Sentiment | Nombre | Écart moyen vs SPY |", "|---|---|---|"]
            for s in ["tres_negatif", "negatif", "neutre", "positif", "tres_positif"]:
                if s in res["par_sentiment"]:
                    g = res["par_sentiment"][s]
                    lines.append(f"| {s} | {g['n']} | {_p(g['vs_spy_moyen'])} |")
            lines.append(f"Titres signalés à risque : {res['risque_n']} — écart moyen {_p(res['risque_vs_spy'])} "
                         f"(autres : {_p(res['autres_vs_spy'])})")
            if res["n"] < MIN_OBS:
                lines.append("→ **Trop peu d'observations pour conclure.**")
            elif not math.isnan(res["correlation"]):
                c = res["correlation"]
                lines.append("→ Lien positif : le sentiment des agents aide à anticiper." if c > 0.1 else
                             "→ Lien négatif : le marché a fait l'inverse du sentiment des agents." if c < -0.1 else
                             "→ Pas de lien net entre le sentiment des agents et la suite.")
    lines.append("\nRappel : quelques mois de données ne suffisent pas à prouver une valeur durable.")
    return "\n".join(lines) + "\n"


def run_report(prices: dict[str, pd.DataFrame]) -> tuple[str, str]:
    d = ai_dir()
    committee = pd.read_csv(d / "committee.csv") if (d / "committee.csv").exists() else pd.DataFrame()
    news = pd.read_csv(d / "news.csv") if (d / "news.csv").exists() else pd.DataFrame()
    text = report(evaluate_committee(committee, prices), evaluate_news(news, prices))
    path = d / f"bilan_{date.today().isoformat()}.md"
    path.write_text(text, encoding="utf-8")
    return text, str(path)
