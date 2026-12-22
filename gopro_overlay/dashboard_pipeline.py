"""
Shared loading / processing steps for gopro-dashboard.py and gopro-snapshot.py

Keeping these in one place guarantees that a snapshot render uses exactly the same
data pipeline (GoPro/GPX/CSV loading, merging, smoothing, speed calculation) as a full render.
"""
import dataclasses
import datetime
from pathlib import Path
from typing import Optional

from gopro_overlay import timeseries_process, gpmd_filters
from gopro_overlay.assertion import assert_file_exists
from gopro_overlay.counter import ReasonCounter
from gopro_overlay.date_overlap import DateRange
from gopro_overlay.dimensions import dimension_from, Dimension
from gopro_overlay.ffmpeg_gopro import FFMPEGGoPro
from gopro_overlay.framemeta import FrameMeta
from gopro_overlay.framemeta_csv import merge_csv_with_gopro
from gopro_overlay.framemeta_gpx import merge_gpx_with_gopro, timeseries_to_framemeta
from gopro_overlay.gpx import video_start as gpx_video_start
from gopro_overlay.gpmf import GPS_FIXED_VALUES, GPSFix
from gopro_overlay.layout import speed_awareness_layout
from gopro_overlay.layout_xml import layout_from_xml, load_xml_layout, Converters
from gopro_overlay.loading import load_external, GoproLoader
from gopro_overlay.log import log, fatal
from gopro_overlay.point import Point
from gopro_overlay.privacy import PrivacyZone, NoPrivacyZone
from gopro_overlay.timeunits import Timeunit
from gopro_overlay.units import units


def fmtdt(dt: datetime.datetime):
    return dt.replace(microsecond=0).isoformat()


def accepter_from_args(include, exclude):
    if include and exclude:
        raise ValueError("Can't use both include and exclude at the same time")

    if include:
        return lambda n: n in include
    if exclude:
        return lambda n: n not in exclude

    return lambda n: True


def create_desired_layout(dimensions, layout, layout_xml: Path, include, exclude, renderer, timeseries, font,
                          privacy_zone, profiler, converters: Converters):
    accepter = accepter_from_args(include, exclude)

    if layout_xml:
        layout = "xml"

    if layout == "default":
        resource_name = Path(f"default-{dimensions.x}x{dimensions.y}")
        try:
            return layout_from_xml(
                load_xml_layout(resource_name), renderer, timeseries, font, privacy_zone, include=accepter,
                decorator=profiler, converters=converters
            )
        except FileNotFoundError:
            raise IOError(f"Unable to locate bundled layout resource: {resource_name}. "
                          f"You may need to create a custom layout for this frame size") from None

    elif layout == "speed-awareness":
        return speed_awareness_layout(renderer, font=font)
    elif layout == "xml":
        return layout_from_xml(
            load_xml_layout(layout_xml), renderer, timeseries, font, privacy_zone, include=accepter,
            decorator=profiler, converters=converters
        )
    else:
        raise ValueError(f"Unsupported layout {layout}")


@dataclasses.dataclass
class LoadedTimeseries:
    frame_meta: FrameMeta
    dimensions: Dimension
    video_duration: Timeunit
    packets_per_second: int
    inputpath: Optional[Path]
    generate: str


def load_timeseries(args, ffmpeg_gopro: FFMPEGGoPro) -> LoadedTimeseries:
    """
    Load GoPro metadata and/or GPX/FIT, merge external GPX and the location CSV.
    """
    inputpath: Optional[Path] = None
    generate = args.generate

    if args.use_gpx_only:

        start_date: Optional[datetime.datetime] = None
        end_date: Optional[datetime.datetime] = None
        duration: Optional[Timeunit] = None
        dimensions = None

        if args.input:
            inputpath = assert_file_exists(args.input)

            recording = ffmpeg_gopro.find_recording(inputpath)
            dimensions = recording.video.dimension

            duration = recording.video.duration

            fns = {
                "file-created": lambda f: f.ctime,
                "file-modified": lambda f: f.mtime,
                "file-accessed": lambda f: f.atime
            }

            if args.video_time_start:
                start_date = fns[args.video_time_start](recording.file)
                end_date = start_date + duration.timedelta()

            if args.video_time_end:
                start_date = fns[args.video_time_end](recording.file) - duration.timedelta()
                end_date = start_date + duration.timedelta()

        else:
            generate = "overlay"

        external_file: Path = assert_file_exists(args.gpx)
        fit_or_gpx_timeseries = load_external(external_file, units)

        log(f"GPX/FIT file:     {fmtdt(fit_or_gpx_timeseries.min)} -> {fmtdt(fit_or_gpx_timeseries.max)}")

        if start_date is None:
            # merge_gpx.py records when the video starts: the first point can be later (no GPS lock yet)
            recorded_start = gpx_video_start(external_file)
            if recorded_start is not None:
                start_date = recorded_start
                end_date = start_date + duration.timedelta() if duration is not None else fit_or_gpx_timeseries.max
                log(f"Video start from GPX: {fmtdt(start_date)} "
                    f"(first point {(fit_or_gpx_timeseries.min - start_date).total_seconds():.1f}s later)")

        # Give a bit of information here about what is going on
        if start_date is not None:
            log(f"Video File Dates: {fmtdt(start_date)} -> {fmtdt(end_date)}")

            overlap = DateRange(start=start_date, end=end_date).overlap_seconds(
                DateRange(start=fit_or_gpx_timeseries.min, end=fit_or_gpx_timeseries.max)
            )

            if overlap == 0:
                fatal(
                    "Video file and GPX/FIT file don't overlap in time -  See "
                    "https://github.com/time4tea/gopro-dashboard-overlay/tree/main/docs/bin#create-a-movie"
                    "-from-gpx-and-video-not-created-with-gopro"
                )

        frame_meta = timeseries_to_framemeta(
            fit_or_gpx_timeseries,
            units,
            start_date=start_date,
            duration=duration
        )
        video_duration = frame_meta.duration()
        packets_per_second = 10
    else:
        inputpath = assert_file_exists(args.input)

        counter = ReasonCounter()

        loader = GoproLoader(
            ffmpeg_gopro=ffmpeg_gopro,
            units=units,
            flags=args.load,
            gps_lock_filter=gpmd_filters.standard(
                dop_max=args.gps_dop_max,
                speed_max=units.Quantity(args.gps_speed_max, args.gps_speed_max_units),
                bbox=args.gps_bbox_lon_lat,
                report=counter.because
            )
        )

        gopro = loader.load(inputpath)

        gpmd_filters.poor_report(counter)

        frame_meta = gopro.framemeta

        dimensions = gopro.recording.video.dimension
        video_duration = gopro.recording.video.duration
        packets_per_second = frame_meta.packets_per_second()

        if len(frame_meta) == 0:
            log("No GPS Information found in the Video - Was GPS Recording enabled?")
            log("If you have a GPX File, See https://github.com/time4tea/gopro-dashboard-overlay/tree/main"
                "/docs/bin#create-a-movie-from-gpx-and-video-not-created-with-gopro")
            exit(1)

        if args.gpx:
            external_file: Path = args.gpx
            fit_or_gpx_timeseries = load_external(external_file, units)
            log(f"GPX/FIT file:     {fmtdt(fit_or_gpx_timeseries.min)} -> {fmtdt(fit_or_gpx_timeseries.max)}")
            overlap = DateRange(start=frame_meta.date_at(frame_meta.min),
                                end=frame_meta.date_at(frame_meta.max)).overlap_seconds(
                DateRange(start=fit_or_gpx_timeseries.min, end=fit_or_gpx_timeseries.max)
            )

            if overlap == 0:
                fatal(
                    "Video file and GPX/FIT file don't overlap in time -  See "
                    "https://github.com/time4tea/gopro-dashboard-overlay/tree/main/docs/bin#create-a-movie"
                    "-from-gpx-and-video-not-created-with-gopro")

            log(f"GPX/FIT Timeseries has {len(fit_or_gpx_timeseries)} data points.. merging...")
            merge_gpx_with_gopro(fit_or_gpx_timeseries, frame_meta, mode=args.gpx_merge)

    if args.overlay_size:
        dimensions = dimension_from(args.overlay_size)

    if args.csv:
        csv_timeseries = load_external(args.csv, units)
        merge_csv_with_gopro(csv_timeseries, frame_meta)

    if len(frame_meta) < 1:
        fatal(f"Unable to load GoPro metadata from {inputpath}. Use --debug-metadata to see more information")

    return LoadedTimeseries(
        frame_meta=frame_meta,
        dimensions=dimensions,
        video_duration=video_duration,
        packets_per_second=packets_per_second,
        inputpath=inputpath,
        generate=generate,
    )


def process_timeseries(frame_meta: FrameMeta, packets_per_second: int):
    """
    Smoothing + derived values (speed, odo, accel, gradient) - the same for every render.
    """
    locked_2d = lambda e: e.gpsfix in GPS_FIXED_VALUES
    locked_3d = lambda e: e.gpsfix == GPSFix.LOCK_3D.value

    frame_meta.process(timeseries_process.process_ses("point", lambda i: i.point, alpha=0.45),
                       filter_fn=locked_2d)
    frame_meta.process_deltas(timeseries_process.calculate_speeds(), skip=packets_per_second * 3,
                              filter_fn=locked_2d)
    frame_meta.process(timeseries_process.calculate_odo(), filter_fn=locked_2d)
    frame_meta.process_accel(timeseries_process.calculate_accel(), skip=18 * 3)
    frame_meta.process_deltas(timeseries_process.calculate_gradient(), skip=packets_per_second * 3,
                              filter_fn=locked_3d)  # hack
    frame_meta.process(timeseries_process.process_kalman("speed", lambda e: e.speed))
    frame_meta.process(timeseries_process.filter_locked())


def privacy_zone_from_args(args):
    # privacy zone applies everywhere, not just at start, so might not always be suitable...
    if args.privacy:
        lat, lon, km = args.privacy.split(",")
        return PrivacyZone(
            Point(float(lat), float(lon)),
            units.Quantity(float(km), units.km)
        )
    return NoPrivacyZone()


def unit_converters_from_args(args) -> Converters:
    return Converters(
        speed_unit=args.units_speed,
        distance_unit=args.units_distance,
        altitude_unit=args.units_altitude,
        temperature_unit=args.units_temperature,
    )
