"""Turn recorded sessions into windowed feature matrices."""
from __future__ import annotations
import json
from dataclasses import dataclass
from pathlib import Path
import numpy as np

from . import features, protocol
from .recorder import REC


def read_node_file(path: Path):
    """-> t, rssi, amp, seq arrays (cached next to the raw file)."""
    path = Path(path)
    cache = path.with_suffix(".npz")
    size = path.stat().st_size
    if cache.exists():
        z = np.load(cache)
        if int(z["size"]) == size:
            return z["t"], z["rssi"], z["amp"], z["seq"]
    data = path.read_bytes()
    ts, rs, am, sq = [], [], [], []
    off = 0
    while off + REC.size <= len(data):
        recv, n = REC.unpack_from(data, off)
        off += REC.size
        d = protocol.decode(data[off:off + n])
        off += n
        if d is None:
            continue
        ts.append(recv); rs.append(d[3]); sq.append(d[1]); am.append(d[7])
    t = np.asarray(ts, np.float64)
    order = np.argsort(t, kind="stable")
    out = (t[order], np.asarray(rs, np.float32)[order],
           np.asarray(am, np.float32).reshape(-1, protocol.N_SC)[order],
           np.asarray(sq, np.uint32)[order])
    np.savez(cache, t=out[0], rssi=out[1], amp=out[2], seq=out[3], size=size)
    return out


def load_segments(sdir: Path) -> list[dict]:
    f = Path(sdir) / "segments.jsonl"
    if not f.exists():
        return []
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()]


@dataclass
class Dataset:
    X: np.ndarray
    y: np.ndarray
    session: np.ndarray
    segment: np.ndarray
    activity: np.ndarray
    names: list[str]

    def __len__(self):
        return len(self.y)


def build_dataset(data_dir, room_id: str, node_ids: list[int], window_s=10.0, stride_s=2.0,
                  trim_s=3.0, count_cap: int | None = None, expected_pps=50.0,
                  min_fill=0.4, sessions: list[str] | None = None, verbose=True) -> Dataset:
    """Slide a window over every labelled segment of `room_id`.

    Features come from `node_ids` (they may include nodes from other rooms,
    e.g. an empty-room reference node, as long as they were recorded in the
    same session).
    """
    X, y, ses, seg_id, act = [], [], [], [], []
    names: list[str] = []
    min_pkts = int(min_fill * expected_pps * window_s)
    for sdir in sorted(p for p in Path(data_dir).iterdir() if p.is_dir()):
        if sessions and sdir.name not in sessions:
            continue
        segs = [s for s in load_segments(sdir) if s["room"] == room_id and s.get("t1")]
        if not segs:
            continue
        arrs = {}
        for nid in node_ids:
            f = sdir / f"node_{nid}.bin"
            if f.exists():
                arrs[nid] = read_node_file(f)
        if len(arrs) != len(node_ids):
            if verbose:
                print(f"  skip {sdir.name}: missing nodes {sorted(set(node_ids) - set(arrs))}")
            continue
        for si, s in enumerate(segs):
            c = int(s["count"]) if count_cap is None else min(int(s["count"]), count_cap)
            a, b = s["t0"] + trim_s, s["t1"] - trim_s
            t0 = a
            while t0 + window_s <= b:
                win = {}
                for nid, (t, r, am, _) in arrs.items():
                    i, j = np.searchsorted(t, [t0, t0 + window_s])
                    win[nid] = (t[i:j], r[i:j], am[i:j]) if j - i >= min_pkts else None
                t0 += stride_s
                if any(v is None for v in win.values()):
                    continue
                rv = features.room_vector(win)
                if rv is None:
                    continue
                X.append(rv[0]); names = rv[1]
                y.append(c); ses.append(sdir.name); seg_id.append(f"{sdir.name}#{si}")
                act.append(s.get("activity", ""))
    if verbose:
        print(f"  {len(y)} windows for room '{room_id}' from nodes {node_ids}")
    return Dataset(np.asarray(X, np.float32).reshape(len(y), -1), np.asarray(y, int),
                   np.asarray(ses), np.asarray(seg_id), np.asarray(act), names)


def session_baselines(ds: Dataset, min_empty: int = 10) -> dict:
    """Median feature vector of the empty (count==0) windows of each session."""
    out = {}
    for s in sorted(set(ds.session)):
        e = (ds.session == s) & (ds.y == 0)
        if e.sum() >= min_empty:
            out[s] = np.median(ds.X[e], 0)
    return out


def normalise(ds: Dataset):
    """Subtract each session's own empty-room baseline.

    Returns (Xn, keep_mask, baseline_ref) - sessions without empty data are dropped,
    baseline_ref is the mean baseline (fallback when no live calibration exists).
    """
    base = session_baselines(ds)
    keep = np.array([s in base for s in ds.session])
    Xn = np.zeros_like(ds.X)
    for s, b in base.items():
        m = ds.session == s
        Xn[m] = ds.X[m] - b
    ref = np.mean(list(base.values()), 0) if base else None
    return Xn[keep], keep, ref
