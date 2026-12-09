#!/usr/bin/env bash
# Daily export of every trading lane to this public repo. Run from cron on the trading machine,
# after the IDX pnl report (21:35 UTC on weekdays). It only reads the lanes' files; it calls no broker API.
#
#   45 21 * * *  nice -n 19 /path/to/public-paper-trading/publish.sh >> ~/logs/public-paper-trading.log 2>&1
#
# Source paths are the OCS_* variables documented in export.py. Keep them in a private env file
# outside the repo (default ~/.config/public-paper-trading.env), one `export OCS_...=...` per line.
set -euo pipefail
cd "$(dirname "$0")"
ENV_FILE="${PPT_ENV:-$HOME/.config/public-paper-trading.env}"
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
git pull --ff-only --quiet   # the checked-out branch (main once live)
python3 -I export.py
git add data
if git diff --cached --quiet; then echo "no change"; exit 0; fi
git commit --quiet -m "Daily export $(date -u +%F)"
git push --quiet
