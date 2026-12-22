# Street names for a ride (Photon, offline)

Adds street, district, locality, city and state to every point of a GPX file, using a local
[Photon](https://photon.komoot.io/) reverse geocoder (OpenStreetMap data). The result is the CSV that
`--csv` of `gopro-dashboard.py` / `gopro-render.py` / `gopro-snapshot.py` reads.

This is step 3 of the [ride workflow](../docs/ride-workflow.md).

## What is in this folder

| File | Purpose |
|---|---|
| `docker-compose.yml` | Two services: `photon` (the geocoder, Netherlands) and `gopro-script` (runs `bin/gopro-to-csv.py`) |
| `Dockerfile` | Image for `gopro-script`: Python + this repository, nothing else |
| `.env.example` | Template for `.env`: which folder and files to use |
| `run_process.bat` / `run_process.ps1` | Start Photon, wait until it is ready, make the CSV, stop again |
| `merge_gpx.py` | Merge the GPX files of several clips (step 2) |
| `retime_csv.py` | Move an existing CSV onto a re-merged GPX, without running Photon again |
| `analyze_durations.py`, `inspect_gpx.py` | Checks: compare GPX/CSV duration with the video, summarise GPX files |

## Requirements

- [Docker Desktop](https://docs.docker.com/get-docker/), running
- Several GB free disk space for the Photon index of the Netherlands

## Making the CSV

1. Copy `.env.example` to `.env` and fill in your ride:

   ```ini
   VIDEO_DIR=C:\GoPro\100GOPRO-Rondom-Lelystad
   VIDEO_FILE=ride.gpx
   OUTPUT_FILE=ride.csv
   ```

   `VIDEO_FILE` is the merged GPX from `merge_gpx.py`. `.env` is not committed, so it can differ per ride.

2. Run `run_process.bat` (double-click, or from a terminal in this folder; `run_process.ps1` does the same).

It starts Photon and waits until it is healthy, builds the `gopro-script` image if needed (also after code
changes), writes `ride.csv` next to the GPX, and stops the containers again.

**The first run takes long:** Photon downloads and unpacks the index for the Netherlands (`REGION=netherlands`)
into the Docker volume `photon_data`. Later runs reuse it and start much faster.

The CSV looks like this (district and locality are empty where OpenStreetMap has none):

```text
time,lat,lon,street,city,state,district,locality
2025-08-25T12:42:18.199000+00:00,52.3919576,5.2977545,Prismastraat,Almere,Flevoland,Almere Buiten,Regenboogbuurt
```

## Without the script

Start only Photon, and run `gopro-to-csv.py` with your local Python:

```shell
docker compose up -d photon
py ../bin/gopro-to-csv.py --gpx --reverse-geocode --street-state-only ride.gpx ride.csv
docker compose stop
```

Test that Photon answers (Amsterdam):

```shell
curl "http://localhost:2322/reverse?lon=4.89&lat=52.37"
```

Logs: `docker logs -f photon_geocoder`, or Docker Desktop → Containers.

## Merging clips (GPX + location CSV)

Convert every clip to GPX, merge them in video order, then make the CSV of the merged GPX as above:

```sh
py ../bin/gopro-to-gpx.py ride0134.MP4 ride0134.gpx      # per clip
py merge_gpx.py ride0134.gpx ride0135.gpx ride0137.gpx -o ride.gpx
```

`merge_gpx.py` places every clip at the exact moment its video starts in the joined video, using the
duration of the `.MP4` next to each GPX (needs `ffprobe`). Older versions added a 1s gap per clip, which made
the overlay run ~1s late per clip boundary.

Already have a CSV from an older merged GPX? Re-time it instead of running Photon again:

```sh
py retime_csv.py ride_old.gpx ride.gpx ride_old.csv ride.csv
```

Check the sync with `gopro-snapshot.py` (see [docs/bin](../docs/bin/README.md)) before rendering the full overlay.
