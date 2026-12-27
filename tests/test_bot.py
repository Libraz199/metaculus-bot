"""
Prova completa del bot senza spendere: un finto server di Claude risponde alle
richieste HTTP vere che il bot costruisce (ricerca web, ragionamento esteso,
lettura delle risposte), su una domanda di ogni tipo.
"""

import asyncio
import json
import re
import statistics
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from forecasting_tools import (
    BinaryQuestion,
    DateQuestion,
    ForecastReport,
    MultipleChoiceQuestion,
    NumericQuestion,
    PredictedOptionList,
)

import bot_claude
import configurazione as cfg
from integrations.keenable_searcher import KeenableSearcher
from spesa import ContatoreCosti

PREZZI = {  # dollari per token: ingresso, uscita
    "claude-fable-5-2": (8e-6, 40e-6),
    "claude-opus-5-5": (4e-6, 20e-6),
    "claude-sonnet-5-5": (2e-6, 10e-6),
    "claude-haiku-5-5": (0.1e-6, 0.5e-6),
}
PROBABILITA_PER_MODELLO = {"claude-fable-5-2": 0.25, "claude-opus-5-5": 0.30, "claude-sonnet-5-5": 0.40, "claude-haiku-5-5": 0.50}


class FintoClaude:
    """Risponde come l'API di Claude e annota ogni richiesta e il suo costo atteso."""

    def __init__(self) -> None:
        self.richieste: list[dict] = []
        self.costo_atteso = 0.0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        corpo = json.loads(request.content)
        self.richieste.append(corpo)
        modello = corpo["model"]
        testo = _testo_prompt(corpo)
        ricerche = 0
        if any(t.get("name") == "web_search" for t in corpo.get("tools", [])):
            contenuto = [
                {"type": "text", "text": "Searching."},
                {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "q"}},
                {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [
                    {"type": "web_search_result", "url": "https://example.com", "title": "Ex", "encrypted_content": "e", "page_age": "1 day"}]},
                {"type": "text", "text": "\n1. Current status: nothing has changed (Reuters, 2026-12-10)."},
            ]
            ingresso, uscita, ricerche = 30000, 2000, 3
        elif "You are a data analyst helping to convert text into structured data" in testo:
            json_finale = re.search(r"FINAL_JSON: (.+)", testo).group(1)
            contenuto = [{"type": "text", "text": json_finale}]
            ingresso, uscita = 3000, 200
        elif "Please summarize the following research" in testo:
            contenuto = [{"type": "text", "text": "Short summary of the research."}]
            ingresso, uscita = 4000, 300
        else:
            contenuto = [
                {"type": "thinking", "thinking": "thinking...", "signature": "sig"},
                {"type": "text", "text": _risposta_previsione(testo, modello)},
            ]
            ingresso, uscita = 8000, 6000
        p_in, p_out = PREZZI[modello]
        self.costo_atteso += ingresso * p_in + uscita * p_out + ricerche * 0.01
        uso = {"input_tokens": ingresso, "output_tokens": uscita}
        if ricerche:
            uso["server_tool_use"] = {"web_search_requests": ricerche}
        return httpx.Response(200, json={
            "id": f"msg_{len(self.richieste)}", "type": "message", "role": "assistant",
            "model": modello, "content": contenuto, "stop_reason": "end_turn",
            "stop_sequence": None, "usage": uso,
        })

    def previsioni_per_modello(self) -> dict[str, int]:
        conteggio: dict[str, int] = {}
        for corpo in self.richieste:
            if "thinking" in corpo and not corpo.get("tools"):
                conteggio[corpo["model"]] = conteggio.get(corpo["model"], 0) + 1
        return conteggio


def _testo_prompt(corpo: dict) -> str:
    parti = []
    for messaggio in corpo.get("messages", []):
        contenuto = messaggio["content"]
        if isinstance(contenuto, str):
            parti.append(contenuto)
        else:
            parti.extend(b.get("text", "") for b in contenuto)
    return "\n".join(parti)


def _risposta_previsione(prompt: str, modello: str) -> str:
    if 'Probability: ZZ%' in prompt:
        p = PROBABILITA_PER_MODELLO[modello]
        return f"Reasoning.\nProbability: {round(p * 100)}%\nFINAL_JSON: " + json.dumps({"prediction_in_decimal": p})
    if "The options are:" in prompt:
        opzioni = eval(re.search(r"The options are: (\[.*?\])", prompt).group(1))  # lista python nel prompt
        # Il primo previsore mette 0 sull'ultima opzione: il limite agli estremi la deve alzare.
        valori = [0.7, 0.3] + [0.0] * (len(opzioni) - 2)
        righe = "\n".join(f"{o}: {v}" for o, v in zip(opzioni, valori))
        dati = {"predicted_options": [{"option_name": o, "probability": v} for o, v in zip(opzioni, valori)]}
        return f"{righe}\nFINAL_JSON: " + json.dumps(dati)
    percentili = [0.1, 0.2, 0.4, 0.6, 0.8, 0.9]
    if "YYYY-MM-DD" in prompt:
        inizio = datetime(2027, 3, 1, tzinfo=timezone.utc)
        dati = [{"percentile": p, "value": (inizio + timedelta(days=60 * i)).isoformat()} for i, p in enumerate(percentili)]
        return "Dates.\nFINAL_JSON: " + json.dumps(dati)
    # Numerica: valori tra i limiti scritti nel prompt.
    numeri = [float(n.replace(",", "")) for n in re.findall(r"(?:lower|higher) than (-?[\d,.]+)", prompt)]
    basso, alto = min(numeri), max(numeri)
    dati = [{"percentile": p, "value": basso + (alto - basso) * (0.2 + 0.6 * i / 5)} for i, p in enumerate(percentili)]
    return "Numbers.\nFINAL_JSON: " + json.dumps(dati)


@pytest.fixture
def keenable_finto(monkeypatch):
    chiamate = []

    def cerca(self, query):
        chiamate.append(query)
        return [{"title": "Notizia", "url": "https://example.org/n", "description": "Snippet"}]

    monkeypatch.setattr(KeenableSearcher, "_search", cerca)
    return chiamate


def _crea_bot(contatore, limite=100.0, livello=cfg.STAGIONALE_FORTE):
    return bot_claude.BotClaude(
        livello=livello,
        contatore=contatore,
        limite_spesa_usd=limite,
        publish_reports_to_metaculus=False,
        folder_to_save_reports_to=None,
        skip_previously_forecasted_questions=False,
        extra_metadata_in_explanation=False,
    )


def test_giro_completo_su_tutti_i_tipi_di_domanda(domande, keenable_finto):
    claude = FintoClaude()
    contatore = ContatoreCosti().installa()
    bot = _crea_bot(contatore)
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = claude
        rapporti = asyncio.run(bot.forecast_questions(domande, return_exceptions=True))

    errori = [r for r in rapporti if isinstance(r, BaseException)]
    assert not errori, errori
    assert len(rapporti) == len(domande) == 5
    assert len(keenable_finto) == 5  # seconda fonte usata per ogni domanda

    per_tipo = {type(r.question).__name__: r for r in rapporti}
    # Mediana di 0.25 (Fable), 0.30 (Opus), 0.40 (Sonnet)
    assert per_tipo["BinaryQuestion"].prediction == pytest.approx(0.30)
    opzioni = per_tipo["MultipleChoiceQuestion"].prediction.predicted_options
    assert sum(o.probability for o in opzioni) == pytest.approx(1.0)
    assert min(o.probability for o in opzioni) >= 0.009  # nessuna opzione a zero
    for tipo in ("NumericQuestion", "DiscreteQuestion", "DateQuestion"):
        cdf = per_tipo[tipo].prediction.cdf
        valori = [p.percentile for p in cdf]
        assert valori == sorted(valori), tipo

    # Ogni domanda: una previsione con Fable, una con Opus e una con Sonnet, con ragionamento esteso.
    assert claude.previsioni_per_modello() == {
        "claude-fable-5-2": 5, "claude-opus-5-5": 5, "claude-sonnet-5-5": 5,
    }
    previsioni = [c for c in claude.richieste if "thinking" in c and not c.get("tools")]
    assert all(c["thinking"]["type"] == "adaptive" for c in previsioni)
    assert all(c["output_config"]["effort"] == "high" for c in previsioni)
    ricerche = [c for c in claude.richieste if c.get("tools")]
    assert len(ricerche) == 5
    assert all(c["tools"][0]["type"] == "web_search_20250305" and c["tools"][0]["max_uses"] == 5 for c in ricerche)

    # La spesa contata è quella vera, non il doppio.
    assert contatore.totale_usd == pytest.approx(claude.costo_atteso, rel=1e-6)
    assert contatore.ricerche_web == 15


def test_la_ricerca_contiene_tutte_le_fonti(domande, keenable_finto):
    claude = FintoClaude()
    bot = _crea_bot(ContatoreCosti().installa())
    binaria = next(d for d in domande if isinstance(d, BinaryQuestion))
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = claude
        ricerca = asyncio.run(bot.run_research(binaria))
    assert "## Source: Claude web search" in ricerca
    assert "## Source: Keenable web search" in ricerca
    assert "AskNews" not in ricerca  # senza chiavi AskNews non viene usato
    prompt = _testo_prompt(claude.richieste[0])
    assert "still OPEN" in prompt and "Base rates" in prompt


def test_se_una_fonte_cade_le_altre_bastano(domande, monkeypatch):
    def guasto(self, query):
        raise TimeoutError("Keenable non risponde")

    monkeypatch.setattr(KeenableSearcher, "_search", guasto)
    claude = FintoClaude()
    bot = _crea_bot(ContatoreCosti().installa())
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = claude
        ricerca = asyncio.run(bot.run_research(domande[0]))
    assert "Claude web search" in ricerca and "Keenable" not in ricerca


def test_il_tetto_ferma_le_domande_successive(domande, keenable_finto):
    claude = FintoClaude()
    contatore = ContatoreCosti().installa()
    bot = _crea_bot(contatore, limite=0.05)
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = claude
        rapporti = asyncio.run(bot.forecast_questions(domande, return_exceptions=True))
    fatte = [r for r in rapporti if isinstance(r, ForecastReport)]
    fermate = [r for r in rapporti if isinstance(r, BaseException)]
    # Il costo arriva con un attimo di ritardo: al massimo una domanda oltre il limite.
    assert 1 <= len(fatte) <= 2
    assert len(fermate) == 5 - len(fatte)
    assert all("BudgetEsaurito" in str(e) for e in fermate)


def test_limiti_agli_estremi(domande):
    binaria = next(d for d in domande if isinstance(d, BinaryQuestion))
    assert bot_claude.limita_estremi(0.999, binaria) == pytest.approx(0.98)
    assert bot_claude.limita_estremi(0.001, binaria) == pytest.approx(0.02)
    assert bot_claude.limita_estremi(0.5, binaria) == 0.5
    multipla = next(d for d in domande if isinstance(d, MultipleChoiceQuestion))
    lista = PredictedOptionList(predicted_options=[
        {"option_name": "A", "probability": 1.0},
        {"option_name": "B", "probability": 0.0},
        {"option_name": "C", "probability": 0.0},
    ])
    risultato = bot_claude.limita_estremi(lista, multipla)
    valori = [o.probability for o in risultato.predicted_options]
    assert sum(valori) == pytest.approx(1.0) and min(valori) > 0.009


def test_una_domanda_per_tipo(domande):
    doppie = domande + domande
    scelte = bot_claude.una_per_tipo(doppie, 10)
    assert len(scelte) == 5
    assert len({type(d) for d in scelte}) == 5


def test_main_prova_senza_pubblicare(domande, keenable_finto, monkeypatch, tmp_path):
    """Il comando usato da GitHub Actions: sceglie il livello, prevede, registra la spesa."""
    from forecasting_tools import MetaculusClient

    monkeypatch.setattr(bot_claude, "CARTELLA_STATO", tmp_path)
    monkeypatch.setattr(
        MetaculusClient, "get_all_open_questions_from_tournament", lambda self, torneo: domande
    )
    riepilogo = tmp_path / "riepilogo.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(riepilogo))
    claude = FintoClaude()
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = claude
        codice = bot_claude.main(["--torneo", "prova", "--non-pubblicare"])
    assert codice == 0
    dati = json.loads((tmp_path / "spesa_prova.json").read_text())
    mese = next(iter(dati["mesi"].values()))
    assert mese["domande"] == 5 and mese["errori"] == 0
    assert mese["usd"] == pytest.approx(claude.costo_atteso, rel=1e-3)
    assert (tmp_path / "prova.md").exists()
    assert "Previsioni riuscite: 5" in riepilogo.read_text()


def test_main_si_ferma_senza_chiavi(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert bot_claude.main(["--torneo", "stagionale"]) == 2


def test_tornei_seguiti(monkeypatch):
    from forecasting_tools import MetaculusClient

    monkeypatch.delenv("TORNEO_STAGIONALE", raising=False)
    tornei = bot_claude.id_dei_tornei("stagionale")
    assert MetaculusClient.CURRENT_AI_COMPETITION_ID in tornei
    assert MetaculusClient.FE_SPRING_2027_ID in tornei
    monkeypatch.setenv("TORNEO_STAGIONALE", "forzato")
    assert bot_claude.id_dei_tornei("stagionale") == ["forzato"]
    assert bot_claude.id_dei_tornei("prova") == ["bot-testing-area"]


def test_un_torneo_guasto_non_ferma_gli_altri(domande, keenable_finto, monkeypatch):
    from forecasting_tools import MetaculusClient

    monkeypatch.setattr(bot_claude, "id_dei_tornei", lambda t: ["guasto", "buono", "doppione"])

    def leggi(self, torneo):
        if torneo == "guasto":
            raise RuntimeError("404")
        return domande

    monkeypatch.setattr(MetaculusClient, "get_all_open_questions_from_tournament", leggi)
    bot = _crea_bot(ContatoreCosti().installa())
    with respx.mock() as router:
        router.post("https://api.anthropic.com/v1/messages").side_effect = FintoClaude()
        rapporti = asyncio.run(bot_claude.esegui(bot, cfg.PROFILI["stagionale"], "stagionale"))
    assert len(rapporti) == len(domande)
    assert all(isinstance(r, ForecastReport) for r in rapporti)


def test_le_previsioni_su_domande_gia_decise_non_si_scartano():
    bot = _crea_bot(ContatoreCosti())
    assert "always return it" in bot._create_resolved_question_parsing_message()
