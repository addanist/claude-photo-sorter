"""Step 2b (optional): turn GPS metadata into location folders.

  python scripts/geocode.py

Reads GPS coordinates from dashboard/data/inventory.json (extracted from EXIF,
video tags, or Google Takeout sidecars), clusters nearby points (~110m grid),
and reverse-geocodes each unique area once via OpenStreetMap Nominatim (cached
in work/geocode_cache.json).

Naming rule (configurable in places.json):
  - Matching a custom pin in places.json -> pin name
  - Inside a home city (default: Kathmandu, or auto-detected most common city)
    -> neighborhood name (e.g. Dhumbarahi)
  - Outside home cities (traveling) -> city name (e.g. Pokhara)

Writes:
  - place / place_city / place_neighborhood / place_key on each record in inventory.json
  - dashboard/data/places_categories.json (dynamic location folders for dashboard & apply.py)
  - work/labels/_places.json (labels for placed files so AI labeling can skip them)
"""
import datetime, json, math, os, re, shutil, subprocess, sys, time, urllib.parse, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from PIL import Image
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

sys.path.insert(0, os.path.dirname(__file__))
from common import DATA, LABELS, PLACES_CATS, PLACES_CFG, WORK, load, place_key, save

CACHE_PATH = os.path.join(WORK, "geocode_cache.json")
PLACES_LABELS = os.path.join(LABELS, "_places.json")
HAS_FFPROBE = bool(shutil.which("ffprobe"))


def _dms_to_deg(dms, ref):
    try:
        vals = [float(x) for x in dms]
        deg = vals[0] + vals[1] / 60.0 + vals[2] / 3600.0
        if str(ref).upper() in ("S", "W"):
            deg = -deg
        return round(deg, 6)
    except Exception:
        return None


def _extract_geo_and_date(r):
    path = r.get("path")
    if not path or not os.path.exists(path):
        return None, None
    geo, taken = r.get("geo"), r.get("taken")
    if r.get("kind") == "video":
        if HAS_FFPROBE and (not geo or not taken):
            try:
                res = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries",
                     "format_tags=location,com.apple.quicktime.location.ISO6709,creation_time", "-of", "json", path],
                    capture_output=True, text=True, timeout=10,
                )
                tags = (json.loads(res.stdout or "{}").get("format") or {}).get("tags") or {}
                if not geo:
                    s = tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location") or ""
                    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", s.strip())
                    if m:
                        lat, lon = round(float(m.group(1)), 6), round(float(m.group(2)), 6)
                        if lat != 0.0 or lon != 0.0:
                            geo = [lat, lon]
                if not taken and tags.get("creation_time"):
                    ct = tags["creation_time"].strip().replace("Z", "+00:00")
                    taken = int(datetime.datetime.fromisoformat(ct).timestamp())
            except Exception:
                pass
    elif not geo or not taken:
        try:
            with Image.open(path) as im:
                ex = im.getexif()
                if ex:
                    if not geo:
                        gps = ex.get_ifd(0x8825)
                        if gps:
                            lat = _dms_to_deg(gps.get(2), gps.get(1))
                            lon = _dms_to_deg(gps.get(4), gps.get(3))
                            if lat is not None and lon is not None and (lat != 0.0 or lon != 0.0):
                                geo = [lat, lon]
                    if not taken:
                        exif_ifd = ex.get_ifd(0x8769) or {}
                        ds = exif_ifd.get(36867) or exif_ifd.get(36868) or ex.get(306)
                        if isinstance(ds, str):
                            taken = int(datetime.datetime.strptime(ds.strip()[:19], "%Y:%m:%d %H:%M:%S").timestamp())
        except Exception:
            pass
    if not taken:
        try:
            taken = int(os.path.getmtime(path))
        except OSError:
            pass
    return geo, taken


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def clean_city(name):
    if not name:
        return ""
    name = re.sub(r"\s+(Sub-?Metropolitan|Metropolitan|Rural)?\s*Municipality$", "", name, flags=re.I)
    name = re.sub(r"\s+(Sub-?Metropolitan|Metropolitan)\s+City$", "", name, flags=re.I)
    return name.strip()


def clean_neighborhood(addr):
    for k in ("neighbourhood", "suburb", "quarter", "residential", "hamlet", "village", "city_district"):
        v = (addr.get(k) or "").strip()
        if not v:
            continue
        if re.match(r"^(ward|wada)\s*\d+$", v, re.I):
            continue
        if re.match(r"^.+\s*-\s*\d{1,2}$", v):  # e.g. Kathmandu-08, Kathmandu-17
            continue
        return v
    return ""


def extract_city(addr):
    for k in ("city", "town", "municipality", "county", "state_district", "state"):
        v = clean_city(addr.get(k) or "")
        if v:
            return v
    return ""


def reverse_geocode(lat, lon):
    url = (
        "https://nominatim.openstreetmap.org/reverse?"
        + urllib.parse.urlencode({
            "format": "jsonv2",
            "lat": f"{lat:.5f}",
            "lon": f"{lon:.5f}",
            "zoom": 16,
            "addressdetails": 1,
            "accept-language": "en",
        })
    )
    req = urllib.request.Request(url, headers={"User-Agent": "claude-photo-sorter-local/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    addr = data.get("address") or {}
    return {
        "city": extract_city(addr),
        "neighborhood": clean_neighborhood(addr),
        "country": (addr.get("country") or "").strip(),
    }


def main():
    inv_path = os.path.join(DATA, "inventory.json")
    inv = load(inv_path, [])
    if not inv:
        sys.exit("No inventory found. Run scan.py first.")

    if not any(r.get("geo") for r in inv) or not any(r.get("taken") for r in inv):
        print(f"Reading GPS & date metadata from {len(inv)} scanned files...", flush=True)
        with ThreadPoolExecutor(8) as ex:
            for r, (g, t) in zip(inv, ex.map(_extract_geo_and_date, inv)):
                if g and not r.get("geo"):
                    r["geo"] = g
                if t and not r.get("taken"):
                    r["taken"] = t
        save(inv_path, inv)
        print(f"Found GPS metadata in {sum(1 for r in inv if r.get('geo'))}/{len(inv)} files.", flush=True)

    cfg = load(PLACES_CFG, {}) or {}
    home_cities = [c.strip().lower() for c in (cfg.get("home_cities") or []) if c and c.strip()]
    use_trips = bool(cfg.get("trips", False))
    min_place_files = max(1, int(cfg.get("min_place_files", 15)))
    aliases = {k.strip().lower(): v.strip() for k, v in (cfg.get("aliases") or {}).items() if k and v}
    pins = cfg.get("pins") or []
    pin_names = {str(p.get("name", "")).strip() for p in pins if str(p.get("name", "")).strip()}

    cache = load(CACHE_PATH, {}) or {}
    cells = {}
    for r in inv:
        geo = r.get("geo")
        if geo and len(geo) == 2:
            key = f"{geo[0]:.3f},{geo[1]:.3f}"
            if key not in cells:
                cells[key] = (geo[0], geo[1])

    missing_keys = [k for k in cells if k not in cache]
    if missing_keys:
        print(f"Looking up {len(missing_keys)} unique photo locations ({len(cells) - len(missing_keys)} cached)...", flush=True)
        for i, key in enumerate(missing_keys, 1):
            lat, lon = cells[key]
            try:
                info = reverse_geocode(lat, lon)
                cache[key] = info
                save(CACHE_PATH, cache)
                lbl = ", ".join(x for x in (info.get("neighborhood"), info.get("city")) if x) or key
                print(f"📍 [{i}/{len(missing_keys)}] {lbl}", flush=True)
            except Exception as e:
                print(f"  geocode skipped for {key}: {e}", flush=True)
            print(f"PROGRESS {i} {len(missing_keys)}", flush=True)
            if i < len(missing_keys):
                time.sleep(1.05)  # respect Nominatim 1 req/sec policy
    else:
        print(f"All {len(cells)} unique photo locations are cached.", flush=True)

    # Auto-detect home city from the most frequent city if places.json leaves home_cities empty
    if not home_cities:
        city_counts = Counter()
        for r in inv:
            geo = r.get("geo")
            if geo and len(geo) == 2:
                info = cache.get(f"{geo[0]:.3f},{geo[1]:.3f}") or {}
                if info.get("city"):
                    city_counts[info["city"].lower()] += 1
        if city_counts:
            home_cities = [city_counts.most_common(1)[0][0]]
            print(f"Auto-detected home city: {home_cities[0].title()}", flush=True)

    placed_labels = {}
    place_counts = Counter()  # (place_name, kind) -> count
    travel_groups = defaultdict(list)  # city_name -> [rec, ...]

    for r in inv:
        for field in ("place", "place_city", "place_neighborhood", "place_key", "trip"):
            r.pop(field, None)
        geo = r.get("geo")
        if not geo or len(geo) != 2:
            continue
        lat, lon = geo[0], geo[1]
        chosen = ""
        is_travel = False

        # 1. Custom GPS pins win first
        for pin in pins:
            try:
                if haversine_m(lat, lon, float(pin["lat"]), float(pin["lon"])) <= float(pin.get("radius_m", 300)):
                    chosen = str(pin["name"]).strip()
                    break
            except Exception:
                continue

        info = cache.get(f"{lat:.3f},{lon:.3f}") or {}
        city = info.get("city") or ""
        nb = info.get("neighborhood") or ""
        if re.match(r"^(ward|wada)\s*\d+$", nb, re.I) or re.match(r"^.+\s*-\s*\d{1,2}$", nb):
            nb = ""
        if city:
            r["place_city"] = city
        if nb:
            r["place_neighborhood"] = nb

        # 2. Neighborhood when at home, city-level (with auto-trips) when traveling
        if not chosen:
            is_home = any(city.lower() == hc or hc in city.lower() for hc in home_cities) if city else False
            if is_home:
                chosen = nb or city
            else:
                chosen = city or nb
                is_travel = bool(chosen)

        if chosen:
            chosen = aliases.get(chosen.lower(), chosen)
            if is_travel and use_trips and r.get("taken"):
                travel_groups[chosen].append(r)
            else:
                pk = place_key(chosen, r["kind"])
                r["place"] = chosen
                r["place_key"] = pk
                placed_labels[str(r["id"])] = pk
                place_counts[(chosen, r["kind"])] += 1

    # Split traveling cities into distinct trips (gap > 10 days -> new YYYY-MM Place folder)
    TRIP_GAP = 10 * 86400
    for city_name, recs_in_city in travel_groups.items():
        recs_in_city.sort(key=lambda x: x.get("taken") or 0)
        trips = []
        for r in recs_in_city:
            if not trips or (r["taken"] - trips[-1][-1]["taken"]) > TRIP_GAP:
                trips.append([r])
            else:
                trips[-1].append(r)
        for trip_recs in trips:
            ym = datetime.datetime.fromtimestamp(trip_recs[0]["taken"]).strftime("%Y-%m")
            folder_name = f"{city_name} {ym}"
            for r in trip_recs:
                pk = place_key(folder_name, r["kind"])
                r["place"] = folder_name
                r["trip"] = folder_name
                r["place_key"] = pk
                placed_labels[str(r["id"])] = pk
                place_counts[(folder_name, r["kind"])] += 1

    # Enforce min_place_files: drop tiny stops so they fall back to normal visual categories
    totals_by_place = Counter()
    for (name, _kind), cnt in place_counts.items():
        totals_by_place[name] += cnt
    allowed_places = {name for name, cnt in totals_by_place.items() if cnt >= min_place_files or name in pin_names}
    dropped_places = set(totals_by_place) - allowed_places
    if dropped_places:
        for r in inv:
            if r.get("place") in dropped_places:
                placed_labels.pop(str(r["id"]), None)
                r.pop("place_key", None)
                r.pop("trip", None)
        place_counts = Counter({k: v for k, v in place_counts.items() if k[0] in allowed_places})

    save(inv_path, inv)

    place_cats = []
    for (name, kind), count in place_counts.most_common():
        place_cats.append({
            "key": place_key(name, kind),
            "kind": kind,
            "label": name,
            "emoji": "📍",
            "rule": f"Taken in {name} (from GPS metadata)",
            "location": True,
        })
    save(PLACES_CATS, place_cats)

    os.makedirs(LABELS, exist_ok=True)
    if placed_labels:
        save(PLACES_LABELS, placed_labels)
    elif os.path.exists(PLACES_LABELS):
        os.remove(PLACES_LABELS)

    unique_places = sorted({name for name, _ in place_counts})
    print(f"Matched {len(placed_labels)}/{len(inv)} files to {len(unique_places)} locations (min {min_place_files} files; {len(dropped_places)} tiny spots folded into visual categories)"
          + (f": {', '.join(unique_places[:12])}" + ("..." if len(unique_places) > 12 else "") if unique_places else ""),
          flush=True)


if __name__ == "__main__":
    main()
