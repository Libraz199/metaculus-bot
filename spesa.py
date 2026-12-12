"""
Conteggio della spesa: quanto costa ogni chiamata a Claude, quanto si è speso
nel mese e quale livello usare per restare dentro il tetto.

Perché un contatore nostro: il contatore della libreria forecasting-tools, con la
versione di litellm in uso, conta due volte ogni chiamata (verificato il
12/12/2026). Questo conta ogni chiamata una sola volta, usando il suo codice
identificativo.
"""

from __future__ import annotations

import calendar
import json
import random
import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import litellm
from litellm.integrations.custom_logger import CustomLogger

from configurazione import RESIDUO_MINIMO_USD, Livello, Profilo

logger = logging.getLogger(__name__)


# Modelli che la versione di litellm in uso non conosce ancora: senza prezzo il loro
# costo risulterebbe zero e il tetto di spesa non funzionerebbe. Prezzi dalla pagina
# ufficiale https://platform.claude.com/docs/en/about-claude/pricing (12/12/2026).
MODELLI_DA_REGISTRARE: dict[str, dict[str, Any]] = {
    "claude-fable-5-2": {
        "modello_simile": "claude-opus-5-5",
        "input_cost_per_token": 8e-06,
        "output_cost_per_token": 4e-05,
        "input_cost_per_token_batches": 4e-06,
        "output_cost_per_token_batches": 2e-05,
        "cache_read_input_token_cost": 2e-07,
        "cache_creation_input_token_cost": 1e-05,
        "cache_creation_input_token_cost_above_1hr": 1.6e-05,
    },
}


def registra_modelli_mancanti() -> list[str]:
    """Aggiunge a litellm prezzi e capacità dei modelli che non conosce."""
    aggiunti = []
    for nome, dati in MODELLI_DA_REGISTRARE.items():
        if nome in litellm.model_cost:
            continue
        voce = dict(litellm.model_cost.get(dati["modello_simile"], {}))
        voce.update({k: v for k, v in dati.items() if k != "modello_simile"})
        voce["litellm_provider"] = "anthropic"
        litellm.register_model({nome: voce})
        aggiunti.append(nome)
    return aggiunti


class ContatoreCosti(CustomLogger):
    """Somma il costo di ogni chiamata a litellm, una volta sola per chiamata."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._chiamate_viste: set[str] = set()
        self.totale_usd = 0.0
        self.per_modello: dict[str, float] = {}
        self.ricerche_web = 0

    def log_success_event(self, kwargs, response_obj, start_time, end_time):  # noqa: D401
        self._registra(kwargs, response_obj)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._registra(kwargs, response_obj)

    def _registra(self, kwargs: dict[str, Any], response_obj: Any) -> None:
        id_chiamata = kwargs.get("litellm_call_id") or f"obj-{id(response_obj)}"
        costo = kwargs.get("response_cost")
        if costo is None:
            try:
                costo = litellm.completion_cost(completion_response=response_obj)
            except Exception:  # costo sconosciuto: meglio 0 che fermare il bot
                logger.warning("Costo non calcolabile per una chiamata", exc_info=True)
                costo = 0.0
        modello = str(kwargs.get("model") or getattr(response_obj, "model", "?"))
        ricerche = _ricerche_web(response_obj)
        with self._lock:
            if id_chiamata in self._chiamate_viste:
                return
            self._chiamate_viste.add(id_chiamata)
            self.totale_usd += float(costo or 0.0)
            self.per_modello[modello] = self.per_modello.get(modello, 0.0) + float(costo or 0.0)
            self.ricerche_web += ricerche

    def installa(self) -> "ContatoreCosti":
        if self not in litellm.callbacks:
            litellm.callbacks.append(self)
        return self


def _ricerche_web(response_obj: Any) -> int:
    uso = getattr(response_obj, "usage", None)
    server = getattr(uso, "server_tool_use", None) if uso is not None else None
    numero = getattr(server, "web_search_requests", None) if server is not None else None
    return int(numero or 0)


@dataclass
class SceltaLivello:
    livello: Livello | None  # None = fermo per il resto del mese
    motivo: str
    residuo_usd: float


class Registro:
    """Registro mensile della spesa di un torneo, salvato in un file JSON nel repository."""

    def __init__(self, percorso: Path, profilo: str) -> None:
        self.percorso = percorso
        self.profilo = profilo
        if percorso.exists():
            self.dati = json.loads(percorso.read_text(encoding="utf-8"))
        else:
            self.dati = {"profilo": profilo, "mesi": {}}

    @staticmethod
    def chiave_mese(oggi: date) -> str:
        return f"{oggi.year:04d}-{oggi.month:02d}"

    def mese(self, oggi: date) -> dict[str, Any]:
        return self.dati["mesi"].setdefault(
            self.chiave_mese(oggi),
            {"usd": 0.0, "domande": 0, "errori": 0, "giri": 0, "per_livello": {}},
        )

    def speso_nel_mese(self, oggi: date) -> float:
        mese = self.dati["mesi"].get(self.chiave_mese(oggi))
        return float(mese["usd"]) if mese else 0.0

    def costo_medio(self, oggi: date, livello: str) -> float | None:
        """Costo medio per domanda del livello, nel mese o in quello prima."""
        chiavi = [self.chiave_mese(oggi)]
        mese_prima = date(oggi.year - (oggi.month == 1), (oggi.month - 2) % 12 + 1, 1)
        chiavi.append(self.chiave_mese(mese_prima))
        for chiave in chiavi:
            dati = self.dati["mesi"].get(chiave, {}).get("per_livello", {}).get(livello)
            if dati and dati.get("domande", 0) >= 3:
                return dati["usd"] / dati["domande"]
        return None

    def aggiungi(
        self, oggi: date, livello: str, usd: float, domande: int, errori: int
    ) -> None:
        mese = self.mese(oggi)
        mese["usd"] = round(mese["usd"] + usd, 4)
        mese["domande"] += domande
        mese["errori"] += errori
        mese["giri"] += 1
        per_livello = mese["per_livello"].setdefault(livello, {"usd": 0.0, "domande": 0})
        per_livello["usd"] = round(per_livello["usd"] + usd, 4)
        per_livello["domande"] += domande
        self.dati["ultimo_aggiornamento"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )

    def salva(self) -> None:
        self.percorso.parent.mkdir(parents=True, exist_ok=True)
        self.percorso.write_text(
            json.dumps(self.dati, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def riepilogo_markdown(self, profilo: Profilo, oggi: date) -> str:
        righe = [
            f"# {profilo.descrizione}",
            "",
            f"Tetto mensile: {profilo.tetto_mensile_usd:.0f} $. "
            f"Ultimo aggiornamento: {self.dati.get('ultimo_aggiornamento', '-')} (UTC).",
            "",
            "| Mese | Spesa | Domande previste | Costo medio | Errori | Giri |",
            "|---|---|---|---|---|---|",
        ]
        for chiave in sorted(self.dati["mesi"], reverse=True):
            m = self.dati["mesi"][chiave]
            medio = f"{m['usd'] / m['domande']:.2f} $" if m["domande"] else "-"
            righe.append(
                f"| {chiave} | {m['usd']:.2f} $ | {m['domande']} | {medio} | {m['errori']} | {m['giri']} |"
            )
        return "\n".join(righe) + "\n"


def scegli_livello(
    registro: Registro,
    profilo: Profilo,
    oggi: date,
    caso: random.Random | None = None,
) -> SceltaLivello:
    """
    Sceglie il livello per questo giro tenendo il mese dentro il tetto.

    Se il budget basta per il livello forte fino a fine mese: forte. Se basta solo
    per il risparmio: risparmio. In mezzo, forte con la probabilità che fa tornare
    i conti in media, così la qualità resta distribuita su tutto il mese invece di
    finire i soldi a metà. Sotto il residuo minimo: fermo.
    """
    caso = caso or random.Random()
    residuo = profilo.tetto_mensile_usd - registro.speso_nel_mese(oggi)
    if residuo < RESIDUO_MINIMO_USD:
        return SceltaLivello(None, f"tetto mensile raggiunto (residuo {residuo:.2f} $)", residuo)

    giorni_mese = calendar.monthrange(oggi.year, oggi.month)[1]
    domande_rimaste = profilo.domande_attese_al_giorno * (giorni_mese - oggi.day + 1)
    costo_forte = registro.costo_medio(oggi, "forte") or profilo.costo_stimato_forte_usd
    costo_risparmio = (
        registro.costo_medio(oggi, "risparmio") or profilo.costo_stimato_risparmio_usd
    )
    serve_forte = costo_forte * domande_rimaste
    serve_risparmio = min(costo_risparmio, costo_forte) * domande_rimaste
    if serve_forte <= residuo:
        probabilita = 1.0
    elif serve_risparmio >= residuo or serve_forte <= serve_risparmio:
        probabilita = 0.0
    else:
        probabilita = (residuo - serve_risparmio) / (serve_forte - serve_risparmio)
    motivo = (
        f"residuo {residuo:.2f} $, servono {serve_forte:.2f} $ col livello forte e "
        f"{serve_risparmio:.2f} $ col risparmio: forte con probabilità {probabilita:.0%}"
    )
    livello = profilo.forte if caso.random() < probabilita else profilo.risparmio
    return SceltaLivello(livello, motivo, residuo)
