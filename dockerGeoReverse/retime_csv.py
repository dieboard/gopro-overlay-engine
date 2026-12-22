"""
Re-time a location CSV after re-merging the GPX, so Photon doesn't have to run again.

The CSV made by gopro-to-csv.py from a merged GPX uses the timestamps of that merged GPX.
When the GPX is merged again with different clip offsets (see merge_gpx.py), the points are the
same but their timestamps move. This maps every CSV row to the same point in the new GPX:

    old merged GPX point i  (time == CSV row time)  ->  new merged GPX point i  (new time)

Both GPX files must be merged from the same clip GPX files in the same order.

    python retime_csv.py ride_old.gpx ride.gpx ride_old.csv ride.csv
"""
import argparse
import csv
from datetime import datetime

import gpxpy


def points(path):
    with open(path, encoding="utf-8") as f:
        gpx = gpxpy.parse(f)
    return [p for t in gpx.tracks for s in t.segments for p in s.points]


def main():
    parser = argparse.ArgumentParser(description="Move CSV timestamps from an old merged GPX to a new merged GPX")
    parser.add_argument("old_gpx", help="Merged GPX the CSV was made from")
    parser.add_argument("new_gpx", help="Newly merged GPX (same clips, same order)")
    parser.add_argument("in_csv", help="CSV made from old_gpx")
    parser.add_argument("out_csv", help="Output CSV with the timestamps of new_gpx")
    args = parser.parse_args()

    old = points(args.old_gpx)
    new = points(args.new_gpx)
    if len(old) != len(new):
        raise SystemExit(f"GPX files have a different number of points ({len(old)} vs {len(new)}) - "
                         f"were they merged from the same clips?")

    mapping = {}
    for i, (o, n) in enumerate(zip(old, new)):
        if abs(o.latitude - n.latitude) > 1e-7 or abs(o.longitude - n.longitude) > 1e-7:
            raise SystemExit(f"Point {i} differs in position between the GPX files - not the same clips/order")
        mapping[o.time] = n.time

    with open(args.in_csv, newline="", encoding="utf-8") as fin, \
            open(args.out_csv, "w", newline="", encoding="utf-8") as fout:
        reader = csv.DictReader(fin)
        writer = csv.DictWriter(fout, fieldnames=reader.fieldnames)
        writer.writeheader()
        moved = missing = 0
        for row in reader:
            t = datetime.fromisoformat(row["time"])
            if t in mapping:
                row["time"] = mapping[t].isoformat()
                moved += 1
            else:
                missing += 1
                continue
            writer.writerow(row)

    print(f"Re-timed {moved} rows, {missing} rows had no matching GPX point (dropped)")
    if missing:
        print("WARNING: some rows were dropped - check that the CSV really was made from old_gpx")


if __name__ == "__main__":
    main()
