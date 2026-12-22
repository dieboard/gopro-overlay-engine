#!/usr/bin/env python3
import sys
from importlib import metadata
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from gopro_overlay.arguments import gopro_dashboard_arguments
from gopro_overlay.buffering import SingleBuffer, DoubleBuffer
from gopro_overlay.common import temp_file_name
from gopro_overlay.config import Config
from gopro_overlay.dashboard_pipeline import load_timeseries, process_timeseries, privacy_zone_from_args, \
    unit_converters_from_args, create_desired_layout
from gopro_overlay.execution import InProcessExecution
from gopro_overlay.ffmpeg import FFMPEG
from gopro_overlay.ffmpeg_gopro import FFMPEGGoPro
from gopro_overlay.ffmpeg_overlay import FFMPEGNull, FFMPEGOverlay, FFMPEGOverlayVideo
from gopro_overlay.ffmpeg_profile import load_ffmpeg_profile
from gopro_overlay.font import load_font
from gopro_overlay.geo import MapRenderer, api_key_finder, MapStyler
from gopro_overlay.layout import Overlay
from gopro_overlay.log import log, fatal
from gopro_overlay.progresstrack import ProgressBarProgress
from gopro_overlay.timeunits import timeunits
from gopro_overlay.timing import PoorTimer, Timers
from gopro_overlay.widgets.profile import WidgetProfiler


if __name__ == "__main__":

    args = gopro_dashboard_arguments()

    try:
        version = metadata.version("gopro_overlay")
    except PackageNotFoundError:
        version = "local"

    log(f"Starting gopro-dashboard version {version}")

    ffmpeg_exe = FFMPEG(location=args.ffmpeg_dir, print_cmds=args.show_ffmpeg)

    if not ffmpeg_exe.is_installed():
        log("Can't start ffmpeg - is it installed?")
        exit(1)
    if not ffmpeg_exe.libx264_is_installed():
        log("ffmpeg doesn't seem to handle libx264 files - it needs to be compiled with support for this, "
            "check your installation")
        exit(1)

    try:
        log(f"ffmpeg version is {ffmpeg_exe.version()}")
    except ValueError:
        log("ffmpeg version is unknown")

    log(f"Using Python version {sys.version}")
    if sys.version_info < (3, 10):
        log("*** Python version below 3.10 is not supported, please use supported version of Python")

    try:
        font = load_font(args.font)
    except OSError:
        fatal(f"Unable to load font '{args.font}' - use --font to choose a font that is installed.")

    ffmpeg_gopro = FFMPEGGoPro(ffmpeg_exe)

    config_dir = args.config_dir
    config_dir.mkdir(exist_ok=True)

    config_loader = Config(config_dir)

    cache_dir = args.cache_dir
    cache_dir.mkdir(exist_ok=True)

    timers = Timers(printing=args.print_timings)

    try:
        with timers.timer("program"):
            with timers.timer("loading timeseries"):
                loaded = load_timeseries(args, ffmpeg_gopro)

            frame_meta = loaded.frame_meta
            dimensions = loaded.dimensions
            video_duration = loaded.video_duration
            packets_per_second = loaded.packets_per_second
            inputpath = loaded.inputpath
            generate = loaded.generate

            log(f"Generating overlay at {dimensions}")
            log(f"Timeseries has {len(frame_meta)} data points")
            log("Processing....")

            with timers.timer("processing"):
                process_timeseries(frame_meta, packets_per_second)

            privacy_zone = privacy_zone_from_args(args)

            with MapRenderer(
                    cache_dir=cache_dir,
                    styler=MapStyler(
                        api_key_finder=api_key_finder(config_loader, args)
                    )
            ).open(args.map_style) as renderer:

                if args.profiler:
                    profiler = WidgetProfiler()
                else:
                    profiler = None

                if args.profile:
                    ffmpeg_options = load_ffmpeg_profile(config_loader, args.profile)
                else:
                    ffmpeg_options = None

                if args.show_ffmpeg:
                    redirect = None
                else:
                    redirect = temp_file_name(suffix=".txt")
                    log(f"FFMPEG Output is in {redirect}")

                execution = InProcessExecution(redirect=redirect)

                output: Path = args.output

                if generate == "none":
                    ffmpeg = FFMPEGNull()
                elif generate == "overlay":
                    output.unlink(missing_ok=True)
                    ffmpeg = FFMPEGOverlay(
                        ffmpeg=ffmpeg_exe,
                        output=output,
                        options=ffmpeg_options,
                        overlay_size=dimensions,
                        execution=execution,
                        creation_time=frame_meta.date_at(frame_meta.min)
                    )
                else:
                    output.unlink(missing_ok=True)
                    ffmpeg = FFMPEGOverlayVideo(
                        ffmpeg=ffmpeg_exe,
                        input=inputpath,
                        output=output,
                        options=ffmpeg_options,
                        overlay_size=dimensions,
                        execution=execution,
                        creation_time=frame_meta.date_at(frame_meta.min)
                    )

                draw_timer = PoorTimer("drawing frames")

                # Draw an overlay frame every 0.1 seconds of video
                timelapse_correction = frame_meta.duration() / video_duration
                log(f"Timelapse Factor = {timelapse_correction:.3f}")
                stepper = frame_meta.stepper(timeunits(seconds=0.1 * timelapse_correction))
                progress = ProgressBarProgress("Render")

                unit_converters = unit_converters_from_args(args)

                layout_creator = create_desired_layout(
                    layout=args.layout,
                    layout_xml=args.layout_xml,
                    dimensions=dimensions,
                    include=args.include,
                    exclude=args.exclude,
                    renderer=renderer,
                    timeseries=frame_meta,
                    font=font,
                    privacy_zone=privacy_zone,
                    profiler=profiler,
                    converters=unit_converters
                )

                overlay = Overlay(framemeta=frame_meta, create_widgets=layout_creator)

                try:
                    progress.start(len(stepper))
                    with ffmpeg.generate() as writer:

                        if args.double_buffer:
                            log("*** NOTE: Double Buffer mode is experimental. It is believed to work fine on Linux. "
                                "Please raise issues if you see it working or not-working. Thanks ***")
                            buffer = DoubleBuffer(dimensions, args.bg, writer)
                        else:
                            buffer = SingleBuffer(dimensions, args.bg, writer)

                        with buffer:
                            for index, dt in enumerate(stepper.steps()):
                                progress.update(index)
                                draw_timer.time(lambda: buffer.draw(lambda frame: overlay.draw(dt, frame)))

                    log("Finished drawing frames. waiting for ffmpeg to catch up")
                    progress.complete()

                finally:
                    for t in [draw_timer]:
                        log(t)

                    if profiler:
                        log("\n\n*** Widget Timings ***")
                        profiler.print()
                        log("***\n\n")

    except KeyboardInterrupt:
        log("User interrupted...")