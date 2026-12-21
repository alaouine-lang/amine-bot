"""Tests des agents IA avec un faux client Claude (aucun appel réseau, aucun coût)."""

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Nvidia beats estimates as AI demand surges</title><link>http://a</link>
<pubDate>{d}</pubDate><source url="x">Reuters</source></item>
<item><title>Old news</title><link>http://b</link><pubDate>Mon, 01 Jan 2018 10:00:00 GMT</pubDate><source url="y">X</source></item>
</channel></rss>"""


class FakeMessages:
    def __init__(self, answers, calls):
        self.answers, self.calls = answers, calls

    def create(self, **kw):
        self.calls.append(kw)
        agent_schema = kw["output_config"]["format"]["schema"].get("properties", {})
        if "decisions" in agent_schema:
            payload = self.answers["committee"]
        elif "regime" in agent_schema:
            payload = self.answers["macro"]
        else:
            payload = dict(self.answers["news"])
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(payload))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0, cache_creation_input_tokens=0),
            stop_reason=self.answers.get("stop_reason", "end_turn"),
            model=kw["model"],
        )


class FakeClient:
    def __init__(self, answers):
        self.calls = []
        self.messages = FakeMessages(answers, self.calls)
        self.beta = SimpleNamespace(messages=FakeMessages(answers, self.calls))


ANSWERS = {
    "news": {"ticker": "X", "resume": "Résultats solides.", "sentiment": "positif", "catalyseur": "resultats",
             "risque_majeur": False, "raison_risque": "", "themes": ["ia", "resultats"], "titres_pertinents": 1},
    "macro": {"regime": "ralentissement", "confiance": "moyenne", "resume": "Marché sous pression <test>.",
              "risques": ["taux"], "secteurs_favorables": ["XLU"], "secteurs_defavorables": ["XLK"],
              "evenements_a_surveiller": ["Fed"]},
    "committee": {"decisions": [{"ticker": "AAPL", "decision": "confirmer", "niveau_risque": "faible",
                                 "justification": "Rien à signaler & tendance intacte."}],
                  "commentaire_global": "RAS."},
}


@pytest.fixture
def ai_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SWING_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AI_ENABLED", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("AI_MONTHLY_BUDGET", "150")
    return tmp_path


def fake_fetch(query, days=3, limit=10, session=None):
    from swing.ai.news import parse_rss
    from email.utils import format_datetime
    from datetime import datetime, timezone
    items = parse_rss(RSS.format(d=format_datetime(datetime.now(timezone.utc))))
    return items[:1]


def test_parse_rss_reads_title_source_date():
    from swing.ai.news import parse_rss
    items = parse_rss(RSS.format(d="Fri, 27 Nov 2026 10:00:00 GMT"))
    assert items[0].title.startswith("Nvidia")
    assert items[0].source == "Reuters"
    assert items[0].published.year == 2026


def test_news_agent_logs_results_and_cost(ai_env):
    from swing.ai.llm import LLM, spent_this_month
    from swing.ai.news import run_news
    client = FakeClient(ANSWERS)
    res = run_news(LLM(client), ["NVDA", "T"], fetch=fake_fetch)
    assert [r["ticker"] for r in res] == ["NVDA", "T"]
    assert (ai_env / "ai" / "news.csv").exists()
    # Haiku : pas de repli serveur, endpoint standard, sortie JSON imposée
    assert all(c["model"] == "claude-haiku-5-5" and "fallbacks" not in c for c in client.calls)
    assert client.calls[0]["output_config"]["format"]["type"] == "json_schema"
    expected = 2 * (1000 * 0.10 + 500 * 0.50) / 1e6
    assert spent_this_month() == pytest.approx(expected, rel=1e-3)


def test_opus_and_sonnet_use_server_fallback(ai_env):
    from swing.ai.committee import run_committee
    from swing.ai.llm import LLM
    client = FakeClient(ANSWERS)
    run_committee(LLM(client), "2026-11-30", {"AAPL": 0.1, "SPY": 0.5}, [])
    call = client.calls[-1]
    assert call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert (ai_env / "ai" / "committee.csv").exists()


def test_budget_blocks_calls(ai_env, monkeypatch):
    from swing.ai.llm import LLM, BudgetExceeded
    monkeypatch.setenv("AI_MONTHLY_BUDGET", "0")
    with pytest.raises(BudgetExceeded):
        LLM(FakeClient(ANSWERS)).call_json("x", "claude-haiku-5-5", "s", "p", {"type": "object", "required": []})


def test_refusal_and_truncation_raise(ai_env):
    from swing.ai.llm import LLM, AIError
    for reason in ("refusal", "max_tokens"):
        answers = dict(ANSWERS, stop_reason=reason)
        with pytest.raises(AIError):
            LLM(FakeClient(answers)).call_json("x", "claude-haiku-5-5", "s", "p", {"type": "object", "required": []})


def test_theme_acceleration_detected():
    from swing.ai.themes import accelerating
    idx = [f"2026-11-{d:02d}" for d in range(1, 16)]
    counts = pd.DataFrame({"ia": [2] * 14 + [3], "nucleaire_uranium": [0, 1] * 7 + [6]}, index=idx)
    alerts = accelerating(counts)
    assert [a["theme"] for a in alerts] == ["nucleaire_uranium"]
    assert accelerating(counts.iloc[:5]) == []  # pas assez d'historique


def test_pipeline_end_to_end_escapes_html(ai_env):
    from swing.ai import pipeline
    from swing.ai.llm import LLM
    idx = pd.bdate_range("2025-01-01", periods=300)
    rng = np.random.default_rng(0)
    close = pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.normal(0.001, 0.01, 300))) for t in ["SPY", "AAPL", "MSFT", "XLK", "XLU"]}, index=idx)
    text = pipeline.run_ai(close, idx[-1], {"AAPL": 10}, {"AAPL": 0.2, "SPY": 0.5}, signal=True,
                           llm=LLM(FakeClient(ANSWERS)), fetch=fake_fetch,
                           kalshi_fetch=fake_kalshi, fred_fetch=fake_fred)
    assert "Agents IA" in text and "Comité" in text and "Macro" in text
    assert "&lt;test&gt;" in text and "&amp;" in text  # texte des agents échappé pour Telegram
    assert "Coût IA ce mois" in text
    assert "presse inaccessible" not in text  # les fausses actualités ont bien été utilisées


def test_tests_make_no_network_calls(monkeypatch):
    """Garde-fou : aucun test ne doit contacter internet."""
    import requests

    def boom(*a, **k):
        raise AssertionError("appel réseau interdit dans les tests")

    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests, "post", boom)
    test_parse_rss_reads_title_source_date()


def test_pipeline_disabled_without_flag(monkeypatch):
    from swing.ai.pipeline import enabled
    monkeypatch.delenv("AI_ENABLED", raising=False)
    assert enabled()[0] is False


def test_split_message_respects_limit():
    from swing.live import split_message
    text = "\n".join(["x" * 100] * 100)
    chunks = split_message(text, limit=1000)
    assert all(len(c) <= 1000 for c in chunks)
    assert "\n".join(chunks) == text


# ---------- Kalshi ----------

KALSHI_PAYLOAD = {"events": [{
    "event_ticker": "KXCPIYOY-26DEC", "title": "CPI YoY in December",
    "markets": [
        {"ticker": "A30", "yes_sub_title": "Above 3.0%", "yes_bid_dollars": "0.99", "yes_ask_dollars": "1.00", "last_price_dollars": "0.99", "volume_fp": "100"},
        {"ticker": "A32", "yes_sub_title": "Above 3.2%", "yes_bid_dollars": "0.84", "yes_ask_dollars": "0.85", "last_price_dollars": "0.85", "volume_fp": "100"},
        {"ticker": "A33", "yes_sub_title": "Above 3.3%", "yes_bid_dollars": "0.47", "yes_ask_dollars": "0.48", "last_price_dollars": "0.48", "volume_fp": "100"},
        {"ticker": "A34", "yes_sub_title": "Above 3.4%", "yes_bid_dollars": "0.10", "yes_ask_dollars": "0.60", "last_price_dollars": "0.14", "volume_fp": "100"},
        {"ticker": "A35", "yes_sub_title": "Above 3.5%", "yes_bid_dollars": "0.00", "yes_ask_dollars": "0.90", "last_price_dollars": "0.00", "volume_fp": "0"},
    ]}]}


def fake_kalshi(series, session=None, limit=2):
    from swing.ai.kalshi import parse_events
    return parse_events(KALSHI_PAYLOAD, series) if series == "KXCPIYOY" else []


def fake_fred(series_id, session=None):
    idx = pd.date_range("2024-01-01", periods=30, freq="MS")
    return pd.Series(np.linspace(3.5, 4.2, 30), index=idx, name=series_id)


def test_kalshi_prices_use_tight_spread_or_last_trade():
    from swing.ai.kalshi import parse_events
    ms = {m.ticker: m for m in parse_events(KALSHI_PAYLOAD, "KXCPIYOY")}
    assert ms["A32"].prob == pytest.approx(0.845)       # fourchette serrée → milieu
    assert ms["A34"].prob == pytest.approx(0.14)        # fourchette large → dernier prix
    assert ms["A35"].prob is None                       # aucun échange, fourchette large → inconnu


def test_kalshi_median_and_filter():
    from swing.ai.kalshi import Market, implied_median, is_informative, parse_events
    ms = [m for m in parse_events(KALSHI_PAYLOAD, "KXCPIYOY") if m.prob is not None]
    assert "3.2%" in implied_median(ms)
    decided = [Market("S", "E", "t", "x", "Exactly 0 cuts", 0.99, 1), Market("S", "E", "t", "y", "Exactly 1 cut", 0.01, 1)]
    assert is_informative(decided) is False


def test_kalshi_big_moves_detected():
    from swing.ai.kalshi import big_moves
    h = pd.DataFrame([
        {"date": "2026-12-10", "serie": "KXFEDDECISION", "marche": "HIKE", "libelle": "Hike 25bps", "proba": 0.40},
        {"date": "2026-12-21", "serie": "KXFEDDECISION", "marche": "HIKE", "libelle": "Hike 25bps", "proba": 0.84},
        {"date": "2026-12-10", "serie": "KXCPIYOY", "marche": "A33", "libelle": "Above 3.3%", "proba": 0.45},
        {"date": "2026-12-21", "serie": "KXCPIYOY", "marche": "A33", "libelle": "Above 3.3%", "proba": 0.48},
    ])
    moves = big_moves(h)
    assert [m["marche"] for m in moves] == ["HIKE"]


def test_kalshi_snapshot_survives_errors(ai_env):
    from swing.ai.kalshi import snapshot
    def flaky(series, session=None, limit=2):
        if series == "KXFEDDECISION":
            raise ConnectionError("boom")
        return fake_kalshi(series)
    ms, errors = snapshot(fetch=flaky)
    assert ms and errors and (ai_env / "ai" / "kalshi.csv").exists()


# ---------- FRED ----------

def test_fred_parsers():
    from swing.ai.fred import parse_api_json, parse_fredgraph_csv
    s = parse_fredgraph_csv("observation_date,UNRATE\n2026-10-01,4.0\n2026-11-01,.\n2026-12-01,4.1\n", "UNRATE")
    assert list(s.values) == [4.0, 4.1]
    j = parse_api_json({"observations": [{"date": "2026-11-01", "value": "3.9"}, {"date": "2026-12-01", "value": "."}]}, "UNRATE")
    assert list(j.values) == [3.9]


def test_fred_indicators_sahm_and_inflation():
    from swing.ai.fred import indicators, summary_text
    idx = pd.date_range("2024-01-01", periods=24, freq="MS")
    un = pd.Series([3.6] * 18 + [3.8, 4.0, 4.2, 4.3, 4.4, 4.5], index=idx)
    cpi = pd.Series(np.linspace(300, 310, 24), index=idx)
    curve = pd.Series([-0.2] * 24, index=idx)
    ind = indicators({"UNRATE": un, "CPIAUCSL": cpi, "T10Y2Y": curve})
    assert ind["sahm"] >= 0.5 and ind["courbe_inversee"] is True
    assert ind["inflation_12m"] == pytest.approx((cpi.iloc[-1] / cpi.iloc[-13] - 1) * 100)
    txt = summary_text({"UNRATE": un, "CPIAUCSL": cpi, "T10Y2Y": curve})
    assert "SIGNAL DE RÉCESSION" in txt and "INVERSÉE" in txt


def test_fred_falls_back_to_cache(ai_env):
    from swing.ai.fred import load_all
    data, err = load_all(fake_fred)
    assert "UNRATE" in data and not err
    def down(sid, session=None):
        raise ConnectionError("FRED indisponible")
    data2, err2 = load_all(down)
    assert "UNRATE" in data2 and len(err2) == len(data2)


# ---------- Bilan des agents ----------

def _prices_for_eval():
    idx = pd.bdate_range("2026-01-01", periods=80)
    def df(daily):
        c = 100 * np.cumprod(np.full(80, 1 + daily))
        return pd.DataFrame({"Open": c, "High": c, "Low": c, "Close": c, "Volume": 1.0}, index=idx)
    return idx, {"SPY": df(0.0), "GOOD": df(0.004), "BAD": df(-0.004)}


def test_forward_return_starts_at_next_open():
    from swing.ai.evaluation import forward_return
    idx, p = _prices_for_eval()
    ret, start, end = forward_return(p["GOOD"], idx[10], days=5)
    assert start == idx[11] and end == idx[15]
    assert ret == pytest.approx(p["GOOD"]["Close"].iloc[15] / p["GOOD"]["Open"].iloc[11] - 1)
    assert forward_return(p["GOOD"], idx[78], days=5) is None  # pas assez de recul


def test_committee_evaluation_detects_useful_vetos():
    from swing.ai.evaluation import evaluate_committee, report
    idx, p = _prices_for_eval()
    c = pd.DataFrame([
        {"date_signal": idx[5].date().isoformat(), "ticker": "GOOD", "decision": "confirmer", "poids": 0.1},
        {"date_signal": idx[5].date().isoformat(), "ticker": "BAD", "decision": "veto_suggere", "poids": 0.1},
        {"date_signal": idx[30].date().isoformat(), "ticker": "GOOD", "decision": "confirmer", "poids": 0.1},
    ])
    ev = evaluate_committee(c, p)
    assert ev["par_decision"]["veto_suggere"]["vs_spy_moyen"] < 0 < ev["par_decision"]["confirmer"]["vs_spy_moyen"]
    assert ev["impact_vetos"] > 0  # éviter BAD aurait rapporté
    assert "trop peu pour conclure" in report(ev, {"n": 0})


def test_news_evaluation_correlation():
    from swing.ai.evaluation import evaluate_news
    idx, p = _prices_for_eval()
    rows = []
    for i in range(0, 40, 2):
        rows.append({"date": idx[i].date().isoformat(), "ticker": "GOOD", "sentiment": "positif", "risque_majeur": False})
        rows.append({"date": idx[i].date().isoformat(), "ticker": "BAD", "sentiment": "negatif", "risque_majeur": True})
    ev = evaluate_news(pd.DataFrame(rows), p)
    h5 = ev["horizons"][5]
    assert h5["correlation"] > 0.8  # 2 niveaux de sentiment seulement : le maximum théorique est ~0,89
    assert h5["risque_vs_spy"] < 0 < h5["autres_vs_spy"]
