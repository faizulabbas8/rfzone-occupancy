"""Multi-sensor fusion, used by train_csv.py and (through the saved model) by the live pages.

 * feature level : mean / max / min of the same signal feature across the nodes ("how disturbed is the most disturbed link")
 * decision level: one model per node, averaged with the model that sees all nodes
 * fallback      : if a node is offline (its columns are empty) only the per-node models of the others are used

The saved model takes the same columns as before (<feature>_nK...), so the caller does not change.
"""
import re
import numpy as np, pandas as pd
from sklearn.base import clone

NODE_RE = re.compile(r"^(.*)_n(\d+)(_avg|_std|_m30|_s30)?$")


def node_columns(cols):
    """{node number: [its columns]}"""
    out = {}
    for c in cols:
        m = NODE_RE.match(c)
        if m:
            out.setdefault(int(m.group(2)), []).append(c)
    return dict(sorted(out.items()))


def add_fused(X):
    """X plus fuse_<mean|max|min>_<feature> columns for every feature that two or more nodes have"""
    groups = {}
    for c in X.columns:
        m = NODE_RE.match(c)
        if m:
            groups.setdefault(m.group(1) + (m.group(3) or ""), []).append(c)
    new = {}
    for name, cs in groups.items():
        if len(cs) > 1:
            g = X[cs]
            new[f"fuse_mean_{name}"], new[f"fuse_max_{name}"], new[f"fuse_min_{name}"] = g.mean(axis=1), g.max(axis=1), g.min(axis=1)
    return pd.concat([X, pd.DataFrame(new, index=X.index)], axis=1) if new else X


class _Fusion:
    can_degrade = True

    def __init__(self, base, fused=True):
        self.base, self.fused = base, fused       # fused=False: all-node model on the plain columns (per-node models only as fallback)

    def _joint_x(self, X):
        return add_fused(X) if self.fused else X

    def fit(self, X, y):
        self.columns_ = list(X.columns)
        self.nodes_ = node_columns(self.columns_)
        y = np.asarray(y)
        Xj = self._joint_x(X)
        self.joint_columns_ = list(Xj.columns)
        self.joint_ = clone(self.base).fit(Xj, y)
        self.per_node_ = {k: clone(self.base).fit(X[cs], y) for k, cs in self.nodes_.items()}
        if hasattr(self.joint_, "classes_"):
            self.classes_ = self.joint_.classes_
        return self

    def _combine(self, X, method):
        X = X.reindex(columns=self.columns_)
        live = [k for k, cs in self.nodes_.items() if not X[cs].isna().any().any()]
        if not live:
            raise ValueError("no sensor has complete data")
        everyone = len(live) == len(self.nodes_)
        if everyone:
            joint = getattr(self.joint_, method)(self._joint_x(X)[self.joint_columns_])
            if not self.fused:
                return joint
        single = np.mean([getattr(self.per_node_[k], method)(X[self.nodes_[k]]) for k in live], axis=0)
        return (joint + single) / 2 if everyone else single


class FusionClassifier(_Fusion):
    def predict_proba(self, X):
        return self._combine(X, "predict_proba")

    def predict(self, X):
        return self.classes_[np.argmax(self.predict_proba(X), axis=1)]

    def importance(self):
        return list(zip(self.joint_columns_, map(float, self.joint_.feature_importances_)))


class FusionRegressor(_Fusion):
    def predict(self, X):
        return self._combine(X, "predict")
