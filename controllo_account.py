"""Dice a quale account Metaculus appartiene il token e se le previsioni risultano pubblicate."""

import os
import sys

import requests

API = "https://www.metaculus.com/api"
DOMANDE = sys.argv[1:] or ["47260", "47255", "47052"]
testata = {"Authorization": f"Token {os.environ['METACULUS_TOKEN'].strip()}"}

risposta = requests.get(f"{API}/users/me/", headers=testata, timeout=60)
print("Stato account:", risposta.status_code)
risposta.raise_for_status()
io = risposta.json()
for campo in ("id", "username", "is_bot", "is_active", "is_primary_bot", "date_joined"):
    print(f"  {campo}: {io.get(campo)}")

for numero in DOMANDE:
    post = requests.get(f"{API}/posts/{numero}/", headers=testata, timeout=60)
    domanda = (post.json().get("question") or {}) if post.ok else {}
    mie = domanda.get("my_forecasts") or {}
    quanti = {}
    for nome, extra in {
        "privati": {"is_private": "true"},
        "pubblici": {"is_private": "false"},
        "tutti": {},
    }.items():
        commenti = requests.get(
            f"{API}/comments/",
            params={"post": numero, "limit": 100, "sort": "-created_at", **extra},
            headers=testata,
            timeout=60,
        )
        quanti[nome] = (
            sum(c["author"]["id"] == io["id"] for c in commenti.json().get("results", []))
            if commenti.ok
            else f"errore {commenti.status_code}"
        )
    print(
        f"Domanda {numero}: stato {domanda.get('status')}, risolta {domanda.get('resolution') is not None}, "
        f"previsioni mie {len(mie.get('history') or [])}, commenti miei {quanti}"
    )
