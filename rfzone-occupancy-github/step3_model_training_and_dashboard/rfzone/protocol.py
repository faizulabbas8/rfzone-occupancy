"""Wire format between ESP32 nodes and the gateway (little endian).

Header (22 bytes) followed by `len` bytes of raw CSI (int8 pairs [imag, real]
per subcarrier; 128 bytes = 64 subcarriers from the L-LTF):

    magic 'RZ' | ver u8 | node_id u8 | seq u32 | ts_us u64 | rssi i8 | noise i8
    | channel u8 | flags u8 | len u16
"""
from __future__ import annotations
import struct
import numpy as np

MAGIC = b"RZ"
VERSION = 1
HDR = struct.Struct("<2sBBIQbbBBH")
HDR_SIZE = HDR.size            # 22
CSI_BYTES = 128                # 64 subcarriers x (imag, real)
# 52 usable subcarriers of a 20 MHz L-LTF (index 32 is DC, 0-5 and 59-63 are guard)
VALID_SC = np.r_[6:32, 33:59]
N_SC = len(VALID_SC)


def pack(node_id: int, seq: int, ts_us: int, rssi: int, noise: int,
         channel: int, flags: int, raw: bytes) -> bytes:
    return HDR.pack(MAGIC, VERSION, node_id, seq & 0xFFFFFFFF, ts_us & 0xFFFFFFFFFFFFFFFF,
                    rssi, noise, channel, flags, len(raw)) + raw


def amp_from_raw(raw: bytes) -> np.ndarray:
    a = np.frombuffer(raw[:CSI_BYTES], dtype=np.int8).astype(np.float32)
    return np.hypot(a[0::2], a[1::2])[VALID_SC]


def decode(dg: bytes):
    """-> (node_id, seq, ts_us, rssi, noise, channel, flags, amp[52]) or None."""
    if len(dg) < HDR_SIZE + CSI_BYTES or dg[:2] != MAGIC:
        return None
    _, ver, node, seq, ts, rssi, noise, ch, flags, n = HDR.unpack_from(dg)
    if ver != VERSION or n < CSI_BYTES or len(dg) < HDR_SIZE + n:
        return None
    return node, seq, ts, rssi, noise, ch, flags, amp_from_raw(dg[HDR_SIZE:HDR_SIZE + n])
