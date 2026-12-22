import datetime
from datetime import timedelta
from enum import Enum

import gpxpy

from gopro_overlay.entry import Entry
from gopro_overlay.framemeta import FrameMeta
from gopro_overlay.timeseries import Timeseries
from gopro_overlay.timeunits import Timeunit, timeunits


def framemeta_to_gpx(fm: FrameMeta, step: timedelta = timedelta(seconds=0), filter_fn=lambda e: True):
    gpx = gpxpy.gpx.GPX()

    gpx_track = gpxpy.gpx.GPXTrack()
    gpx.tracks.append(gpx_track)

    gpx_segment = gpxpy.gpx.GPXTrackSegment()
    gpx_track.segments.append(gpx_segment)

    for entry in filter(filter_fn, fm.items(step=step)):
        entry_dt = entry.dt

        gpx_segment.points.append(
            gpxpy.gpx.GPXTrackPoint(
                time=entry_dt,
                latitude=entry.point.lat,
                longitude=entry.point.lon,
                elevation=entry.alt.to("m").magnitude)
        )

    return gpx


VIDEO_ALIGNED = "video-aligned"


def framemeta_to_video_aligned_gpx(fm: FrameMeta, locked=lambda e: True):
    """
    GPX whose point times follow the video, not the camera's GPS clock.

    Every point gets  time = video start + its position in the video.  The video start is taken from the
    locked points (median of GPS time - video time), so a GPS clock that is not synced yet at the start of a
    recording (seen: 2.5 minutes without lock, clock 18s off) does not shift the whole clip.
    Points without a lock are left out: their position is usually stale.

    The GPX's metadata time holds the video start and its description is VIDEO_ALIGNED, so merge_gpx.py
    can place the clip exactly even when its first point is minutes into the video.

    -> (gpx, video start datetime, number of points left out)
    """
    fm.check_modified()
    kept = [(t, fm.frames[t]) for t in fm.framelist if locked(fm.frames[t])]
    if not kept:
        raise ValueError("No GPS lock in this video - cannot align GPS to the video")

    offsets = sorted((e.dt - timedelta(microseconds=t.us)) for t, e in kept)
    video_start = offsets[len(offsets) // 2]

    gpx = gpxpy.gpx.GPX()
    gpx.time = video_start
    gpx.description = VIDEO_ALIGNED
    track = gpxpy.gpx.GPXTrack()
    gpx.tracks.append(track)
    segment = gpxpy.gpx.GPXTrackSegment()
    track.segments.append(segment)
    for t, entry in kept:
        segment.points.append(gpxpy.gpx.GPXTrackPoint(
            time=video_start + timedelta(microseconds=t.us),
            latitude=entry.point.lat,
            longitude=entry.point.lon,
            elevation=entry.alt.to("m").magnitude if entry.alt is not None else None))
    return gpx, video_start, len(fm.framelist) - len(kept)


class MergeMode(Enum):
    EXTEND = 0
    OVERWRITE = 1


def merge_gpx_with_gopro(gpx_timeseries: Timeseries, gopro_framemeta: FrameMeta, mode: MergeMode = MergeMode.OVERWRITE):
    # pretty hacky merge
    # assume that the GPS timestamps in gopro are basically correct.
    # overwrite the location with the interpolated location from GPX
    # copy over any other attributes that are there
    # if no entry for that time exists in the GPX file, just ignore.

    if gpx_timeseries.min > gopro_framemeta.get(gopro_framemeta.max).dt:
        raise ValueError("GPX file seems to start after the end of the video")

    if gpx_timeseries.max < gopro_framemeta.get(gopro_framemeta.min).dt:
        raise ValueError("GPX file seems to finish before the start of the video")

    def processor(gopro_entry: Entry):
        try:
            gpx_entry = gpx_timeseries.get(gopro_entry.dt)

            updates = {
                "speed": None,
                "dop": None,
            }

            gpx_items = gpx_entry.items

            if mode == MergeMode.EXTEND:
                for k in gopro_entry.items.keys():
                    gpx_items.pop(k, None)

            elif mode == MergeMode.OVERWRITE:
                pass

            updates.update(gpx_items)

            return updates
        except ValueError:
            pass

    gopro_framemeta.process(processor)


def timeseries_to_framemeta(gpx_timeseries: Timeseries, units, start_date: datetime.datetime = None,
                            duration: Timeunit = None) -> FrameMeta:
    fake_frame_meta = FrameMeta()

    if start_date is None:
        start_date = gpx_timeseries.min

    if duration is None:
        end_date = gpx_timeseries.max
    else:
        end_date = start_date + duration.timedelta()

    stepper = gpx_timeseries.stepper(step=timeunits(seconds=0.1))

    for pts in stepper.steps():

        entry = gpx_timeseries.get(pts)

        point_datetime = entry.dt

        if point_datetime < start_date:
            continue
        if point_datetime > end_date:
            break

        offset = Timeunit.from_timedelta(point_datetime - start_date)

        fake_frame_meta.add(
            offset,
            Entry(
                dt=point_datetime,
                timestamp=units.Quantity(offset.millis(), units.number),
                **{'dop': units.Quantity(10, units.number), **entry.items}
            )
        )

    return fake_frame_meta
