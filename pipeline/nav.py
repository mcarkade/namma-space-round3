"""Stage 5: build the walkable map the viewer uses for collision, stairs and the minimap.

Splats have no surfaces, so walls and floors are inferred from how much opacity
the Gaussians pile up in each place. Training builds walls from many faint,
overlapping Gaussians (the median opacity is about 0.06), so opacity is summed
rather than counting only the opaque ones:
  * The camera path is known to be walkable. The foot point under every frame
    is the camera position minus the camera height, which also gives the height
    of every stair the person climbed.
  * From those seeds a flood fill spreads over 5 cm cells. A neighbour cell is
    walkable if it has floor opacity within a small step of the current height
    and too little opacity between ankle and head height above it to be a wall
    or furniture.
  * The fill never goes further than --reach metres from the camera path, so
    mirror reflections and views through windows cannot leak the map outside.
Surfaces stacked above each other (two storeys) go into separate layers.

Output: nav.bin (Int16 millimetres, -32768 = blocked), nav.json (grid geometry
for the manifest) and nav_preview.png for a visual check.
"""
import argparse
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import pycolmap
from ply import read_vertices
from scipy import ndimage

from common import log, read_json, write_json

BLOCKED = -32768
STEP = 0.06          # floor height change allowed between neighbouring cells off the camera path (m)
ANKLE, HEAD = 0.25, 1.70
SAME_SURFACE = 0.5   # heights closer than this in one cell are the same surface (m)
BODY = 0.25          # half-width of the space a walking person occupies (m)
FLOOR_OPACITY = 0.3  # summed opacity near a height that counts as floor
MAX_HOLE = 2.0       # enclosed gaps up to this area with nothing standing in them are floor (m2)
SEED_BELOW, SEED_ABOVE = 0.4, 0.8  # the floor under a frame is searched this far below and above camera height
                                   # minus --camera-height (m): a phone is often held lower, rarely higher
LEVEL_SNAP = 0.1     # walkable heights this close to a storey's floor are set to it, so flat floors walk flat (m)
SEED_ON_LEVEL = 0.1  # a foot point this close to a storey floor is on it, even where its floor evidence is thin (m)
SPECK_CELLS = 4      # blocked specks up to this many cells inside flat floor are floaters, not obstacles
PIT_DEPTH = 0.1      # a stair cell this far below most of its 8 neighbours is a hole in the evidence, not a step (m)


def fill_specks(layers):
    """Open tiny blocked specks inside flat walkable floor, in place; returns how many cells.

    A floater between ankle and head height blocks the 5 cm cell under it. In open floor these
    specks are invisible posts the walker bumps into. A group of up to SPECK_CELLS blocked cells
    (8-connected) whose surrounding cells in the same layer are all walkable and within STEP of each
    other gets their median height. Anything bigger, or at a wall or edge, stays blocked."""
    filled = 0
    for L in range(layers.shape[0]):
        h = layers[L]
        walk = ~np.isnan(h)
        lab, n = ndimage.label(~walk, structure=np.ones((3, 3)))
        if not n:
            continue
        size = np.bincount(lab.ravel())
        d, w = h.shape
        for k, box in enumerate(ndimage.find_objects(lab), 1):
            if box is None or size[k] > SPECK_CELLS:
                continue
            r0, r1 = max(box[0].start - 1, 0), min(box[0].stop + 1, d)
            c0, c1 = max(box[1].start - 1, 0), min(box[1].stop + 1, w)
            cells = lab[r0:r1, c0:c1] == k
            ring = ndimage.binary_dilation(cells, structure=np.ones((3, 3))) & ~cells
            touches_edge = box[0].start == 0 or box[1].start == 0 or box[0].stop == d or box[1].stop == w
            sub = h[r0:r1, c0:c1]
            if touches_edge or not walk[r0:r1, c0:c1][ring].all():
                continue
            around = sub[ring]
            if np.ptp(around) > STEP:
                continue
            sub[cells] = np.median(around)
            filled += int(cells.sum())
    return filled


def fill_pits(layers, floor_ys):
    """Raise one-cell pits on stairs to the step around them, in place; returns how many.

    On a flight, one cell sometimes reads the floor below (too few Gaussians on that bit of tread).
    A walkable cell counts as a pit if at least 5 of its 8 neighbours in the same layer are more
    than PIT_DEPTH higher; it is set to the median of those neighbours, but only if that height is
    a stair (not within LEVEL_SNAP of a storey floor), so floor edges next to a flight stay."""
    filled = 0
    floor_ys = np.asarray(floor_ys, np.float32)
    for L in range(layers.shape[0]):
        h = layers[L]
        pad = np.pad(h, 2, constant_values=np.nan)
        d, w = h.shape
        ring = lambda k: np.stack([pad[2 + dr:2 + dr + d, 2 + dc:2 + dc + w]
                                   for dr in range(-k, k + 1) for dc in range(-k, k + 1) if dr or dc])
        nb, wide = ring(1), ring(2)
        with np.errstate(invalid="ignore"):
            high = nb > h[None] + PIT_DEPTH
            area = (wide > h[None] + PIT_DEPTH).sum(0)
        cand = ~np.isnan(h) & (high.sum(0) >= 5) & (area >= 12)
        if not cand.any():
            continue
        r, c = np.nonzero(cand)
        new = np.nanmedian(np.where(high[:, r, c], nb[:, r, c], np.nan), axis=0)
        stair = np.abs(new[:, None] - floor_ys[None]).min(1) > LEVEL_SNAP
        h[r[stair], c[stair]] = new[stair]
        filled += int(stair.sum())
    return filled


def load_gaussians(ply, min_opacity, max_size):
    """Centres and opacities of Gaussians that are not negligible and not huge (huge ones are background)."""
    v = read_vertices(ply)
    xyz = np.stack([v["x"], v["y"], v["z"]], 1).astype(np.float32)
    alpha = 1 / (1 + np.exp(-np.asarray(v["opacity"], np.float64)))
    size = np.exp(np.max(np.stack([v["scale_0"], v["scale_1"], v["scale_2"]], 1), 1))
    keep = (alpha > min_opacity) & (size < max_size)
    return xyz[keep], alpha[keep]


class CellIndex:
    """Gaussian heights and opacities grouped by grid cell and sorted by height, for fast range sums."""

    def __init__(self, xyz, alpha, origin, cell, w, d):
        col = np.floor((xyz[:, 0] - origin[0]) / cell).astype(np.int64)
        row = np.floor((xyz[:, 2] - origin[1]) / cell).astype(np.int64)
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < d)
        key = row[ok] * w + col[ok]
        y, a = xyz[ok, 1], alpha[ok]
        order = np.lexsort((y, key))
        self.key, self.y, self.a = key[order], y[order], a[order]
        self.cum = np.r_[0.0, np.cumsum(self.a)]
        self.start = np.searchsorted(self.key, np.arange(w * d + 1))
        self.w, self.d = w, d

    def span(self, r, c, lo, hi):
        k = r * self.w + c
        s, e = self.start[k], self.start[k + 1]
        h = self.y[s:e]
        return s + np.searchsorted(h, lo), s + np.searchsorted(h, hi)

    def opacity(self, r, c, lo, hi):
        i, j = self.span(r, c, lo, hi)
        return float(self.cum[j] - self.cum[i])

    def floor_under(self, r, c, lo, hi, k):
        """Height of the densest surface between heights lo and hi in the disk of k cells around (r, c), or None."""
        ys, al = [], []
        for dr in range(-k, k + 1):
            for dc in range(-k, k + 1):
                rr, cc = r + dr, c + dc
                if dr * dr + dc * dc <= k * k and 0 <= rr < self.d and 0 <= cc < self.w:
                    i, j = self.span(rr, cc, lo, hi)
                    ys.append(self.y[i:j])
                    al.append(self.a[i:j])
        y, a = np.concatenate(ys), np.concatenate(al)
        if a.sum() < FLOOR_OPACITY:
            return None
        edges = np.arange(lo, hi + 0.02, 0.02)
        hist = np.convolve(np.histogram(y, edges, weights=a)[0], [1, 2, 1], "same")
        b = int(hist.argmax())
        near = np.abs(y - (edges[b] + 0.01)) < 0.04
        return float(np.dot(y[near], a[near]) / a[near].sum())

    def floor_near(self, r, c, h):
        """Opacity-weighted floor height within STEP of h, or None if there is too little floor there."""
        i, j = self.span(r, c, h - STEP, h + STEP)
        wsum = self.cum[j] - self.cum[i]
        if wsum < FLOOR_OPACITY:
            return None
        return float(np.dot(self.y[i:j], self.a[i:j]) / wsum)


def seed_heights(idx, feet, floor_ys, origin, cell):
    """Floor height under each foot point (camera minus camera height), median-filtered along the walk.

    A storey floor in range wins if there is floor there: below a shiny floor its reflection is
    often as dense. A foot point within SEED_ON_LEVEL of a storey floor takes that floor even where
    it has little evidence (otherwise a floater above it can win). Otherwise (stairs, landings) the
    densest surface in range is taken."""
    k = int(round(0.2 / cell))
    out = []
    for f in feet:
        c0, r0 = np.floor((f[[0, 2]] - origin) / cell).astype(int)
        low, high = f[1] - SEED_BELOW, f[1] + SEED_ABOVE
        levels = sorted((y for y in floor_ys if low <= y <= high), key=lambda y: abs(y - f[1]))
        h = next((v for v in (idx.floor_under(r0, c0, y - LEVEL_SNAP, y + LEVEL_SNAP, k) for y in levels)
                  if v is not None), None)
        if h is None and levels and abs(levels[0] - f[1]) < SEED_ON_LEVEL:
            h = levels[0]   # a frame taken on a storey floor: thin floor evidence, not a surface higher up
        if h is None:
            h = idx.floor_under(r0, c0, low, high, k)
        if h is None:
            h = levels[0] if levels else f[1]
        out.append(h)
    return ndimage.median_filter(np.array(out), size=5, mode="nearest")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--splats", type=Path, required=True, help="trained point_cloud.ply in the aligned frame")
    ap.add_argument("--scene", type=Path, required=True, help="aligned scene folder (sparse/ and alignment.json)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cell", type=float, default=0.05)
    ap.add_argument("--reach", type=float, default=3.0, help="max distance from the camera path (m)")
    ap.add_argument("--obstacle-opacity", type=float, default=1.5,
                    help="summed opacity between ankle and head height that makes a cell a wall (default 1.5)")
    args = ap.parse_args()

    align = read_json(args.scene / "alignment.json")
    cam_h = align["camera_height_m"]
    rec = pycolmap.Reconstruction(args.scene / "sparse")
    cams = np.array([im.projection_center() for im in sorted(rec.images.values(), key=lambda im: im.name)])
    feet = cams - np.array([0, cam_h, 0])

    g, alpha = load_gaussians(args.splats, 0.02, 0.25)
    cell = args.cell
    lo = cams[:, [0, 2]].min(0) - args.reach - 0.5
    hi = cams[:, [0, 2]].max(0) + args.reach + 0.5
    w, d = (np.ceil((hi - lo) / cell)).astype(int)
    log(f"{len(g)} Gaussians, grid {w} x {d} cells of {cell * 100:.0f} cm")
    idx = CellIndex(g, alpha, lo, cell, w, d)

    # Distance from the camera path in plan view, used to bound the fill.
    path_img = np.zeros((d, w), np.uint8)
    fc = np.floor((feet[:, [0, 2]] - lo) / cell).astype(int)
    for a, b in zip(fc[:-1], fc[1:]):
        if np.abs(a - b).max() < int(1.0 / cell):     # do not draw across jumps between clips
            cv2.line(path_img, tuple(map(int, a)), tuple(map(int, b)), 1, 1)
    path_img[fc[:, 1], fc[:, 0]] = 1
    dist = cv2.distanceTransform(1 - path_img, cv2.DIST_L2, 5) * cell

    layers = np.full((2, d, w), np.nan, np.float32)

    def place(r, c, h):
        """Store height h in the first layer that is free or already holds this surface, adding a layer when
        every one is taken (each storey and stair landing stacked above a spot needs its own). False if already there."""
        nonlocal layers
        for L in range(len(layers)):
            cur = layers[L, r, c]
            if np.isnan(cur):
                layers[L, r, c] = h
                return True
            if abs(cur - h) < SAME_SURFACE:
                return False
        layers = np.concatenate([layers, np.full((1, d, w), np.nan, np.float32)])
        layers[-1, r, c] = h
        return True

    def clear_above(r, c, h):
        return idx.opacity(r, c, h + ANKLE, h + HEAD) < args.obstacle_opacity

    # Seeds: the foot path, interpolated so stairs are continuous and widened to the
    # space a person occupies, since the person physically walked there.
    # The phone is not held at exactly the same height in every frame, so the foot height
    # under each camera is taken from the floor measured there, not camera height minus a constant.
    floor_ys = np.array([f["y"] for f in align.get("floors", [])] or [0.0])
    measured = seed_heights(idx, feet, floor_ys, lo, cell)
    log(f"Floor under the frames: median {np.median(np.abs(measured - feet[:, 1])) * 100:.0f} cm "
        f"from camera height minus {cam_h} m")
    feet = feet.copy()
    feet[:, 1] = measured

    queue = deque()
    k = int(round(BODY / cell))
    disk = [(dr, dc) for dr in range(-k, k + 1) for dc in range(-k, k + 1) if dr * dr + dc * dc <= k * k]
    for a, b in zip(feet[:-1], feet[1:]):
        if np.linalg.norm((a - b)[[0, 2]]) > 1.0:
            continue
        n = max(1, int(np.linalg.norm((a - b)[[0, 2]]) / (cell / 2)))
        for t in np.linspace(0, 1, n + 1):
            p = a + t * (b - a)
            c, r = np.floor((p[[0, 2]] - lo) / cell).astype(int)
            for dr, dc in disk:
                if 0 <= r + dr < d and 0 <= c + dc < w and place(r + dr, c + dc, float(p[1])):
                    queue.append((r + dr, c + dc, float(p[1])))

    # Flood fill over floor evidence near the current height.
    while queue:
        r, c, h = queue.popleft()
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            rr, cc = r + dr, c + dc
            if not (0 <= rr < d and 0 <= cc < w) or dist[rr, cc] > args.reach:
                continue
            nh = idx.floor_near(rr, cc, h)
            if nh is None:
                # No floor Gaussians in this cell: allow it only next to the path (plain floors can be
                # sparse) and only at a storey's floor level. Otherwise one floater near the path spreads
                # its height down a whole bare corridor as a second, raised surface. Stairs come from the
                # walked path itself.
                if dist[rr, cc] > 0.5 or np.abs(floor_ys - h).min() > LEVEL_SNAP:
                    continue
                nh = h
            if clear_above(rr, cc, nh) and place(rr, cc, nh):
                queue.append((rr, cc, nh))

    # Fill gaps enclosed by walkable floor. Plain or shiny floors leave few Gaussians, and each
    # gap would act as an invisible wall. A gap is filled cell by cell where nothing stands
    # between ankle and head height, unless it is large or has a walked surface far below it
    # (a stairwell opening).
    for L in range(len(layers)):
        m = ~np.isnan(layers[L])
        if not m.any():
            continue
        lab, n = ndimage.label(ndimage.binary_fill_holes(m) & ~m)
        if not n:
            continue
        small = np.r_[False, np.bincount(lab.ravel())[1:] * cell * cell <= MAX_HOLE]
        _, (ir, ic) = ndimage.distance_transform_edt(~m, return_indices=True)
        others = np.delete(layers, L, axis=0)
        filled = 0
        for r, c in zip(*np.nonzero(small[lab])):
            h = float(layers[L, ir[r, c], ic[r, c]])
            if np.any(others[:, r, c] < h - SAME_SURFACE):
                continue
            if clear_above(r, c, h):
                layers[L, r, c] = h
                filled += 1
        log(f"Layer {L}: {n} enclosed gaps, {filled} cells filled")

    for y0 in floor_ys:
        layers[np.abs(layers - y0) < LEVEL_SNAP] = y0
    log(f"Filled {fill_pits(layers, floor_ys)} one-cell pits on stairs, {fill_specks(layers)} cells of blocked specks in open floor")

    used = [L for L in range(len(layers)) if (~np.isnan(layers[L])).any()]
    layers = layers[used]
    out = np.where(np.isnan(layers), BLOCKED, np.clip(np.round(layers * 1000), -32767, 32767)).astype("<i2")
    args.out.mkdir(parents=True, exist_ok=True)
    out.tofile(args.out / "nav.bin")
    meta = {"file": "nav.bin", "origin": [round(float(lo[0]), 4), round(float(lo[1]), 4)], "cell": cell,
            "width": int(w), "depth": int(d), "layers": len(used)}
    write_json(args.out / "nav.json", meta)

    # Preview: walkable cells coloured by height, camera path in red.
    walk = ~np.isnan(layers)
    top = np.where(walk, layers, -np.inf).max(0)
    anyw = walk.any(0)
    img = np.full((d, w, 3), 30, np.uint8)
    if anyw.any():
        t = (top - top[anyw].min()) / max(np.ptp(top[anyw]), 0.1)
        img[anyw] = cv2.applyColorMap((t[anyw] * 200 + 40).astype(np.uint8)[:, None], cv2.COLORMAP_VIRIDIS)[:, 0]
    img[path_img > 0] = (0, 0, 255)
    cv2.imwrite(str(args.out / "nav_preview.png"), img)
    area = walk.any(0).sum() * cell * cell
    log(f"Walkable area {area:.1f} m2 in {len(used)} layer(s); saved {args.out / 'nav.bin'}")


if __name__ == "__main__":
    main()
