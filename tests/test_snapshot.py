import csv
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gpxpy
import gpxpy.gpx
import pytest

ROOT = Path(__file__).parent.parent


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = load_script("gopro_snapshot", ROOT / "bin" / "gopro-snapshot.py")
merge_gpx = load_script("merge_gpx", ROOT / "dockerGeoReverse" / "merge_gpx.py")
retime_csv = load_script("retime_csv", ROOT / "dockerGeoReverse" / "retime_csv.py")


# --- gopro-snapshot.py positions -------------------------------------------------

def test_positions_percentages_seconds_and_times():
    positions = snapshot.parse_positions("5,35%,83.5s,1:23,1:02:03", duration_s=1000)
    assert positions == [
        ("5pct", 50.0),
        ("35pct", 350.0),
        ("t83.5s", 83.5),
        ("t1-23", 83.0),
        ("t1-02-03", 3723.0),
    ]


def test_start_is_clamped_into_video_and_on_overlay_grid():
    assert snapshot.clamp_start(-5, 30, 100) == 0.0
    assert snapshot.clamp_start(90, 30, 100) == 70.0
    assert snapshot.clamp_start(12.34, 30, 100) == pytest.approx(12.3)
    # video shorter than the snapshot
    assert snapshot.clamp_start(5, 30, 10) == 0.0


# --- gopro-snapshot.py VideoSource (clips back-to-back) ------------------------

def video_source(audio=False):
    return snapshot.VideoSource([(Path("a.mp4"), 100.0), (Path("b.mp4"), 50.0), (Path("c.mp4"), 20.0)], audio=audio)


def test_video_source_duration_and_locate():
    source = video_source()
    assert source.duration == 170.0
    assert source.locate(0) == (Path("a.mp4"), 0.0)
    assert source.locate(99.9) == (Path("a.mp4"), pytest.approx(99.9))
    assert source.locate(100.0) == (Path("b.mp4"), 0.0)
    assert source.locate(160.5) == (Path("c.mp4"), pytest.approx(10.5))


def test_video_source_segment_inside_one_clip():
    inputs, n, graph = video_source().clip_inputs(110, 30)
    assert n == 1
    assert inputs == ["-ss", "10.000", "-t", "30.000", "-i", "b.mp4"]
    assert graph == "[0:v:0]null[src]"


def test_video_source_segment_over_clip_boundary():
    source = video_source()
    segments = source.segments(90, 30)
    assert [(p.name, round(s, 3), round(d, 3)) for p, s, d in segments] == [("a.mp4", 90.0, 10.0),
                                                                             ("b.mp4", 0.0, 20.0)]
    inputs, n, graph = source.clip_inputs(90, 30)
    assert n == 2
    assert graph == "[0:v:0]null[v0];[1:v:0]null[v1];[v0][v1]concat=n=2:v=1:a=0[src]"


# --- merge_gpx.py / retime_csv.py ----------------------------------------------

T0 = datetime(2025, 8, 25, 12, 0, 0, tzinfo=timezone.utc)


def write_gpx(path, start, count, lat0):
    gpx = gpxpy.gpx.GPX()
    track = gpxpy.gpx.GPXTrack()
    segment = gpxpy.gpx.GPXTrackSegment()
    gpx.tracks.append(track)
    track.segments.append(segment)
    for i in range(count):
        segment.points.append(
            gpxpy.gpx.GPXTrackPoint(latitude=lat0 + i * 0.0001, longitude=5.0, time=start + timedelta(seconds=i))
        )
    path.write_text(gpx.to_xml(), encoding="utf-8")


def read_points(path):
    gpx = gpxpy.parse(path.read_text(encoding="utf-8"))
    return [p for t in gpx.tracks for s in t.segments for p in s.points]


def test_merge_uses_video_duration_for_clip_start(tmp_path, monkeypatch):
    a, b = tmp_path / "a.gpx", tmp_path / "b.gpx"
    write_gpx(a, T0, 10, 52.0)  # 0..9s
    write_gpx(b, T0 + timedelta(minutes=10), 5, 53.0)  # after a 10 minute pause
    (tmp_path / "a.MP4").write_bytes(b"")
    (tmp_path / "b.MP4").write_bytes(b"")
    monkeypatch.setattr(merge_gpx, "video_duration", lambda v: {"a.MP4": 10.2, "b.MP4": 5.0}[v.name])

    out = tmp_path / "merged.gpx"
    merge_gpx.merge_gpx_files(out, a, b)
    points = read_points(out)

    assert len(points) == 15
    assert points[0].time == T0  # first clip keeps its real time
    assert points[10].time == T0 + timedelta(seconds=10.2)  # second clip starts where its video starts


def test_merge_without_video_uses_sample_interval(tmp_path):
    a, b = tmp_path / "a.gpx", tmp_path / "b.gpx"
    write_gpx(a, T0, 10, 52.0)
    write_gpx(b, T0 + timedelta(minutes=10), 5, 53.0)

    out = tmp_path / "merged.gpx"
    merge_gpx.merge_gpx_files(out, a, b, use_videos=False)
    points = read_points(out)

    assert points[10].time == T0 + timedelta(seconds=10)


def test_retime_csv_moves_rows_to_new_timeline(tmp_path, monkeypatch):
    old_gpx, new_gpx = tmp_path / "old.gpx", tmp_path / "new.gpx"
    write_gpx(old_gpx, T0, 3, 52.0)
    write_gpx(new_gpx, T0 - timedelta(seconds=1), 3, 52.0)

    in_csv, out_csv = tmp_path / "in.csv", tmp_path / "out.csv"
    with open(in_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time", "street"])
        for i in range(3):
            w.writerow([(T0 + timedelta(seconds=i)).isoformat(), f"street{i}"])

    monkeypatch.setattr(sys, "argv", ["retime_csv.py", str(old_gpx), str(new_gpx), str(in_csv), str(out_csv)])
    retime_csv.main()

    with open(out_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert [r["street"] for r in rows] == ["street0", "street1", "street2"]
    assert datetime.fromisoformat(rows[0]["time"]) == T0 - timedelta(seconds=1)


def test_retime_csv_refuses_different_clips(tmp_path, monkeypatch):
    old_gpx, new_gpx = tmp_path / "old.gpx", tmp_path / "new.gpx"
    write_gpx(old_gpx, T0, 3, 52.0)
    write_gpx(new_gpx, T0, 3, 60.0)
    in_csv = tmp_path / "in.csv"
    in_csv.write_text("time,street\n", encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["retime_csv.py", str(old_gpx), str(new_gpx), str(in_csv), str(tmp_path / "o.csv")])
    with pytest.raises(SystemExit):
        retime_csv.main()


def test_video_source_with_audio():
    inputs, n, graph = video_source(audio=True).clip_inputs(110, 30)
    assert graph == "[0:v:0]null[src];[0:a:0]anull[srca]"

    inputs, n, graph = video_source(audio=True).clip_inputs(90, 30)
    assert graph == "[0:v:0]null[v0];[1:v:0]null[v1];[v0][0:a:0][v1][1:a:0]concat=n=2:v=1:a=1[src][srca]"
