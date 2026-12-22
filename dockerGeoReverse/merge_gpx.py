import argparse
import json
import statistics
import subprocess
from datetime import timedelta
from pathlib import Path

import gpxpy
import gpxpy.gpx

# same marker as gopro_overlay.framemeta_gpx.VIDEO_ALIGNED (kept here so this script runs without the package)
VIDEO_ALIGNED = "video-aligned"
CLOCK_SHIFT = "clock-shift="

VIDEO_SUFFIXES = [".MP4", ".mp4", ".MOV", ".mov"]


def video_duration(video: Path):
    """ Duration in seconds via ffprobe, or None if not available """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
            capture_output=True, text=True, check=True
        ).stdout
        return float(json.loads(out)["format"]["duration"])
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError):
        return None


def find_video(gpx_file: Path, video_dir: Path = None):
    """ The video with the same name as the GPX: next to it, or in video_dir """
    folders = [gpx_file.parent] + ([Path(video_dir)] if video_dir else [])
    for folder in folders:
        for suffix in VIDEO_SUFFIXES:
            candidate = folder / (gpx_file.stem + suffix)
            if candidate.exists():
                return candidate
    return None


def merge_gpx_files(output_file, *gpx_files, use_videos=True, video_dir=None):
    """
    Merges GPX files (one per video clip) into one continuous timeline that matches
    the clips' videos joined back-to-back.

    Every clip is placed at the exact moment its video starts in the joined video:
    clip N starts at (start of clip 1) + (sum of the video durations of clips 1..N-1).
    The video next to the GPX (same name, .MP4) is used to get that duration.

    Without a video, the clip starts one sample interval after the last point of the
    previous clip (accurate to ~0.1-0.3s per clip boundary).
    """
    merged_gpx = gpxpy.gpx.GPX()

    # Where the next clip starts on the merged timeline
    next_clip_start = None

    print(f"Merging {len(gpx_files)} GPX files...")

    for file_path in gpx_files:
        file_path = Path(file_path)
        try:
            with open(file_path, 'r', encoding='utf-8') as gpx_file:
                gpx = gpxpy.parse(gpx_file)
        except Exception as e:
            print(f"  -> An error occurred processing '{file_path}': {e}. Skipping.")
            continue

        all_points = [point for track in gpx.tracks for segment in track.segments for point in segment.points]

        if not all_points:
            print(f"  -> Warning: '{file_path}' contains no points. Skipping.")
            continue

        # When the video started, in this file's time. A GPX from `gopro-to-gpx.py --video-aligned` records it
        # (its first point can be minutes into the video, if the GPS had no lock yet); otherwise the first point
        # is taken as the start of the video.
        video_aligned = gpx.description == VIDEO_ALIGNED and gpx.time is not None
        video_start_in_file = gpx.time if video_aligned else all_points[0].time

        # The first clip keeps its real time, so the clock in the overlay stays correct.
        clip_start = video_start_in_file if next_clip_start is None else next_clip_start
        shift = clip_start - video_start_in_file

        # One track per clip. Its description holds how far the clip was moved, so the overlay's clock can
        # still show the real time of day (the pauses between clips are not in the joined video).
        gpx_track = gpxpy.gpx.GPXTrack(name=file_path.stem,
                                       description=f"{CLOCK_SHIFT}{-shift.total_seconds():.6f}")
        merged_gpx.tracks.append(gpx_track)
        gpx_segment = gpxpy.gpx.GPXTrackSegment()
        gpx_track.segments.append(gpx_segment)
        for point in all_points:
            point.time = point.time + shift
            gpx_segment.points.append(point)

        if merged_gpx.time is None:
            # the joined video starts here; the overlay maps video time 0 to this moment
            merged_gpx.time = clip_start
            merged_gpx.description = VIDEO_ALIGNED

        video = find_video(file_path, video_dir) if use_videos else None
        duration = video_duration(video) if video else None

        if duration is not None:
            next_clip_start = clip_start + timedelta(seconds=duration)
            how = f"video {video.name} = {duration:.3f}s"
        else:
            intervals = [(b.time - a.time).total_seconds() for a, b in zip(all_points, all_points[1:])]
            step = statistics.median(intervals) if intervals else 1.0
            next_clip_start = all_points[-1].time + timedelta(seconds=step)
            how = f"no video found - next clip starts {step:.2f}s after last point (less exact)"

        lead = (all_points[0].time - clip_start).total_seconds()
        aligned = f", video-aligned, first point {lead:.1f}s into the video" if video_aligned else ""
        print(f"  '{file_path.name}': {len(all_points)} points, placed at {clip_start.isoformat()} "
              f"(shift {shift.total_seconds():+.1f}s{aligned}) - {how}")

    print(f"\nWriting merged GPX to '{output_file}'...")
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(merged_gpx.to_xml())

    print("Merge complete!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Merge GPX files (one per video clip) into one timeline that matches the joined video.")
    parser.add_argument('gpx_files', nargs='+', help="Paths to the GPX files to merge, in video order.")
    parser.add_argument('-o', '--output', required=True, help="Path for the merged output GPX file.")
    parser.add_argument('--no-videos', action='store_true',
                        help="Don't look for the matching videos (less exact clip boundaries)")
    parser.add_argument('--video-dir', help="Folder with the videos, if they are not next to the GPX files")

    args = parser.parse_args()

    merge_gpx_files(args.output, *args.gpx_files, use_videos=not args.no_videos, video_dir=args.video_dir)
