"""
Impostazioni del bot: modelli, budget e quante previsioni fare.

È l'unico file da modificare per cambiare comportamento. Tutto il resto
(bot_claude.py, spesa.py) legge da qui.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Modelli Claude (nomi nel formato della libreria litellm)
FABLE = "anthropic/claude-fable-5-2"  # il più forte, costa il doppio di Opus
OPUS = "anthropic/claude-opus-5-5"
SONNET = "anthropic/claude-sonnet-5-5"
HAIKU = "anthropic/claude-haiku-5-5"

# Le probabilità sulle domande sì/no restano tra il 2% e il 98%.
# Un errore sicuro al 99% costa moltissimi punti, un 98% giusto ne perde pochissimi.
LIMITE_ESTREMI_BINARIE = 0.02


@dataclass(frozen=True)
class Previsore:
    """Un membro dell'insieme di previsioni: un modello con un livello di ragionamento."""

    modello: str
    ragionamento: str | None  # "low", "medium", "high" oppure None (senza ragionamento esteso)
    max_token: int = 20000


@dataclass(frozen=True)
class Livello:
    """Una configurazione completa: chi fa la ricerca e chi fa le previsioni."""

    nome: str
    modello_ricerca: str
    ragionamento_ricerca: str | None
    ricerche_web: str  # "low" = 1 ricerca, "medium" = fino a 5, "high" = fino a 10
    previsori: tuple[Previsore, ...]
    usa_keenable: bool = True  # motore di ricerca gratuito, seconda fonte
    usa_asknews: bool = True  # terza fonte, solo se ci sono le chiavi AskNews


@dataclass(frozen=True)
class Profilo:
    """Le regole per un torneo: livelli, tetto di spesa e ritmo atteso di domande."""

    descrizione: str
    tetto_mensile_usd: float
    domande_attese_al_giorno: float
    costo_stimato_forte_usd: float  # usati finché non ci sono costi reali del mese
    costo_stimato_risparmio_usd: float
    forte: Livello
    risparmio: Livello
    salta_domande_gia_previste: bool = True
    max_domande_per_giro: int | None = None
    solo_un_tipo_per_domanda: bool = False


# Budget: la chiave del bot sta in un workspace della Console con limite di 70 $ al mese.
# Stagionale 58 + MiniBench 10 = 68 $, sotto il limite con 2 $ di margine.

# --- Torneo stagionale: 50.000 $ di premi, ~350 domande a stagione -------------
# Qui si concentra la spesa: è dove ci sono i premi veri (circa 140 $ per domanda).
# Le 5 previsioni si uniscono con la mediana, cioè conta il valore di mezzo: con 3
# previsori su 5 tra Fable e Opus, sono i modelli più forti a decidere.
STAGIONALE_FORTE = Livello(
    nome="forte",
    modello_ricerca=SONNET,
    ragionamento_ricerca="medium",
    ricerche_web="medium",
    previsori=(
        Previsore(FABLE, "high"),
        Previsore(FABLE, "high"),
        Previsore(OPUS, "high"),
        Previsore(SONNET, "high"),
        Previsore(SONNET, "high"),
    ),
)
STAGIONALE_RISPARMIO = Livello(
    nome="risparmio",
    modello_ricerca=SONNET,
    ragionamento_ricerca=None,
    ricerche_web="medium",
    previsori=tuple(Previsore(SONNET, "medium", 16000) for _ in range(5)),
)

# --- MiniBench: 1.000 $ ogni due settimane, ~60 domande per turno --------------
# Premi piccoli (circa 17 $ per domanda): configurazione leggera.
MINIBENCH_FORTE = Livello(
    nome="forte",
    modello_ricerca=HAIKU,
    ragionamento_ricerca=None,
    ricerche_web="medium",
    previsori=tuple(Previsore(SONNET, "low", 16000) for _ in range(3)),
)
MINIBENCH_RISPARMIO = Livello(
    nome="risparmio",
    modello_ricerca=HAIKU,
    ragionamento_ricerca=None,
    ricerche_web="low",
    previsori=tuple(Previsore(HAIKU, None, 8000) for _ in range(3)),
)

PROFILI: dict[str, Profilo] = {
    "stagionale": Profilo(
        descrizione="Torneo stagionale FutureEval",
        tetto_mensile_usd=58.0,
        domande_attese_al_giorno=3.5,
        costo_stimato_forte_usd=1.20,
        costo_stimato_risparmio_usd=0.45,
        forte=STAGIONALE_FORTE,
        risparmio=STAGIONALE_RISPARMIO,
    ),
    "minibench": Profilo(
        descrizione="MiniBench",
        tetto_mensile_usd=10.0,
        domande_attese_al_giorno=4.5,
        costo_stimato_forte_usd=0.15,
        costo_stimato_risparmio_usd=0.04,
        forte=MINIBENCH_FORTE,
        risparmio=MINIBENCH_RISPARMIO,
    ),
    # Prova di funzionamento sull'area di test di Metaculus: una domanda per tipo,
    # con la configurazione forte dello stagionale, così si collauda proprio quella.
    "prova": Profilo(
        descrizione="Prova sull'area di test (bot-testing-area)",
        tetto_mensile_usd=10.0,
        domande_attese_al_giorno=0.0,
        costo_stimato_forte_usd=1.20,
        costo_stimato_risparmio_usd=1.20,
        forte=STAGIONALE_FORTE,
        risparmio=STAGIONALE_FORTE,
        salta_domande_gia_previste=False,
        max_domande_per_giro=5,
        solo_un_tipo_per_domanda=True,
    ),
}

# Sotto questa cifra residua il bot non inizia nuove domande nel mese.
RESIDUO_MINIMO_USD = 1.0

# Quante previsioni chiedere a Claude nello stesso momento. Se nei registri di
# GitHub compaiono errori "RateLimitError" (limiti dell'account API), abbassare a 1.
PREVISIONI_IN_PARALLELO = 3

# Tentativi per ogni chiamata a Claude prima di arrendersi (con attese crescenti).
TENTATIVI_PER_CHIAMATA = 4
