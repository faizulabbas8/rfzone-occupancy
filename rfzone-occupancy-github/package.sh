#!/usr/bin/env bash
# Pack the project (code + trained model + settings, no virtualenv, no big public-data downloads) to copy to another computer.
# On the other computer: unpack, then run: python3 install.py
cd "$(dirname "$0")/.."; N="$(basename "$OLDPWD")"
OUT="$HOME/rfzone-portable.tar.gz"
tar czf "$OUT" --exclude="$N/.venv" --exclude="$N/data/external/*/download" --exclude="$N/data/external/radiopoints" \
    --exclude="$N/data/external/wicount" --exclude="$N/data/models_backup_*" --exclude='__pycache__' "$N"
echo "Wrote $OUT ($(du -h "$OUT" | cut -f1))  ->  copy it to the other computer, then:  tar xzf rfzone-portable.tar.gz && cd $N && python3 install.py"
