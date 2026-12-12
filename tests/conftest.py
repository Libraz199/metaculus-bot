"""Impostazioni comuni dei test: chiavi finte e niente chiamate vere a Claude."""

import json
import os
import sys
from pathlib import Path

import pytest

RADICE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RADICE))

os.environ["ANTHROPIC_API_KEY"] = "sk-ant-finta-per-i-test"
os.environ["METACULUS_TOKEN"] = "token-finto-per-i-test"
for nome in ("ASKNEWS_CLIENT_ID", "ASKNEWS_SECRET", "ASKNEWS_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(nome, None)

import litellm  # noqa: E402

# Con il trasporto httpx le richieste a Claude si intercettano con respx.
litellm.disable_aiohttp_transport = True


@pytest.fixture
def domande():
    """Una domanda per tipo, presa dall'area di test pubblica di Metaculus (12/12/2026)."""
    from forecasting_tools import MetaculusClient

    client = MetaculusClient(token="finto")
    post = json.loads((RADICE / "tests" / "dati" / "domande_area_di_test.json").read_text())
    risultato = []
    for p in post:
        risultato.extend(
            client._post_json_to_questions_while_handling_groups(p, "unpack_subquestions")
        )
    return risultato
