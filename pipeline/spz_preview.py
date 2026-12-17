"""Write a smaller preview copy of an .spz, for the viewer to show while the full file downloads.

  python spz_preview.py <in.spz> <out.spz> --keep 600000 [--sh 1]

Keeps the splats that cover the most: opacity times the area of their two largest axes. Small and faint
splats add fine detail; dropping them first keeps walls, floor and seats in place. The full file then
replaces the preview in the viewer, so nothing is lost.
"""
import argparse
import gzip
import struct
from pathlib import Path

import numpy as np

SH_DIM = {0: 0, 1: 3, 2: 8, 3: 15}


def read(path):
    raw = gzip.decompress(Path(path).read_bytes())
    magic, version, n, sh, frac, flags, _ = struct.unpack_from("<IIIBBBB", raw, 0)
    if magic != 0x5053474E or version not in (2, 3):
        raise SystemExit(f"{path}: not an SPZ v2/v3 file")
    rot = 4 if version == 3 else 3
    widths = {"pos": 9, "alpha": 1, "color": 3, "scale": 3, "rot": rot, "sh": SH_DIM[sh] * 3}
    cols, at = {}, 16
    for name, w in widths.items():
        cols[name] = np.frombuffer(raw, np.uint8, n * w, at).reshape(n, w)
        at += n * w
    if at != len(raw):
        raise SystemExit(f"{path}: {len(raw) - at} unexpected bytes after the splat data")
    return dict(version=version, n=n, sh=sh, frac=frac, flags=flags, cols=cols)


def write(path, s, keep, sh):
    cols = dict(s["cols"])
    cols["sh"] = cols["sh"][:, : SH_DIM[sh] * 3] if sh < s["sh"] else cols["sh"]
    sh = min(sh, s["sh"])
    # SH is stored coefficient-major per splat (15 coefficients x RGB for degree 3); lower degrees are a prefix.
    header = struct.pack("<IIIBBBB", 0x5053474E, s["version"], len(keep), sh, s["frac"], s["flags"], 0)
    body = b"".join(np.ascontiguousarray(cols[k][keep]).tobytes() for k in ("pos", "alpha", "color", "scale", "rot", "sh"))
    Path(path).write_bytes(gzip.compress(header + body, 9))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--keep", type=int, default=600_000, help="splats to keep (default 600000)")
    ap.add_argument("--sh", type=int, default=1, choices=range(4), help="highest SH degree to keep (default 1)")
    args = ap.parse_args()
    s = read(args.input)
    alpha = s["cols"]["alpha"][:, 0] / 255.0
    log_scale = s["cols"]["scale"].astype(np.float32) / 16.0 - 10.0
    two_largest = np.sort(log_scale, axis=1)[:, 1:].sum(axis=1)
    score = alpha * np.exp(two_largest)
    keep = np.sort(np.argsort(-score)[: min(args.keep, s["n"])])
    write(args.output, s, keep, args.sh)
    size = Path(args.output).stat().st_size
    print(f"{s['n']:,} -> {len(keep):,} splats, SH {min(args.sh, s['sh'])}, {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
