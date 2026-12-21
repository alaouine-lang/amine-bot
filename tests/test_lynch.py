"""Tests de la poche Peter Lynch sur des comptes fictifs (aucun appel réseau)."""

import math

import numpy as np
import pandas as pd
import pytest

from swing import lynch


def fact(val, end, filed, accn, start=None, form="10-K"):
    f = {"val": val, "end": end, "filed": filed, "accn": accn, "form": form}
    if start:
        f["start"] = start
    return f


def eps_facts(values_by_year, filed, accn):
    """Rapport annuel présentant 3 exercices (comme un vrai 10-K)."""
    return [fact(v, f"{y}-12-31", filed, accn, start=f"{y}-01-01") for y, v in values_by_year.items()]


def make_facts(eps_reports, debt=100.0, equity=1000.0, inventory=None, revenue=None):
    usd = lambda items: {"units": {"USD": items}}
    g = {"EarningsPerShareDiluted": {"units": {"USD/shares": sum(eps_reports, [])}},
         "LongTermDebtNoncurrent": usd([fact(debt, "2019-12-31", "2020-02-15", "a1")]),
         "StockholdersEquity": usd([fact(equity, "2019-12-31", "2020-02-15", "a1")])}
    if inventory:
        g["InventoryNet"] = usd([fact(v, f"{y}-12-31", "2020-02-15", "a1") for y, v in inventory.items()])
    if revenue:
        g["Revenues"] = usd([fact(v, f"{y}-12-31", "2020-02-15", "a1", start=f"{y}-01-01") for y, v in revenue.items()])
    return {"facts": {"us-gaap": g}}


GOOD = make_facts([eps_facts({2017: 2.0, 2018: 2.4, 2019: 2.88}, "2020-02-15", "a1")])


def no_split(d):
    return 1.0


def test_metrics_growth_pe_peg():
    m = lynch.metrics_at(GOOD, pd.Timestamp("2020-06-30"), price_adj=43.2, split_factor_after=no_split)
    assert m.eps_growth == pytest.approx(0.20)      # 2,00 → 2,88 en 2 ans = +20 %/an
    assert m.pe == pytest.approx(43.2 / 2.88)       # PER 15
    assert m.peg == pytest.approx(15 / 20)          # PEG 0,75
    assert m.debt_equity == pytest.approx(0.1)
    assert lynch.passes(m)


def test_no_lookahead_before_publication():
    assert lynch.metrics_at(GOOD, pd.Timestamp("2020-02-14"), 43.2, no_split) is None


def test_later_restatement_not_used_before_filed():
    restated = make_facts([
        eps_facts({2017: 2.0, 2018: 2.4, 2019: 2.88}, "2020-02-15", "a1"),
        eps_facts({2017: 2.0, 2018: 2.4, 2019: 1.00}, "2020-09-01", "a2"),  # révision publiée plus tard
    ])
    before = lynch.metrics_at(restated, pd.Timestamp("2020-06-30"), 43.2, no_split)
    after = lynch.metrics_at(restated, pd.Timestamp("2020-10-01"), 43.2, no_split)
    assert before.eps == pytest.approx(2.88) and after.eps == pytest.approx(1.00)


def test_split_after_publication_is_neutralised():
    # Division 4 pour 1 en 2021 : Yahoo affiche aujourd'hui 43,2 / 4 = 10,8 pour la date de 2020
    f = lynch.split_factor_fn(pd.Series({pd.Timestamp("2021-08-01"): 4.0}))
    m = lynch.metrics_at(GOOD, pd.Timestamp("2020-06-30"), price_adj=10.8, split_factor_after=f)
    assert m.pe == pytest.approx(15.0)


def test_filters_reject_debt_inventory_and_negative_eps():
    heavy = make_facts([eps_facts({2017: 2.0, 2018: 2.4, 2019: 2.88}, "2020-02-15", "a1")], debt=2000.0)
    stock = make_facts([eps_facts({2017: 2.0, 2018: 2.4, 2019: 2.88}, "2020-02-15", "a1")],
                       inventory={2018: 100.0, 2019: 150.0}, revenue={2018: 1000.0, 2019: 1050.0})
    loss = make_facts([eps_facts({2017: -1.0, 2018: 2.4, 2019: 2.88}, "2020-02-15", "a1")])
    when = pd.Timestamp("2020-06-30")
    assert not lynch.passes(lynch.metrics_at(heavy, when, 43.2, no_split))   # dette/FP = 2
    assert not lynch.passes(lynch.metrics_at(stock, when, 43.2, no_split))   # stocks +50 %, ventes +5 %
    assert lynch.metrics_at(loss, when, 43.2, no_split) is None              # perte sur un exercice


def test_select_ranks_by_peg_and_caps_sector(monkeypatch):
    monkeypatch.setattr(lynch, "group_of", lambda t: "tech")
    when = pd.Timestamp("2020-06-30")
    facts = {f"T{i}": GOOD for i in range(5)}
    raw = pd.DataFrame({f"T{i}": [30.0 + i] for i in range(5)}, index=[when])
    w, table = lynch.select(when, facts, raw, {})
    assert list(w) == ["T0", "T1"]                  # 2 par secteur au maximum, PEG le plus bas d'abord
    assert all(v == pytest.approx(0.1) for v in w.values())
    assert table["retenu"].all()


def test_annual_facts_prefers_first_concept_and_skips_quarters():
    f = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [fact(10.0, "2019-12-31", "2020-02-15", "a", start="2019-01-01"),
                                       fact(3.0, "2019-12-31", "2020-02-15", "a", start="2019-10-01")]}},
        "SalesRevenueNet": {"units": {"USD": [fact(99.0, "2019-12-31", "2020-02-15", "a", start="2019-01-01")]}},
    }}}
    df = lynch.annual_facts(f, ["Revenues", "SalesRevenueNet"], "USD", flow=True)
    assert list(df["val"]) == [10.0]


def test_missing_user_agent_is_explicit(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(RuntimeError, match="SEC_USER_AGENT"):
        lynch.sec_user_agent()


# ---------- Portefeuille fictif Lynch ----------

def _market(n=120, start="2026-09-01"):
    idx = pd.bdate_range(start, periods=n)
    def df(drift):
        c = 100 * np.cumprod(np.full(n, 1 + drift))
        return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1e6}, index=idx)
    return idx, {"SPY": df(0.0005), "AAPL": df(0.001), "MSFT": df(0.002), "TLT": df(0.0), "IEF": df(0.0), "GLD": df(0.0)}


def test_lynch_paper_initial_selection_then_quarterly(tmp_path, monkeypatch):
    from swing import lynch_live

    monkeypatch.setenv("SWING_DATA_DIR", str(tmp_path))
    idx, data = _market()
    calls = []

    def fake_selector(day, d):
        calls.append(day)
        return {"AAPL": 0.1, "MSFT": 0.1}, pd.DataFrame([{"ticker": "AAPL", "retenu": True}])

    def upto(i):
        return {t: df.iloc[: i + 1] for t, df in data.items()}

    first = 10  # pas une fin de trimestre
    rep, st = lynch_live.run_lynch_daily(upto(first), capital=50_000, selector=fake_selector)
    assert rep.signal and st.pending and st.book == "paper_lynch"           # sélection initiale immédiate
    rep2, st2 = lynch_live.run_lynch_daily(upto(first + 1), capital=50_000, selector=fake_selector)
    assert rep2.fills and set(st2.positions) == {"AAPL", "MSFT"} and not rep2.signal
    qe = [i for i, d in enumerate(idx) if lynch_live.is_quarter_end(d) and i > first][0]
    rep3, _ = lynch_live.run_lynch_daily(upto(qe), capital=50_000, selector=fake_selector)
    assert rep3.signal and len(calls) == 2                                   # nouvelle sélection en fin de trimestre
    assert (tmp_path / "paper_lynch" / "equity.csv").exists()
    assert not (tmp_path / "paper" / "state.json").exists()                 # le portefeuille principal n'est pas touché


def test_lynch_paper_survives_selector_error(tmp_path, monkeypatch):
    from swing import lynch_live

    monkeypatch.setenv("SWING_DATA_DIR", str(tmp_path))
    _, data = _market(30)

    def broken(day, d):
        raise RuntimeError("SEC indisponible")

    rep, st = lynch_live.run_lynch_daily(data, capital=50_000, selector=broken)
    assert rep.error and not rep.signal and st.pending is None
    assert "Sélection impossible" in rep.message(st)
