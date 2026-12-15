# Adapted from gsplat 1.5.3 examples/simple_trainer.py and datasets/colmap.py.
# Copyright the gsplat authors. https://github.com/nerfstudio-project/gsplat
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy at http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND. See the License for permissions and limitations.
# Modifications: official pycolmap, CPU cache, masked torch SSIM, resumable MCMC,
# dependency-free grid slicing, affine evaluation correction and standard PLY.
"""Train an antialiased MCMC 3DGS scene without changing its metric world frame.

Example, from the repository root::

    python -m pipeline.train --scene ../work/runs/room/scene \
        --out ../work/runs/room/train_room --data-factor 2 --cap-max 300000

``--steps`` is the total target step, including resumed steps. Learning-rate,
SH and MCMC schedules use a separate 30k-step horizon so short smoke tests can
continue into production training. Checkpoints include optimizer and RNG state.
Only load checkpoints you trust. The PLY contains neutral SH colours, raw opacity
logits, log scales and normalized wxyz rotations, in the input world frame.

Evaluation reports neutral and per-view affine-corrected metrics separately.
Correction fits a global 3x4 RGB affine map to valid, unsaturated test pixels,
following the evaluation colour-correction practice in gsplat's trainer. It does
not change geometry or exported colours. Numbers at a different resolution,
with correction, AA or masks are not directly comparable to published 3DGS.
"""

import argparse
import csv
import hashlib
import math
import os
from pathlib import Path
import shutil
import socket
import time

import cv2
import imageio.v2 as imageio
import numpy as np
import pycolmap
import torch
from torch import nn
from torch.nn import functional as F
from torch.utils.checkpoint import checkpoint
from scipy.spatial import cKDTree

if __package__:
    from .ply import write_vertices
    from .common import log, write_json
    from .bilagrid import BilateralGrid
else:
    from ply import write_vertices
    from common import log, write_json
    from bilagrid import BilateralGrid


def ssim(pred, target, mask=None):
    """Differentiable single-scale SSIM, HWC [0,1], Gaussian 11x11, sigma 1.5.

    Valid convolution matches the gsplat training convention. With masks, only
    windows whose entire footprint is valid contribute; ignored pixels cannot
    affect either the score or its gradients. Tiny images use a smaller window.
    """
    size = min(11, pred.shape[0], pred.shape[1])
    size -= (size + 1) % 2
    axis = torch.arange(size, device=pred.device, dtype=pred.dtype) - size // 2
    kernel = torch.exp(-axis.square() / (2 * 1.5**2))
    kernel /= kernel.sum()
    x, y = pred.permute(2, 0, 1)[None], target.permute(2, 0, 1)[None]
    moments = torch.cat((x, y, x * x, y * y, x * y), dim=1)
    channels = moments.shape[1]
    moments = F.conv2d(moments, kernel.view(1, 1, 1, size).expand(channels, 1, 1, size), groups=channels)
    moments = F.conv2d(moments, kernel.view(1, 1, size, 1).expand(channels, 1, size, 1), groups=channels)
    mx, my, xx, yy, xy = moments.chunk(5, dim=1)
    vx, vy, cov = xx - mx.square(), yy - my.square(), xy - mx * my
    score = ((2 * mx * my + 0.01**2) * (2 * cov + 0.03**2)) / (
        (mx.square() + my.square() + 0.01**2) * (vx + vy + 0.03**2)
    )
    if mask is None:
        return score.mean()
    valid = F.avg_pool2d(mask.float()[None, None], size, stride=1) >= 1 - 1e-7
    # No full valid window: SSIM contributes zero loss, L1 still supervises.
    return torch.where(valid, score, 0).sum() / (valid.sum() * 3).clamp_min(1) + (valid.sum() == 0).to(score.dtype)


def masked_mean(values, mask):
    if mask is None:
        return values.mean()
    return torch.where(mask[..., None], values, 0).sum() / (mask.sum() * values.shape[-1]).clamp_min(1)


def check_memory(root, reconstruction, factor, share=0.7):
    """Every training image is held decoded in RAM. Stop before loading if they would take more than
    `share` of the memory available now, instead of capping the frame count in advance."""
    need = 0
    for image in reconstruction.images.values():
        if (root / "images" / image.name).exists():
            camera = reconstruction.cameras[image.camera_id]
            need += max(1, camera.width // factor) * max(1, camera.height // factor) * 4   # RGB + mask
    try:
        free = next(int(line.split()[1]) * 1024 for line in open("/proc/meminfo") if line.startswith("MemAvailable"))
    except (OSError, StopIteration):
        try:
            import psutil
            free = psutil.virtual_memory().available
        except ImportError:
            return
    if need > share * free:
        raise SystemExit(f"Training images need {need / 2**30:.1f} GB of RAM; {free / 2**30:.1f} GB is available. "
                         f"Use a larger --data-factor, or thin the frames with run.py --train-max.")
    log(f"Training images need {need / 2**30:.1f} GB of RAM of {free / 2**30:.1f} GB available")


class Scene:
    """Read an undistorted model once; retain resized uint8 RGB on the CPU."""

    def __init__(self, root, factor, holdout_gap=0, train_stride=1):
        sparse = root / "sparse"
        if not any((sparse / f"cameras.{ext}").is_file() for ext in ("bin", "txt")):
            sparse = sparse / "0"
        reconstruction = pycolmap.Reconstruction(str(sparse))
        check_memory(root, reconstruction, factor)
        self.views, self.cameras = [], []
        signature = hashlib.sha256()
        for image in sorted(reconstruction.images.values(), key=lambda im: im.name):
            camera = reconstruction.cameras[image.camera_id]
            if camera.model_name != "PINHOLE":
                raise ValueError(f"{image.name}: expected undistorted PINHOLE, got {camera.model_name}")
            path = root / "images" / image.name
            if not path.exists():   # sfm undistorts only a thinned set of the placed frames
                continue
            rgb = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if rgb is None:
                raise FileNotFoundError(path)
            if rgb.shape[:2] != (camera.height, camera.width):
                raise ValueError(f"{path}: image dimensions disagree with COLMAP")
            width, height = max(1, camera.width // factor), max(1, camera.height // factor)
            if factor != 1:
                rgb = cv2.resize(rgb, (width, height), interpolation=cv2.INTER_AREA)
            rgb = np.ascontiguousarray(rgb[..., ::-1])
            K = camera.calibration_matrix().astype(np.float32)
            K[0] *= width / camera.width
            K[1] *= height / camera.height
            pose = image.cam_from_world()
            w2c = np.eye(4, dtype=np.float32)
            w2c[:3] = pose.matrix()
            mask_path = (root / "masks" / image.name).with_suffix(".png")
            # Also accept e.g. frame.jpg.png for segmentation tools that append .png.
            if not mask_path.exists():
                mask_path = root / "masks" / (image.name + ".png")
            mask = None
            if mask_path.exists():
                original_mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
                if original_mask is None or original_mask.shape != (camera.height, camera.width):
                    raise ValueError(f"Invalid mask dimensions: {mask_path}")
                # Conservative downscale: a resized pixel touching an ignored source
                # pixel is ignored too. This avoids mixing a person into valid RGB.
                coverage = cv2.resize((original_mask != 0).astype(np.float32), (width, height), interpolation=cv2.INTER_AREA)
                mask = np.ascontiguousarray(coverage >= 1 - 1e-7)
                if not mask.any():
                    log(f"Skipping fully masked frame {image.name}")
                    continue
                if mask.all():
                    mask = None
            view = dict(name=image.name, rgb=torch.from_numpy(rgb),
                        mask=None if mask is None else torch.from_numpy(mask),
                        K=torch.from_numpy(K), w2c=torch.from_numpy(w2c))
            self.views.append(view)
            self.cameras.append(dict(name=image.name, R=w2c[:3, :3].tolist(), t=w2c[:3, 3].tolist(),
                                     fx=float(K[0, 0]), fy=float(K[1, 1]), cx=float(K[0, 2]), cy=float(K[1, 2]),
                                     width=width, height=height, convention="world_to_camera_OpenCV", up_axis="+Y"))
            for value in (image.name.encode(), K.tobytes(), w2c.tobytes(), rgb.tobytes(), b"" if mask is None else mask.tobytes()):
                signature.update(value)
        if len(self.views) < 2:
            raise ValueError("At least two registered images are required for train/test splitting")
        # With a gap, the views within `holdout_gap` of a held-out view are left out of training too,
        # so the score is for a place the model was not trained right next to.
        self.test_ids = list(range(0, len(self.views), 8 * (holdout_gap + 1)))
        near = {j for t in self.test_ids for j in range(t - holdout_gap, t + holdout_gap + 1)}
        self.train_ids = [i for i in range(len(self.views)) if i not in near][::train_stride]
        points = list(reconstruction.points3D.values())
        self.xyz = np.array([p.xyz for p in points], dtype=np.float32).reshape(-1, 3)
        self.rgb = np.array([p.color for p in points], dtype=np.uint8).reshape(-1, 3)
        if len(self.xyz) < 4 or not np.isfinite(self.xyz).all():
            raise ValueError("Need at least four finite SfM points")
        signature.update(self.xyz.tobytes())
        signature.update(self.rgb.tobytes())
        self.signature = signature.hexdigest()
        centers = np.array([np.linalg.inv(v["w2c"].numpy())[:3, 3] for v in self.views])
        self.scale = max(float(np.linalg.norm(centers - centers.mean(0), axis=1).max()) * 1.1, 1e-4)
        if not self.train_ids:
            raise ValueError("No training images left after masking and holdout. Check coverage and holdout settings.")
        log(f"Cached {len(self.train_ids)} training / {len(self.test_ids)} test images on CPU; {len(self.xyz):,} SfM points; scene LR scale {self.scale:.4g}")


def initialize(scene, cap, device):
    xyz, rgb = scene.xyz, scene.rgb
    if len(xyz) > cap:
        ids = torch.randperm(len(xyz))[:cap].numpy()
        xyz, rgb = xyz[ids], rgb[ids]
        log(f"Subsampled SfM initialization to cap {cap:,}")
    distances = cKDTree(xyz).query(xyz, k=4, workers=1)[0][:, 1:]
    # MCMC preset: opacity .5, scale .1 times the RMS 3-neighbour distance.
    scales = np.log(np.maximum(np.sqrt(np.mean(distances**2, axis=1)) * 0.1, 1e-7))
    n = len(xyz)
    return nn.ParameterDict({
        "means": nn.Parameter(torch.from_numpy(xyz.copy())),
        "scales": nn.Parameter(torch.from_numpy(scales.astype(np.float32))[:, None].repeat(1, 3)),
        "quats": nn.Parameter(F.normalize(torch.randn(n, 4), dim=-1)),
        "opacities": nn.Parameter(torch.zeros(n)),
        "sh0": nn.Parameter(((torch.from_numpy(rgb.copy()).float() / 255 - 0.5) / 0.28209479177387814)[:, None]),
        "shN": nn.Parameter(torch.zeros(n, 15, 3)),
    }).to(device)


def make_optimizers(splats, scale):
    rates = dict(means=1.6e-4 * scale, scales=5e-3, quats=1e-3,
                 opacities=5e-2, sh0=2.5e-3, shN=2.5e-3 / 20)
    return {key: torch.optim.Adam([value], lr=rates[key], eps=1e-15, foreach=False)
            for key, value in splats.items()}


def render(splats, view, device, degree, crop=None):
    from gsplat import rasterization
    height, width = view["rgb"].shape[:2]
    K = view["K"].to(device).clone()
    if crop is not None:
        x, y, width, height = crop
        K[0, 2] -= x
        K[1, 2] -= y
    colors, _, info = rasterization(
        means=splats["means"], quats=splats["quats"], scales=splats["scales"].exp(),
        opacities=splats["opacities"].sigmoid(), colors=torch.cat((splats["sh0"], splats["shN"]), dim=1),
        viewmats=view["w2c"].to(device)[None], Ks=K[None], width=width, height=height,
        sh_degree=degree, packed=True, rasterize_mode="antialiased", near_plane=0.01,
        # None is black. gsplat 1.5.3's packed wrapper rejects an explicit Cx3
        # background despite the high-level API accepting that shape.
        far_plane=1e10,
    )
    return colors[0], info


@torch.no_grad()
def export_ply(splats, path):
    """Standard 3DGS PLY: SH rest is channel-major, quaternions are wxyz."""
    n = len(splats["means"])
    names = (["x", "y", "z", "nx", "ny", "nz"] + [f"f_dc_{i}" for i in range(3)]
             + [f"f_rest_{i}" for i in range(45)] + ["opacity"]
             + [f"scale_{i}" for i in range(3)] + [f"rot_{i}" for i in range(4)])
    rows = np.empty(n, dtype=[(name, "<f4") for name in names])
    parts = [splats["means"], torch.zeros_like(splats["means"]), splats["sh0"].flatten(1),
             splats["shN"].transpose(1, 2).flatten(1), splats["opacities"][:, None],
             splats["scales"], F.normalize(splats["quats"], dim=-1)]
    offset = 0
    for part in parts:
        array = part.detach().cpu().numpy()
        if not np.isfinite(array).all():
            raise ValueError("Cannot export nonfinite Gaussian parameters")
        for column in range(array.shape[1]):
            rows[names[offset + column]] = array[:, column]
        offset += array.shape[1]
    temporary = path.with_suffix(".ply.tmp")
    write_vertices(temporary, rows)
    os.replace(temporary, path)


def affine_correct(pred, target, mask):
    """Fit a global RGB affine map on CPU, excluding saturated/ignored pixels."""
    rgb = pred.detach().cpu().numpy().reshape(-1, 3).astype(np.float64)
    ref = target.detach().cpu().numpy().reshape(-1, 3).astype(np.float64)
    valid = np.ones(len(rgb), dtype=bool) if mask is None else mask.cpu().numpy().ravel().copy()
    valid &= ((rgb > 0.5 / 255) & (rgb < 1 - 0.5 / 255)).all(1)
    valid &= ((ref > 0.5 / 255) & (ref < 1 - 0.5 / 255)).all(1)
    indices = np.flatnonzero(valid)
    indices = indices[::max(1, math.ceil(len(indices) / 65536))]
    if len(indices) < 16:
        return pred, "skipped: fewer than 16 valid unsaturated pixels"
    design = np.column_stack((rgb[indices], np.ones(len(indices))))
    if np.linalg.matrix_rank(design) < 4:
        return pred, "skipped: rank-deficient RGB fit"
    weights = np.linalg.lstsq(design, ref[indices], rcond=None)[0]
    tensor = torch.as_tensor(weights, device=pred.device, dtype=pred.dtype)
    return (pred @ tensor[:3] + tensor[3]).clamp(0, 1), "fitted global 3x4 affine RGB"


def load_lpips(mode, device):
    if mode == "off":
        return None, "skipped: disabled by --lpips off"
    weights = Path(torch.hub.get_dir()) / "checkpoints" / "alexnet-owt-7be5be79.pth"
    if mode == "auto" and not weights.is_file():
        return None, "skipped: AlexNet weights absent from torch cache; auto mode never downloads; use --lpips download when online"
    old_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(15)
        from torchmetrics.image.lpip import LearnedPerceptualImagePatchSimilarity
        metric = LearnedPerceptualImagePatchSimilarity(net_type="alex", normalize=True).to(device).eval()
        return metric, "computed: torchmetrics LPIPS AlexNet, normalize=True, full evaluation resolution"
    except Exception as error:
        return None, f"skipped: LPIPS unavailable: {type(error).__name__}: {error}"
    finally:
        socket.setdefaulttimeout(old_timeout)


@torch.no_grad()
def evaluate(scene, splats, args, step, device):
    lpips, lpips_status = load_lpips(args.lpips, device)
    log(f"Evaluation LPIPS: {lpips_status}")
    per_view = []
    comparisons = args.out / "comparisons"
    comparisons.mkdir(exist_ok=True)
    for ordinal, index in enumerate(scene.test_ids):
        view = scene.views[index]
        gt = view["rgb"].to(device).float() / 255
        mask = None if view["mask"] is None else view["mask"].to(device)
        if mask is not None and not mask.any():
            per_view.append(dict(name=view["name"], skipped="all pixels masked"))
            continue
        pred, _ = render(splats, view, device, min(3, max(0, (step - 1) // args.sh_interval)))
        pred = pred.clamp(0, 1)
        corrected, correction_status = affine_correct(pred, gt, mask)
        entry = dict(name=view["name"], width=gt.shape[1], height=gt.shape[0], correction=correction_status)
        has_ssim_windows = True
        if mask is not None:
            window = min(11, *mask.shape)
            window -= (window + 1) % 2
            has_ssim_windows = bool((F.avg_pool2d(mask.float()[None, None], window, stride=1) >= 1 - 1e-7).any())
        for key, image in (("neutral", pred), ("corrected", corrected)):
            mse = float(masked_mean((image - gt).square(), mask))
            values = dict(psnr=-10 * math.log10(max(mse, 1e-12)),
                          ssim=float(ssim(image, gt, mask)) if has_ssim_windows else None, lpips=None)
            if not has_ssim_windows:
                values["ssim_status"] = "skipped: no completely valid SSIM window"
            if lpips is not None and mask is None:
                values["lpips"] = float(lpips(image.permute(2, 0, 1)[None], gt.permute(2, 0, 1)[None]))
                lpips.reset()
            elif mask is not None:
                values["lpips_status"] = "skipped: masked image; full-image LPIPS would include ignored pixels"
            entry[key] = values
        per_view.append(entry)
        if ordinal < args.save_comparisons:
            # Left to right: ground truth, neutral render, affine-corrected render.
            canvas = torch.cat((gt, pred, corrected), dim=1)
            imageio.imwrite(comparisons / f"view_{ordinal:03d}.png", (canvas.cpu().numpy() * 255).round().astype(np.uint8))
        if (ordinal + 1) % 8 == 0:
            log(f"Evaluated {ordinal + 1}/{len(scene.test_ids)} held-out views")
    metrics = dict(step=step, num_gaussians=len(splats["means"]), data_factor=args.data_factor,
                   holdout_gap=args.holdout_gap, train_stride=args.train_stride,
                   split=f"name-sorted indices 0,{8 * (args.holdout_gap + 1)},... held out; {args.holdout_gap} views each side left out of training; "
                         f"every {args.train_stride} remaining view trained", lpips_status=lpips_status,
                   colour_correction="global 3x4 affine RGB least squares per held-out view, up to 65536 valid unsaturated pixels; evaluation only",
                   metric_method="mean of per-view scores; PSNR on [0,1] sRGB RGB MSE; SSIM Gaussian 11 sigma1.5 valid windows; LPIPS AlexNet",
                   masks="L1/MSE exclude ignored pixels; SSIM excludes entire windows touching them; LPIPS skipped for masked views",
                   comparison_columns=["ground_truth", "neutral_render", "affine_corrected_render"], views=per_view)
    for key in ("neutral", "corrected"):
        metrics[key] = {}
        for metric in ("psnr", "ssim", "lpips"):
            values = [v[key][metric] for v in per_view if key in v and v[key][metric] is not None]
            metrics[key][metric] = float(np.mean(values)) if values else None
            metrics[key][metric + "_views"] = len(values)
    if not metrics["corrected"]["psnr_views"]:
        raise ValueError("No valid held-out images for evaluation")
    log(f"Held-out neutral {metrics['neutral']}; corrected {metrics['corrected']}")
    return metrics


def save_checkpoint(args, scene, splats, optimizers, grid, grid_optimizer, state, step, sampler, pending, elapsed):
    """Atomically replace one rolling checkpoint; no accumulation of old copies."""
    payload = dict(version=1, step=step, config={k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()},
                   scene_signature=scene.signature, splats={k: v.detach().cpu() for k, v in splats.items()},
                   optimizers={k: v.state_dict() for k, v in optimizers.items()}, grid=grid.state_dict(),
                   grid_optimizer=grid_optimizer.state_dict(), strategy_state=state, sampler=sampler.get_state(),
                   pending=pending, torch_rng=torch.get_rng_state(), cuda_rng=torch.cuda.get_rng_state(), elapsed=elapsed)
    temporary = args.out / "checkpoint.tmp"
    torch.save(payload, temporary)
    os.replace(temporary, args.out / "checkpoint.pt")
    log(f"Checkpoint at step {step:,}")


def train(scene, splats, args, device, saved):
    from gsplat.strategy import MCMCStrategy
    optimizers = make_optimizers(splats, scene.scale)
    grid = BilateralGrid(len(scene.train_ids)).to(device)
    grid_optimizer = torch.optim.Adam(grid.parameters(), lr=2e-3, eps=1e-15, foreach=False)
    strategy = MCMCStrategy(cap_max=args.cap_max, refine_stop_iter=round(args.schedule_steps * 25000 / 30000))
    strategy.check_sanity(splats, optimizers)
    state = strategy.initialize_state()
    sampler = torch.Generator().manual_seed(args.seed)
    pending, start, previous_time = [], 0, 0.0
    if saved is not None:
        for key, optimizer in optimizers.items():
            optimizer.load_state_dict(saved["optimizers"][key])
        grid.load_state_dict(saved["grid"])
        grid_optimizer.load_state_dict(saved["grid_optimizer"])
        state = saved["strategy_state"]
        sampler.set_state(saved["sampler"])
        pending, start, previous_time = saved["pending"], saved["step"], saved["elapsed"]
        torch.set_rng_state(saved["torch_rng"])
        torch.cuda.set_rng_state(saved["cuda_rng"])
    means_rate = 1.6e-4 * scene.scale
    log_path = args.out / "train_log.csv"
    # Preserve a log from another output directory by starting a new CSV at resume.
    if log_path.exists():
        with log_path.open(newline="", encoding="utf-8") as stream:
            previous = list(csv.DictReader(stream))
        if previous and int(previous[-1]["step"]) > start and saved is not None:
            # A crash may leave CSV rows newer than the last durable checkpoint.
            # Roll those rows back along with the model, then replay the steps.
            previous = [row for row in previous if int(row["step"]) <= start]
            temporary = log_path.with_suffix(".csv.tmp")
            with temporary.open("w", newline="", encoding="utf-8") as stream:
                rollback = csv.DictWriter(stream, fieldnames=["step", "loss", "num_gaussians", "time"])
                rollback.writeheader()
                rollback.writerows(previous)
            os.replace(temporary, log_path)
            log(f"Rolled CSV back to checkpoint step {start:,}")
        if previous and int(previous[-1]["step"]) != start:
            raise ValueError("Output CSV does not end at the resume step; use a new --out directory")
    with log_path.open("a", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        if stream.tell() == 0:
            writer.writerow(["step", "loss", "num_gaussians", "time"])
        torch.cuda.synchronize()
        started = time.perf_counter()
        for step in range(start, args.steps):
            if not pending:
                pending = torch.randperm(len(scene.train_ids), generator=sampler).tolist()
            train_index = pending.pop()
            view = scene.views[scene.train_ids[train_index]]
            full_h, full_w = view["rgb"].shape[:2]
            w, h = min(args.patch_size or full_w, full_w), min(args.patch_size or full_h, full_h)
            x = int(torch.randint(full_w - w + 1, (), generator=sampler))
            y = int(torch.randint(full_h - h + 1, (), generator=sampler))
            gt = view["rgb"][y:y + h, x:x + w].to(device).float() / 255
            mask = None if view["mask"] is None else view["mask"][y:y + h, x:x + w].to(device)
            if mask is not None and not mask.any():
                # Use the full image rather than silently counting an empty crop.
                x, y, w, h = 0, 0, full_w, full_h
                gt = view["rgb"].to(device).float() / 255
                mask = view["mask"].to(device)
            degree = min(3, step // args.sh_interval)
            decay = 0.01 ** (step / args.schedule_steps)
            optimizers["means"].param_groups[0]["lr"] = means_rate * decay
            grid_optimizer.param_groups[0]["lr"] = 2e-3 * min(1.0, 0.01 + step / 1000) * decay
            pred, info = render(splats, view, device, degree, (x, y, w, h))
            gy, gx = torch.meshgrid((torch.arange(h, device=device) + y + 0.5) / full_h,
                                    (torch.arange(w, device=device) + x + 0.5) / full_w, indexing="ij")
            xy = torch.stack((gx, gy), dim=-1)
            if not args.grid:
                corrected = pred
                similarity = (checkpoint(ssim, pred, gt, mask, use_reentrant=False) if args.memory_efficient
                              else ssim(pred, gt, mask))
            elif args.memory_efficient:
                corrected = checkpoint(grid, pred, train_index, xy, use_reentrant=False)
                similarity = checkpoint(ssim, corrected, gt, mask, use_reentrant=False)
            else:
                corrected = grid(pred, train_index, xy)
                similarity = ssim(corrected, gt, mask)
            # A full frame of one room still cannot see the rest of the building.
            # Penalizing unseen Gaussians gives Adam a gradient that keeps fading
            # them even though this image supplies no evidence about them.
            seen = info["gaussian_ids"].unique()
            visible_opacity = splats["opacities"][seen].sigmoid()
            visible_size = splats["scales"][seen].exp()
            loss = (0.8 * masked_mean((corrected - gt).abs(), mask) + 0.2 * (1 - similarity)
                    + (10 * grid.tv_loss(train_index) if args.grid else 0)
                    + args.opacity_reg * visible_opacity.sum() / max(visible_opacity.numel(), 1)
                    + 0.01 * visible_size.sum() / max(visible_size.numel(), 1) / scene.scale)
            if not torch.isfinite(loss):
                raise FloatingPointError(f"Nonfinite loss at step {step + 1}")
            loss.backward()
            for optimizer in optimizers.values():
                optimizer.step()
                optimizer.zero_grad(set_to_none=True)
            grid_optimizer.step()
            grid_optimizer.zero_grad(set_to_none=True)
            # MCMC must run AFTER Adam. It replaces parameters and optimizer state.
            # Its position noise is lr * covariance, tuned for a scene normalised to about 1 unit.
            # Covariance grows with the square of the scene size and means_rate with the size,
            # so divide by scale**2 to keep the noise the same fraction of the scene in metres.
            strategy.step_post_backward(splats, optimizers, state, step, info,
                                        lr=args.noise * means_rate * 0.01 ** ((step + 1) / args.schedule_steps) / scene.scale ** 2)
            elapsed = previous_time + time.perf_counter() - started
            writer.writerow([step + 1, float(loss.detach()), len(splats["means"]), elapsed])
            if (step + 1) % args.log_every == 0 or step == start:
                torch.cuda.synchronize()
                elapsed = previous_time + time.perf_counter() - started
                live = float((splats["opacities"].detach().sigmoid() > 0.05).float().mean())
                log(f"Step {step + 1:,}/{args.steps:,}, loss {float(loss.detach()):.5f}, SH {degree}, {len(splats['means']):,} GS, {100 * live:.1f}% visible, {(step + 1 - start) / max(elapsed - previous_time, 1e-9):.2f} steps/s, peak {torch.cuda.max_memory_allocated() / 2**30:.2f} GiB")
                stream.flush()
                # A healthy run keeps well over 10% of Gaussians above opacity 0.05 (classroom: 17%).
                # A collapsed run falls below 1% within a few thousand steps (building, opacity reg 0.01: 0.5%).
                if step + 1 >= 3000 and live < 0.02:
                    raise SystemExit(f"Training collapsed at step {step + 1:,}: only {100 * live:.1f}% of Gaussians "
                                     f"are visible. Lower --opacity-reg (now {args.opacity_reg}) and start again.")
            if (step + 1) % args.checkpoint_every == 0 or step + 1 == args.steps:
                stream.flush()
                torch.cuda.synchronize()
                elapsed = previous_time + time.perf_counter() - started
                save_checkpoint(args, scene, splats, optimizers, grid, grid_optimizer, state,
                                step + 1, sampler, pending, elapsed)
        torch.cuda.synchronize()
        seconds = time.perf_counter() - started
    return dict(start_step=start, end_step=args.steps, session_steps=args.steps - start,
                session_training_seconds=seconds, cumulative_training_seconds=previous_time + seconds,
                steps_per_second=(args.steps - start) / max(seconds, 1e-9),
                timing="training loop including CSV, densification and checkpoint I/O; excludes initialization/evaluation")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scene", "--data-dir", type=Path, required=True, help="Undistorted, metric +Y-up scene with images/ and sparse/")
    parser.add_argument("--out", "--result-dir", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=30000, help="Total target steps, including resumed steps (default: 30000)")
    parser.add_argument("--schedule-steps", type=int, default=30000, help="LR/MCMC schedule horizon; keep fixed on resume")
    parser.add_argument("--cap-max", type=int, default=1500000, help="MCMC Gaussian cap (default: 1500000 for 24 GB); use 300000 to 500000 on 6 GB")
    parser.add_argument("--opacity-reg", type=float, default=0.001,
                        help="Opacity penalty (default 0.001); lower than gsplat's 0.01 preset to test building-collapse recovery")
    parser.add_argument("--grid", action=argparse.BooleanOptionalAction, default=False,
                        help="bilateral grid for exposure differences between images. Off by default: the viewer "
                             "shows the scene without it, and in testing it lowered held-out PSNR without "
                             "colour correction")
    parser.add_argument("--noise", type=float, default=1.0, help="multiplier on MCMC position noise (0 turns it off)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--data-factor", type=int, default=2, help="CPU image downscale factor (default: 2)")
    parser.add_argument("--patch-size", type=int, default=None, help="Training crop; default 512 on <=8 GB, full images otherwise; 0 forces full images")
    parser.add_argument("--memory-efficient", action=argparse.BooleanOptionalAction, default=None, help="Recompute grid/SSIM during backward; automatic on <=8 GB")
    parser.add_argument("--sh-interval", type=int, default=1000, help="Raise SH degree every N steps, up to degree 3")
    parser.add_argument("--checkpoint-every", type=int, default=5000, help="Atomically replace checkpoint.pt every N steps and at the end")
    parser.add_argument("--log-every", type=int, default=100)
    parser.add_argument("--resume", type=Path, help="Trusted checkpoint.pt; restores optimizers, grids, sampler and RNG")
    parser.add_argument("--eval-only", action="store_true", help="Requires --resume; render held-out views without training")
    parser.add_argument("--lpips", choices=("auto", "download", "off"), default="auto", help="auto uses cached AlexNet weights only; download allows torchmetrics to fetch them")
    parser.add_argument("--save-comparisons", type=int, default=4)
    parser.add_argument("--holdout-gap", type=int, default=0,
                        help="also leave the N views on each side of a held-out view out of training (held out: every 8(N+1)th)")
    parser.add_argument("--train-stride", type=int, default=1, help="train on every Nth of the remaining views")
    args = parser.parse_args()
    for key in ("steps", "schedule_steps", "cap_max", "data_factor", "sh_interval", "checkpoint_every", "log_every"):
        if getattr(args, key) < 1:
            parser.error(f"--{key.replace('_', '-')} must be positive")
    if (args.patch_size is not None and args.patch_size < 0) or args.save_comparisons < 0:
        parser.error("Crop size and comparison count must be nonnegative")
    if args.eval_only and args.resume is None:
        parser.error("--eval-only requires --resume")
    return args


def main():
    args = parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError("A CUDA-enabled PyTorch and gsplat build are required")
    device = torch.device("cuda")
    small_gpu = torch.cuda.get_device_properties(device).total_memory <= 8 * 2**30
    if args.patch_size is None:
        args.patch_size = 512 if small_gpu else 0
    if args.memory_efficient is None:
        args.memory_efficient = small_gpu
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    args.scene, args.out = args.scene.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    # Atomic rolling checkpoint can coexist with its predecessor and final PLY.
    projected_bytes = (args.cap_max * 62 * 4 + 16 * 2**20 if args.eval_only
                       else args.cap_max * 59 * 4 * 8 + 128 * 2**20)
    if shutil.disk_usage(args.out).free - projected_bytes < 10 * 2**30:
        raise RuntimeError(f"Insufficient output disk space: need 10 GiB free plus {projected_bytes / 2**30:.2f} GiB export/checkpoint headroom; lower --cap-max or free space")
    if not args.eval_only and not args.resume and (args.out / "checkpoint.pt").exists():
        raise FileExistsError("Output has a checkpoint; use --resume or a new --out")
    scene = Scene(args.scene, args.data_factor, args.holdout_gap, args.train_stride)
    saved = None
    if args.resume:
        saved = torch.load(args.resume, map_location="cpu", weights_only=True)
        if saved.get("version") != 1 or saved["scene_signature"] != scene.signature:
            raise ValueError("Checkpoint scene/images/masks/intrinsics differ; use the original scene and --data-factor")
        if not args.eval_only:
            for key in ("data_factor", "schedule_steps", "sh_interval", "patch_size", "memory_efficient", "seed"):
                if saved["config"][key] != getattr(args, key):
                    raise ValueError(f"Resume setting differs: --{key.replace('_', '-')}")
            for key, default in (("holdout_gap", 0), ("train_stride", 1)):
                if saved["config"].get(key, default) != getattr(args, key):
                    raise ValueError(f"Resume setting differs: --{key.replace('_', '-')}")
            if saved["step"] > args.steps:
                raise ValueError("--steps is below checkpoint step; use --eval-only to evaluate it")
            if saved["step"] == args.steps:
                log("Training already reached the requested step. Finishing export and evaluation.")
                args.eval_only = True
        splats = nn.ParameterDict({k: nn.Parameter(v.to(device)) for k, v in saved["splats"].items()})
        if len(splats["means"]) > args.cap_max and not args.eval_only:
            raise ValueError("--cap-max is smaller than the checkpoint's Gaussian count")
    else:
        splats = initialize(scene, args.cap_max, device)
    write_json(args.out / "cameras.json", scene.cameras)
    write_json(args.out / "config.json", {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()})
    log(f"{torch.cuda.get_device_name()}; packed AA rasterization; crop {args.patch_size or 'full'}; cap {args.cap_max:,}; recompute {args.memory_efficient}")
    torch.cuda.reset_peak_memory_stats()
    started = time.perf_counter()
    if args.eval_only:
        step = saved["step"]
        args.sh_interval = saved["config"]["sh_interval"]
        performance = dict(evaluation_only=True)
    else:
        performance = train(scene, splats, args, device, saved)
        step = args.steps
    export_ply(splats, args.out / "point_cloud.ply")
    # Drop CPU checkpoint tensors and training state before full-view evaluation.
    del saved
    torch.cuda.empty_cache()
    metrics = evaluate(scene, splats, args, step, device)
    torch.cuda.synchronize()
    performance.update(elapsed_seconds=time.perf_counter() - started,
                       peak_gpu_allocated_gib=torch.cuda.max_memory_allocated() / 2**30,
                       peak_gpu_reserved_gib=torch.cuda.max_memory_reserved() / 2**30,
                       gpu=torch.cuda.get_device_name(), torch_version=torch.__version__)
    metrics["performance"] = performance
    write_json(args.out / "metrics.json", metrics)
    log(f"Finished: {step:,} steps; {len(splats['means']):,} GS; {performance['elapsed_seconds']:.1f}s including export/eval; peak allocated {performance['peak_gpu_allocated_gib']:.2f} GiB, reserved {performance['peak_gpu_reserved_gib']:.2f} GiB")


if __name__ == "__main__":
    main()
