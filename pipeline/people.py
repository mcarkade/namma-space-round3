"""Person masks, so people in the frames give COLMAP no features and do not train into the splats.

  python people.py detect --images <frames> --out <masks>      one mask per frame, plus people.json
  (sfm.py --masks <masks> then extracts features outside the masks and writes undistorted copies to
  <work>/scene/masks, which train.py reads.)

A mask is <frame name>.png (COLMAP's naming): white where the frame is used, black where a person is.
People are found with torchvision's Mask R-CNN (COCO "person"), and each mask is grown by GROW of the
frame width to cover motion blur and loose outlines. Every person is masked, standing or walking: a
person standing still in every view leaves a hole, which is better than a person baked into the model.
Shadows and reflections of people are not masked.
"""
import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

IMAGE_EXT = {".jpg", ".jpeg", ".png"}
PERSON = 1        # COCO label id in torchvision's detection models
SCORE = 0.5       # detections below this score are ignored
GROW = 0.01       # mask growth, as a fraction of the frame width (about 19 px at 1920)
MOSTLY = 0.5      # frames more than half masked are listed in people.json


def detect(images, out, batch, threads):
    import torch
    from torchvision.models.detection import MaskRCNN_ResNet50_FPN_V2_Weights, maskrcnn_resnet50_fpn_v2
    if threads:
        torch.set_num_threads(threads)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = maskrcnn_resnet50_fpn_v2(weights=MaskRCNN_ResNet50_FPN_V2_Weights.DEFAULT).eval().to(device)
    out.mkdir(parents=True, exist_ok=True)
    names = sorted(p.name for p in images.iterdir() if p.suffix.lower() in IMAGE_EXT)
    stats, t0 = {}, time.time()
    for i in range(0, len(names), batch):
        chunk = names[i:i + batch]
        frames = [cv2.imread(str(images / n))[..., ::-1] for n in chunk]
        x = [torch.from_numpy(np.ascontiguousarray(f)).permute(2, 0, 1).float().div(255).to(device) for f in frames]
        with torch.inference_mode():
            found = model(x)
        for n, f, d in zip(chunk, frames, found):
            keep = (d["labels"] == PERSON) & (d["scores"] >= SCORE)
            person = (d["masks"][keep, 0] > 0.5).any(0).cpu().numpy() if keep.any() else np.zeros(f.shape[:2], bool)
            stats[n] = write_mask(out / f"{n}.png", person)
        done = i + len(chunk)
        if done % (batch * 50) < batch or done == len(names):
            print(f"[people] {done}/{len(names)} frames, {time.time() - t0:.0f} s", flush=True)
    report = summary(stats)
    (out / "people.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"[people] {report['frames_with_people']} of {report['frames']} frames have people; "
          f"{report['mean_masked_fraction']:.1%} of all pixels masked; {len(report['mostly_masked'])} frames over half masked")


def write_mask(path, person):
    """Grow the person area, save the keep-mask, return the masked fraction."""
    if person.any():
        r = max(1, round(GROW * person.shape[1]))
        person = cv2.dilate(person.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))) > 0
    if not cv2.imwrite(str(path), np.where(person, 0, 255).astype(np.uint8)):
        raise OSError(f"Could not save person mask {path}")
    return float(person.mean())


def summary(stats):
    masked = np.array(list(stats.values()) or [0.0])
    return {"frames": len(stats), "frames_with_people": int((masked > 0).sum()),
            "mean_masked_fraction": round(float(masked.mean()), 4),
            "mostly_masked": sorted(n for n, m in stats.items() if m > MOSTLY),
            "masked_fraction": {n: round(m, 4) for n, m in stats.items() if m > 0}}


def undistort_masks(masks, distorted, scene, log=print):
    """Write scene/masks/<name>.png for the undistorted training frames in scene/sparse.

    The masks are drawn on the original frames (COLMAP's OPENCV camera in `distorted`); training uses the
    undistorted PINHOLE frames, so each mask is remapped with the same camera change. Nearest-neighbour
    sampling keeps it black and white; outside the original frame counts as usable."""
    import pycolmap
    src_rec, dst_rec = pycolmap.Reconstruction(distorted), pycolmap.Reconstruction(scene / "sparse")
    src_cam = {im.name: src_rec.cameras[im.camera_id] for im in src_rec.images.values()}
    out = scene / "masks"
    out.mkdir(exist_ok=True)
    maps, written = {}, 0
    for im in dst_rec.images.values():
        path = masks / f"{im.name}.png"
        if not path.exists():
            continue
        a, b = src_cam[im.name], dst_rec.cameras[im.camera_id]
        key = (a.camera_id, b.camera_id)
        if key not in maps:
            maps[key] = remap_tables(a, b)
        m = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        cv2.imwrite(str(out / f"{im.name}.png"),
                    cv2.remap(m, *maps[key], cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=255))
        written += 1
    log(f"Undistorted {written} person masks to {out}")
    return written


def remap_tables(src, dst):
    """cv2 remap tables from a COLMAP OPENCV camera (fx, fy, cx, cy, k1, k2, p1, p2) to a PINHOLE one."""
    if src.model.name != "OPENCV" or dst.model.name != "PINHOLE":
        raise ValueError(f"expected OPENCV -> PINHOLE cameras, got {src.model.name} -> {dst.model.name}")
    fx, fy, cx, cy, *dist = src.params
    K = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1]])
    gx, gy, hx, hy = dst.params
    K2 = np.array([[gx, 0, hx], [0, gy, hy], [0, 0, 1]])
    return cv2.initUndistortRectifyMap(K, np.array(dist), None, K2, (dst.width, dst.height), cv2.CV_32FC1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("detect", help="mask the people in a folder of frames")
    d.add_argument("--images", type=Path, required=True)
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("--batch", type=int, default=4)
    d.add_argument("--threads", type=int, default=0, help="CPU threads for torch (default: torch's choice)")
    args = ap.parse_args()
    detect(args.images, args.out, args.batch, args.threads)


if __name__ == "__main__":
    main()
