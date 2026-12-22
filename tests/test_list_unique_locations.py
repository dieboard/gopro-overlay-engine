import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("list_unique_locations", ROOT / "list-unique-locations.py")
lul = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lul)

T0 = datetime(2025, 8, 25, 12, 0, tzinfo=timezone.utc)


def rows(*spans):
    """ spans: (seconds, street, locality, city), one row per second """
    out, t = [], 0
    for seconds, street, locality, city in spans:
        for _ in range(seconds):
            out.append({"time": (T0 + timedelta(seconds=t)).isoformat(), "street": street,
                        "locality": locality, "city": city, "district": ""})
            t += 1
    return out


RIDE = rows((100, "Prismastraat", "Regenboogbuurt", "Almere"),
            (5, "Grensweg", "", "Lelystad"),
            (200, "Artemisweg", "Flevopoort 3", "Lelystad"),
            (100, "Prismastraat", "Regenboogbuurt", "Almere"))


def test_unique_in_ride_order_without_empty_values():
    found = lul.get_unique_locations(RIDE)
    assert found["street"] == ["Prismastraat", "Grensweg", "Artemisweg"]
    assert found["locality"] == ["Regenboogbuurt", "Flevopoort 3"]
    assert found["district"] == []


def test_alphabetical():
    assert lul.get_unique_locations(RIDE, alphabetical=True)["city"] == ["Almere", "Lelystad"]


def test_chapters_skip_short_stays_and_start_at_zero():
    assert lul.chapters(RIDE, min_seconds=30) == [
        ("0:00", "Regenboogbuurt, Almere"),
        ("1:45", "Flevopoort 3, Lelystad"),
        ("5:05", "Regenboogbuurt, Almere"),
    ]


def test_hms():
    assert lul.hms(59) == "0:59"
    assert lul.hms(3725) == "1:02:05"
