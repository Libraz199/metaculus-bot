#!/usr/bin/env bash
# Salva nel repository la cartella stato/ (spesa e riepiloghi), se è cambiata.
set -u
nome="${1:-bot}"
git config user.name "metaculus-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add stato/
if git diff --cached --quiet; then exit 0; fi
git commit -q -m "Spesa ${nome}: $(date -u '+%Y-%m-%d %H:%M') UTC"
for tentativo in 1 2 3; do
  if git pull -q --rebase --autostash && git push -q; then exit 0; fi
  sleep $((tentativo * 7))
done
echo "::error::Non riesco a salvare la spesa"
exit 1
