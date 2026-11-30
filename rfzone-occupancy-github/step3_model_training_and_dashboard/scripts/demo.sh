#!/usr/bin/env bash
# Full simulated demo: generate data -> train -> run gateway + simulated nodes. No hardware needed.
set -e
cd "$(dirname "$0")/.."
python -m rfzone.simulate dataset --out data/sessions --sessions 3 --seg 70 --seed 1
python -m rfzone.train --room lab
python -m rfzone.train --room empty_space
python -m rfzone.server &
SERVER=$!
sleep 3
echo "Open http://localhost:8000  - press 'Calibrate all rooms' (1 min) during the first 80 s, while the simulated rooms are empty."
trap "kill $SERVER" EXIT
python -m rfzone.simulate live --warmup 80 --step 45
