"""
Bot di previsioni per i tornei FutureEval di Metaculus, basato su Claude.

Parte dal bot modello ufficiale di Metaculus (main.py, FallTemplateBot2026) e cambia:
- ricerca da più fonti insieme: ricerca web di Claude a più passi, motore Keenable
  (gratuito) e AskNews se ci sono le chiavi;
- un insieme di previsioni con modelli diversi (Fable, Opus e Sonnet con ragionamento esteso),
  unite con la mediana;
- limiti alle probabilità estreme;
- tetto di spesa mensile con passaggio automatico a una configurazione più economica.

Uso:
    python bot_claude.py --torneo stagionale
    python bot_claude.py --torneo minibench
    python bot_claude.py --torneo prova            (area di test di Metaculus)
    python bot_claude.py --torneo prova --non-pubblicare
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import dotenv

from bot_helpers import silence_noisy_dependencies

silence_noisy_dependencies()

from forecasting_tools import (  # noqa: E402
    AskNewsSearcher,
    BinaryQuestion,
    ForecastReport,
    GeneralLlm,
    MetaculusClient,
    MetaculusQuestion,
    PredictedOptionList,
    clean_indents,
)
from forecasting_tools.data_models.forecast_report import (  # noqa: E402
    ResearchWithPredictions,
)
from forecasting_tools.data_models.multiple_choice_report import (  # noqa: E402
    PredictedOption,
)

import configurazione as cfg  # noqa: E402
from integrations.keenable_searcher import KeenableSearcher  # noqa: E402
from main import FallTemplateBot2026  # noqa: E402
from spesa import (  # noqa: E402
    ContatoreCosti,
    Registro,
    registra_modelli_mancanti,
    scegli_livello,
)

logger = logging.getLogger("bot_claude")
registra_modelli_mancanti()

CARTELLA_STATO = Path(__file__).parent / "stato"

# Il previsore che sta lavorando in questo momento. Ogni previsione gira in un suo
# task asyncio, che ha una copia propria di questa variabile.
_previsore_corrente: ContextVar[GeneralLlm | None] = ContextVar(
    "previsore_corrente", default=None
)


class BudgetEsaurito(RuntimeError):
    """Il tetto di spesa del mese è stato raggiunto durante il giro."""


def crea_llm(
    modello: str,
    ragionamento: str | None,
    max_token: int,
    timeout: int = 600,
    **extra: Any,
) -> GeneralLlm:
    parametri: dict[str, Any] = {
        "model": modello,
        "max_tokens": max_token,
        "timeout": timeout,
        "allowed_tries": cfg.TENTATIVI_PER_CHIAMATA,
    }
    if ragionamento:
        parametri["reasoning_effort"] = ragionamento
    parametri.update(extra)
    return GeneralLlm(**parametri)


def asknews_configurato() -> bool:
    return bool(
        (os.getenv("ASKNEWS_CLIENT_ID") and os.getenv("ASKNEWS_SECRET"))
        or os.getenv("ASKNEWS_API_KEY")
    )


class BotClaude(FallTemplateBot2026):
    def __init__(
        self,
        *,
        livello: cfg.Livello,
        contatore: ContatoreCosti,
        limite_spesa_usd: float,
        **kwargs: Any,
    ) -> None:
        self.livello = livello
        self.contatore = contatore
        self.limite_spesa_usd = limite_spesa_usd
        # Un semaforo per bot (nel modello è condiviso dalla classe): una ricerca alla volta.
        self._concurrency_limiter = asyncio.Semaphore(self._max_concurrent_questions)
        # Poche previsioni insieme, per non superare i limiti di velocità dell'account API.
        self._limite_previsioni = asyncio.Semaphore(cfg.PREVISIONI_IN_PARALLELO)
        self.previsori = [
            crea_llm(p.modello, p.ragionamento, p.max_token) for p in livello.previsori
        ]
        self.llm_ricerca = crea_llm(
            livello.modello_ricerca,
            livello.ragionamento_ricerca,
            16000,
            web_search_options={"search_context_size": livello.ricerche_web},
        )
        llms = {
            "default": self.previsori[0],
            "summarizer": crea_llm(cfg.HAIKU, None, 4000, timeout=180),
            "researcher": self.llm_ricerca,
            "parser": crea_llm(cfg.HAIKU, None, 4000, timeout=180),
        }
        super().__init__(
            research_reports_per_question=1,
            predictions_per_research_report=len(self.previsori),
            llms=llms,
            **kwargs,
        )

    # ------------------------------------------------------------------ modelli

    def get_llm(self, purpose: str = "default", guarantee_type=None):  # type: ignore[override]
        if purpose == "default":
            corrente = _previsore_corrente.get()
            if corrente is not None:
                return corrente.model if guarantee_type == "string_name" else corrente
        return super().get_llm(purpose, guarantee_type)

    async def _previsione_con(
        self, previsore: GeneralLlm, question: MetaculusQuestion, research: str
    ):
        async with self._limite_previsioni:
            token = _previsore_corrente.set(previsore)
            try:
                return await self._make_prediction(question, research)
            finally:
                _previsore_corrente.reset(token)

    async def _research_and_make_predictions(
        self, question: MetaculusQuestion
    ) -> ResearchWithPredictions:
        """Come nella libreria, ma ogni previsione usa il suo modello dell'insieme."""
        notepad = await self._get_notepad(question)
        notepad.total_research_reports_attempted += 1
        research = await self.run_research(question)
        summary_report = await self.summarize_research(question, research)
        tasks = [
            self._previsione_con(previsore, question, research)
            for previsore in self.previsori
        ]
        valid_predictions, errors, exception_group = (
            await self._gather_results_and_exceptions(tasks)
        )
        if errors:
            logger.warning(f"Errori in alcune previsioni di {question.page_url}: {errors}")
        if len(valid_predictions) == 0:
            assert exception_group is not None
            self._reraise_exception_with_prepended_message(
                exception_group, "Tutte le previsioni sono fallite"
            )
        return ResearchWithPredictions(
            research_report=research,
            summary_report=summary_report,
            errors=errors,
            predictions=valid_predictions,
        )

    def _create_resolved_question_parsing_message(self) -> str:
        """
        Il modello di Metaculus scarta le previsioni che danno la domanda per già decisa.
        Qui si tengono: sono spesso le più facili, e i limiti agli estremi proteggono
        dagli errori (il 22/12/2026 quella regola ha fatto fallire un giro).
        """
        return (
            "- If the text gives a final forecast, always return it, even when the text "
            "says that the outcome already looks decided."
        )

    # ------------------------------------------------------------------ ricerca

    def _controlla_budget(self) -> None:
        # Il costo di una chiamata arriva un attimo dopo la risposta: il limite può
        # essere superato al massimo del costo di una domanda.
        if self.contatore.totale_usd >= self.limite_spesa_usd:
            raise BudgetEsaurito(
                f"Spesi {self.contatore.totale_usd:.2f} $ su un limite di "
                f"{self.limite_spesa_usd:.2f} $ per questo giro"
            )

    async def run_research(self, question: MetaculusQuestion) -> str:
        async with self._concurrency_limiter:
            self._controlla_budget()
            nomi = ["Claude web search", "Keenable web search", "AskNews news summaries"]
            esiti = await asyncio.gather(
                self._ricerca_claude(question),
                self._ricerca_keenable(question),
                self._ricerca_asknews(question),
                return_exceptions=True,
            )
            parti = []
            for nome, esito in zip(nomi, esiti):
                if isinstance(esito, BaseException):
                    logger.warning(f"Fonte '{nome}' fallita per {question.page_url}: {esito!r}")
                    continue
                if esito and esito.strip():
                    parti.append(f"## Source: {nome}\n{esito.strip()}")
            if not parti:
                logger.error(f"Nessuna fonte di ricerca disponibile per {question.page_url}")
                return (
                    "No research is available for this question (all research sources "
                    "failed). Rely on your background knowledge and keep your forecast "
                    "appropriately uncertain."
                )
            ricerca = "\n\n".join(parti)
            logger.info(f"Ricerca per {question.page_url}:\n{ricerca}")
            return ricerca

    async def _ricerca_claude(self, question: MetaculusQuestion) -> str:
        oggi = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        prompt = clean_indents(
            f"""
            You are the research assistant of a professional superforecaster.
            Today is {oggi}. The question below is still OPEN: do not assume it has
            already resolved, and do not give a forecast yourself.

            Use several targeted web searches, then write a concise but information-dense
            briefing with these sections:
            1. Current status: the latest facts and numbers that bear directly on the
               resolution criteria, each with its date and the name of its source.
            2. Upcoming events: scheduled events, releases or deadlines between today and
               the resolution date that could decide the outcome.
            3. Base rates: a reference class of comparable past situations and how often
               each outcome happened, with numbers where possible.
            4. Market signals: prices or probabilities on prediction markets (for example
               Polymarket, Kalshi, Manifold) for the same or closely related events, if any.
            5. What would have to happen for each outcome, and how far things are from it now.
            Say clearly when information is missing, old or contradictory.

            Question:
            {question.question_text}

            Resolution criteria:
            {question.resolution_criteria}

            Fine print:
            {question.fine_print}

            Background:
            {question.background_info}
            """
        )
        return await self.llm_ricerca.invoke(prompt)

    async def _ricerca_keenable(self, question: MetaculusQuestion) -> str:
        if not self.livello.usa_keenable:
            return ""
        testo = await asyncio.wait_for(
            KeenableSearcher(max_results=8).invoke(question.question_text), timeout=60
        )
        if testo.startswith("No Keenable search results"):
            return ""
        return "Raw search results (title, link, snippet):\n" + testo

    async def _ricerca_asknews(self, question: MetaculusQuestion) -> str:
        if not (self.livello.usa_asknews and asknews_configurato()):
            return ""
        return await asyncio.wait_for(
            AskNewsSearcher().call_preconfigured_version(
                "asknews/news-summaries", question.question_text
            ),
            timeout=180,
        )

    # ------------------------------------------------------------- aggregazione

    async def _aggregate_predictions(self, predictions, question):  # type: ignore[override]
        aggregato = await super()._aggregate_predictions(predictions, question)
        return limita_estremi(aggregato, question)


def limita_estremi(aggregato: Any, question: MetaculusQuestion) -> Any:
    """Tiene lontane dagli estremi le probabilità finali."""
    if isinstance(question, BinaryQuestion) and isinstance(aggregato, float):
        limite = cfg.LIMITE_ESTREMI_BINARIE
        return min(max(aggregato, limite), 1 - limite)
    if isinstance(aggregato, PredictedOptionList) and aggregato.predicted_options:
        opzioni = aggregato.predicted_options
        minimo = min(0.01, 0.2 / len(opzioni))
        valori = [max(o.probability, minimo) for o in opzioni]
        totale = sum(valori)
        return PredictedOptionList(
            predicted_options=[
                PredictedOption(option_name=o.option_name, probability=v / totale)
                for o, v in zip(opzioni, valori)
            ]
        )
    return aggregato


# ---------------------------------------------------------------------- avvio


def id_dei_tornei(torneo: str) -> list[int | str]:
    """
    I tornei da seguire. Per lo stagionale: quello in corso secondo la libreria più le
    due stagioni più recenti che conosce, così a cavallo di due stagioni non si perde
    nessuna domanda e il passaggio avviene da solo.
    """
    if torneo == "stagionale":
        forzato = os.getenv("TORNEO_STAGIONALE")
        if forzato:
            return [forzato]
        stagioni = sorted(
            valore
            for nome, valore in vars(MetaculusClient).items()
            if nome.startswith("FE_") and nome.endswith("_ID") and isinstance(valore, int)
        )
        return list(dict.fromkeys([MetaculusClient.CURRENT_AI_COMPETITION_ID, *stagioni[-2:]]))
    if torneo == "minibench":
        return [os.getenv("TORNEO_MINIBENCH") or MetaculusClient.CURRENT_MINIBENCH_ID]
    return ["bot-testing-area"]


def una_per_tipo(domande: Sequence[MetaculusQuestion], massimo: int) -> list[MetaculusQuestion]:
    """Per la prova: una domanda per ogni tipo (sì/no, scelta multipla, numerica, ...)."""
    scelte: dict[str, MetaculusQuestion] = {}
    for domanda in domande:
        scelte.setdefault(type(domanda).__name__, domanda)
    return list(scelte.values())[:massimo]


async def esegui(bot: BotClaude, profilo: cfg.Profilo, torneo: str) -> list:
    domande: list[MetaculusQuestion] = []
    problemi: list[Exception] = []
    tornei = id_dei_tornei(torneo)
    for id_torneo in tornei:
        logger.info(f"Torneo: {id_torneo}")
        try:
            trovate = bot.metaculus_client.get_all_open_questions_from_tournament(id_torneo)
        except Exception as errore:  # un torneo irraggiungibile non deve fermare gli altri
            logger.warning(f"Torneo {id_torneo} non leggibile: {errore!r}")
            problemi.append(errore)
            continue
        gia_viste = {d.id_of_question for d in domande}
        domande.extend(d for d in trovate if d.id_of_question not in gia_viste)
    if len(problemi) == len(tornei):
        raise problemi[0]
    if profilo.solo_un_tipo_per_domanda:
        domande = una_per_tipo(domande, profilo.max_domande_per_giro or 6)
    elif profilo.max_domande_per_giro:
        domande = domande[: profilo.max_domande_per_giro]
    rapporti = await bot.forecast_questions(domande, return_exceptions=True)
    # litellm registra il costo di ogni chiamata un attimo dopo la risposta:
    # si aspetta che finisca, così la spesa del giro è completa.
    await asyncio.sleep(2)
    return rapporti


def controlla_ambiente() -> list[str]:
    problemi = []
    for nome in ("METACULUS_TOKEN", "ANTHROPIC_API_KEY"):
        valore = (os.getenv(nome) or "").strip()
        if not valore or valore == "REPLACE_ME":
            problemi.append(f"Manca il segreto {nome}")
    return problemi


def scrivi_riepilogo_github(testo: str) -> None:
    percorso = os.getenv("GITHUB_STEP_SUMMARY")
    if percorso:
        with open(percorso, "a", encoding="utf-8") as file:
            file.write(testo + "\n")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    parser = argparse.ArgumentParser(description="Bot di previsioni Metaculus con Claude")
    parser.add_argument("--torneo", choices=sorted(cfg.PROFILI), required=True)
    parser.add_argument("--non-pubblicare", action="store_true")
    args = parser.parse_args(argv)

    dotenv.load_dotenv()
    problemi = controlla_ambiente()
    if problemi:
        for problema in problemi:
            print(f"ERRORE: {problema}")
        return 2

    profilo = cfg.PROFILI[args.torneo]
    oggi = datetime.now(timezone.utc).date()
    registro = Registro(CARTELLA_STATO / f"spesa_{args.torneo}.json", args.torneo)
    mese_nuovo = Registro.chiave_mese(oggi) not in registro.dati["mesi"]
    scelta = scegli_livello(registro, profilo, oggi)
    print(f"Torneo: {profilo.descrizione}. Scelta: {scelta.motivo}.")

    if scelta.livello is None:
        scrivi_riepilogo_github(f"**{profilo.descrizione}**: fermo, {scelta.motivo}.")
        if mese_nuovo:
            registro.mese(oggi)
            registro.salva()
        return 0

    contatore = ContatoreCosti().installa()
    bot = BotClaude(
        livello=scelta.livello,
        contatore=contatore,
        limite_spesa_usd=scelta.residuo_usd,
        publish_reports_to_metaculus=not args.non_pubblicare,
        folder_to_save_reports_to=None,
        skip_previously_forecasted_questions=profilo.salta_domande_gia_previste,
        extra_metadata_in_explanation=False,
    )

    rapporti: list = []
    try:
        rapporti = asyncio.run(esegui(bot, profilo, args.torneo))
    finally:
        riusciti = [r for r in rapporti if isinstance(r, ForecastReport)]
        falliti = [r for r in rapporti if isinstance(r, BaseException)]
        spesa = contatore.totale_usd
        if spesa > 0 or riusciti or falliti or mese_nuovo:
            registro.aggiungi(oggi, scelta.livello.nome, spesa, len(riusciti), len(falliti))
            registro.salva()
            (CARTELLA_STATO / f"{args.torneo}.md").write_text(
                registro.riepilogo_markdown(profilo, oggi), encoding="utf-8"
            )

    righe = [
        f"### {profilo.descrizione}",
        f"- Livello: **{scelta.livello.nome}** ({scelta.motivo})",
        f"- Previsioni riuscite: {len(riusciti)}, fallite: {len(falliti)}",
        f"- Spesa di questo giro: {spesa:.3f} $ (ricerche web: {contatore.ricerche_web})",
        f"- Spesa del mese: {registro.speso_nel_mese(oggi):.2f} $ su {profilo.tetto_mensile_usd:.0f} $",
    ]
    for modello, costo in sorted(contatore.per_modello.items()):
        righe.append(f"  - {modello}: {costo:.3f} $")
    for rapporto in riusciti:
        righe.append(f"- OK {rapporto.question.page_url}")
    for errore in falliti:
        righe.append(f"- ERRORE {type(errore).__name__}: {str(errore)[:300]}")
    testo = "\n".join(righe)
    print(testo)
    scrivi_riepilogo_github(testo)

    solo_budget = all("BudgetEsaurito" in str(e) for e in falliti)
    if falliti and not riusciti and not solo_budget:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
