"""Shared paths and helpers. Everything the tool writes lives inside this repo:
  dashboard/data/   inventory, thumbnails, labels (what the dashboard reads)
  work/             contact sheets and raw labels (scratch)
Your original photos are only ever read, never changed.
"""
import glob
import json
import os
import re
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "dashboard", "data")
THUMBS = os.path.join(DATA, "thumbs")
WORK = os.path.join(ROOT, "work")
LABELS = os.path.join(WORK, "labels")      # Claude writes one JSON per batch here
JEV_OUT = os.path.join(WORK, "jev.json")   # Jev labels (optional)
CATEGORIES = os.path.join(ROOT, "categories.json")
PLACES_CFG = os.path.join(ROOT, "places.json")
PLACES_CATS = os.path.join(DATA, "places_categories.json")
CAPTIONS_OUT = os.path.join(DATA, "captions.json")
PEOPLE_OUT = os.path.join(DATA, "people.json")
PEOPLE_NAMES = os.path.join(WORK, "people_names.json")
BLURRY_OUT = os.path.join(DATA, "blurry.json")

IMG = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
VID = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".webm"}


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, indent=1)


def categories():
    cats = load(CATEGORIES)
    keys = [c["key"] for c in cats]
    assert len(keys) == len(set(keys)), "categories.json has duplicate keys"
    for kind in ("photo", "video"):
        assert any(c["kind"] == kind for c in cats), f"categories.json needs at least one {kind} folder"
    return cats


def all_categories():
    """Base categories plus any dynamic location folders discovered by geocode.py."""
    base = categories()
    seen = {c["key"] for c in base}
    extra = [c for c in (load(PLACES_CATS, []) or []) if c.get("key") not in seen]
    return extra + base


def place_slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "place"


def place_key(name, kind="photo"):
    slug = place_slug(name)
    return f"loc:{slug}__vid" if kind == "video" else f"loc:{slug}"


def find_opencode():
    """Locate the OpenCode CLI binary on PATH or in standard macOS install locations."""
    env_bin = os.environ.get("OPENCODE_BIN")
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    for name in ("opencode", "opencode-cli"):
        found = shutil.which(name)
        if found:
            return found
    home = os.path.expanduser("~")
    patterns = [
        os.path.join(home, "Library", "Application Support", "ai.opencode.desktop", "cli", "*", "opencode-cli"),
        os.path.join(home, "Library", "Application Support", "Herd", "bin", "tools", "versions", "opencode", "*", "opencode"),
        os.path.join(home, ".opencode", "bin", "opencode"),
    ]
    for pat in patterns:
        matches = sorted(glob.glob(pat), reverse=True)
        for m in matches:
            if os.path.isfile(m) and os.access(m, os.X_OK):
                return m
    return None


def ollama_status():
    """Return (available, models_list) for the local Ollama server."""
    import urllib.request
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [m.get("name", "") for m in (data.get("models") or []) if m.get("name")]
        return True, models
    except Exception:
        return False, []
