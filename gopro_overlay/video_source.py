"""
Video inputs for gopro-snapshot.py / gopro-render.py: one video, or several clips played back-to-back.
"""
import json
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from gopro_overlay.dimensions import Dimension
from gopro_overlay.ffmpeg import FFMPEG
from gopro_overlay.log import log


def hms(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:d}:{(whole % 3600) // 60:02d}:{whole % 60:02d}.{int(round((seconds - whole) * 10)) % 10}"


def probe(ffmpeg: FFMPEG, video: Path) -> dict:
    out = subprocess.run(
        [str(ffmpeg.ffprobe()._path()), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "format=duration:stream=width,height,nb_frames,r_frame_rate", "-of", "json", str(video)],
        capture_output=True, text=True, check=True
    ).stdout
    info = json.loads(out)
    stream = info["streams"][0]
    fps = Fraction(stream.get("r_frame_rate", "0/1"))
    duration = float(info["format"]["duration"])
    frames = int(stream["nb_frames"]) if str(stream.get("nb_frames", "")).isdigit() else None
    if frames is None and fps:
        frames = int(round(duration * fps))
    return {
        "duration": duration,
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": fps,
        "frames": frames,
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


# Named filters for --clip-filter. "night": strong lift of the shadows, for a recording made at night
# with a daylight exposure (fixed low ISO). Highlights stay, so street lights don't blow out more than they were.
CLIP_FILTER_PRESETS = {
    "night": "curves=all='0/0 0.02/0.25 0.06/0.5 0.2/0.8 1/1'",
}


def parse_clip_filters(pairs) -> Dict[str, str]:
    """ [[clip, filter-or-preset], ...] -> {clip file name (lower case): ffmpeg filter} """
    filters = {}
    for clip, value in pairs or []:
        filters[Path(clip).name.lower()] = CLIP_FILTER_PRESETS.get(value, value)
    return filters


def clip_filter(filters: Dict[str, str], path: Path) -> Optional[str]:
    return (filters or {}).get(Path(path).name.lower())


class VideoSource:
    """
    One video, or several clips played back-to-back. Seeks directly inside the right clip
    (fast, frame accurate) instead of decoding everything from the start of the joined video.
    """

    def __init__(self, clips: List[Tuple[Path, float]], audio: bool = False, filters: Dict[str, str] = None):
        self.clips = clips
        self.audio = audio
        self.filters = filters or {}
        self.offsets = []
        total = 0.0
        for _, duration in clips:
            self.offsets.append(total)
            total += duration
        self.duration = total

    @staticmethod
    def from_videos(ffmpeg: FFMPEG, videos: List[Path], filters: Dict[str, str] = None) -> Tuple['VideoSource', Dimension]:
        infos = [probe(ffmpeg, v) for v in videos]
        for video, info, in zip(videos, infos):
            log(f"Clip {video.name}: {hms(info['duration'])} ({info['width']}x{info['height']})")
        source = VideoSource([(v, i["duration"]) for v, i in zip(videos, infos)],
                             audio=all(i["audio"] for i in infos), filters=filters)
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

    def frame_filter(self, t: float) -> Optional[str]:
        """ The --clip-filter of the clip at time t, if any """
        path, _ = self.locate(t)
        return clip_filter(self.filters, path)

    def clip_inputs(self, start: float, length: float) -> Tuple[List[str], int, str]:
        """ -> (ffmpeg input args, number of inputs, filter producing [src] and, with audio, [srca]) """
        segments = self.segments(start, length)
        args = []
        for path, local, duration in segments:
            args += ["-ss", f"{local:.3f}", "-t", f"{duration:.3f}", "-i", str(path)]
        n = len(segments)
        video = [clip_filter(self.filters, path) or "null" for path, _, _ in segments]
        if n == 1:
            graph = f"[0:v:0]{video[0]}[src]"
            if self.audio:
                graph += ";[0:a:0]anull[srca]"
            return args, 1, graph
        prep = "".join(f"[{i}:v:0]{video[i]}[v{i}];" for i in range(n))
        if self.audio:
            joined = "".join(f"[v{i}][{i}:a:0]" for i in range(n))
            return args, n, f"{prep}{joined}concat=n={n}:v=1:a=1[src][srca]"
        joined = "".join(f"[v{i}]" for i in range(n))
        return args, n, f"{prep}{joined}concat=n={n}:v=1:a=0[src]"
