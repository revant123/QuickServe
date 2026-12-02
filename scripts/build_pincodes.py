"""Build migrations/data/india_pincodes.csv.gz from the All India Pincode Directory.

Source: Department of Posts, Ministry of Communications, Government of India,
"All India Pincode Directory", published on data.gov.in under the Government
Open Data License - India (GODL-India). One row per post office (~157,000),
with latitude and longitude for most of them.

    python -m scripts.build_pincodes path/to/pincode.csv

Output: one row per pincode (~19,300), with a display area name, up to twelve
locality names (for search), district, state, and a location:

  - Post-office coordinates are sometimes wrong: outside India, mistyped, or a
    placeholder repeated across a whole region. We drop points outside India
    and points more than 60 km from their district's median, then take the
    median of what's left for each pincode.
  - A pincode with nothing usable falls back to its district's median, and so
    does one whose location is shared by many pincodes (a placeholder). Both
    are marked approximate, so the app can say "approximate location".
  - CHECKED: localities where QuickServe has demo stores get coordinates checked
    against the map by hand, so customers who pick that pincode see the stores
    that are really there.

The result is reference data, not personal data: every value is public.
"""

import collections
import csv
import gzip
import io
import math
import re
import statistics
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "migrations" / "data" / "india_pincodes.csv.gz"
OFFICE_WORDS = re.compile(r"\s*\b(?:[SBH]\.?\s?O|G\.?\s?P\.?\s?O|N\.?\s?D\.?)\b\.?", re.I)
NOISE = re.compile(r"\s*\((?:[^)]*)\)\s*$")

# pincode: (latitude, longitude) for the localities with demo stores, checked by hand.
CHECKED: dict[str, tuple[float, float]] = {
    # Delhi NCR
    "110001": (28.6315, 77.2167),  # Connaught Place
    "110016": (28.5494, 77.2001),  # Hauz Khas
    "110006": (28.6506, 77.2303),  # Chandni Chowk
    "122002": (28.4950, 77.0890),  # DLF Phase 2, Gurugram
    "201301": (28.5700, 77.3260),  # Sector 18, Noida
    # Maharashtra and Goa
    "400058": (19.1364, 72.8296),  # Andheri West
    "400050": (19.0596, 72.8295),  # Bandra West
    "400001": (18.9322, 72.8351),  # Fort
    "411001": (18.5362, 73.8930),  # Koregaon Park
    "440001": (21.1458, 79.0882),  # Sitabuldi, Nagpur
    "403001": (15.4989, 73.8278),  # Panaji
    # Karnataka, Tamil Nadu, Kerala, Puducherry
    "560034": (12.9352, 77.6245),  # Koramangala
    "560038": (12.9784, 77.6408),  # Indiranagar
    "560011": (12.9308, 77.5838),  # Jayanagar
    "570001": (12.3051, 76.6551),  # Mysuru
    "600017": (13.0418, 80.2341),  # T. Nagar
    "600020": (13.0012, 80.2565),  # Adyar
    "625001": (9.9195, 78.1193),  # Madurai
    "641002": (11.0090, 76.9500),  # R.S. Puram, Coimbatore
    "605001": (11.9340, 79.8306),  # Puducherry
    "682016": (9.9700, 76.2850),  # Ernakulam
    "695001": (8.5030, 76.9520),  # Thiruvananthapuram
    "682555": (10.5626, 72.6369),  # Kavaratti, Lakshadweep
    # Telangana and Andhra Pradesh
    "500034": (17.4126, 78.4392),  # Banjara Hills
    "500032": (17.4401, 78.3489),  # Gachibowli
    "500002": (17.3616, 78.4747),  # Charminar
    "530016": (17.7290, 83.3080),  # Dwaraka Nagar, Visakhapatnam
    "520010": (16.5000, 80.6560),  # Benz Circle, Vijayawada
    # East
    "700016": (22.5535, 88.3520),  # Park Street
    "700091": (22.5760, 88.4330),  # Salt Lake Sector V
    "700019": (22.5180, 88.3660),  # Gariahat
    "751007": (20.2900, 85.8450),  # Saheed Nagar, Bhubaneswar
    "800001": (25.6110, 85.1440),  # Gandhi Maidan, Patna
    "834001": (23.3640, 85.3320),  # Main Road, Ranchi
    "492001": (21.2480, 81.6300),  # Raipur
    # Northeast
    "781005": (26.1580, 91.7770),  # G.S. Road, Guwahati
    "793001": (25.5740, 91.8820),  # Police Bazar, Shillong
    "795001": (24.8080, 93.9380),  # Imphal
    "796001": (23.7300, 92.7170),  # Aizawl
    "797001": (25.6740, 94.1080),  # Kohima
    "799001": (23.8320, 91.2790),  # Agartala
    "791111": (27.0844, 93.6053),  # Itanagar
    "737101": (27.3290, 88.6125),  # M.G. Marg, Gangtok
    # West and centre
    "380009": (23.0360, 72.5610),  # Navrangpura, Ahmedabad
    "395007": (21.1785, 72.8091),  # Ghod Dod Road, Surat
    "302001": (26.9165, 75.8090),  # M.I. Road, Jaipur
    "342001": (26.2920, 73.0240),  # Jodhpur
    "313001": (24.5854, 73.7125),  # Udaipur
    "462011": (23.2330, 77.4340),  # M.P. Nagar, Bhopal
    "452010": (22.7533, 75.8937),  # Vijay Nagar, Indore
    "396210": (20.4140, 72.8328),  # Daman
    "396230": (20.2738, 73.0083),  # Silvassa
    # North
    "226001": (26.8500, 80.9460),  # Hazratganj, Lucknow
    "221001": (25.3090, 83.0100),  # Varanasi
    "282001": (27.1767, 78.0081),  # Agra
    "248001": (30.3255, 78.0436),  # Rajpur Road, Dehradun
    "171001": (31.1048, 77.1734),  # The Mall, Shimla
    "190001": (34.0700, 74.8090),  # Lal Chowk, Srinagar
    "180001": (32.7300, 74.8650),  # Jammu
    "194101": (34.1642, 77.5848),  # Leh
    "143001": (31.6200, 74.8765),  # Amritsar
    "141001": (30.9010, 75.8573),  # Ludhiana
    "744101": (11.6234, 92.7265),  # Port Blair
    # Chandigarh tricity (the original demo restaurants)
    "160017": (30.7398, 76.7827),  # Sector 17
    "160022": (30.7333, 76.7794),  # Sectors 21, 22, 34, 35
    "160009": (30.7420, 76.8020),  # Sector 8
    "160062": (30.7046, 76.7179),  # Phase 7, Mohali (Sector 61)
}


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians((a[0] + b[0]) / 2)
    return math.hypot((a[1] - b[1]) * 111.32 * math.cos(lat), (a[0] - b[0]) * 111.32)


def in_india(lat: float, lng: float) -> bool:
    return 6.5 <= lat <= 37.5 and 68.0 <= lng <= 97.5


def title(text: str) -> str:
    small = {"and", "of", "the"}
    return " ".join(w.lower() if i and w.lower() in small else w.capitalize() for i, w in enumerate(text.split()))


def clean_office(name: str) -> str:
    """'Indiranagar S.O (Bengaluru)' -> 'Indiranagar'; 'KORAMANGALA VI BK' -> 'Koramangala VI Bk'."""
    name = NOISE.sub("", OFFICE_WORDS.sub("", name)).strip(" .,-")
    name = re.sub(r"\s+", " ", name)
    if name.isupper() or name.islower():
        name = " ".join(
            w if len(w) <= 3 and w.isupper() and w.isalpha() and w not in {"THE", "AND"} else w.capitalize()
            for w in name.split()
        )
    return name


def build(source: str) -> list[list[str]]:
    rows = list(csv.DictReader(open(source, encoding="utf-8", errors="replace")))
    offices: dict[str, list] = collections.defaultdict(list)
    district_points: dict[tuple, list] = collections.defaultdict(list)
    for r in rows:
        pin = r["Pincode"].strip()
        if not re.fullmatch(r"[1-8]\d{5}", pin):  # 9xxxxx: Army Postal Service, not a delivery area
            continue
        try:
            point = (float(r["Latitude"]), float(r["Longitude"]))
            point = point if in_india(*point) else None
        except ValueError:
            point = None
        offices[pin].append((r, point))
        if point:
            district_points[(r["StateName"], r["District"])].append(point)
    centre = {
        k: (statistics.median(p[0] for p in v), statistics.median(p[1] for p in v)) for k, v in district_points.items()
    }

    located: dict[str, tuple[float, float, bool]] = {}
    for pin, items in offices.items():
        first = items[0][0]
        dc = centre.get((first["StateName"], first["District"]))
        good = [p for _, p in items if p and (dc is None or km(p, dc) <= 60)]
        if good:
            located[pin] = (statistics.median(p[0] for p in good), statistics.median(p[1] for p in good), False)
        elif dc:
            located[pin] = (dc[0], dc[1], True)
    # A location shared by many pincodes is a placeholder, not a place.
    shared = collections.Counter((round(v[0], 4), round(v[1], 4)) for v in located.values())
    rank = {"HO": 0, "PO": 1, "SO": 1, "BO": 2}
    out = []
    for pin in sorted(located):
        lat, lng, rough = located[pin]
        first = offices[pin][0][0]
        if shared[(round(lat, 4), round(lng, 4))] >= 4:
            rough = True
        if pin in CHECKED:
            (lat, lng), rough = CHECKED[pin], False
        names: list[str] = []
        for r, _ in sorted(offices[pin], key=lambda o: (rank.get(o[0]["OfficeType"], 3), o[0]["OfficeName"])):
            n = clean_office(r["OfficeName"])
            if n and n not in names:
                names.append(n)
        out.append(
            [
                pin,
                names[0][:80],
                ", ".join(names[:12])[:300],
                title(first["District"])[:60],
                title(first["StateName"])[:60],
                f"{lat:.6f}",
                f"{lng:.6f}",
                "1" if rough else "0",
            ]
        )
    missing = sorted(set(CHECKED) - set(located))
    if missing:
        raise SystemExit(f"Checked pincodes not in the directory: {missing}")
    return out


def main() -> None:
    out = build(sys.argv[1])
    with gzip.GzipFile(OUT, "wb", mtime=0) as raw, io.TextIOWrapper(raw, encoding="utf-8", newline="") as f:
        # mtime=0: the same input always gives the same bytes (no noisy git diffs).
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["pincode", "area", "localities", "district", "state", "latitude", "longitude", "approximate"])
        w.writerows(out)
    rough = sum(r[7] == "1" for r in out)
    print(f"{len(out)} pincodes in {len({r[4] for r in out})} states/UTs ({rough} approximate) -> {OUT}")


if __name__ == "__main__":
    main()
