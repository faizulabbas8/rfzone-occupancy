"""Count classifier, empty-room baseline detector, metrics, cross-validation."""
from __future__ import annotations
import math
import time
import numpy as np
import joblib
from sklearn.ensemble import (ExtraTreesClassifier, HistGradientBoostingClassifier,
                              RandomForestClassifier, RandomForestRegressor)
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

STATES = ["EMPTY", "PARTIAL", "FULL"]


def state_of(count: int, capacity: int, full_fraction: float) -> str:
    if count <= 0:
        return "EMPTY"
    return "FULL" if count >= math.ceil(full_fraction * capacity) else "PARTIAL"


def make_estimator(algo: str = "rf", seed: int = 0):
    if algo == "rf":
        return RandomForestClassifier(300, min_samples_leaf=2, class_weight="balanced_subsample",
                                      n_jobs=-1, random_state=seed)
    if algo == "et":
        return ExtraTreesClassifier(400, min_samples_leaf=2, class_weight="balanced",
                                    n_jobs=-1, random_state=seed)
    if algo == "gb":
        return HistGradientBoostingClassifier(max_depth=4, learning_rate=0.08, max_iter=200,
                                              random_state=seed)
    if algo == "svm":
        return make_pipeline(StandardScaler(), SVC(C=5, probability=True,
                                                   class_weight="balanced", random_state=seed))
    if algo == "xgb":
        from xgboost import XGBClassifier  # optional dependency
        return XGBClassifier(n_estimators=300, max_depth=4, learning_rate=0.08, subsample=0.8,
                             colsample_bytree=0.8, n_jobs=-1, random_state=seed)
    raise ValueError(f"unknown algo {algo}")


class Predictor:
    """Fitted estimator that always outputs probability columns for `classes`."""

    def __init__(self, est, n_classes):
        self.est, self.n = est, n_classes
        self.cols = [int(c) for c in est.classes_]

    def __call__(self, Xn):
        out = np.zeros((len(Xn), self.n))
        out[:, self.cols] = self.est.predict_proba(Xn)
        return out


def fit_proba(est, X, y, classes):
    idx = {c: i for i, c in enumerate(classes)}
    est.fit(X, np.array([idx[v] for v in y]))
    return Predictor(est, len(classes))


def make_regressor(seed: int = 0):
    return RandomForestRegressor(300, min_samples_leaf=2, n_jobs=-1, random_state=seed)


def hybrid_count(p_empty: float, estimate: float, cap: int) -> int:
    """Classifier decides empty vs occupied, regressor gives the headcount."""
    if p_empty >= 0.5:
        return 0
    return int(min(max(round(estimate), 1), cap))


def evaluate(y, proba, classes, capacity, full_fraction, est=None) -> dict:
    classes = np.asarray(classes)
    y = np.asarray(y)
    p0 = proba[:, list(classes).index(0)] if 0 in classes else np.zeros(len(y))
    argm = classes[proba.argmax(1)]
    if est is None:
        pred = argm
    else:
        pred = np.array([hybrid_count(a, b, int(classes.max())) for a, b in zip(p0, est)])
    pres_t, pres_p = y > 0, pred > 0
    st_t = [state_of(v, capacity, full_fraction) for v in y]
    st_p = [state_of(v, capacity, full_fraction) for v in pred]
    return dict(
        n=int(len(y)),
        accuracy=float(accuracy_score(y, pred)),
        macro_f1=float(f1_score(y, pred, average="macro")),
        within1=float(np.mean(np.abs(pred - y) <= 1)),
        mae=float(np.mean(np.abs(pred - y))),
        mae_classifier_only=float(np.mean(np.abs(argm - y))),
        presence_f1=float(f1_score(pres_t, pres_p)) if pres_t.any() else None,
        presence_recall=float(pres_p[pres_t].mean()) if pres_t.any() else None,
        empty_specificity=float((~pres_p[~pres_t]).mean()) if (~pres_t).any() else None,
        state_f1=float(f1_score(st_t, st_p, average="macro", labels=STATES)),
        confusion=confusion_matrix(y, pred, labels=classes).tolist(),
        classes=[int(c) for c in classes],
    )


def cross_validate(X, y, groups, algo, classes, capacity, full_fraction, max_splits=5):
    """Group-wise CV: windows of one session never appear in train and test."""
    groups = np.asarray(groups)
    ng = len(set(groups))
    if ng < 2:
        raise ValueError("need at least 2 groups (sessions) for honest cross-validation")
    oof = np.zeros((len(y), len(classes)))
    oof_est = np.zeros(len(y))
    for tr, te in GroupKFold(n_splits=min(max_splits, ng)).split(X, y, groups):
        pred = fit_proba(make_estimator(algo), X[tr], y[tr], classes)
        oof[te] = pred(X[te])
        oof_est[te] = make_regressor().fit(X[tr], y[tr]).predict(X[te])
    return evaluate(y, oof, classes, capacity, full_fraction, oof_est), oof, oof_est


class ClassifierBundle:
    kind = "classifier"

    def __init__(self, room, nodes, classes, names, predictor, regressor, baseline_ref,
                 window_s, metrics, algo, n):
        self.room, self.nodes, self.classes, self.names = room, list(nodes), list(classes), names
        self.predictor, self.regressor, self.baseline_ref = predictor, regressor, baseline_ref
        self.window_s, self.metrics, self.algo, self.n = window_s, metrics, algo, n
        self.trained_at = time.time()

    def predict(self, x):
        """x must already be baseline-normalised (see dataset.normalise)."""
        x = x[None, :]
        return {"proba": self.predictor(x)[0], "estimate": float(self.regressor.predict(x)[0])}

    def info(self):
        return dict(kind=self.kind, algo=self.algo, nodes=self.nodes, classes=self.classes,
                    n_windows=self.n, trained_at=self.trained_at, metrics=self.metrics)


class BaselineDetector:
    """Presence-only detector fitted on empty-room windows (robust z-scores).

    Only fluctuation features are used (static fingerprints and mean RSSI drift
    from day to day).  Score = mean of the largest |z| values; the threshold sits
    above the scores seen while the room was empty.  Fit it on the *same day's*
    calibration for best results.
    """
    kind = "baseline"
    DYN = ("std_", "mi_", "bp_", "pc1", "pc2", "n90", "rssi_std", "rssi_ptp", "gain_std")

    def __init__(self, room, nodes, names, window_s):
        self.room, self.nodes, self.names, self.window_s = room, list(nodes), names, window_s
        self.idx = np.array([i for i, n in enumerate(names) if n.split(":")[1].startswith(self.DYN)])

    def fit(self, X):
        X = X[:, self.idx]
        self.med = np.median(X, 0)
        self.scale = np.maximum(1.4826 * np.median(np.abs(X - self.med), 0), 0.1 + 0.05 * np.abs(self.med))
        self.k = max(3, X.shape[1] // 10)
        s = np.array([self._z(x) for x in X])
        self.thr = float(max(np.percentile(s, 99.5) * 1.15, 1.3))
        self.n = len(X)
        self.trained_at = time.time()
        self.empty_score = (float(s.mean()), float(s.std()))
        return self

    def _z(self, xs):
        z = np.abs((xs - self.med) / self.scale)
        return float(np.sort(z)[-self.k:].mean())

    def predict(self, x):
        return {"score": self._z(x[self.idx]), "thr": self.thr}

    def info(self):
        return dict(kind=self.kind, nodes=self.nodes, n_windows=self.n,
                    trained_at=self.trained_at, thr=self.thr)


def save(bundle, path):
    joblib.dump(bundle, path)


def load(path):
    return joblib.load(path)
