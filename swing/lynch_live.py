"""Portefeuille fictif « Peter Lynch », suivi chaque soir en OBSERVATION (aucun ordre réel).

Indépendant du paper trading principal : dossier data/paper_lynch/.
  - première exécution : sélection initiale immédiate (pour avoir des observations pendant le test) ;
  - ensuite : nouvelle sélection le dernier jour de bourse de chaque trimestre ;
  - exécution simulée à l'ouverture suivante, comme le portefeuille principal.
Nécessite SEC_USER_AGENT dans .env (les comptes SEC sont gardés en cache 7 jours).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from . import universe as U
from .live import (PaperState, _append_csv, execute_pending, is_month_end, paper_dir, planned_orders,
                   portfolio_value)
from .portfolio import build_panel

BOOK = "paper_lynch"


def is_quarter_end(day: pd.Timestamp) -> bool:
    return is_month_end(day) and day.month in (3, 6, 9, 12)


def default_selector(day: pd.Timestamp, data: dict[str, pd.DataFrame]) -> tuple[dict[str, float], pd.DataFrame]:
    from .lynch import load_facts, load_raw_close, load_splits, select, stock_universe

    tickers = [t for t in stock_universe() if t in data]
    facts, _ = load_facts(tickers)
    raw = load_raw_close(sorted(facts))
    splits = load_splits(sorted(facts))
    return select(day, facts, raw, splits)


@dataclass
class LynchReport:
    day: pd.Timestamp
    value: float
    spy_value: float | None
    fills: list[dict]
    signal: bool
    targets: dict[str, float] | None
    orders: list[dict]
    error: str | None = None

    def message(self, state: PaperState) -> str:
        perf = self.value / state.initial_capital - 1
        lines = [f"\n<b>📚 Poche Peter Lynch</b> (observation) : {self.value:,.0f} $ ({perf:+.1%} depuis le {state.start_date})"]
        if self.spy_value is not None:
            lines.append(f"S&P 500 sur la même période : {self.spy_value / state.initial_capital - 1:+.1%}")
        if self.fills:
            lines.append("Exécuté ce matin : " + ", ".join(f"{f['action']} {f['quantite']} {f['ticker']}" for f in self.fills))
        if self.signal and self.targets is not None:
            if self.targets:
                lines.append("🔔 Nouvelle sélection trimestrielle : " + ", ".join(sorted(self.targets)))
            else:
                lines.append("🔔 Nouvelle sélection trimestrielle : aucune action ne remplit les critères (cash)")
        if self.error:
            lines.append(f"⚠️ Sélection impossible ce soir : {self.error}")
        return "\n".join(lines)


def run_lynch_daily(data: dict[str, pd.DataFrame], capital: float = 50_000.0, force_signal: bool = False,
                    selector=default_selector) -> tuple[LynchReport, PaperState]:
    state = PaperState.load(capital, book=BOOK)
    open_, close = build_panel(data, U.BENCHMARK)
    day = close.index[-1]
    if state.start_date is None:
        state.start_date = day.date().isoformat()
        state.spy_start = float(close.at[day, "SPY"])

    fills = execute_pending(state, open_, day)

    first = state.last_signal_date is None
    signal = (is_quarter_end(day) or force_signal or first) and state.last_signal_date != day.date().isoformat()
    targets, orders, error = None, [], None
    if signal:
        try:
            targets, table = selector(day, data)
            orders = planned_orders(state, targets, close.loc[day])
            state.pending = {"signal_date": day.date().isoformat(), "weights": targets}
            state.last_signal_date = day.date().isoformat()
            if table is not None and not table.empty:
                table.to_csv(paper_dir(BOOK) / f"selection_{day.date().isoformat()}.csv", index=False)
            (paper_dir(BOOK) / f"orders_{day.date().isoformat()}.json").write_text(
                json.dumps({"signal_date": day.date().isoformat(), "targets": targets, "orders": orders}, indent=2),
                encoding="utf-8")
        except Exception as exc:  # comptes SEC indisponibles, identité manquante…
            error = f"{type(exc).__name__} — {str(exc)[:160]}"
            signal, targets = False, None

    value = portfolio_value(state, close.loc[day])
    spy_value = state.initial_capital * float(close.at[day, "SPY"]) / state.spy_start if state.spy_start else None
    eq_path = paper_dir(BOOK) / "equity.csv"
    if not eq_path.exists() or day.date().isoformat() not in eq_path.read_text():
        _append_csv(eq_path, [{"date": day.date().isoformat(), "valeur": round(value, 2),
                               "spy_equivalent": round(spy_value, 2) if spy_value else None}])
    state.save()
    return LynchReport(day, value, spy_value, fills, signal, targets, orders, error), state
