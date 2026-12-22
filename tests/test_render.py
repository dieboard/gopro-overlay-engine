import importlib.util
from fractions import Fraction
from pathlib import Path

import pytest

from gopro_overlay.render_control import RenderControl, parse_command, describe_speed

ROOT = Path(__file__).parent.parent

spec = importlib.util.spec_from_file_location("gopro_render", ROOT / "bin" / "gopro-render.py")
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)

FPS = Fraction(60000, 1001)
FD = 1001 / 60000


def clips():
    return [
        render.Clip(path=Path("a.mp4"), offset=0.0, frames=600, fps=FPS),
        render.Clip(path=Path("b.mp4"), offset=600 * FD, frames=300, fps=FPS),
    ]


# --- chunk planning ------------------------------------------------------------

def test_chunks_cover_every_frame_and_never_cross_clips():
    chunks = render.plan_chunks(clips(), chunk_seconds=4)
    assert sum(c.frames for c in chunks) == 900
    assert [c.clip for c in chunks] == [0, 0, 0, 1, 1]
    assert [c.first_frame for c in chunks] == [0, 240, 480, 0, 240]
    assert [c.frames for c in chunks] == [240, 240, 120, 240, 60]
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.start == pytest.approx(prev.start + prev.duration)
    assert [c.index for c in chunks] == list(range(5))


def test_chunks_with_range_across_clip_boundary():
    chunks = render.plan_chunks(clips(), chunk_seconds=100, range_start=9.0, range_end=11.0)
    assert [(c.clip, c.first_frame) for c in chunks] == [(0, 540), (1, 0)]
    assert chunks[0].start == pytest.approx(540 * FD)
    assert chunks[0].start >= 9.0 - 1e-9
    end = chunks[-1].start + chunks[-1].duration
    assert end >= 11.0 - 1e-9 and end < 11.0 + FD


def test_overlay_window_aligns_to_10fps_grid():
    chunk = render.Chunk(index=0, clip=0, first_frame=0, frames=60, start=12.34, duration=1.0)
    j0, count, offset = render.overlay_window(chunk)
    assert j0 == 123
    assert count == 11  # 12.3 .. 13.4 covers 12.34 .. 13.34
    assert offset == pytest.approx(-0.04)


def test_signature_ignores_volatile_options_only():
    chunks = render.plan_chunks(clips(), chunk_seconds=4)
    base = render.signature(["--profile", "youtube-4k", "out.mp4"], chunks)
    assert render.signature(["--profile", "youtube-4k", "--speed", "2", "--low-priority", "out.mp4"], chunks) == base
    assert render.signature(["--profile", "nnvgpu", "out.mp4"], chunks) != base
    assert render.signature(["--profile", "youtube-4k", "out.mp4"], render.plan_chunks(clips(), 5)) != base


# --- live controls -------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("pause", ("pause", None)),
    ("  RUN\n", ("resume", None)),
    ("stop", ("stop", None)),
    ("speed 2", ("speed", 2.0)),
    ("speed 0.5x", ("speed", 0.5)),
    ("speed max", ("speed", None)),
    ("speed fast", None),
    ("speed -1", None),
    ("", None),
    ("hello", None),
])
def test_parse_command(text, expected):
    assert parse_command(text) == expected


class FakeKeys:
    def __init__(self, keys=""):
        self.keys = list(keys)

    def read(self):
        return self.keys.pop(0) if self.keys else None

    def close(self):
        pass


def test_keys_step_speed_and_toggle_pause(tmp_path):
    control = RenderControl(tmp_path / "control.txt", speed=None, keys=FakeKeys("--+p"))
    control.poll()
    assert describe_speed(control.speed) == "8x"  # max -> 8x -> 4x -> 8x
    assert control.paused


def test_control_file_applies_when_changed(tmp_path):
    f = tmp_path / "control.txt"
    now = [100.0]
    control = RenderControl(f, keys=FakeKeys(), clock=lambda: now[0])
    f.write_text("speed 1", encoding="utf-8")
    control.poll()
    assert control.speed == 1.0
    f.write_text("stop", encoding="utf-8")
    now[0] += 2
    control.poll()
    assert control.stopped


def test_speed_limit_throttles_frames(tmp_path):
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    control = RenderControl(tmp_path / "c.txt", speed=2.0, keys=FakeKeys(), clock=lambda: now[0], sleep=sleep)
    for _ in range(5):
        control.frame(0.1)
    assert now[0] == pytest.approx(0.2)  # 4 intervals of 0.05s
