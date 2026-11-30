"""Train a room model from recorded sessions.

    python -m rfzone.train --room lab --data data/sessions [--algo rf] [--ablate]
    python -m rfzone.train --room lab --nodes 1,2,3      # also use the reference node's features

A room whose data contains only count=0 gets a presence-only BaselineDetector.
"""
from __future__ import annotations
import argparse
import itertools
import json
from pathlib import Path
import numpy as np

from . import config as cfgmod, model
from .dataset import build_dataset, normalise


def _cols(names, nodes):
    keep = [i for i, n in enumerate(names) if int(n.split(":")[0][1:]) in nodes]
    return keep


def _plot_cm(m, path, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = np.array(m["confusion"], float)
    cmn = cm / np.maximum(cm.sum(1, keepdims=True), 1)
    fig, ax = plt.subplots(figsize=(5.2, 4.6))
    im = ax.imshow(cmn, cmap="Blues", vmin=0, vmax=1)
    ax.set_xticks(range(len(m["classes"]))); ax.set_xticklabels(m["classes"])
    ax.set_yticks(range(len(m["classes"]))); ax.set_yticklabels(m["classes"])
    ax.set_xlabel("predicted people"); ax.set_ylabel("true people"); ax.set_title(title)
    for i in range(len(cm)):
        for j in range(len(cm)):
            if cm[i, j]:
                ax.text(j, i, int(cm[i, j]), ha="center", va="center", fontsize=7,
                        color="white" if cmn[i, j] > .5 else "black")
    fig.colorbar(im, fraction=.046); fig.tight_layout(); fig.savefig(path, dpi=130); plt.close(fig)


def fmt(m):
    f = lambda v: "  n/a" if v is None else f"{v:5.3f}"
    return (f"acc {m['accuracy']:.3f} | macroF1 {m['macro_f1']:.3f} | ±1 {m['within1']:.3f} | MAE {m['mae']:.2f} "
            f"| presence F1 {f(m['presence_f1'])} recall {f(m['presence_recall'])} spec {f(m['empty_specificity'])} "
            f"| state F1 {m['state_f1']:.3f}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/rooms.yaml")
    ap.add_argument("--data", default="data/sessions")
    ap.add_argument("--room", required=True)
    ap.add_argument("--nodes", help="comma list of node ids (default: room's features_from)")
    ap.add_argument("--algo", default="rf", choices=["rf", "et", "gb", "svm", "xgb"])
    ap.add_argument("--out", default="models")
    ap.add_argument("--ablate", action="store_true", help="CV for every subset of nodes")
    ap.add_argument("--group-by", default="session", choices=["session", "segment"])
    a = ap.parse_args(argv)

    cfg = cfgmod.load(a.config)
    room = cfg.rooms[a.room]
    nodes = [int(x) for x in a.nodes.split(",")] if a.nodes else room.features_from
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    print(f"room '{room.id}' nodes {nodes}")
    ds = build_dataset(a.data, room.id, nodes, cfg.window_s, cfg.stride_s,
                       count_cap=room.count_cap, expected_pps=cfg.expected_pps)
    if len(ds) == 0:
        raise SystemExit("no labelled windows found - record sessions first")
    if set(ds.y.tolist()) != {0}:
        Xn, keep, ref = normalise(ds)
        dropped = sorted(set(ds.session[~keep]))
        if dropped:
            print(f"  WARNING: dropped sessions without >=10 empty windows (needed for baseline): {dropped}")
        if keep.sum() == 0:
            raise SystemExit("no session contains empty-room data; record a count=0 segment in each session")
        ds = type(ds)(Xn, ds.y[keep], ds.session[keep], ds.segment[keep], ds.activity[keep], ds.names)
    else:
        ref = None
    classes = sorted(set(ds.y.tolist()))
    print("  windows per count:", {c: int((ds.y == c).sum()) for c in classes})

    if classes == [0]:
        from .model import BaselineDetector
        det = BaselineDetector(room.id, nodes, ds.names, cfg.window_s).fit(ds.X)
        model.save(det, out / f"{room.id}_baseline.joblib")
        print(f"  empty-only data -> baseline detector, threshold {det.thr:.2f} "
              f"(empty scores {det.empty_score[0]:.2f}±{det.empty_score[1]:.2f}); "
              f"record some occupied sessions to train a count model")
        return

    groups = ds.session if a.group_by == "session" else ds.segment
    if len(set(groups)) < 2:
        print("  WARNING: only one session -> falling back to segment groups; results will be optimistic. "
              "Record on several days / seating arrangements.")
        groups = ds.segment
    print(f"  {len(set(groups))} groups ({a.group_by}); algo {a.algo}")

    if a.ablate:
        res = {}
        for r in range(1, len(nodes) + 1):
            for sub in itertools.combinations(nodes, r):
                cols = _cols(ds.names, set(sub))
                m, _, _ = model.cross_validate(ds.X[:, cols], ds.y, groups, a.algo, classes,
                                            room.capacity, room.full_fraction)
                res[",".join(map(str, sub))] = {k: m[k] for k in ("accuracy", "macro_f1", "within1", "mae",
                                                                  "presence_f1", "state_f1")}
                print(f"  nodes {str(sub):12s} {fmt(m)}")
        (out / f"{room.id}_ablation.json").write_text(json.dumps(res, indent=1))

    m, _, _ = model.cross_validate(ds.X, ds.y, groups, a.algo, classes, room.capacity, room.full_fraction)
    print("  grouped CV:", fmt(m))
    _plot_cm(m, out / f"{room.id}_confusion.png", f"{room.name}: grouped CV ({a.algo})")
    predictor = model.fit_proba(model.make_estimator(a.algo), ds.X, ds.y, classes)
    reg = model.make_regressor().fit(ds.X, ds.y)
    b = model.ClassifierBundle(room.id, nodes, classes, ds.names, predictor, reg, ref, cfg.window_s, m, a.algo, len(ds))
    model.save(b, out / f"{room.id}.joblib")
    (out / f"{room.id}_report.json").write_text(json.dumps(m, indent=1))
    print(f"  saved {out / (room.id + '.joblib')}")


if __name__ == "__main__":
    main()
