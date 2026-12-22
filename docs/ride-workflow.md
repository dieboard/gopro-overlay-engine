# From GoPro clips to one YouTube video with an overlay

This is the complete workflow for a ride recorded as several GoPro clips (for example `ride0134.MP4`,
`ride0135.MP4`, `ride0137.MP4`): one 4K video with date/time, speed, street name and a moving map.

![Result](../examples/2026-12-ride-4k-overview.jpg)

At full size (4K) – time and speed top left, location bottom left, map top right:

![Details](../examples/2026-12-ride-4k-details.jpg)

## Overview

| Step | What | Command | Time (2h14m ride) |
|---|---|---|---|
| 1 | Extract GPS from every clip | `gopro-to-gpx.py` | a few minutes |
| 2 | Merge the GPS of the clips | `merge_gpx.py` | seconds |
| 3 | Look up street names (offline, Photon) | `run_process.bat` | ~10–30 min |
| 4 | Check that everything is in sync | `gopro-snapshot.py` | a few minutes |
| 5 | Render the full video | `gopro-render.py` | ~2 hours (≈ realtime) |
| 6 | Upload to YouTube + make the description | `list-unique-locations.py` | seconds |

The clips do **not** need to be joined first: step 5 plays them back-to-back itself.

## Requirements

- Python with this repository installed (see [windows.md](windows.md))
- `ffmpeg` and `ffprobe` on the path
- Docker Desktop, for the offline street names (step 3)
- An NVIDIA graphics card for the fast `youtube-4k` profile (it also works without one, see [Options](#options))
- Font: Roboto is usually not installed on Windows, use `--font arial.ttf`

All examples assume you are in the folder with the clips, for example
`C:\GoPro\100GOPRO-Rondom-Lelystad`, and that `REPO` points to this repository.

## Step 1 – GPS from every clip

```shell
py REPO/bin/gopro-to-gpx.py --video-aligned ride0134.MP4 ride0134.gpx
py REPO/bin/gopro-to-gpx.py --video-aligned ride0135.MP4 ride0135.gpx
py REPO/bin/gopro-to-gpx.py --video-aligned ride0137.MP4 ride0137.gpx
```

`--video-aligned` ties every GPS point to its moment in the video instead of to the camera's GPS clock, and leaves
out points without GPS lock. Always use it for clips you are going to merge: at the start of a recording the GPS
can take minutes to lock, with a clock that is not synced yet (seen: 2.5 minutes without lock and a clock 18 seconds
off for the whole clip). Without this option the overlay of that clip would run 18 seconds early.

## Step 2 – Merge

Give the GPX files in **the same order** as the videos:

```shell
py REPO/dockerGeoReverse/merge_gpx.py ride0134.gpx ride0135.gpx ride0137.gpx -o ride.gpx
```

`merge_gpx.py` reads the duration of the `.MP4` next to each GPX and places every clip at exactly the moment
its video starts. (Older versions left a 1 second gap per clip, so the overlay fell further behind after every
clip boundary.) The pauses between clips are dropped: the video is one continuous ride, but the clock in the
overlay still shows the real time of day, jumping at every clip boundary (each clip is a track in `ride.gpx`
that records how far it was moved).

GPX files in another folder than the videos: add `--video-dir FOLDER`.

## Step 3 – Street names (Photon, offline)

1. Set the folder and files in `dockerGeoReverse/.env`:

   ```ini
   VIDEO_DIR=C:\GoPro\100GOPRO-Rondom-Lelystad
   VIDEO_FILE=ride.gpx
   OUTPUT_FILE=ride.csv
   ```

2. Run `dockerGeoReverse/run_process.bat` (or `run_process.ps1`). It starts Photon, waits until it is ready,
   looks up street, district, locality, city and state for every GPS point, and writes `ride.csv`.
   The first time, Photon has to import the map of the Netherlands, which takes a long time.

More about the Photon container: [dockerGeoReverse/README.md](../dockerGeoReverse/README.md).

Already have a `ride.csv` from an older merged GPX? Then Photon does not need to run again. Take the street names
over by position (works whatever changed in the GPX, as long as it comes from the same clips):

```shell
py REPO/dockerGeoReverse/relocate_csv.py ride.gpx ride_old.csv ride.csv
```

## Step 4 – Snapshot: is everything right?

Renders only a few short pieces, so within minutes you can see whether speed, map and street name line up
with the picture (and the sound):

```shell
py REPO/bin/gopro-snapshot.py --use-gpx-only --gpx ride.gpx --csv ride.csv --overlay-size 3840x2160 --units-speed kph --units-distance km --font arial.ttf --at 5,35,60,85,55:03 --length 15 snapshots --videos ride0134.MP4 ride0135.MP4 ride0137.MP4
```

Then open `snapshots/index.html`: for every moment the video frame, the overlay and the combination, with the
data underneath. Also put a snapshot just after each clip boundary (here `55:03`): that is where things go wrong first.

## Step 5 – The full video

```shell
py REPO/bin/gopro-render.py --use-gpx-only --gpx ride.gpx --csv ride.csv --overlay-size 3840x2160 --units-speed kph --units-distance km --font arial.ttf --profile youtube-4k --low-priority ride-overlay.mp4 --videos ride0134.MP4 ride0135.MP4 ride0137.MP4
```

Result: `ride-overlay.mp4`, 4K60, H.264 ~60 Mbit/s, with the sound of the clips (about 60 GB for 2h14m).
While rendering, the pieces are kept in `ride-overlay.mp4.chunks\`; at the end they are joined without
quality loss and removed. Make sure you have about 2× the final size in free disk space.

### A clip that is too dark

Recorded at night with a daylight setting (fixed low ISO)? Brighten only that clip while rendering:

```shell
... --clip-filter ride0168.MP4 night
```

`night` lifts the shadows strongly and keeps the highlights. Any ffmpeg video filter works too, e.g.
`--clip-filter ride0168.MP4 "eq=gamma=1.5"`. Use the same option with `gopro-snapshot.py` to check it first.
The brightened clip renders slower (about 0.6x realtime at 4K60 instead of 1x).

### Pause, slow down, stop

In the window where it runs:

| Key | Effect |
|---|---|
| `p` or space | pause / resume |
| `-` and `+` | slower / faster (max, 8x, 4x, 2x, 1x, 0.5x, 0.25x realtime) |
| `q` | stop (resume later) |

Or – also when it runs in the background – write a word into `ride-overlay.mp4.chunks\control.txt`:

```powershell
Set-Content ride-overlay.mp4.chunks\control.txt "pause"
```

`pause`, `resume`, `speed 0.5`, `speed max` or `stop`. Gaming while it renders? Set it to `pause`.

Stopped, crashed or PC restarted? **Run the same command again**: finished pieces are checked and skipped.
Different settings (layout, profile, data) are refused, so you never get a mixed video; `--restart` starts over.

## Step 6 – YouTube

Upload `ride-overlay.mp4` as it is. The `youtube-4k` profile follows
[YouTube's recommended upload settings](https://support.google.com/youtube/answer/1722171) for 2160p 60fps.
YouTube makes the 4K version available only a few hours after the upload; lower resolutions appear first.

### Description: places, neighbourhoods, streets and chapters

```shell
py REPO/list-unique-locations.py ride.csv --chapters -o description.txt
```

`description.txt` contains, ready to paste:

- **chapters**: a timestamp for every neighbourhood where you stay at least 30 seconds (`--min-chapter 60` for
  fewer chapters). YouTube turns these into chapters in the progress bar automatically.
- all **cities, districts, neighbourhoods and streets**, in the order of the ride (`--sort` for alphabetical)

A YouTube description can be at most 5000 characters. Too long? Leave out the streets with `--no-streets`.

```text
Chapters:
0:00 Regenboogbuurt, Almere
1:59 Eilandenbuurt, Almere
...
40:26 Flevopoort 3, Lelystad
...

Streets:
- Prismastraat
- ...
```

## Options

### Profile (`--profile`)

| Profile | When | Speed 4K60 (RTX 4080) |
|---|---|---|
| `youtube-4k` | **Recommended.** Uploading to YouTube; needs NVIDIA. H.264 High, 60 Mbit/s (max 68) | ~1x realtime |
| `nnvgpu` | Fast, NVIDIA, but only 25 Mbit/s: visibly softer (grass, leaves) | ~1x realtime |
| (none) | No NVIDIA card; runs on the processor | much slower |

Your own profiles go in `~/.gopro-graphics/ffmpeg-profiles.json`, see [bin/README.md](bin/README.md).
Video at 24–30 fps? YouTube then recommends 35–45 Mbit/s: copy `youtube-4k` and lower `-b:v`/`-maxrate:v`.

### Other choices

| Option | Value here | Meaning |
|---|---|---|
| `--overlay-size` | `3840x2160` | Video resolution; also picks the layout `default-3840x2160` automatically |
| `--units-speed` / `--units-distance` | `kph` / `km` | Units |
| `--font` | `arial.ttf` | Font |
| `--low-priority` | | Keeps the PC usable while rendering |
| `--speed 2` | | Start with a speed limit (x realtime) |
| `--chunk-minutes` | `10` | Length of a piece; stopping loses at most one piece |
| `--range 1:00:00 1:10:00` | | Render only this part |
| `--layout-xml my.xml` with `--layout xml` | | Your own layout |
| `--map-style` | `osm` | Map style, see [maps](maps/README.md) |
| `--privacy lat,lon,km` | | Hide the map around, for example, your home |

### Changing the layout

The 4K layout is in `gopro_overlay/layouts/default-3840x2160.xml`. What it contains now:

- top left: date/time and speed, white and semi-transparent, no outline
- bottom left: district (only when known), street, locality, city, state; the labels slightly lighter than the values
- top right: map without outline, with soft edges that blend into the picture
- disabled (kept as comments in the file, can be switched back on): altitude/slope with chart,
  temperature, cadence, heart rate, GPS info and the whole route (journey map / cairo)

After a change: first a snapshot (step 4), then the full render.

## Still open

- **Whole-route map**: disabled, still needs to be redesigned.
- **District** is often empty: OpenStreetMap has no districts for Lelystad. It is hidden then.
- **1080p layout**: the location block runs off the bottom of the frame.
- **`gopro-dashboard.py` with `nnvgpu` at 4K** gives a green band at the bottom (3840x2176); `gopro-render.py`
  does not have this problem.
- **Docker image `gopro-dev-final`** (needed for step 3) – how to build it is not described yet.
- **Image tests**: part of the tests in `tests/layout` and `tests/widgets` fail (Pillow version differences),
  and they open a window for every failure. Don't run them during a render: hundreds of windows fill the
  video memory and make the GPU render crash.
- **Steps 1–3 in one go**: still three separate actions; could become one script.
