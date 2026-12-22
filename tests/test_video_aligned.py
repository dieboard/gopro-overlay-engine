"""
Clips whose GPS locked late / whose GPS clock was not synced at the start (gopro-to-gpx.py --video-aligned),
merging them (merge_gpx.py), the real clock after merging, relocate_csv.py and --clip-filter.
"""
import csv
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

import gpxpy
import gpxpy.gpx

from gopro_overlay.entry import Entry
from gopro_overlay.ffmpeg_overlay import FFMPEGOptions
from gopro_overlay.framemeta import FrameMeta
from gopro_overlay.framemeta_gpx import framemeta_to_video_aligned_gpx, VIDEO_ALIGNED
from gopro_overlay.gpmf import GPSFix
from gopro_overlay.gpx import load_timeseries, video_start
from gopro_overlay.layout_xml import date_formatter_from
from gopro_overlay.point import Point
from gopro_overlay.timeunits import timeunits
from gopro_overlay.units import units
from gopro_overlay.video_source import VideoSource, parse_clip_filters, CLIP_FILTER_PRESETS

ROOT = Path(__file__).parent.parent


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge_gpx = load_script("merge_gpx_va", ROOT / "dockerGeoReverse" / "merge_gpx.py")
relocate_csv = load_script("relocate_csv", ROOT / "dockerGeoReverse" / "relocate_csv.py")
render = load_script("gopro_render_va", ROOT / "bin" / "gopro-render.py")

T0 = datetime(2025, 11, 28, 12, 5, 3, tzinfo=timezone.utc)


def framemeta(lock_at_s=3, clock_error_s=18.0, seconds=10):
    """ 10 samples/s; no lock (and a GPS clock running ahead) before lock_at_s """
    fm = FrameMeta()
    for i in range(seconds * 10):
        t = i / 10
        locked = t >= lock_at_s
        dt = T0 + timedelta(seconds=t) + (timedelta(0) if locked else timedelta(seconds=clock_error_s))
        fm.add(timeunits(seconds=t), Entry(dt, point=Point(52.0 + i * 1e-5, 5.0),
                                           gpsfix=(GPSFix.LOCK_3D if locked else GPSFix.NO).value))
    return fm


def test_video_aligned_gpx_drops_unlocked_points_and_records_video_start():
    gpx, start, dropped = framemeta_to_video_aligned_gpx(
        framemeta(), locked=lambda e: e.gpsfix == GPSFix.LOCK_3D.value)
    points = gpx.tracks[0].segments[0].points
    assert dropped == 30
    assert start == T0
    assert gpx.time == T0 and gpx.description == VIDEO_ALIGNED
    assert points[0].time == T0 + timedelta(seconds=3)  # first locked point, 3s into the video


def write_aligned(path, video_start_dt, first_offset_s, count, lat0):
    gpx = gpxpy.gpx.GPX()
    gpx.time = video_start_dt
    gpx.description = VIDEO_ALIGNED
    track = gpxpy.gpx.GPXTrack()
    segment = gpxpy.gpx.GPXTrackSegment()
    gpx.tracks.append(track)
    track.segments.append(segment)
    for i in range(count):
        segment.points.append(gpxpy.gpx.GPXTrackPoint(
            latitude=lat0 + i * 1e-4, longitude=5.0,
            time=video_start_dt + timedelta(seconds=first_offset_s + i)))
    path.write_text(gpx.to_xml(), encoding="utf-8")


def test_merge_places_video_aligned_clips_by_video_start_and_keeps_the_clock(tmp_path, monkeypatch):
    a, b = tmp_path / "a.gpx", tmp_path / "b.gpx"
    write_aligned(a, T0, 146, 10, 52.0)  # GPS lock 146s into clip a
    write_aligned(b, T0 + timedelta(hours=2), 0, 5, 53.0)  # after a long pause
    videos = tmp_path / "videos"
    videos.mkdir()
    (videos / "a.MP4").write_bytes(b"")
    (videos / "b.MP4").write_bytes(b"")
    monkeypatch.setattr(merge_gpx, "video_duration", lambda v: {"a.MP4": 200.0, "b.MP4": 5.0}[v.name])

    out = tmp_path / "ride.gpx"
    merge_gpx.merge_gpx_files(out, a, b, video_dir=videos)

    assert video_start(out) == T0
    series = load_timeseries(out, units)
    first = series.get(series.min)
    assert first.dt == T0 + timedelta(seconds=146)
    clip_b = series.get(T0 + timedelta(seconds=200))
    assert clip_b.clock == T0 + timedelta(hours=2)  # real time of day of clip b
    assert first.clock == first.dt


def test_clock_widget_prefers_the_real_clock():
    e = Entry(T0, clock=T0 + timedelta(hours=1, minutes=45))
    assert date_formatter_from(lambda: e, "%H:%M", tz=timezone.utc)() == "13:50"
    plain = Entry(T0)
    assert date_formatter_from(lambda: plain, "%H:%M", tz=timezone.utc)() == "12:05"


def test_relocate_csv_matches_on_position(tmp_path, monkeypatch, capsys):
    gpx_path = tmp_path / "ride.gpx"
    write_aligned(gpx_path, T0, 0, 4, 52.0)
    old_csv, new_csv = tmp_path / "old.csv", tmp_path / "new.csv"
    with open(old_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time", "lat", "lon", "street", "city"])
        for i in (0, 1, 3):  # point 2 is missing from the old CSV
            w.writerow([(T0 - timedelta(hours=1, seconds=i)).isoformat(), 52.0 + i * 1e-4, 5.0, f"street{i}", "Utrecht"])

    monkeypatch.setattr(sys, "argv", ["relocate_csv.py", str(gpx_path), str(old_csv), str(new_csv)])
    relocate_csv.main()

    with open(new_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["street"] for r in rows] == ["street0", "street1", "street1", "street3"]
    assert datetime.fromisoformat(rows[3]["time"]) == T0 + timedelta(seconds=3)
    assert "3 matched by position, 1 took the previous location" in capsys.readouterr().out


def test_clip_filter_presets_and_graph():
    filters = parse_clip_filters([["C:/GoPro/ride0168.MP4", "night"], ["other.mp4", "eq=gamma=2"]])
    assert filters == {"ride0168.mp4": CLIP_FILTER_PRESETS["night"], "other.mp4": "eq=gamma=2"}
    source = VideoSource([(Path("ride0167.MP4"), 10.0), (Path("ride0168.MP4"), 10.0)], filters=filters)
    _, _, graph = source.clip_inputs(8.0, 4.0)
    assert graph.startswith(f"[0:v:0]null[v0];[1:v:0]{CLIP_FILTER_PRESETS['night']}[v1];")
    assert source.frame_filter(15.0) == CLIP_FILTER_PRESETS["night"]
    assert source.frame_filter(5.0) is None


class FakeFFMPEG:
    def _path(self):
        return "ffmpeg"


def test_render_applies_clip_filter_on_cpu_and_cuda():
    clip = render.Clip(path=Path("ride0168.MP4"), offset=0.0, frames=600, fps=Fraction(60000, 1001),
                       filter="curves=all='0/0 1/1'")
    chunk = render.plan_chunks([clip], 5)[0]
    cpu = FFMPEGOptions()
    cmd = render.chunk_command(FakeFFMPEG(), cpu, clip, chunk, render.Dimension(100, 100), 0.0, Path("x.mp4"))
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.startswith("[0:v]setpts=PTS-STARTPTS,curves=all='0/0 1/1'[m];")

    cuda = FFMPEGOptions(input=["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"],
                         filter_spec="[0:v]scale_cuda=format=yuv420p[a];[1:v]format=yuva444p,hwupload[b];[a][b]overlay_cuda")
    cmd = render.chunk_command(FakeFFMPEG(), cuda, clip, chunk, render.Dimension(100, 100), 0.0, Path("x.mp4"))
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "setpts=PTS-STARTPTS,hwdownload,format=nv12,curves=all='0/0 1/1',format=nv12,hwupload[m]" in graph
