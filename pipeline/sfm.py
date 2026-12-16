"""Stage 2: recover camera poses and a sparse point cloud with COLMAP, then undistort.

Matching has two parts:
  * sequential: nearby frames in filename order, with COLMAP's quadratic spacing for longer jumps;
  * loop closure: every 5th frame is looked up in an image-retrieval index against the whole walk, so a
    place seen again later is tied back to its first visit. Without the index, every Nth frame is matched
    against every other Nth frame instead.
Pairs the folder rule (folders.py) forbids are dropped, so identical floors only meet through the stairs,
and weak pairs are kept only between nearby frames of the same clip (see MIN_MATCHES). Each storey is then
mapped incrementally and the storeys are joined on the stairs (see storey_mapping). Frames are sampled
densely so consecutive views overlap; training needs fewer, so only every --train-every frame of the
largest model (at most --train-max, if set) is undistorted to PINHOLE cameras in <work>/scene. All cameras stay
in the model for alignment.
"""
import argparse
import math
import os
import time
from pathlib import Path

import pycolmap

import camera_groups
from common import NO_GEOMETRY, colmap, log, no_geometry, read_json, remove, run, vocab_tree, write_json

IMAGE_EXT = {".jpg", ".jpeg", ".png"}
# Pairs of frames far apart in the walk need this many verified matches: joins through a few weak
# loop pairs (look-alike desks) bent the whole model in testing. Frames close together in the same clip
# are known to overlap, so a weaker link is kept there; past a blank wall neighbours can share only
# 15 to 40 matches, and dropping them split one walk into many pieces.
MIN_MATCHES = 50
MIN_NEIGHBOUR_MATCHES = 15
DARK_MEAN = 70   # mean lightness (0-255) under which a frame's features come from an equalised copy
PAIR = 2147483647   # COLMAP pair_id = image_id1 * PAIR + image_id2
# NAMMA_COLMAP_CPU=1 runs SIFT extraction and matching on the CPU, for machines without a free GPU.
CPU = os.environ.get("NAMMA_COLMAP_CPU") == "1"
EXTRACT_CPU = ["--FeatureExtraction.use_gpu", 0] if CPU else []
MATCH_CPU = ["--FeatureMatching.use_gpu", 0] if CPU else []


def drop_weak_far_pairs(db_path, names, window):
    """Delete verified pairs with fewer than MIN_MATCHES matches unless the frames are within
    `window` of each other in the same clip (names are clip_index in filming order)."""
    import sqlite3
    order = {n: i for i, n in enumerate(names)}
    clip = {n: n.rsplit("_", 1)[0] for n in names}
    db = sqlite3.connect(db_path)
    name = dict(db.execute("SELECT image_id, name FROM images"))
    drop = []
    for pair_id, rows in db.execute("SELECT pair_id, rows FROM two_view_geometries WHERE rows > 0"):
        a, b = name[pair_id // PAIR], name[pair_id % PAIR]
        near = clip[a] == clip[b] and abs(order[a] - order[b]) <= window
        if rows < MIN_MATCHES and not near:
            drop.append((pair_id,))
    db.executemany("DELETE FROM two_view_geometries WHERE pair_id = ?", drop)
    db.commit()
    db.close()
    return len(drop)


def drop_disallowed_pairs(db_path, keep):
    """Delete verified pairs that keep(name_a, name_b) rejects (video frames sorted into floors)."""
    import sqlite3
    db = sqlite3.connect(db_path)
    name = dict(db.execute("SELECT image_id, name FROM images"))
    drop = [(pid,) for (pid,) in db.execute("SELECT pair_id FROM two_view_geometries WHERE rows > 0")
            if not keep(name[pid // PAIR], name[pid % PAIR])]
    db.executemany("DELETE FROM two_view_geometries WHERE pair_id = ?", drop)
    db.commit()
    db.close()
    return len(drop)


def write_loop_pairs(names, every, min_gap, path):
    keys = range(0, len(names), every)
    pairs = [f"{names[i]} {names[j]}" for i in keys for j in keys if j - i > min_gap]
    path.write_text("\n".join(pairs) + "\n", encoding="utf-8")
    return len(keys), len(pairs)


def drop_stray_cameras(rec, limit=20.0):
    """Deregister cameras far from every other camera: a capture is a walk, so each camera has others
    within a few steps. Distance to the third-nearest camera, over its median for the whole capture:
    healthy captures stay under 5; misplaced frames in testing were far above 20. Strays make the
    scene look hundreds of times larger, which sets the training rates far too high."""
    import numpy as np
    from scipy.spatial import cKDTree
    images = [im for im in rec.images.values() if im.has_pose]
    if len(images) < 10:
        return []
    centres = np.array([im.projection_center() for im in images])
    gap = cKDTree(centres).query(centres, k=4)[0][:, 3]
    stray = [im for im, g in zip(images, gap) if g > limit * np.median(gap)]
    for im in stray:
        rec.deregister_frame(im.frame_id)
    return sorted(im.name for im in stray)


def pieces(sparse_dir):
    """Every reconstructed piece as (folder, frame names), largest first."""
    found = [(d, sorted(im.name for im in pycolmap.Reconstruction(d).images.values()))
             for d in sorted(p for p in sparse_dir.iterdir() if p.is_dir())]
    if not found:
        no_geometry("COLMAP did not reconstruct anything. Check that the frames overlap and are sharp.")
    return sorted(found, key=lambda p: -len(p[1]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--images", type=Path, required=True, help="folder of frames, sorted by name in filming order")
    ap.add_argument("--work", type=Path, required=True, help="working folder for the database, models and logs")
    ap.add_argument("--overlap", type=int, default=20, help="COLMAP sequential overlap with quadratic spacing (default 20)")
    ap.add_argument("--loop-every", type=int, default=15, help="keyframe spacing for loop closure without the index (default 15)")
    ap.add_argument("--max-features", type=int, default=8192)
    ap.add_argument("--train-every", type=int, default=1, help="undistort every Nth placed frame for training (default 1)")
    ap.add_argument("--train-max", type=int, default=0, help="most frames undistorted for training (default 0, no cap)")
    ap.add_argument("--frames-json", type=Path, required=True, help="frames.json; its frames carry floor/stairs folders")
    ap.add_argument("--camera-groups", help="one number per video in frames.json order, e.g. 1,1,2. "
                    "Repeat a number for the same lens and zoom. Default: one shared calibration")
    ap.add_argument("--reuse-matches", action="store_true",
                    help="map again from the features and matches in the existing database.db")
    ap.add_argument("--map-every", type=int, default=1,
                    help="map every Nth frame of a storey, then place the rest against that model (default 1, all frames)")
    ap.add_argument("--masks", type=Path, help="person masks from people.py: no features there, and undistorted "
                                                "copies in <work>/scene/masks for training")
    args = ap.parse_args()

    w = args.work
    w.mkdir(parents=True, exist_ok=True)
    logf = w / "colmap.log"
    db = w / "database.db"
    names = sorted(p.name for p in args.images.iterdir() if p.suffix.lower() in IMAGE_EXT)
    if len(names) < 10:
        raise SystemExit(f"Only {len(names)} images in {args.images}; need at least 10.")
    frames = read_json(args.frames_json)
    try:
        labels = camera_groups.parse(args.camera_groups, len(frames.get("videos", [])))
        groups = camera_groups.partition(labels, frames["frames"], names)
    except ValueError as exc:
        ap.error(str(exc))
    reuse = args.reuse_matches
    if reuse and not db.exists():
        raise SystemExit(f"--reuse-matches: there is no {db}")
    if reuse:
        check_database(db, names, groups)
    for old in ([] if reuse else [db]) + [w / "sparse", w / "scene"]:
        remove(old)
    t0 = time.time()
    c = colmap()
    problems = []
    if reuse:
        log("Reusing the features and matches in the existing database")
    else:
        match(c, db, args, names, w, logf, problems, frames, groups)
    mapping(c, db, args, names, w, logf, t0, problems)


def check_database(db_path, names, groups):
    """Compare which images share a camera. COLMAP assigns its own camera IDs."""
    import sqlite3
    link = sqlite3.connect(db_path)
    try:
        saved = dict(link.execute("SELECT name, camera_id FROM images"))
    finally:
        link.close()
    if saved.keys() != set(names):
        raise SystemExit(f"--reuse-matches: the database is of other frames ({len(saved)} in it, {len(names)} here)")
    split_group = any(len({saved[n] for n in group}) != 1 for group in groups.values())
    if split_group or len(set(saved.values())) != len(groups):
        raise SystemExit("--reuse-matches: the camera groups have changed. Run again without --reuse-matches.")


def feature_images(images, names, out):
    """Folder the features are found in: the frames themselves, except dark ones (a stair landing at
    night), which get a contrast-equalised copy (CLAHE on lightness) so SIFT finds corners in the
    shadows. Only matching sees the copies; the mapper, undistortion and training use the frames."""
    import cv2
    remove(out)
    out.mkdir(parents=True)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    dark = 0
    for n in names:
        src = images / n
        im = cv2.imread(str(src))
        lab = cv2.cvtColor(im, cv2.COLOR_BGR2LAB)
        if lab[..., 0].mean() < DARK_MEAN:
            lab[..., 0] = clahe.apply(lab[..., 0])
            cv2.imwrite(str(out / n), cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
            dark += 1
        else:
            (out / n).symlink_to(src.resolve())
    return dark


def extract_features(c, db, args, feats, groups, w, logf):
    # Each invocation creates its own camera and rig in the same database. Matching still sees the whole walk.
    cmd = [c, "feature_extractor", "--database_path", db, "--image_path", feats,
           "--ImageReader.single_camera", 1, "--ImageReader.camera_model", "OPENCV",
           "--FeatureExtraction.type", "SIFT", "--SiftExtraction.max_num_features", args.max_features] + EXTRACT_CPU
    if args.masks:
        cmd += ["--ImageReader.mask_path", args.masks]
    if len(groups) == 1:
        run(cmd, logf)
        return
    for label, members in groups.items():
        path = w / f"camera_{label}.txt"
        path.write_text("\n".join(members) + "\n", encoding="utf-8")
        log(f"Camera group {label}: extracting features from {len(members)} frames")
        run(cmd + ["--image_list_path", path], logf)


def match(c, db, args, names, w, logf, problems, frames, groups):
    feats = w / "feature_images"
    dark = feature_images(args.images, names, feats)
    log(f"Features for {len(names)} images ({dark} dark frames contrast-equalised for matching only)")
    extract_features(c, db, args, feats, groups, w, logf)

    sequential(c, db, args, names, w, logf)
    from arcore import loop_pairs
    present = set(names)
    try:
        revisits = [p for p in loop_pairs(frames) if p[0] in present and p[1] in present]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"Could not use the phone pose files for matching ({exc}). Check the *_poses.csv files.")
        log(problems[-1])
        revisits = []
    if revisits:
        (w / "arcore_pairs.txt").write_text("".join(f"{a} {b}\n" for a, b in revisits), encoding="utf-8")
        log(f"Matching {len(revisits)} pairs of frames the phone saw at the same place and facing the same way")
        run([c, "matches_importer", "--database_path", db, "--match_list_path", w / "arcore_pairs.txt",
             "--match_type", "pairs"] + MATCH_CPU, logf)
    from folders import STAIR_WINDOW, keeper
    folder_of = {f["name"]: f["folder"] for f in frames["frames"]}
    window = round(STAIR_WINDOW * frames["fps"])   # about one stair step a second
    log(f"Folder rule: dropped {drop_disallowed_pairs(db, keeper(names, folder_of, window))} pairs between "
        f"different floors; floors meet only through the stairs (stairs window {window} frames)")


def sequential(c, db, args, names, w, logf):
    tree = vocab_tree()
    seq = [c, "sequential_matcher", "--database_path", db, "--SequentialMatching.overlap", args.overlap] + MATCH_CPU
    if tree:
        log("Sequential matching with loop closure by image retrieval")
        run(seq + ["--SequentialMatching.loop_detection", 1, "--SequentialMatching.loop_detection_period", 5,
                   "--SequentialMatching.loop_detection_num_images", 50, "--SequentialMatching.vocab_tree_path", tree], logf)
    else:
        log("Sequential matching")
        run(seq, logf)
        nk, npairs = write_loop_pairs(names, args.loop_every, args.overlap, w / "loop_pairs.txt")
        if npairs:
            log(f"Loop-closure matching: {nk} keyframes, {npairs} pairs")
            run([c, "matches_importer", "--database_path", db, "--match_list_path", w / "loop_pairs.txt",
                 "--match_type", "pairs"] + MATCH_CPU, logf)


def storey_mapping(c, db, args, names, w, logf, sparse, problems):
    """Incremental mapping one storey at a time, storeys in parallel, then merged through the stairs.

    On a straight walk the directions between cameras all point one way, so a global mapper leaves the
    distance along a corridor free. The incremental mapper places each frame against 3D points and keeps
    the shape, but its adjustments run on one core and grow with the model. So each storey (its floor
    folder plus every stairs folder touching it, so two storeys share the stairs frames) is mapped from
    every --map-every'th frame, all storeys at once; the other frames of the storey are placed against
    that model; model_merger joins the storeys on the shared stairs frames, and one bundle adjustment
    settles everything."""
    import shutil
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from folders import parse
    frames = read_json(args.frames_json)["frames"]
    folder = {f["name"]: f.get("folder") for f in frames}
    floors = sorted({parse(f)[1] for f in folder.values() if f and parse(f)[0] == "floor"})
    if not floors:
        raise SystemExit("No frames in a floor folder. Name the videos R<nn>_<floor>_<Room>.")
    fast = ["--Mapper.min_num_matches", MIN_NEIGHBOUR_MATCHES, "--Mapper.ba_global_ignore_redundant_points3D", 1,
            "--Mapper.ba_global_frames_ratio", 1.3, "--Mapper.ba_global_points_ratio", 1.3,
            "--Mapper.ba_global_max_num_iterations", 30, "--Mapper.ba_global_max_refinements", 1,
            "--Mapper.abs_pose_min_num_inliers", 15,
            "--Mapper.abs_pose_min_inlier_ratio", 0.15]

    def one(k):
        mine = [n for n in names if folder.get(n) and (
            parse(folder[n]) == ("floor", k) or (parse(folder[n])[0] == "stairs" and k in parse(folder[n])[1:]))]
        every = max(1, args.map_every)
        sub, full = w / f"storey{k}_map.txt", w / f"storey{k}_all.txt"
        sub.write_text("\n".join(mine[::every]) + "\n", encoding="utf-8")
        full.write_text("\n".join(mine) + "\n", encoding="utf-8")
        first, out = w / f"sparse_storey{k}_map", w / f"sparse_storey{k}"
        for d in (first, out):
            remove(d)
            d.mkdir()
        klog = w / f"colmap_storey{k}.log"
        db = w / f"database_storey{k}.db"
        log(f"Storey {k}: incremental mapping of {len(mine[::every])} of its {len(mine)} frames")
        run([c, "mapper", "--database_path", db, "--image_path", args.images, "--output_path", first,
             "--Mapper.image_list_path", sub, *fast], klog)
        base = pieces(first)[0]
        log(f"Storey {k}: mapped {len(base[1])} of {len(mine[::every])}; placing the other frames")
        run([c, "image_registrator", "--database_path", db, "--input_path", base[0], "--output_path", out,
             "--Mapper.image_list_path", full, "--Mapper.min_num_matches", MIN_NEIGHBOUR_MATCHES], klog)
        n = pycolmap.Reconstruction(out).num_reg_images()
        log(f"Storey {k}: placed {n} of {len(mine)} frames")
        remove(db)
        return out

    # One database per storey: mappers opening the same file at the same moment fail with "database is locked".
    link = sqlite3.connect(db)
    try:
        link.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        link.close()
    for k in floors:
        shutil.copyfile(db, w / f"database_storey{k}.db")
    models, failures = {}, []
    with ThreadPoolExecutor(len(floors)) as pool:
        jobs = {k: pool.submit(one, k) for k in floors}
        for k, job in jobs.items():
            try:
                models[k] = job.result()
            except SystemExit as exc:
                failures.append(exc.code)
                problems.append(f"Could not map floor{k} ({exc}). See colmap_storey{k}.log.")
                log(problems[-1])
    if not models:
        if all(code == NO_GEOMETRY for code in failures):
            no_geometry("No floor reconstructed. Check overlap, focus and the per-floor logs.")
        raise SystemExit("COLMAP did not reconstruct any floor. Check the per-floor logs.")
    # Stairs join only adjacent floors, so merging in floor order joins every storey that is connected.
    # model_merger exits 0 even when it cannot merge and then writes one input only; a storey that did
    # not join starts a new piece, and the build reports the map as broken into pieces (exit 6).
    def frames_in(m):
        if not (m / "images.bin").exists() and not (m / "images.txt").exists():
            return set()
        return {im.name for im in pycolmap.Reconstruction(m).images.values()}

    ordered = iter(models.items())
    previous, merged = next(ordered)
    chains = []
    for k, other in ordered:
        if k != previous + 1:
            chains.append(merged)
            previous, merged = k, other
            continue
        previous = k
        out = w / f"sparse_merged{k}"
        remove(out)
        out.mkdir()
        log(f"Merging storey {k} into the model through the shared stairs frames")
        try:
            run([c, "model_merger", "--input_path1", merged, "--input_path2", other, "--output_path", out], logf)
            got = frames_in(out)
        except SystemExit as exc:
            problems.append(f"Could not join floor{k} to the floor below ({exc}). See colmap.log.")
            got = set()
        a, b = frames_in(merged), frames_in(other)
        if len(got & a) >= 0.9 * len(a) and len(got & b) >= 0.9 * len(b):
            merged = out
        else:
            log(f"WARNING: storey {k} did not join the floors below it through the stairs")
            chains.append(merged)
            merged = other
    chains.append(merged)
    chains.sort(key=lambda m: -len(frames_in(m)))
    (sparse / "0").mkdir()
    log("Adjusting the merged model")
    run([c, "bundle_adjuster", "--input_path", chains[0], "--output_path", sparse / "0",
         "--BundleAdjustmentCeres.max_num_iterations", 30], logf)
    for i, m in enumerate(chains[1:], 1):
        shutil.copytree(m, sparse / str(i))


def mapping(c, db, args, names, w, logf, t0, problems):
    log(f"Dropped {drop_weak_far_pairs(db, names, args.overlap)} weak pairs between distant frames")
    sparse = w / "sparse"
    sparse.mkdir()
    storey_mapping(c, db, args, names, w, logf, sparse, problems)
    found = pieces(sparse)
    model = found[0][0]
    rec = pycolmap.Reconstruction(model)
    stray = drop_stray_cameras(rec)
    if stray:
        rec.write(model)
        log(f"Removed {len(stray)} cameras placed far from all others: {', '.join(stray)}")
    registered = {im.name for im in rec.images.values() if im.has_pose}
    n_reg = len(registered)

    every = max(args.train_every, math.ceil(n_reg / args.train_max) if args.train_max else 1)
    train = sorted(registered)[::every]
    (w / "train_list.txt").write_text("\n".join(train) + "\n", encoding="utf-8")
    log(f"Undistorting {len(train)} frames (every {every}) to PINHOLE cameras for training")
    run([c, "image_undistorter", "--image_path", args.images, "--input_path", model,
         "--output_path", w / "scene", "--output_type", "COLMAP", "--image_list_path", w / "train_list.txt"], logf)
    if args.masks:
        from people import undistort_masks
        undistort_masks(args.masks, model, w / "scene", log)

    import numpy as np
    missing = [n for n in names if n not in registered]
    # A few points come out of the storey merge with their error unset (COLMAP leaves sqrt(DBL_MAX)),
    # which wrecks compute_mean_reprojection_error, so skip those and report the median as well.
    errs = np.array([p.error for p in rec.points3D.values()])
    unset = ~np.isfinite(errs) | (errs > 1e100)
    report = {
        "images": len(names), "registered": n_reg, "registered_fraction": round(n_reg / len(names), 4),
        "models": len(found), "problems": problems,
        "other_pieces": [p[1] for p in found[1:]],   # frames placed only in a smaller piece
        "points": rec.num_points3D(),
        "mean_reprojection_error_px": round(float(errs[~unset].mean()), 3) if (~unset).any() else None,
        "median_reprojection_error_px": round(float(np.median(errs[~unset])), 3) if (~unset).any() else None,
        "points_without_error": int(unset.sum()),
        "mean_track_length": round(rec.compute_mean_track_length(), 2),
        "training_images": len(train), "unregistered": missing, "minutes": round((time.time() - t0) / 60, 1),
    }
    write_json(w / "sfm_report.json", report)
    log(f"Registered {n_reg}/{len(names)} images ({100 * n_reg / len(names):.1f}%), "
        f"{report['points']} points, reprojection error {report['mean_reprojection_error_px']} px, "
        f"{report['minutes']} min")
    if report["models"] > 1:
        log(f"WARNING: the walk split into {report['models']} separate pieces; only the largest is used.")


if __name__ == "__main__":
    main()
