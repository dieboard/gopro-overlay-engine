"""
Live control of a long render: pause/resume, speed limit, stop.

Two ways to control it, both always active:

- keys in the terminal (when it is interactive):
    p = pause / resume     - = slower     + = faster     q = stop (resume later by running the same command)

- a text file (works in Docker / from another window): write one command into <work-dir>/control.txt
    pause | resume | stop | speed max | speed 2 | speed 0.5
  "speed N" means N x realtime (1 = as fast as the video plays). The file is read when it changes.
"""
import os
import sys
import time
from pathlib import Path
from typing import Optional

# speed levels for -/+ : None = no limit, otherwise x realtime
SPEED_LEVELS = [None, 8.0, 4.0, 2.0, 1.0, 0.5, 0.25]


def describe_speed(speed: Optional[float]) -> str:
    return "max" if speed is None else f"{speed:g}x"


def parse_command(text: str):
    """ -> (command, value) or None. command in pause/resume/stop/speed """
    words = text.strip().lower().split()
    if not words:
        return None
    cmd = words[0]
    if cmd in ("pause", "resume", "run", "stop"):
        return ("resume" if cmd == "run" else cmd), None
    if cmd == "speed" and len(words) > 1:
        if words[1] in ("max", "unlimited", "0"):
            return "speed", None
        try:
            value = float(words[1].rstrip("x"))
        except ValueError:
            return None
        return ("speed", value) if value > 0 else None
    return None


class KeyReader:
    """ Non-blocking single key reads; does nothing when stdin is not a terminal """

    def __init__(self):
        self.enabled = False
        self._restore = None
        try:
            if not sys.stdin or not sys.stdin.isatty():
                return
        except (ValueError, AttributeError):
            return
        if os.name == "nt":
            import msvcrt  # noqa
            self.enabled = True
        else:
            try:
                import termios
                import tty
                fd = sys.stdin.fileno()
                old = termios.tcgetattr(fd)
                tty.setcbreak(fd)
                self._restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)
                self.enabled = True
            except Exception:
                self.enabled = False

    def read(self) -> Optional[str]:
        if not self.enabled:
            return None
        if os.name == "nt":
            import msvcrt
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):  # function / arrow key prefix
                    msvcrt.getwch()
                    return None
                return ch
            return None
        import select
        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if ready:
            return sys.stdin.read(1)
        return None

    def close(self):
        if self._restore:
            self._restore()
            self._restore = None


class RenderControl:

    def __init__(self, control_file: Path, speed: Optional[float] = None, clock=time.monotonic, sleep=time.sleep,
                 keys: Optional[KeyReader] = None):
        self.control_file = control_file
        self.speed = speed
        self.paused = False
        self.stopped = False
        self.clock = clock
        self.sleep = sleep
        self.keys = keys if keys is not None else KeyReader()
        self._file_mtime = self._mtime()
        self._last_file_check = 0.0
        self._next_frame_at = None
        self.message = ""

    def _mtime(self):
        try:
            return self.control_file.stat().st_mtime
        except OSError:
            return None

    def apply(self, command, value=None):
        if command == "pause":
            self.paused = True
            self.message = "paused"
        elif command == "resume":
            self.paused = False
            self._next_frame_at = None
            self.message = "resumed"
        elif command == "toggle":
            self.apply("resume" if self.paused else "pause")
        elif command == "stop":
            self.stopped = True
            self.paused = False
            self.message = "stopping"
        elif command == "speed":
            self.speed = value
            self._next_frame_at = None
            self.message = f"speed {describe_speed(value)}"

    def _step_speed(self, direction):
        """ direction +1 = faster, -1 = slower """
        levels = SPEED_LEVELS
        if self.speed in levels:
            i = levels.index(self.speed)
        else:
            i = min(range(1, len(levels)), key=lambda k: abs(levels[k] - self.speed))
        i = max(0, min(len(levels) - 1, i - direction))
        self.apply("speed", levels[i])

    def poll(self):
        key = self.keys.read()
        while key:
            k = key.lower()
            if k == "p" or k == " ":
                self.apply("toggle")
            elif k in ("+", "="):
                self._step_speed(+1)
            elif k in ("-", "_"):
                self._step_speed(-1)
            elif k == "q":
                self.apply("stop")
            key = self.keys.read()

        now = self.clock()
        if now - self._last_file_check >= 1.0:
            self._last_file_check = now
            mtime = self._mtime()
            if mtime is not None and mtime != self._file_mtime:
                self._file_mtime = mtime
                try:
                    parsed = parse_command(self.control_file.read_text(encoding="utf-8"))
                except OSError:
                    parsed = None
                if parsed:
                    self.apply(*parsed)

    def frame(self, video_seconds_per_frame: float, on_wait=None):
        """
        Call once per rendered overlay frame. Blocks while paused, and sleeps to keep the
        render at or below the speed limit (x realtime).
        """
        self.poll()
        while self.paused and not self.stopped:
            if on_wait:
                on_wait()
            self.sleep(0.2)
            self.poll()
        if self.stopped or self.speed is None:
            self._next_frame_at = None
            return
        interval = video_seconds_per_frame / self.speed
        now = self.clock()
        if self._next_frame_at is None or self._next_frame_at < now - 1.0:
            self._next_frame_at = now
        wait = self._next_frame_at - now
        if wait > 0:
            self.sleep(wait)
        self._next_frame_at += interval

    def close(self):
        self.keys.close()


def lower_priority():
    """ Run this process (and the ffmpeg it starts) at below-normal priority, so the PC stays responsive """
    try:
        if os.name == "nt":
            import ctypes
            below_normal = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), below_normal)
        else:
            os.nice(10)
        return True
    except Exception:
        return False
