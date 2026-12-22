"""
Make a location CSV for a (re-)merged GPX from an existing location CSV, matching on position.

Use this when the GPX was made again in a way that changes which points it has (for example
`gopro-to-gpx.py --video-aligned`, which leaves out points without GPS lock), so retime_csv.py can't
map point by point. GPS positions from the same camera data are identical, so the street, city, ...
of a point can be looked up by its exact lat/lon. Photon doesn't have to run again.

    python relocate_csv.py ride.gpx ride_old.csv ride.csv

Points whose position is not in the old CSV get the location of the previous point (and are counted).
"""
import argparse
import csv

import gpxpy

KEY_DIGITS = 7


def key(lat, lon):
    return round(float(lat), KEY_DIGITS), round(float(lon), KEY_DIGITS)


def main():
    parser = argparse.ArgumentParser(description="Location CSV for a merged GPX, taken from an existing CSV by position")
    parser.add_argument("gpx", help="The (new) merged GPX")
    parser.add_argument("in_csv", help="Existing location CSV (time,lat,lon,street,...)")
    parser.add_argument("out_csv", help="CSV to write, with the times of the GPX")
    args = parser.parse_args()

    with open(args.in_csv, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        by_position = {}
        for row in reader:
            by_position.setdefault(key(row["lat"], row["lon"]), row)

    with open(args.gpx, encoding="utf-8") as f:
        gpx = gpxpy.parse(f)
    points = [p for t in gpx.tracks for s in t.segments for p in s.points]

    location_fields = [f for f in fields if f not in ("time", "lat", "lon")]
    found = carried = missing = 0
    previous = None
    with open(args.out_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for p in points:
            row = by_position.get(key(p.latitude, p.longitude))
            if row is not None:
                found += 1
                previous = row
            elif previous is not None:
                carried += 1
                row = previous
            else:
                missing += 1
                continue
            out = {"time": p.time.isoformat(), "lat": p.latitude, "lon": p.longitude}
            out.update({k: row.get(k, "") for k in location_fields})
            writer.writerow(out)

    total = len(points)
    print(f"{total} points: {found} matched by position, {carried} took the previous location, "
          f"{missing} before the first match (left out)")
    if total and found / total < 0.95:
        print("WARNING: fewer than 95% matched - was the old CSV made from the same clips? Consider running Photon.")


if __name__ == "__main__":
    main()
