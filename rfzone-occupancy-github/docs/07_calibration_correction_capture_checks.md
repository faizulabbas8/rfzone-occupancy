# 07 · Empty-room calibration, "correct me", and capture checks

## 1. Capture checks (what makes sure the ESP32 data are captured correctly)
Every serial line is validated by `step2_data_pipeline/csi_features.py: parse_frame` before it can reach a feature:
exactly 58 fields, all numeric, plausible RSSI (-100..-1) and channel (1..14), every one of the 52 amplitudes finite and within
0..256 (int8 I/Q pairs cannot exceed 180), and not all zero. Cut, merged or corrupted lines are rejected, never half-used.
`LinkStats` then uses the firmware's sequence number to count **lost frames** (gaps), drop **duplicates / out-of-order** frames
and recognise a **board reset**; it also reports the median frame interval, channel and noise floor.
Both pages show this per sensor (`✓ channel 6 · frame every 102 ms · lost 0 % (30 s) · 0 corrupt lines`; `⚠` when loss > 10 % or any
corrupt line in 30 s). Hover for the totals and rejection reasons. Check on the real boards (about 680 frames each): 0 lost, 0 rejected.

Known facts about the real capture:
* Frames arrive every **102 ms**, i.e. about 10 per second, the standard Wi-Fi beacon interval. The 20 Hz pings add no extra frames,
  so the effective rate is beacon-only (enough for presence, a limit for fast motion). Not yet investigated why.
* Node 1 and node 2 joined **different channels (6 and 1)**, so on the shared YOUR-WIFI network they listen to different access points.
* The firmware keeps subcarrier pairs 6..57 of the buffer (includes the DC null, skips one edge subcarrier). Harmless for the models.
* `csi_var` has occasional large spikes (tens to ~170 against a median of ~1-2). Rejected-line counts were 0, so these are real signal
  changes (interference or movement), not parsing errors.

## 2. Features (same code live, in step 2 and in the public-data import)
Per second and per sensor: `n_pkts, rssi_mean, rssi_std, csi_mean, csi_var, csi_vmed, csi_vp90, csi_dif, csi_rng` (see the header of
`csi_features.py`), plus rolling mean/std over 5 s. Sheets recorded before this existed lack the new columns and are skipped when
newer sheets are present.

## 3. Empty-room calibration (Training page -> "Calibrate the empty room")
The room must be empty. The server records >= 30 good seconds (default 120), stores the median of every feature in
`data/baseline.json`, and writes the seconds as an `empty` sheet (`data/raw/sheet_multi_cal_*.csv`). Models trained from now on
(`build_dataset.py --normalize`, OFF by default so the Testing page predicts immediately; the Training page has an
"Adapt to my room" tick box) use **change versus the empty room**: dB difference for RSSI mean,
log ratio for everything else. Public data uses its own empty recordings as its baseline, your sensors use `baseline.json`.
A normalised model (only when you ask for it) shows **NEEDS CALIBRATION** on the Testing page until `baseline.json` exists. Recalibrate when sensors move.
Evidence so far: on the public data alone (leave-one-recording-out, 15 recordings) old features, new features and normalised
features all score the same (people MAE 0.38, 71 % exact). The benefit is meant for transfer between rooms and cannot be measured
until your own labeled data exists.

## 4. "Correct me" (Testing page)
Type the real head-count; the last 20-120 good seconds (default 30) are saved to `data/raw/sheet_multi_corr_*.csv` with that count,
the zone label from `zones.json`, and the model's wrong guess in `note`. Retrain with **Public + my data** (Training page, or
`python3 step3_model_training_and_dashboard/build_combined_model.py [--no-install]`). Use it only when the room really holds that
many people right now.

## Model installation
`build_public_model.py` and `build_combined_model.py` replace the active model (`data/models/`, previous one backed up to
`data/models_backup_<time>/`); pass `--no-install` to only build into `data/external/*/models/`.

## 5. Choosing the training data (tick boxes) and the model library
Training is optional: the Testing page predicts with whichever model is in use. On the Training page **"Training data"** lists the public
WiCount dataset and every sheet in `data/raw/` (recordings, calibrations, corrections) as tick boxes; new files appear automatically.
**Train on selected data** builds public only / public + sheets (sensor 1) / sheets only (both sensors). Each result is stored in the
**model library** (`data/external/wicount|combined|own/models`) and **Use for Testing** switches the active model instantly.
Same from the command line: `build_combined_model.py --files a.csv,b.csv [--no-public] [--normalize] [--no-install]`.

## 6. RadioPoints crowd-counting dataset (0-8 people)
`step2_data_pipeline/import_radiopoints.py [--download]` fetches (87 MB, first use) and converts the public
[WiFi-CrowdCounting](https://github.com/RadioPoints/Device-free_RF_Human_Sensing_Datasets/tree/master/WiFi-CrowdCounting) logs
(Intel 5300, Linux 802.11n CSI Tool format, 3 rooms, 0-8 people, 4,533 one-second rows) into `data/external/radiopoints/raw/`.
The decoder matches the reference `read_bf_file.m` logic exactly on 900 test records. It is a tick box on the Training page (off by
default) and `build_combined_model.py --datasets wicount,radiopoints`. Licence: repo says GPL-3.0, README says non-commercial research with citation.
Evidence (people count, random forest, 5 s rolling features): leave-one-room-out on the three Intel rooms: MAE 1.3-2.0 people
(always-guess-the-median 2.0-2.2), 19-32 % exact, 53-67 % within +-1. Intel -> ESP32-S3 transfer is inconsistent (raw features MAE 0.55
but the held-out ESP32 empty room was classed as occupied 58/58; room-relative features MAE 1.67): mixing hardware is unreliable.

## Head-count features: 30-second window (added 2026-11-18)

`build_dataset.py` (`--win2`, default 30, 0 = off) adds `<feature>_m30` / `<feature>_s30` (mean / std over the last 30 s) next to the 5 s `_avg` / `_std`
columns; the live server computes the same two windows (`csi_features.WIN2`), so training and prediction match. `train_csv.py --regressor rf|extra`
(default `rf`). Leave-one-room-out on the RadioPoints data (train on two rooms, test on the third, average of three):

| variant | average miss (people) | exact | within ±1 |
|---|---|---|---|
| 5 s features, random forest (before) | 1.33 | 22 % | 62 % |
| **+ 30 s features, random forest (now)** | **1.14** | **30 %** | **69 %** |
| + 30 s features, Extra-Trees | 1.16 | 28 % | 67 % |
| empty-room reference ("Adapt to my room"), + 30 s | 1.32 - 1.42 | 28 - 31 % | 60 % |

The empty-room reference did not help on the public data, so it stays optional. Old models without `_m30` columns still load (the server computes all windows and
selects the model's own feature list).
