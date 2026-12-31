from datetime import date
from types import SimpleNamespace

import pytest

import configurazione as cfg
from spesa import ContatoreCosti, Registro, scegli_livello


def test_registro_somma_e_salva(tmp_path):
    percorso = tmp_path / "spesa.json"
    registro = Registro(percorso, "stagionale")
    oggi = date(2026, 12, 12)
    registro.aggiungi(oggi, "forte", 2.5, domande=3, errori=1)
    registro.aggiungi(oggi, "forte", 0.5, domande=1, errori=0)
    registro.salva()

    riletto = Registro(percorso, "stagionale")
    assert riletto.speso_nel_mese(oggi) == 3.0
    assert riletto.costo_medio(oggi, "forte") == 0.75
    assert riletto.dati["mesi"]["2026-12"]["errori"] == 1
    assert riletto.speso_nel_mese(date(2027, 1, 1)) == 0.0
    assert "2026-12" in riletto.riepilogo_markdown(cfg.PROFILI["stagionale"], oggi)


def test_costo_medio_usa_il_mese_prima_a_gennaio(tmp_path):
    registro = Registro(tmp_path / "s.json", "stagionale")
    registro.aggiungi(date(2026, 12, 20), "forte", 3.0, domande=4, errori=0)
    assert registro.costo_medio(date(2027, 1, 2), "forte") == 0.75


def test_scelta_livello(tmp_path):
    import random
    from dataclasses import replace

    # Cifre fisse, così il test non dipende dai tetti e dai costi configurati.
    profilo = replace(
        cfg.PROFILI["stagionale"],
        tetto_mensile_usd=58.0,
        domande_attese_al_giorno=3.5,
        costo_stimato_forte_usd=0.80,
        costo_stimato_risparmio_usd=0.30,
    )
    registro = Registro(tmp_path / "s.json", "stagionale")

    # Fine mese e niente speso: il budget basta per il forte.
    scelta = scegli_livello(registro, profilo, date(2026, 12, 25), random.Random(1))
    assert scelta.livello is profilo.forte and "100%" in scelta.motivo

    # Inizio mese: il forte tutto il mese costerebbe più del tetto, quindi si
    # alternano i due livelli. La media deve stare dentro il tetto.
    caso = random.Random(42)
    scelte = [scegli_livello(registro, profilo, date(2026, 12, 1), caso).livello for _ in range(2000)]
    quota_forte = sum(s is profilo.forte for s in scelte) / len(scelte)
    giorni = 31 * profilo.domande_attese_al_giorno
    spesa_media = giorni * (quota_forte * profilo.costo_stimato_forte_usd + (1 - quota_forte) * profilo.costo_stimato_risparmio_usd)
    assert 0.3 < quota_forte < 0.95
    assert spesa_media == pytest.approx(profilo.tetto_mensile_usd, rel=0.05)

    # Speso tanto a metà mese: solo risparmio.
    registro.aggiungi(date(2026, 12, 15), "forte", 50.0, domande=50, errori=0)
    scelta = scegli_livello(registro, profilo, date(2026, 12, 15), random.Random(1))
    assert scelta.livello is profilo.risparmio

    # Tetto raggiunto: fermo.
    registro.aggiungi(date(2026, 12, 20), "risparmio", 7.5, domande=20, errori=0)
    scelta = scegli_livello(registro, profilo, date(2026, 12, 20))
    assert scelta.livello is None


def test_i_tetti_stanno_nel_limite_di_70_dollari():
    assert sum(cfg.PROFILI[t].tetto_mensile_usd for t in ("stagionale", "minibench")) <= 70


def test_contatore_conta_una_volta_sola_ogni_chiamata():
    contatore = ContatoreCosti()
    risposta = SimpleNamespace(model="x", usage=SimpleNamespace(server_tool_use=SimpleNamespace(web_search_requests=2)))
    kwargs = {"litellm_call_id": "abc", "response_cost": 0.15, "model": "claude-opus-5-5"}
    # litellm chiama sia la versione sincrona sia quella asincrona della stessa chiamata
    contatore.log_success_event(kwargs, risposta, None, None)
    contatore.log_success_event(kwargs, risposta, None, None)
    assert contatore.totale_usd == 0.15
    assert contatore.ricerche_web == 2
    contatore.log_success_event({**kwargs, "litellm_call_id": "def"}, risposta, None, None)
    assert round(contatore.totale_usd, 6) == 0.30


def test_fable_ha_prezzo_e_ragionamento_adattivo():
    import litellm

    import bot_claude  # noqa: F401  registra i modelli mancanti all'import

    voce = litellm.model_cost["claude-fable-5-2"]
    assert voce["input_cost_per_token"] == 8e-06 and voce["output_cost_per_token"] == 4e-05
    assert voce["supports_adaptive_thinking"] is True
