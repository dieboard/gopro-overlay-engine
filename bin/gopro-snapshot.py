#!/usr/bin/env python3
"""
Render short "sync check" snapshots of the overlay at a few points in a video.

Takes exactly the same arguments as gopro-dashboard.py (so you can re-use your real render
command), except that OUTPUT is a directory. For every requested position it writes:

    NN_<label>/
        composite.mp4      source video clip with the overlay burned in (what the real render looks like)
        overlay.mov        the overlay only, transparent (ProRes 4444) - lay it on top of source.mp4 in an editor
        source.mp4         the exact same piece of the source video, without overlay
        data.csv           the data behind every overlay frame (10 per second): gps time, lat/lon, speed, street...
        stills/
            t0123.0_overlay.png     transparent overlay frame
            t0123.0_frame.png       the source video frame at exactly the same moment
            t0123.0_composite.png   both combined
        snapshot.json      summary (positions, times, gps time at start/end)
    index.html             overview of all stills with their data, open in a browser

Examples:

    # 30s at 5%, 35%, 60% and 85% of the video
    gopro-snapshot.py --csv ride.csv --use-gpx-only --gpx ride.gpx ride.mp4 snapshots

    # other positions / length: percentages, seconds (83.5s) or timestamps (1:23 / 1:02:03)
    gopro-snapshot.py ride.mp4 snapshots --at 10%,1:23,1:02:03 --length 15 --stills-every 2.5

    # only the stills, no video clips (much faster)
    gopro-snapshot.py ride.mp4 snapshots --no-video

    # clips that are not joined yet: overlay from the merged GPX/CSV, video from the clips back-to-back
    gopro-snapshot.py --use-gpx-only --gpx ride.gpx --csv ride.csv snapshots --videos ride0134.MP4 ride0135.MP4
"""
import argparse
import csv
import html
import json
import subprocess
import sys
from importlib import metadata
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image

from gopro_overlay.arguments import gopro_dashboard_arguments
from gopro_overlay.config import Config
from gopro_overlay.dimensions import Dimension
from gopro_overlay.dashboard_pipeline import load_timeseries, process_timeseries, privacy_zone_from_args, \
    unit_converters_from_args, create_desired_layout
from gopro_overlay.ffmpeg import FFMPEG
from gopro_overlay.ffmpeg_gopro import FFMPEGGoPro
from gopro_overlay.font import load_font
from gopro_overlay.geo import MapRenderer, api_key_finder, MapStyler
from gopro_overlay.layout import Overlay
from gopro_overlay.layout_xml import metric_accessor_from
from gopro_overlay.log import log, fatal
from gopro_overlay.timeunits import timeunits

# gopro-dashboard draws one overlay frame per 0.1s of video, and feeds them to ffmpeg at 10fps.
OVERLAY_FPS = 10

LOCATION_FIELDS = ["street", "locality", "district", "city", "state"]


def snapshot_arguments(argv) -> Tuple[argparse.Namespace, List[str]]:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--at", default="5,35,60,85",
                        help="Comma separated positions: percentage (35 or 35%%), seconds (83.5s) or time (1:23, 1:02:03)")
    parser.add_argument("--length", type=float, default=30.0, help="Length of each snapshot in seconds")
    parser.add_argument("--stills-every", type=float, default=5.0,
                        help="Write overlay/frame/composite PNGs every N seconds (0 = no stills)")
    parser.add_argument("--no-video", action="store_true",
                        help="Only write stills + data, skip composite/overlay/source clips")
    parser.add_argument("--videos", nargs="+", type=Path, default=None,
                        help="Use these clips, joined back-to-back, as the video (with --use-gpx-only and no INPUT)")
    parser.add_argument("--snapshot-help", action="store_true", help="Show snapshot options")

    snap, rest = parser.parse_known_args(argv)
    if snap.snapshot_help:
        print(__doc__)
        parser.print_help()
        print("\nAll other options are the same as gopro-dashboard.py --help")
        sys.exit(0)
    return snap, rest


def parse_time(text: str) -> float:
    parts = [float(p) for p in text.split(":")]
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


def parse_positions(spec: str, duration_s: float) -> List[Tuple[str, float]]:
    """ -> [(label, requested start in seconds)] """
    positions = []
    for token in [t.strip() for t in spec.split(",") if t.strip()]:
        if token.endswith("%"):
            pct = float(token[:-1])
            positions.append((f"{pct:g}pct", duration_s * pct / 100.0))
        elif ":" in token:
            positions.append((f"t{token.replace(':', '-')}", parse_time(token)))
        elif token.endswith("s"):
            positions.append((f"t{float(token[:-1]):g}s", float(token[:-1])))
        else:
            pct = float(token)
            positions.append((f"{pct:g}pct", duration_s * pct / 100.0))
    return positions


def clamp_start(requested: float, length: float, duration_s: float) -> float:
    start = min(max(0.0, requested), max(0.0, duration_s - length))
    # align on the overlay frame grid, so stills match the real render exactly
    return round(start * OVERLAY_FPS) / OVERLAY_FPS


def hms(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:d}:{(whole % 3600) // 60:02d}:{whole % 60:02d}.{int(round((seconds - whole) * 10)) % 10}"


def magnitude(value, unit: Optional[str] = None):
    if value is None:
        return ""
    try:
        if unit is not None:
            value = value.to(unit)
        return round(float(value.magnitude), 3)
    except Exception:
        try:
            return round(float(value.magnitude), 3)
        except Exception:
            return value


def data_row(video_time: float, entry, args) -> dict:
    point = entry.point
    row = {
        "video_time": round(video_time, 1),
        "video_hms": hms(video_time),
        "gps_time": entry.dt.isoformat() if entry.dt else "",
        "lat": round(point.lat, 6) if point else "",
        "lon": round(point.lon, 6) if point else "",
        # same accessors as the layout widgets use
        f"speed_{args.units_speed}": magnitude(metric_accessor_from("speed")(entry), args.units_speed),
        f"alt_{args.units_altitude}": magnitude(metric_accessor_from("alt")(entry), args.units_altitude),
        f"odo_{args.units_distance}": magnitude(metric_accessor_from("odo")(entry), args.units_distance),
        "gpsfix": entry.gpsfix if entry.gpsfix is not None else "",
    }
    for field in LOCATION_FIELDS:
        value = getattr(entry, field)
        row[field] = "" if value is None else str(value)
    return row


def probe(ffmpeg: FFMPEG, video: Path) -> dict:
    out = subprocess.run(
        [str(ffmpeg.ffprobe()._path()), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "format=duration:stream=width,height", "-of", "json", str(video)],
        capture_output=True, text=True, check=True
    ).stdout
    info = json.loads(out)
    return {
        "duration": float(info["format"]["duration"]),
        "width": int(info["streams"][0]["width"]),
        "height": int(info["streams"][0]["height"]),
        "audio": has_audio(ffmpeg, video),
    }


def has_audio(ffmpeg: FFMPEG, video: Path) -> bool:
    out = subprocess.run(
        [str(ffmpeg.ffprobe()._path()), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=index", "-of", "json", str(video)],
        capture_output=True, text=True
    ).stdout
    try:
        return len(json.loads(out).get("streams", [])) > 0
    except ValueError:
        return False


class VideoSource:
    """
    One video, or several clips played back-to-back. Seeks directly inside the right clip
    (fast, frame accurate) instead of decoding everything from the start of the joined video.
    """

    def __init__(self, clips: List[Tuple[Path, float]], audio: bool = False):
        self.clips = clips
        self.audio = audio
        self.offsets = []
        total = 0.0
        for _, duration in clips:
            self.offsets.append(total)
            total += duration
        self.duration = total

    @staticmethod
    def from_videos(ffmpeg: FFMPEG, videos: List[Path]) -> Tuple['VideoSource', Dimension]:
        infos = [probe(ffmpeg, v) for v in videos]
        for video, info, in zip(videos, infos):
            log(f"Clip {video.name}: {hms(info['duration'])} ({info['width']}x{info['height']})")
        source = VideoSource([(v, i["duration"]) for v, i in zip(videos, infos)],
                             audio=all(i["audio"] for i in infos))
        return source, Dimension(infos[0]["width"], infos[0]["height"])

    def locate(self, t: float) -> Tuple[Path, float]:
        for (path, duration), offset in zip(self.clips, self.offsets):
            if t < offset + duration:
                return path, max(0.0, t - offset)
        path, duration = self.clips[-1]
        return path, duration

    def segments(self, start: float, length: float) -> List[Tuple[Path, float, float]]:
        """ -> [(clip, local start, duration)] covering start..start+length """
        result = []
        end = start + length
        for (path, duration), offset in zip(self.clips, self.offsets):
            seg_start = max(start, offset)
            seg_end = min(end, offset + duration)
            if seg_end - seg_start > 0.001:
                result.append((path, seg_start - offset, seg_end - seg_start))
        return result

    def frame_input(self, t: float) -> List[str]:
        path, local = self.locate(t)
        return ["-ss", f"{local:.3f}", "-i", str(path)]

    def clip_inputs(self, start: float, length: float) -> Tuple[List[str], int, str]:
        """ -> (ffmpeg input args, number of inputs, filter producing [src] and, with audio, [srca]) """
        segments = self.segments(start, length)
        args = []
        for path, local, duration in segments:
            args += ["-ss", f"{local:.3f}", "-t", f"{duration:.3f}", "-i", str(path)]
        n = len(segments)
        if n == 1:
            graph = "[0:v:0]null[src]"
            if self.audio:
                graph += ";[0:a:0]anull[srca]"
            return args, 1, graph
        if self.audio:
            joined = "".join(f"[{i}:v:0][{i}:a:0]" for i in range(n))
            return args, n, f"{joined}concat=n={n}:v=1:a=1[src][srca]"
        joined = "".join(f"[{i}:v:0]" for i in range(n))
        return args, n, f"{joined}concat=n={n}:v=1:a=0[src]"


H264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-write_tmcd", "0"]
AAC = ["-c:a", "aac", "-b:a", "192k"]
PRORES_4444 = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-write_tmcd", "0"]


class FFMPEGSnapshotWriter:
    """
    Writes the overlay frames to overlay.mov, then (when there is a source video) combines source + overlay.mov
    into composite.mp4 and source.mp4.

    Two separate steps on purpose: feeding raw 4K overlay frames into the same ffmpeg that decodes the 4K source
    makes ffmpeg queue the (faster) overlay frames in memory until it runs out.
    """

    def __init__(self, ffmpeg: FFMPEG, source: Optional[VideoSource], start: float, length: float, size, out: Path):
        self.ffmpeg = ffmpeg
        self.source = source
        self.start = start
        self.length = length
        self.out = out
        cmd = [
            str(ffmpeg._path()), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-framerate", str(OVERLAY_FPS), "-s", f"{size.x}x{size.y}", "-pix_fmt", "rgba", "-i", "-",
            *PRORES_4444, str(out / "overlay.mov"),
        ]
        self.log_file = open(out / "ffmpeg.log", "w")
        self.process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log_file)

    def write(self, image: Image.Image):
        self.process.stdin.write(image.tobytes())

    def close(self):
        self.process.stdin.close()
        code = self.process.wait()
        if code == 0 and self.source is not None:
            code = self._compose()
        self.log_file.close()
        if code != 0:
            log(f"ffmpeg exited with status {code} - see {self.log_file.name}")
        return code

    def _compose(self):
        inputs, n, src_filter = self.source.clip_inputs(self.start, self.length)
        graph = (f"{src_filter};[src]split=2[s1][s2];"
                 f"[s1][{n}:v]overlay=eof_action=pass[comp]")
        audio1, audio2 = [], []
        if self.source.audio:
            graph += ";[srca]asplit=2[a1][a2]"
            audio1 = ["-map", "[a1]", *AAC]
            audio2 = ["-map", "[a2]", *AAC]
        cmd = [
            str(self.ffmpeg._path()), "-hide_banner", "-loglevel", "error", "-y",
            *inputs,
            "-i", str(self.out / "overlay.mov"),
            "-filter_complex", graph,
            "-map", "[comp]", *H264, *audio1, str(self.out / "composite.mp4"),
            "-map", "[s2]", *H264, *audio2, str(self.out / "source.mp4"),
        ]
        log("Combining source video and overlay...")
        self.log_file.flush()
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=self.log_file).returncode


def extract_frame(ffmpeg: FFMPEG, source: VideoSource, at: float, dest: Path) -> bool:
    cmd = [
        str(ffmpeg._path()), "-hide_banner", "-loglevel", "error", "-y",
        *source.frame_input(at), "-map", "0:v:0", "-frames:v", "1", str(dest)
    ]
    result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0 or not dest.exists():
        log(f"Unable to extract frame at {at:.1f}s: {result.stderr.strip()}")
        return False
    return True


def composite(frame_png: Path, overlay: Image.Image, dest: Path):
    base = Image.open(frame_png).convert("RGBA")
    base.paste(overlay, (0, 0), overlay)
    base.convert("RGB").save(dest)


def write_index(root: Path, snapshots: List[dict]):
    def rel(p):
        return html.escape(Path(p).relative_to(root).as_posix())

    parts = ["""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Overlay snapshots</title>
<style>
body{font-family:system-ui,sans-serif;background:#16181c;color:#e6e6e6;margin:24px}
h1{font-size:20px} h2{font-size:17px;margin-top:40px;border-top:1px solid #333;padding-top:16px}
a{color:#8ab4f8} .meta{color:#9aa0a6;font-size:13px}
.stills{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:16px;margin-top:12px}
figure{margin:0;background:#202227;border-radius:6px;overflow:hidden}
figure img{width:100%;display:block} figcaption{padding:8px 10px;font-size:13px}
table{border-collapse:collapse;width:100%} td{padding:1px 6px;vertical-align:top} td:first-child{color:#9aa0a6;width:38%}
</style></head><body>
<h1>Overlay snapshots</h1>
<p class="meta">Each still shows the source frame and the overlay frame for exactly the same video time.
Compare street/speed in the image with what you see in the video. Click an image for full size.</p>
"""]
    for snap in snapshots:
        links = " · ".join(
            f'<a href="{rel(Path(snap["dir"]) / name)}">{name}</a>'
            for name in ["composite.mp4", "source.mp4", "overlay.mov", "data.csv"]
            if (Path(snap["dir"]) / name).exists()
        )
        parts.append(
            f'<h2>{html.escape(snap["label"])} — video {snap["start_hms"]} → {snap["end_hms"]}</h2>'
            f'<p class="meta">GPS time {html.escape(snap["gps_start"])} → {html.escape(snap["gps_end"])}<br>{links}</p>'
            '<div class="stills">'
        )
        for still in snap["stills"]:
            image = still.get("composite") or still["overlay"]
            rows = "".join(
                f"<tr><td>{html.escape(k)}</td><td>{html.escape(str(v)) if v != '' else '—'}</td></tr>"
                for k, v in still["data"].items() if v != "" or k in LOCATION_FIELDS
            )
            others = " · ".join(
                f'<a href="{rel(still[k])}">{k}</a>' for k in ["frame", "overlay", "composite"] if still.get(k)
            )
            parts.append(
                f'<figure><a href="{rel(image)}"><img loading="lazy" src="{rel(image)}"></a>'
                f'<figcaption><b>video {still["data"]["video_hms"]}</b> · {others}<table>{rows}</table></figcaption></figure>'
            )
        parts.append("</div>")
    parts.append("</body></html>")
    (root / "index.html").write_text("\n".join(parts), encoding="utf-8")


if __name__ == "__main__":

    snap_args, rest = snapshot_arguments(sys.argv[1:])
    args = gopro_dashboard_arguments(rest)

    try:
        version = metadata.version("gopro_overlay")
    except PackageNotFoundError:
        version = "local"
    log(f"Starting gopro-snapshot version {version}")

    ffmpeg_exe = FFMPEG(location=args.ffmpeg_dir, print_cmds=args.show_ffmpeg)
    if not ffmpeg_exe.is_installed():
        fatal("Can't start ffmpeg - is it installed?")

    try:
        font = load_font(args.font)
    except OSError:
        fatal(f"Unable to load font '{args.font}' - use --font to choose a font that is installed.")

    args.config_dir.mkdir(exist_ok=True)
    args.cache_dir.mkdir(exist_ok=True)
    config_loader = Config(args.config_dir)

    loaded = load_timeseries(args, FFMPEGGoPro(ffmpeg_exe))
    frame_meta = loaded.frame_meta
    dimensions = loaded.dimensions
    inputpath = loaded.inputpath

    root: Path = args.output
    root.mkdir(parents=True, exist_ok=True)

    if snap_args.videos:
        if inputpath is not None or not args.use_gpx_only:
            fatal("--videos only works with --use-gpx-only and without an INPUT video")
        source, video_size = VideoSource.from_videos(ffmpeg_exe, snap_args.videos)
        duration_s = source.duration
        if dimensions is None:
            dimensions = video_size
        overlay_s = frame_meta.duration().millis() / 1000.0
        log(f"Joined clips: {hms(duration_s)} - overlay data covers {hms(overlay_s)} "
            f"(difference {overlay_s - duration_s:+.1f}s)")
    elif inputpath is not None:
        duration_s = loaded.video_duration.millis() / 1000.0
        source = VideoSource([(inputpath, duration_s)], audio=has_audio(ffmpeg_exe, inputpath))
    else:
        source = None
        duration_s = loaded.video_duration.millis() / 1000.0

    if dimensions is None:
        fatal("Unable to determine overlay size - use --overlay-size")

    log(f"Timeseries has {len(frame_meta)} data points - processing...")
    process_timeseries(frame_meta, loaded.packets_per_second)

    length = min(snap_args.length, duration_s)
    timelapse_correction = frame_meta.duration() / loaded.video_duration
    step = timeunits(seconds=0.1 * timelapse_correction)  # identical to gopro-dashboard.py

    log(f"Video duration {hms(duration_s)} - Timelapse Factor = {timelapse_correction:.3f}")

    positions = parse_positions(snap_args.at, duration_s)
    want_video = not snap_args.no_video
    stills_every = max(0.0, snap_args.stills_every)

    with MapRenderer(
            cache_dir=args.cache_dir,
            styler=MapStyler(api_key_finder=api_key_finder(config_loader, args))
    ).open(args.map_style) as renderer:

        layout_creator = create_desired_layout(
            layout=args.layout,
            layout_xml=args.layout_xml,
            dimensions=dimensions,
            include=args.include,
            exclude=args.exclude,
            renderer=renderer,
            timeseries=frame_meta,
            font=font,
            privacy_zone=privacy_zone_from_args(args),
            profiler=None,
            converters=unit_converters_from_args(args)
        )
        overlay = Overlay(framemeta=frame_meta, create_widgets=layout_creator)

        summaries = []

        for index, (label, requested) in enumerate(positions, start=1):
            start = clamp_start(requested, length, duration_s)
            if abs(start - requested) > 0.05:
                log(f"{label}: start moved from {requested:.1f}s to {start:.1f}s to fit the video")

            out = root / f"{index:02d}_{label}"
            stills_dir = out / "stills"
            stills_dir.mkdir(parents=True, exist_ok=True)

            n_frames = int(round(length * OVERLAY_FPS))
            first_index = int(round(start * OVERLAY_FPS))
            still_every_frames = int(round(stills_every * OVERLAY_FPS))
            still_frames = set(range(0, n_frames, still_every_frames)) if still_every_frames > 0 else set()

            log(f"[{index}/{len(positions)}] {label}: video {hms(start)} -> {hms(start + length)} "
                f"({n_frames} overlay frames, {len(still_frames)} stills)")

            writer = FFMPEGSnapshotWriter(ffmpeg_exe, source, start, length, dimensions, out) if want_video else None

            rows = []
            stills = []
            try:
                for k in range(n_frames):
                    video_time = start + k / OVERLAY_FPS
                    image = Image.new("RGBA", (dimensions.x, dimensions.y), args.bg)
                    overlay.draw(step * (first_index + k), image)
                    row = data_row(video_time, overlay.entry(), args)
                    rows.append(row)

                    if writer:
                        writer.write(image)

                    if k in still_frames:
                        name = f"t{video_time:07.1f}"
                        still = {"data": row, "overlay": stills_dir / f"{name}_overlay.png", "time": video_time}
                        image.save(still["overlay"])
                        stills.append((still, image.copy()))
            finally:
                if writer:
                    writer.close()

            if source is not None:
                for still, image in stills:
                    frame = still["overlay"].with_name(still["overlay"].name.replace("_overlay", "_frame"))
                    if extract_frame(ffmpeg_exe, source, still["time"], frame):
                        still["frame"] = frame
                        still["composite"] = frame.with_name(frame.name.replace("_frame", "_composite"))
                        composite(frame, image, still["composite"])

            with open(out / "data.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)

            summary = {
                "label": label,
                "dir": str(out),
                "requested_start": round(requested, 3),
                "start": start,
                "length": length,
                "start_hms": hms(start),
                "end_hms": hms(start + length),
                "gps_start": rows[0]["gps_time"],
                "gps_end": rows[-1]["gps_time"],
                "timelapse_correction": round(timelapse_correction, 5),
                "stills": [{k: (str(v) if isinstance(v, Path) else v) for k, v in s.items()} for s, _ in stills],
            }
            (out / "snapshot.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
            summaries.append(summary)

    write_index(root, summaries)
    log(f"Done - open {root / 'index.html'}")
