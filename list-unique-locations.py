"""
List the places a ride passes through, from the location CSV (made by Photon, see docs/ride-workflow.md),
ready to paste into a YouTube description.

    py list-unique-locations.py ride.csv
    py list-unique-locations.py ride.csv --chapters          # also YouTube chapters (timestamps per area)
    py list-unique-locations.py ride.csv --sort -o beschrijving.txt
"""
import argparse
import csv
from datetime import datetime
from pathlib import Path

FIELDS = [("city", "Cities"), ("district", "Districts"), ("locality", "Localities"), ("street", "Streets")]


def read_rows(csv_file: Path):
    with open(csv_file, "r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def get_unique_locations(rows, alphabetical=False):
    """ -> {field: [values]} in order of first appearance (or alphabetical), empty values skipped """
    result = {}
    for field, _ in FIELDS:
        seen = {}
        for row in rows:
            value = (row.get(field) or "").strip()
            if value and value not in seen:
                seen[value] = len(seen)
        values = list(seen)
        result[field] = sorted(values, key=str.casefold) if alphabetical else values
    return result


def hms(seconds: float) -> str:
    seconds = int(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def area(row):
    locality = (row.get("locality") or "").strip()
    city = (row.get("city") or "").strip()
    if locality and city:
        return f"{locality}, {city}"
    return locality or city


def chapters(rows, min_seconds=30):
    """
    YouTube chapters: one per area (locality, city) the ride stays in for at least min_seconds.
    Video time = CSV time - first CSV time (the merged GPX has no gaps, so this matches the video).
    YouTube needs the first chapter at 0:00, at least 3 chapters, each at least 10 seconds.
    """
    if not rows:
        return []
    t0 = datetime.fromisoformat(rows[0]["time"])
    runs = []  # [label, start, end]
    for row in rows:
        label = area(row)
        t = (datetime.fromisoformat(row["time"]) - t0).total_seconds()
        if not label:
            if runs:
                runs[-1][2] = t
            continue
        if runs and runs[-1][0] == label:
            runs[-1][2] = t
        else:
            runs.append([label, t, t])

    kept = []
    for label, start, end in runs:
        if end - start < min_seconds:
            continue  # passing a boundary briefly: not a chapter
        if kept and kept[-1][0] == label:
            continue
        kept.append([label, start])
    if kept:
        kept[0][1] = 0.0
    return [(hms(start), label) for label, start in kept]


def main():
    parser = argparse.ArgumentParser(description="List unique places of a ride, for a YouTube description")
    parser.add_argument("csv", nargs="?", default="ride.csv", type=Path, help="Location CSV (default ride.csv)")
    parser.add_argument("--sort", action="store_true", help="Alphabetical instead of the order of the ride")
    parser.add_argument("--chapters", action="store_true", help="Also print YouTube chapters (timestamps per area)")
    parser.add_argument("--min-chapter", type=int, default=30, help="Shortest stay (seconds) that becomes a chapter")
    parser.add_argument("--no-streets", action="store_true", help="Leave out the streets")
    parser.add_argument("-o", "--output", type=Path, help="Write to this file instead of the screen")
    args = parser.parse_args()

    rows = read_rows(args.csv)
    locations = get_unique_locations(rows, alphabetical=args.sort)

    lines = []
    if args.chapters:
        found = chapters(rows, args.min_chapter)
        lines.append("Chapters:")
        lines.extend(f"{t} {label}" for t, label in found)
        if len(found) < 3:
            lines.append("(YouTube shows chapters only with 3 or more)")
        lines.append("")

    for field, title in FIELDS:
        if field == "street" and args.no_streets:
            continue
        values = locations[field]
        if not values:
            continue
        lines.append(f"{title}:")
        lines.extend(f"- {v}" for v in values)
        lines.append("")

    text = "\n".join(lines).rstrip() + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"Written to {args.output}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
