# Step 3 - Model training

Command: `.venv/bin/python step3_model_training_and_dashboard/train_csv.py`

* Model: random forest (200 trees, balanced class weights) on the features from step 2.
* Evaluation: the **last session file** is held out as the test set (train on the others). With only one
  session it falls back to a time-ordered 75/25 split and prints a warning: that score is optimistic.
* Output: `data/models/model.joblib` (model + feature names) and `data/models/metrics.json` (per-class
  precision/recall/F1).

Reading the result: look at per-class recall, not just accuracy. A model that never predicts PARTIAL can still
have decent accuracy. Scores from synthetic data are meaningless for your room.

Improving it: more sessions on different days, more distinct labels only if you can label them consistently,
check `rssi_*` vs `csi_*` importance (`model.feature_importances_`), try a longer `--win`.
Re-run steps 2 and 3 whenever you add data (`bash run_pipeline.sh`).
