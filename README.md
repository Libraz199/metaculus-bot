# Bot di previsioni per Metaculus FutureEval

Bot che partecipa da solo ai tornei per bot di [Metaculus FutureEval](https://www.metaculus.com/futureeval/):
il **torneo stagionale** (50.000 $ di premi, tre stagioni l'anno) e il **MiniBench** (1.000 $ ogni due
settimane). Gira gratis su GitHub Actions e controlla ogni 10 minuti e usa i crediti API mensili di Claude.

Parte dal [bot modello ufficiale di Metaculus](https://github.com/Metaculus/metac-bot-template)
(`main.py`, lasciato com'è) e aggiunge quello che, secondo le analisi di Metaculus sulle stagioni 2025-2026,
distingue i bot che vincono:

| Cosa | Come |
|---|---|
| Modello di punta che ragiona a lungo | Claude Fable 5.2, Opus 5.5 e Sonnet 5.5 con ragionamento esteso alto |
| Almeno due fonti di ricerca, a più passi | Ricerca web di Claude (fino a 5 ricerche), motore Keenable (gratis), AskNews se disponibile |
| Più previsioni combinate | 3 previsioni (Fable + Opus + Sonnet) unite con la mediana: decidono i modelli più forti |
| Niente estremi | Domande sì/no tra 2% e 98%, nessuna opzione a zero nelle scelte multiple |
| Tassi di base e segnali di mercato | La ricerca li cerca esplicitamente |
| Nessuna domanda saltata | Controllo ogni 10 minuti, tetto di spesa che rallenta invece di fermarsi |

## Quanto spende

La chiave del bot sta in un workspace della Console con limite di **70 $ al mese**; il bot si tiene
**58 $ per lo stagionale** e **10 $ per il MiniBench**, così non tocca mai quel limite. Quando il ritmo di spesa supera il
tetto, il bot alterna la configurazione forte con una più economica (3 Sonnet), così la qualità resta
distribuita su tutto il mese. Sotto 1 $ di residuo si ferma fino al mese dopo.

I tetti si cambiano in `configurazione.py`. La spesa reale è nella cartella `stato/`:
`stagionale.md` e `minibench.md` hanno il riepilogo per mese.

## Installazione (si fa dal telefono)

### 1. Metaculus
1. Crea il bot da <https://www.metaculus.com/futureeval/participate/> e copia il **token** del bot.
2. Compila il [modulo di partecipazione](https://forms.gle/aQdYMq9Pisrf1v7d8): è obbligatorio prima
   di pubblicare previsioni. Nello stesso modulo puoi chiedere crediti gratuiti per i modelli.

### 2. Chiave API di Claude
1. Nella Console Anthropic (<https://console.anthropic.com>), nell'organizzazione con i crediti mensili:
   **API keys**, Create key, nome `metaculus-bot`.
2. Crea prima un workspace `metaculus-bot` (Settings, Workspaces) con limite di spesa di **70 $ al mese**
   e crea la chiave dentro quel workspace: così gli altri usi dei crediti restano separati.

### 3. Segreti su GitHub
In questo repository: **Settings**, **Secrets and variables**, **Actions**.

Scheda **Secrets**, New repository secret:

| Nome | Valore |
|---|---|
| `METACULUS_TOKEN` | il token del bot (passo 1) |
| `ANTHROPIC_API_KEY` | la chiave del passo 2 |
| `ASKNEWS_CLIENT_ID`, `ASKNEWS_SECRET` | facoltativi, solo se AskNews ti dà l'accesso |

### 4. Prova
Scheda **Actions**, **Prova del bot**, **Run workflow**. Fa una previsione per ogni tipo di domanda
nell'area di test di Metaculus (non conta per i premi) e costa circa 4 $. Dura qualche minuto.
Le previsioni si vedono su Metaculus passando all'account del bot (dal tuo profilo:
Settings, My Forecasting Bots, Switch to bot account).

### 5. Accensione
Se la prova è andata bene: **Settings**, **Secrets and variables**, **Actions**, scheda **Variables**,
New repository variable: nome `BOT_ATTIVO`, valore `si`.

Da quel momento il bot controlla le domande nuove ogni 10 minuti, con giri lunghi quasi 6 ore che si
fanno ripartire da soli. Per fermarlo, cambia `BOT_ATTIVO` in `no`: si ferma alla fine del giro in corso.

## Cosa fa da solo

- **Cambio di stagione:** a ogni giro installa l'ultima versione di `forecasting-tools`, in cui Metaculus
  aggiorna il codice del torneo in corso. Se a inizio stagione non cambiasse, si può forzare con la
  variabile `TORNEO_STAGIONALE` (per esempio `spring-futureeval-2027`).
- **Avvisi:** se un giro fallisce del tutto, GitHub manda un'email.
- **Regola da rispettare:** non si possono guardare le previsioni sulle domande aperte e correggere il bot
  di conseguenza ("human in the loop"). Il bot si migliora solo tra una stagione e l'altra.

## Struttura

| File | Cosa fa |
|---|---|
| `bot_claude.py` | il bot: ricerca, previsioni, avvio |
| `configurazione.py` | modelli, livelli e tetti di spesa |
| `spesa.py` | conteggio dei costi e scelta del livello |
| `main.py`, `bot_helpers.py` | bot modello di Metaculus (non modificati) |
| `.github/workflows/` | giri automatici, prova e test |
| `tests/` | prova completa con un finto server di Claude |

Per sviluppare: `uv sync` e poi `uv run pytest`.

---

## How this bot works (for Metaculus)

Built on the official Metaculus template bot and `forecasting-tools`.

- **Research:** three sources in parallel. (1) Claude Sonnet 5.5 with Anthropic's server-side web search
  (up to 5 searches), prompted for current status with dates, upcoming events, base rates, prediction-market
  signals and what would have to happen for each outcome; (2) Keenable web search results; (3) AskNews news
  summaries when available. The bot never copies the Metaculus community prediction.
- **Forecasting:** the template's forecasting prompts, run by an ensemble of 3 forecasters
  (Claude Fable 5.2, Claude Opus 5.5 and Claude Sonnet 5.5, all with high adaptive reasoning), aggregated with the
  template's default (median for binary questions).
- **Post-processing:** binary forecasts are clipped to [2%, 98%]; multiple-choice options get a small floor
  and are renormalized.
- **Budget control:** a monthly cost cap per tournament; when the projected spend exceeds the cap the bot
  mixes in a cheaper Sonnet-only configuration (chosen per run with the probability that keeps
  the expected monthly spend within the cap) instead of skipping questions.
- **Automation:** long GitHub Actions runs polling every 10 minutes and re-dispatching themselves; no human in the loop.
