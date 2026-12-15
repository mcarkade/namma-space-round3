"""Select the same camera track and clock for field checks, reconstruction and place marks."""
import json
import subprocess

from common import ffprobe


def probe(path):
    out = subprocess.run(
        [ffprobe(), "-v", "error", "-show_entries",
         "stream=index,codec_type,width,height,avg_frame_rate,color_transfer,nb_frames,start_time,duration:"
         "stream_disposition=attached_pic:stream_side_data=rotation:format=start_time,duration",
         "-of", "json", str(path)], capture_output=True, text=True, check=True)
    info = json.loads(out.stdout)
    streams = info.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")
              and s.get("width", 0) and s.get("height", 0)]
    if not videos:
        raise ValueError(f"No usable video track in {path}")
    # ARCore can also record a low-resolution tracking stream. Its duration may differ.
    s = max(videos, key=lambda x: x["width"] * x["height"])
    w, h = s["width"], s["height"]
    if any(int(sd.get("rotation", 0)) % 180 for sd in s.get("side_data_list", [])):
        w, h = h, w
    num, den = map(int, (s.get("avg_frame_rate") or "0/1").split("/"))
    container = info.get("format", {})
    start = float(container.get("start_time", 0))
    offset = float(s.get("start_time", start)) - start
    duration = float(s["duration"]) if "duration" in s else float(container.get("duration", 0)) - offset
    return {"index": s["index"], "width": w, "height": h, "fps": num / den if den else 0.,
            "start_offset": offset, "duration": duration, "frames": int(s.get("nb_frames", 0)),
            "video_streams": len(videos), "streams": len(streams),
            "hdr": s.get("color_transfer") in {"arib-std-b67", "smpte2084"}}
