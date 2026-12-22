#!/usr/bin/env python3
"""
Full render of the overlay onto the video, in chunks, so it can be paused, slowed down,
stopped and resumed later (also after a reboot).

Takes the same options as gopro-dashboard.py, plus:

    --videos A.MP4 B.MP4 ...   clips played back-to-back (with --use-gpx-only and no INPUT)
    --chunk-minutes 10         length of a chunk
    --work-dir DIR             where chunks are kept (default: OUTPUT.chunks next to the output)
    --range 1:00:00 1:10:00    only render this part of the video
    --speed 2                  start with a speed limit (x realtime), default: no limit
    --low-priority             run at below-normal priority, so the PC stays responsive
    --keep-chunks              keep the chunk files after the final video is made
    --restart                  throw away existing chunks and start again

While rendering:   p = pause/resume   - / + = slower/faster   q = stop (resume later)
or write pause / resume / stop / speed 2 / speed max into WORK-DIR/control.txt

Run the same command again to resume: finished chunks are skipped. When all chunks are done
they are joined (no re-encode) and the audio of the source clips is added in one go.

Example:
    gopro-render.py --use-gpx-only --gpx ride.gpx --csv ride.csv --overlay-size 3840x2160 --units-speed kph
        --profile youtube-4k --low-priority ride-overlay.mp4 --videos ride0134.MP4 ride0135.MP4 ride0137.MP4
"""
import argparse
import dataclasses
import hashlib
import json
import math
import shutil
import subprocess
import sys
import time
from fractions import Fraction
from importlib import metadata
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image

from gopro_overlay.arguments import gopro_dashboard_arguments
from gopro_overlay.config import Config
from gopro_overlay.dashboard_pipeline import load_timeseries, process_timeseries, privacy_zone_from_args, \
    unit_converters_from_args, create_desired_layout
from gopro_overlay.dimensions import Dimension
from gopro_overlay.ffmpeg import FFMPEG
from gopro_overlay.ffmpeg_gopro import FFMPEGGoPro
from gopro_overlay.ffmpeg_overlay import FFMPEGOptions
from gopro_overlay.ffmpeg_profile import load_ffmpeg_profile
from gopro_overlay.font import load_font
from gopro_overlay.geo import MapRenderer, api_key_finder, MapStyler
from gopro_overlay.layout import Overlay
from gopro_overlay.log import log, fatal
from gopro_overlay.render_control import RenderControl, describe_speed, lower_priority
from gopro_overlay.timeunits import timeunits
from gopro_overlay.video_source import probe, hms, parse_clip_filters, clip_filter

OVERLAY_FPS = 10
# options that only steer the render, and may change between runs without invalidating chunks
VOLATILE_OPTIONS = {"--speed": 1, "--low-priority": 0, "--keep-chunks": 0, "--restart": 0}


def render_arguments(argv) -> Tuple[argparse.Namespace, List[str]]:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--videos", nargs="+", type=Path, default=None)
    parser.add_argument("--chunk-minutes", type=float, default=10.0)
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--range", nargs=2, default=None, metavar=("START", "END"))
    parser.add_argument("--speed", default=None, help="speed limit, x realtime (e.g. 2, 0.5) or max")
    parser.add_argument("--low-priority", action="store_true")
    parser.add_argument("--keep-chunks", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--clip-filter", nargs=2, action="append", metavar=("CLIP", "FILTER"), default=None)
    parser.add_argument("--render-help", action="store_true")
    ours, rest = parser.parse_known_args(argv)
    if ours.render_help:
        print(__doc__)
        print("All other options are the same as gopro-dashboard.py --help")
        sys.exit(0)
    return ours, rest


def parse_time(text: str) -> float:
    seconds = 0.0
    for part in text.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


@dataclasses.dataclass
class Clip:
    path: Path
    offset: float  # start of this clip in the joined video, seconds
    frames: int
    fps: Fraction
    size: Optional[Dimension] = None
    filter: Optional[str] = None  # --clip-filter: ffmpeg filter applied to this clip's video before the overlay

    @property
    def frame_duration(self) -> float:
        return float(1 / self.fps)


@dataclasses.dataclass
class Chunk:
    index: int
    clip: int
    first_frame: int  # local frame number inside the clip
    frames: int
    start: float  # absolute video time of the first frame
    duration: float

    def name(self):
        return f"chunk_{self.index:04d}.mp4"


def plan_chunks(clips: List[Clip], chunk_seconds: float, range_start: float = 0.0,
                range_end: Optional[float] = None) -> List[Chunk]:
    """
    Chunks never cross a clip boundary, so each chunk reads one source file and the ffmpeg profile
    can be used unchanged. Within a clip, chunks are a whole number of frames.
    """
    chunks = []
    for c, clip in enumerate(clips):
        fd = clip.frame_duration
        clip_end = clip.offset + clip.frames * fd
        if range_end is not None and range_end <= clip.offset:
            break
        if range_start >= clip_end:
            continue
        first = max(0, math.ceil((range_start - clip.offset) / fd - 1e-6))
        last = clip.frames if range_end is None else min(clip.frames, math.ceil((range_end - clip.offset) / fd - 1e-6))
        step = max(1, int(round(chunk_seconds * clip.fps)))
        frame = first
        while frame < last:
            n = min(step, last - frame)
            chunks.append(Chunk(index=len(chunks), clip=c, first_frame=frame, frames=n,
                                start=clip.offset + frame * fd, duration=n * fd))
            frame += n
    return chunks


def overlay_window(chunk: Chunk) -> Tuple[int, int, float]:
    """
    Overlay frame j is shown from j*0.1s to (j+1)*0.1s of video time (as in gopro-dashboard.py).
    -> (first overlay frame, number of overlay frames, pts offset of the first overlay frame in the chunk)
    """
    j0 = math.floor(chunk.start * OVERLAY_FPS + 1e-6)
    j_end = math.ceil((chunk.start + chunk.duration) * OVERLAY_FPS - 1e-6)
    return j0, max(1, j_end - j0), j0 / OVERLAY_FPS - chunk.start


def uses_cuda_frames(options: FFMPEGOptions) -> bool:
    """ The profile decodes into GPU memory (-hwaccel_output_format cuda) """
    args = list(options.input)
    return any(a == "-hwaccel_output_format" and i + 1 < len(args) and args[i + 1] == "cuda"
               for i, a in enumerate(args))


def chunk_command(ffmpeg: FFMPEG, options: FFMPEGOptions, clip: Clip, chunk: Chunk, size: Dimension,
                  overlay_offset: float, out: Path, video_size: Optional[Dimension] = None) -> List[str]:
    fd = clip.frame_duration
    seek = max(0.0, chunk.first_frame * fd - fd / 2)  # half a frame early: the first frame kept is exactly first_frame
    # rebase both inputs to the chunk start, then hand over to the (profile's) overlay filter
    main = "setpts=PTS-STARTPTS"
    if clip.filter:
        if uses_cuda_frames(options):
            # the filter runs on the CPU: fetch the decoded frame from the GPU and hand it back afterwards
            main += f",hwdownload,format=nv12,{clip.filter},format=nv12,hwupload"
        else:
            main += f",{clip.filter}"
    rebase = (f"[0:v]{main}[m];"
              f"[1:v]setpts=PTS-STARTPTS+({overlay_offset:.6f}/TB)[o];")
    graph = rebase + options.filter_complex.replace("[0:v]", "[m]").replace("[1:v]", "[o]")
    if video_size is not None and graph.rstrip().endswith("_cuda"):
        # CUDA filters on 4K HEVC hand the encoder the padded decoder frame (3840x2176, green band at the
        # bottom). Bring the frame back and cut it to the real video size.
        graph += f",hwdownload,format=yuv420p,crop={video_size.x}:{video_size.y}:0:0"
    return [
        str(ffmpeg._path()), "-hide_banner", "-loglevel", "error", "-y",
        *options.input, "-ss", f"{seek:.6f}", "-i", str(clip.path),
        "-f", "rawvideo", "-framerate", str(OVERLAY_FPS), "-s", f"{size.x}x{size.y}", "-pix_fmt", "rgba", "-i", "-",
        "-filter_complex", graph,
        "-frames:v", str(chunk.frames), "-an", "-sn", "-dn",
        *options.output,
        "-f", "mp4", str(out),
    ]


def count_frames(ffmpeg: FFMPEG, video: Path) -> int:
    out = subprocess.run(
        [str(ffmpeg.ffprobe()._path()), "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True
    ).stdout.strip()
    return int(out) if out.isdigit() else -1


def signature(argv: List[str], chunks: List[Chunk]) -> str:
    kept = []
    skip = 0
    for a in argv:
        if skip:
            skip -= 1
            continue
        if a in VOLATILE_OPTIONS:
            skip = VOLATILE_OPTIONS[a]
            continue
        kept.append(a)
    data = json.dumps({"args": kept, "chunks": [dataclasses.astuple(c) for c in chunks]}, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


class Progress:
    def __init__(self, total_video_seconds: float, done_video_seconds: float):
        self.total = total_video_seconds
        self.done_before = done_video_seconds
        self.session_start = time.monotonic()
        self.session_done = 0.0
        self.last_print = 0.0
        self.paused_time = 0.0
        self.pause_started = None

    def update(self, chunk_label, chunk_done, chunk_total, control: RenderControl, force=False):
        now = time.monotonic()
        # time spent paused does not count for the speed / ETA
        if control.paused and self.pause_started is None:
            self.pause_started = now
        elif not control.paused and self.pause_started is not None:
            self.paused_time += now - self.pause_started
            self.pause_started = None
        if not force and now - self.last_print < 0.5:
            return
        self.last_print = now
        current_pause = now - self.pause_started if self.pause_started is not None else 0.0
        elapsed = max(0.001, now - self.session_start - self.paused_time - current_pause)
        rate = self.session_done / elapsed  # video seconds per second
        remaining = self.total - self.done_before - self.session_done
        eta = hms(remaining / rate) if rate > 0.01 else "?"
        pct = 100 * (self.done_before + self.session_done) / self.total if self.total else 100
        state = "PAUSED " if control.paused else ""
        line = (f"\r{state}{chunk_label} {100 * chunk_done / chunk_total:5.1f}% | total {pct:5.1f}% | "
                f"{rate:4.2f}x realtime | limit {describe_speed(control.speed)} | ETA {eta} | "
                f"[p]ause [-/+] speed [q]uit {control.message:<12}")
        sys.stderr.write(line[:200])
        sys.stderr.flush()


def render_chunk(ffmpeg, options, clip, chunk, size, overlay, step, bg, control, progress, work_dir, label) -> str:
    """ -> 'done' | 'stopped' | 'failed' """
    part = work_dir / (chunk.name() + ".part")
    final = work_dir / chunk.name()
    j0, count, offset = overlay_window(chunk)
    cmd = chunk_command(ffmpeg, options, clip, chunk, size, offset, part, video_size=clip.size)
    log_path = work_dir / (chunk.name() + ".log")
    with open(log_path, "w") as log_file:
        process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log_file)
        stopped = False
        try:
            for k in range(count):
                def on_wait():
                    progress.update(label, k, count, control, force=True)

                control.frame(1.0 / OVERLAY_FPS, on_wait=on_wait)
                if control.stopped:
                    stopped = True
                    break
                image = Image.new("RGBA", (size.x, size.y), bg)
                overlay.draw(step * (j0 + k), image)
                try:
                    process.stdin.write(image.tobytes())
                except (BrokenPipeError, OSError):
                    break  # ffmpeg has all frames it needs (-frames:v), or it failed - checked below
                progress.session_done += chunk.duration / count
                progress.update(label, k + 1, count, control)
        except KeyboardInterrupt:
            stopped = True
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

        if stopped:
            process.kill()
            process.wait()
        else:
            code = process.wait()

    if stopped:
        part.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)
        return "stopped"

    if code != 0:
        log(f"\nffmpeg failed for {chunk.name()} (status {code}) - see {log_path}")
        return "failed"
    frames = count_frames(ffmpeg, part)
    if frames != chunk.frames:
        log(f"\n{chunk.name()}: expected {chunk.frames} frames, got {frames} - see {log_path}")
        return "failed"
    part.replace(final)
    log_path.unlink(missing_ok=True)
    return "done"


def finish(ffmpeg: FFMPEG, clips: List[Clip], chunks: List[Chunk], work_dir: Path, output: Path, audio: bool):
    list_file = work_dir / "chunks.txt"
    list_file.write_text("".join(f"file '{(work_dir / c.name()).resolve().as_posix()}'\n" for c in chunks),
                         encoding="utf-8")
    cmd = [str(ffmpeg._path()), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "concat", "-safe", "0", "-i", str(list_file)]
    if audio:
        # one audio segment per clip, padded/trimmed to exactly the video length of that part
        graph = []
        n = 0
        for c, clip in enumerate(clips):
            parts = [ch for ch in chunks if ch.clip == c]
            if not parts:
                continue
            start = parts[0].start - clip.offset
            duration = sum(p.duration for p in parts)
            cmd += ["-ss", f"{start:.6f}", "-t", f"{duration + 0.5:.6f}", "-i", str(clip.path)]
            n += 1
            graph.append(f"[{n}:a:0]asetpts=PTS-STARTPTS,apad=whole_dur={duration:.6f},"
                         f"atrim=0:{duration:.6f}[a{n}]")
        graph.append("".join(f"[a{i}]" for i in range(1, n + 1)) + f"concat=n={n}:v=0:a=1[aout]")
        cmd += ["-filter_complex", ";".join(graph), "-map", "0:v", "-c:v", "copy",
                "-map", "[aout]", "-c:a", "aac", "-b:a", "384k", "-ar", "48000"]
    else:
        cmd += ["-map", "0:v", "-c:v", "copy"]
    cmd += ["-movflags", "+faststart", str(output)]
    log("Joining chunks" + (" and adding audio" if audio else "") + "...")
    result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        fatal(f"Joining failed: {result.stderr.strip()}")


if __name__ == "__main__":
    ours, rest = render_arguments(sys.argv[1:])
    args = gopro_dashboard_arguments(rest)

    try:
        version = metadata.version("gopro_overlay")
    except PackageNotFoundError:
        version = "local"
    log(f"Starting gopro-render version {version}")

    if ours.low_priority:
        log("Running at below-normal priority" if lower_priority() else "Could not lower priority")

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
    options = load_ffmpeg_profile(config_loader, args.profile) if args.profile else FFMPEGOptions()

    # --- the source video(s)
    if ours.videos:
        if args.input is not None or not args.use_gpx_only:
            fatal("--videos only works with --use-gpx-only and without an INPUT video")
        videos = ours.videos
    elif args.input is not None:
        videos = [args.input]
    else:
        fatal("gopro-render needs a source video: INPUT or --videos")

    infos = [probe(ffmpeg_exe, v) for v in videos]
    clip_filters = parse_clip_filters(ours.clip_filter)
    unknown = set(clip_filters) - {v.name.lower() for v in videos}
    if unknown:
        fatal(f"--clip-filter for a clip that is not rendered: {', '.join(sorted(unknown))}")
    clips = []
    offset = 0.0
    for video, info in zip(videos, infos):
        if not info["fps"] or not info["frames"]:
            fatal(f"Unable to read frame rate / frame count of {video}")
        clips.append(Clip(path=video, offset=offset, frames=info["frames"], fps=info["fps"],
                          size=Dimension(info["width"], info["height"]),
                          filter=clip_filter(clip_filters, video)))
        log(f"Clip {video.name}: {hms(info['duration'])}, {info['frames']} frames at {float(info['fps']):.3f} fps")
        offset += info["duration"]
    audio = all(i["audio"] for i in infos)

    range_start, range_end = (parse_time(ours.range[0]), parse_time(ours.range[1])) if ours.range else (0.0, None)
    chunks = plan_chunks(clips, ours.chunk_minutes * 60, range_start, range_end)
    if not chunks:
        fatal("Nothing to render (check --range)")

    output: Path = args.output
    work_dir: Path = ours.work_dir or output.with_name(output.name + ".chunks")
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = work_dir / "manifest.json"
    sig = signature(sys.argv[1:], chunks)

    if ours.restart:
        for f in work_dir.glob("chunk_*"):
            f.unlink()
    elif manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if old.get("signature") != sig and any(work_dir.glob("chunk_*.mp4")):
            fatal(f"{work_dir} has chunks from a render with other settings (layout options, files, chunk size...).\n"
                  f"Use the same command to resume, or add --restart to start again.")
    manifest_path.write_text(json.dumps({"signature": sig, "argv": sys.argv[1:], "chunks": len(chunks)}, indent=2),
                             encoding="utf-8")

    done = [c for c in chunks if (work_dir / c.name()).exists()]
    todo = [c for c in chunks if c not in done]
    total_seconds = sum(c.duration for c in chunks)
    log(f"{len(chunks)} chunks of max {ours.chunk_minutes:g} min, {len(done)} already done, {len(todo)} to render "
        f"({hms(sum(c.duration for c in todo))} of {hms(total_seconds)} video)")

    if todo:
        loaded = load_timeseries(args, FFMPEGGoPro(ffmpeg_exe))
        frame_meta = loaded.frame_meta
        dimensions = loaded.dimensions or Dimension(infos[0]["width"], infos[0]["height"])
        log(f"Timeseries has {len(frame_meta)} data points - processing...")
        process_timeseries(frame_meta, loaded.packets_per_second)
        timelapse_correction = frame_meta.duration() / loaded.video_duration
        step = timeunits(seconds=0.1 * timelapse_correction)  # identical to gopro-dashboard.py

        speed = None
        if ours.speed and ours.speed.lower() != "max":
            speed = float(ours.speed.rstrip("x"))
        control = RenderControl(work_dir / "control.txt", speed=speed)
        progress = Progress(total_seconds, sum(c.duration for c in done))
        log(f"Control: keys p / - / + / q, or write pause|resume|stop|speed N into {work_dir / 'control.txt'}")

        result = "done"
        try:
            with MapRenderer(
                    cache_dir=args.cache_dir,
                    styler=MapStyler(api_key_finder=api_key_finder(config_loader, args))
            ).open(args.map_style) as renderer:
                layout_creator = create_desired_layout(
                    layout=args.layout, layout_xml=args.layout_xml, dimensions=dimensions,
                    include=args.include, exclude=args.exclude, renderer=renderer, timeseries=frame_meta,
                    font=font, privacy_zone=privacy_zone_from_args(args), profiler=None,
                    converters=unit_converters_from_args(args)
                )
                overlay = Overlay(framemeta=frame_meta, create_widgets=layout_creator)

                for chunk in todo:
                    label = f"chunk {chunk.index + 1}/{len(chunks)}"
                    result = render_chunk(ffmpeg_exe, options, clips[chunk.clip], chunk, dimensions, overlay, step,
                                          args.bg, control, progress, work_dir, label)
                    if result != "done":
                        break
        finally:
            control.close()
            sys.stderr.write("\n")

        if result == "stopped":
            log("Stopped. Finished chunks are kept - run the same command again to resume.")
            sys.exit(0)
        if result == "failed":
            fatal("A chunk failed - see the log in the work dir. Run the same command again to retry.")

    finish(ffmpeg_exe, clips, chunks, work_dir, output, audio)
    log(f"Done: {output}")
    if not ours.keep_chunks:
        shutil.rmtree(work_dir, ignore_errors=True)
