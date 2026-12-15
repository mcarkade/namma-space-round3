"""Shared helpers: tool lookup, logging, subprocess and JSON."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
# Default location of tools and models : a "work" folder next to the repository.
WORK = Path(os.environ.get("NAMMA_WORK", REPO.parent / "work"))
# Keep downloaded model weights (LPIPS) with the other tools instead of the user profile.
os.environ.setdefault("TORCH_HOME", str(WORK / "cache" / "torch"))
NO_GEOMETRY = 9


def no_geometry(message):
    """Let the runner distinguish a failed solve from a bad input or unavailable tool."""
    log(message)
    raise SystemExit(NO_GEOMETRY)


def find_tool(name, env_var, candidates=()):
    """Return a tool path from an environment variable, known locations, or PATH."""
    if os.environ.get(env_var):
        return os.environ[env_var]
    for c in candidates:
        if Path(c).exists():
            return str(c)
    found = shutil.which(name)
    if not found:
        sys.exit(f"Cannot find {name}. Install it or set {env_var} to its path.")
    return found


def colmap():
    return find_tool("colmap", "NAMMA_COLMAP", [WORK / "colmap" / "bin" / "colmap.exe", WORK / "colmap" / "bin" / "colmap"])


def ffmpeg():
    return find_tool("ffmpeg", "NAMMA_FFMPEG")


def ffprobe():
    return find_tool("ffprobe", "NAMMA_FFPROBE")


VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi"}


def natural_key(path):
    """IMG_9.JPG before IMG_10.JPG."""
    return [int(s) if s.isdigit() else s.lower() for s in re.split(r"(\d+)", Path(path).name)]


def video_inputs(paths):
    """Capture videos in order, folders expanded, each with its size, so a
    later run can tell whether the input changed."""
    files = []
    for v in paths:
        files += capture_files(v) if v.is_dir() else [v]
    return [[str(v.resolve()), v.stat().st_size] for v in files]


def capture_files(folder):
    """Capture files in a folder, in capture order."""
    def media(d):
        return [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    files = media(folder)
    for sub in sorted(p for p in folder.iterdir() if p.is_dir()):
        files += media(sub)
    return sorted(files, key=natural_key)


VOCAB_TREE_URL ="https://github.com/colmap/colmap/releases/download/3.11.1/vocab_tree_faiss_flickr100K_words256K.bin"


def vocab_tree():
    """COLMAP's image-retrieval index, used to find revisited places. Downloaded once into
    work/cache/colmap (setup does this). Returns None if it cannot be had."""
    path = Path(os.environ.get("NAMMA_VOCAB_TREE", WORK / "cache" / "colmap" / Path(VOCAB_TREE_URL).name))
    if not path.exists():
        import urllib.request
        log(f"Downloading the image-retrieval index to {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            urllib.request.urlretrieve(VOCAB_TREE_URL, path.with_suffix(".part"))
            path.with_suffix(".part").rename(path)
        except OSError as e:
            log(f"WARNING: could not download it ({e}). Download {VOCAB_TREE_URL} to {path} by hand.")
            return None
    return path


def model_dir():
    """Folder holding aliked-n16rot.onnx, aliked-n32.onnx and aliked-lightglue.onnx."""
    return Path(os.environ.get("NAMMA_MODELS", WORK / "colmap-models"))


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


RUNNING = set()   # commands started by run() that have not finished


def stop_running():
    """Stop commands still running in other threads."""
    for p in list(RUNNING):
        p.terminate()


def run(cmd, logfile=None):
    """Run a command, mirror its output to a log file, and stop the pipeline if it fails."""
    cmd = [str(c) for c in cmd]
    log(" ".join(Path(cmd[0]).name if i == 0 else c for i, c in enumerate(cmd)))
    with open(logfile, "a", encoding="utf-8") if logfile else open(os.devnull, "w") as f:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        RUNNING.add(p)
        tail = []
        for line in p.stdout:
            f.write(line)
            if line.startswith("[") and line[1:3].isdigit():   # progress lines from our own stages
                print("    " + line.rstrip(), flush=True)
            tail = (tail + [line.rstrip()])[-30:]
        code = p.wait()
        RUNNING.discard(p)
        if code != 0:
            print("\n".join(tail))
            log(f"Command failed with exit code {p.returncode}: {Path(cmd[0]).name} {cmd[1] if len(cmd) > 1 else ''}")
            sys.exit(p.returncode if p.returncode > 0 else 1)   # the caller sees the stage's own code


def remove(path):
    """Delete a file or folder. Clears read-only flags (COLMAP leaves some on Windows) and retries
    briefly, because Windows can hold files open for a moment."""
    def writable_then_retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    path = Path(path)
    for attempt in range(10):
        try:
            if path.is_dir():
                if sys.version_info >= (3, 12):
                    shutil.rmtree(path, onexc=writable_then_retry)
                else:
                    shutil.rmtree(path, onerror=writable_then_retry)
            elif path.exists():
                path.unlink()
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.5)


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
