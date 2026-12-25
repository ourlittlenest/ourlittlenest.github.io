#!/usr/bin/env python3
"""
Nestflix media tools.

  python tools/nestflix.py sort  --source "C:/Users/you/Pictures/iCloud Photos"
      Reads tools/memories.csv and copies every photo / Live Photo clip / video
      whose capture time falls in any of a memory's dates/ranges into raw/<folder>/.
      start column: "2025-06-15; 2025-06-21" or "2026-05-07 to 2026-05-13" (mix with ;).

  python tools/nestflix.py build [--only s1e2] [--force]
      Turns each raw/<folder>/ into media/<folder>/episode.mp4 (+ thumb.jpg,
      poster.jpg). Live Photo clips get trimmed and slowed, stills get a slow
      pan/zoom, everything fades, the song from raw/<folder>/audio.json is mixed in.

  python tools/nestflix.py looktest [--only 10-month-anniversary]
      Saves tools/look-test.jpg: one frame without / with the dreamy look, side by side.

  python tools/nestflix.py review
      Opens http://localhost:8001 to flip through each movie's photos, spot near-duplicates,
      and mark things to Skip (saved to raw/<folder>/skip.txt, which build ignores).

  python tools/nestflix.py serve
      Local preview of the site at http://localhost:8000 (supports video seeking, unlike http.server).

  python tools/nestflix.py data
      Rewrites the "seasons" and "movies" parts of memories.json from the CSV
      (everything else in memories.json is left alone).

  python tools/nestflix.py all --source ...   (sort, build, data in one go)

Needs: Python 3.9+, ffmpeg on PATH, and `pip install pillow pillow-heif`.
"""
import argparse, csv, json, os, re, shutil, subprocess, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "tools" / "memories.csv"
DATA_PATH = ROOT / "memories.json"
RAW = ROOT / "raw"
MEDIA = ROOT / "media"

MUSIC_DIR = ROOT / "music"  # songs (gitignored), picked per movie in raw/<folder>/audio.json

IMAGE_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png"}
VIDEO_EXT = {".mov", ".mp4", ".m4v"}
MUSIC_EXT = {".mp3", ".m4a", ".wav", ".aac"}

W, H, FPS = 1280, 720, 30
STILL_SECONDS = 3.6
LIVE_MAX = 4.0          # videos shorter than this are treated as Live Photo clips
LIVE_TRIM = 0.3         # seconds cut from each end of a Live Photo clip (shaky bits); less for very short clips
LIVE_SPEED = 0.9        # slow-mo factor for Live Photo video (audio stays 1x in "natural" mode)
LIVE_AS_STILL_SECONDS = 1.0     # a Live Photo whose FULLY VISIBLE time (after trim, slow-mo, and minus the
                                # crossfades in and out) is under this...
SHORT_LIVE_STILL_SECONDS = 2.5  # ...is shown as its photo instead (normal still zoom, silent) for this long.
                                # Per-item overrides from the review page (raw/<folder>/modes.txt) win over the rule.
# Live Photo sound: "natural" (normal 1x speed, never stretched; may end a bit before the picture),
# "rubberband" (slowed to match, pitch kept), or "atempo" (slowed with ffmpeg's basic stretcher).
AUDIO_MODE = "natural"
AUDIO_CUT_FADE = 0.015  # tiny fade at each audio cut so there's no click (sounds like a straight cut)
# Regular videos play in full. Set max_video (seconds) on a row in memories.csv to cap them for that movie.
DAY_ROLLOVER_HOURS = 4  # a "day" runs until 4am, so late nights stay with their date

# ---- transitions
CROSSFADE = 0.8         # seconds a still dissolves into the next still
CROSSFADE_CLIP = 0.3    # shorter crossfade when either side is a video (Live Photo video or regular video)
EDGE_FADE = 0.6         # fade in from black at the start, fade out to black at the end

# ---- music (per movie settings live in raw/<folder>/audio.json, set on the review page)
MUSIC_LUFS = -16        # every song is loudness-normalized to this first (ffmpeg loudnorm, two passes)
MUSIC_VOLUME = 0.7      # music level after normalizing (the review page's music volume slider scales this, 100% = this)
DUCK_AMOUNT = 0.6       # how far the music dips under clip sound (0 = never, 1 = a lot)
DUCK_THRESHOLD = 0.02   # clip sound louder than this (about -34 dB) starts ducking
DUCK_ATTACK = 0.25      # seconds for the music to dip (the dip starts this early, so it's down when the clip starts)
DUCK_RELEASE = 1.2      # seconds for the music to come back up (long = smooth, no pumping)
MUSIC_FADE = 2.5        # music fade in at the start and fade out at the end (or where the song runs out)

# ---- quality
SEG_CRF = 17            # per-clip temp files (high quality, they get re-encoded once more)
OUTPUT_CRF = 20         # final movie (lower = better quality, bigger file)

# ---- "dreamy nostalgic" look, applied once to the whole joined movie
LOOK_ENABLED = True
LOOK_WARMTH = 0.05      # pushes toward orange/amber, away from blue (0 = off, 0.1 = strong)
LOOK_FADE = 0.06        # lifts pure black to a soft dark gray, like old film (0 = off)
LOOK_HIGHLIGHT_ROLLOFF = 0.96  # how bright pure white gets (1 = untouched, lower = softer)
LOOK_CONTRAST = 0.93    # 1 = untouched, lower = flatter/softer
LOOK_SATURATION = 0.88  # 1 = untouched, lower = more muted colors
LOOK_GLOW = 0.18        # strength of the soft glow around bright spots (0 = off)
LOOK_GLOW_SIZE = 18     # how far the glow spreads (blur radius)
LOOK_GRAIN = 5          # film grain amount (0 = off, 10+ = very noticeable)
LOOK_VIGNETTE = 0.45    # edge darkening angle (0 = off, 0.63 = ffmpeg default, stronger)

try:
    from PIL import Image, ImageOps, ImageFilter, ImageEnhance
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pillow_heif = None
except ImportError:
    sys.exit("Missing Pillow. Run:  pip install pillow pillow-heif")


# ---------------------------------------------------------------- helpers
def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "untitled"


def run(cmd, quiet=True, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if r.returncode != 0:
        tail = "\n".join(r.stderr.strip().splitlines()[-12:])
        # last argument is usually the file, so the error says which one
        raise RuntimeError(f"Command failed: {' '.join(map(str, cmd[:6]))} ... {cmd[-1]}\n{tail}")
    return r.stdout


def need_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found. On Windows run:  winget install Gyan.FFmpeg   (then reopen the terminal)")


def parse_date(text, end=False):
    text = (text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%m/%d/%Y %H:%M", "%m/%d/%Y", "%m/%d/%y"):
        try:
            d = datetime.strptime(text, fmt)
            if fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
                d = d.replace(hour=0, minute=0)
                if end:
                    d = d + timedelta(days=1, hours=DAY_ROLLOVER_HOURS)
                else:
                    d = d + timedelta(hours=DAY_ROLLOVER_HOURS)
            return d
        except ValueError:
            pass
    raise ValueError(f"Can't read date '{text}'. Use YYYY-MM-DD (like 2025-10-04).")


def parse_ranges(start_text, end_text=""):
    """Turn the start (and end) columns into a list of (from, to) datetimes.

    start can be one date, or a ; separated list where each entry is a date
    or "YYYY-MM-DD to YYYY-MM-DD". A plain start + end column still works.
    """
    parts = [p.strip() for p in (start_text or "").split(";") if p.strip()]
    ranges = []
    for p in parts:
        bits = re.split(r"\s+to\s+", p, flags=re.IGNORECASE)
        if len(bits) > 2:
            raise ValueError(f"Can't read date range '{p}'. Use YYYY-MM-DD to YYYY-MM-DD.")
        a = bits[0]
        b = bits[1] if len(bits) == 2 else (end_text if len(parts) == 1 and end_text else a)
        lo, hi = parse_date(a), parse_date(b, end=True)
        if hi < lo:
            raise ValueError(f"Date range '{p}' ends before it starts.")
        ranges.append((lo, hi))
    return ranges


def read_memories():
    if not CSV_PATH.exists():
        sys.exit(f"No {CSV_PATH} found.")
    rows = []
    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        for i, r in enumerate(csv.DictReader(f), start=2):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            if not r.get("title"):
                continue
            season = r.get("season", "")
            ep = r.get("episode", "")
            if season:
                season_n = int(season)
                ep_n = int(ep) if ep else 0
                mid = f"s{season_n}e{ep_n}"
                folder = f"season-{season_n}/ep{ep_n:02d}-{slug(r['title'])}"
            else:
                season_n, ep_n = None, None
                mid = slug(r["title"])
                folder = f"extras/{mid}"
            try:
                ranges = parse_ranges(r.get("start"), r.get("end"))
            except ValueError as e:
                sys.exit(f"memories.csv line {i} ({r['title']}): {e}")
            start = min(lo for lo, _ in ranges) if ranges else None
            end = max(hi for _, hi in ranges) if ranges else None
            try:
                max_video = float(r["max_video"]) if r.get("max_video") else None
            except ValueError:
                sys.exit(f"memories.csv line {i} ({r['title']}): max_video should be a number of seconds.")
            rows.append({
                "ranges": ranges, "max_video": max_video,
                "id": mid, "season": season_n, "episode": ep_n, "title": r["title"],
                "description": r.get("description", ""), "note": r.get("note", ""),
                "tags": [t.strip() for t in re.split(r"[;,]", r.get("tags", "")) if t.strip()],
                "rating": r.get("rating", ""), "start": start, "end": end,
                "startText": r.get("start", ""), "folder": folder, "line": i,
            })
    return rows


def row_id(r):
    """A CSV row's movie id, the same way read_memories() makes it."""
    title = (r.get("title") or "").strip()
    season, ep = (r.get("season") or "").strip(), (r.get("episode") or "").strip()
    return f"s{int(season)}e{int(ep) if ep else 0}" if season else slug(title)


def write_csv_text(mid, changes):
    """Set text columns (description, note) for one movie in memories.csv. Every other cell and row keeps
    its value; a missing column is added at the end. Commas, quotes and line breaks are quoted by the csv
    module. Written to a temp file and swapped in, so a build reading the CSV never sees half a file."""
    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    header = rows[0]
    low = [h.strip().lower() for h in header]
    for col in changes:
        if col not in low:
            header.append(col); low.append(col)
    width = len(header)
    found = False
    for r in rows[1:]:
        if len(r) < width and any(c.strip() for c in r):
            r.extend([""] * (width - len(r)))  # older rows get an empty cell for a new column
        rec = {low[i]: r[i] for i in range(min(len(r), width))}
        if rec.get("title", "").strip() and row_id(rec) == mid:
            for col, text in changes.items():
                r[low.index(col)] = text
            found = True
    if not found:
        raise KeyError(f"no row for {mid} in memories.csv")
    tmp = CSV_PATH.with_name(CSV_PATH.name + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)
    swap_in(tmp, CSV_PATH)


def capture_time(path: Path):
    """Best-guess local capture time for a photo or video."""
    return capture_time_info(path)[0]


def capture_time_info(path: Path):
    """(time, real). real is False when no date could be read and it fell back to the file modified time."""
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        try:
            with Image.open(path) as im:
                exif = im.getexif()
                sub = exif.get_ifd(0x8769) if exif else {}
                for val in ((sub or {}).get(36867), exif.get(306)):  # DateTimeOriginal, then DateTime
                    try:
                        return datetime.strptime(str(val).strip("\x00")[:19], "%Y:%m:%d %H:%M:%S"), True
                    except (ValueError, TypeError):
                        pass  # missing or garbage, try the next one
        except Exception:
            pass
    elif ext in VIDEO_EXT:
        try:
            out = run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(path)])
            tags = json.loads(out).get("format", {}).get("tags", {})
            apple = tags.get("com.apple.quicktime.creationdate")
            if apple:  # e.g. 2025-10-04T19:30:12-0400  (already local)
                return datetime.strptime(apple[:19], "%Y-%m-%dT%H:%M:%S"), True
            ct = tags.get("creation_time")
            if ct:
                d = datetime.strptime(ct[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                return d.astimezone().replace(tzinfo=None), True
        except Exception:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime), False


def probe(path: Path):
    out = run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    info = json.loads(out)
    dur = float(info.get("format", {}).get("duration", 0) or 0)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return dur, has_audio, v.get("color_transfer", "")


# ---------------------------------------------------------------- sort
def cmd_sort(args):
    need_ffmpeg()
    mems = [m for m in read_memories() if m["start"]]
    if not mems:
        sys.exit("No memories with a start date in memories.csv.")
    src = Path(args.source).expanduser()
    if not src.exists():
        sys.exit(f"Source folder not found: {src}")
    all_files = [p for p in src.rglob("*") if p.is_file()]
    files = [p for p in all_files if p.suffix.lower() in IMAGE_EXT | VIDEO_EXT]
    media = set(files)
    missed = [(p, f"unsupported file type ({p.suffix or 'no extension'})") for p in all_files if p not in media]
    print(f"Scanning {len(files)} files in {src} ...")
    images = {}
    for p in files:
        if p.suffix.lower() in IMAGE_EXT:
            images[(p.parent, p.stem.lower())] = p

    # folder-name rule: a file in a folder named like a movie ("Dance Nation Visit") always goes in that movie,
    # on top of any movie its date matches
    def norm(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())
    by_title = {norm(m["title"]): m for m in read_memories()}

    def folder_movie(p):
        """Nearest folder (between the file and the source folder) whose name matches a movie title."""
        for d in p.parents:
            if d == src or src not in d.parents:
                return None
            if norm(d.name) in by_title:
                return by_title[norm(d.name)]
        return None

    dry = getattr(args, "dry_run", False)
    existing = {}  # movie folder -> lowercase names already there, so a hand-placed IMG_1234.HEIC isn't copied again

    def already_there(dest_dir, name):
        if dest_dir not in existing:
            existing[dest_dir] = {q.name.lower() for q in dest_dir.iterdir()} if dest_dir.exists() else set()
        names = existing[dest_dir]
        low = name.lower()
        return low in names or any(n.endswith("_" + low) and re.match(r"\d{8}_\d{6}_", n) and len(n) == len(low) + 16
                                   for n in names)

    counts = {m["id"]: 0 for m in mems}
    by_folder = 0
    done = 0
    planned = {}
    for i, p in enumerate(files):
        if i and i % 250 == 0:
            print(f"  {i}/{len(files)} checked")
        is_video = p.suffix.lower() in VIDEO_EXT
        twin = images.get((p.parent, p.stem.lower())) if is_video else None
        when, real = capture_time_info(twin or p)
        targets = [m for m in mems if any(a <= when <= b for a, b in m["ranges"])] if real else []
        fm = folder_movie(p)
        if fm and fm["id"] not in {m["id"] for m in targets}:
            targets.append(fm)
            by_folder += 1
        if not targets:
            missed.append((p, f"date {when:%Y-%m-%d %H:%M} is outside every movie's dates, and no folder name matches a movie title"
                           if real else "no readable date, and no folder name matches a movie title"))
            continue
        for m in targets:
            dest_dir = RAW / m["folder"]
            dest = dest_dir / f"{when:%Y%m%d_%H%M%S}_{p.name}"
            if not already_there(dest_dir, p.name):
                if dry:
                    planned.setdefault(m["folder"], []).append(dest.name)
                else:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dest)
                    existing[dest_dir].add(dest.name.lower())
                done += 1
            counts.setdefault(m["id"], 0)
            counts[m["id"]] += 1
    if dry:
        print(f"\nDry run: would copy {done} new files (nothing was copied):")
        for folder, names in sorted(planned.items()):
            print(f"  raw/{folder}/  ({len(names)})")
            for n in sorted(names):
                print(f"      {n}")
    else:
        print(f"\nCopied {done} new files into raw/.")
    if by_folder:
        print(f"{by_folder} file(s) went in by their folder name (no date, or a date outside that movie).")
    print()
    for m in mems:
        n = counts[m["id"]]
        flag = "   <-- nothing found, check the dates" if n == 0 else ""
        print(f"  {m['id']:>8}  {n:4d} files  {m['title']}{flag}")
    if missed:
        print(f"\nNot sorted anywhere ({len(missed)} file(s)):")
        for p, why in sorted(missed, key=lambda x: str(x[0]).lower()):
            print(f"  {p.relative_to(src)}  ->  {why}")
    else:
        print("\nEvery file landed in a movie.")
    print("\nNext: open each folder in raw/ and delete the shots you don't want, then run:  python tools/nestflix.py build")


# ---------------------------------------------------------------- build
def compose_still(src: Path, out: Path):
    """Photo centered on a blurred, darkened copy of itself, 16:9, 1920x1080."""
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    BW, BH = 1920, 1080
    bg = ImageOps.fit(im, (BW // 4, BH // 4), Image.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(10)).resize((BW, BH), Image.LANCZOS)
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    r = min(BW / im.width, BH / im.height)
    fg = im.resize((max(1, round(im.width * r)), max(1, round(im.height * r))), Image.LANCZOS)
    bg.paste(fg, ((BW - fg.width) // 2, (BH - fg.height) // 2))
    bg.save(out, quality=92)


def make_cover(src: Path, out: Path, size):
    tmp = out.with_name(out.stem + ".tmp.jpg")  # write then swap in, so nothing reads a half-saved image
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        ImageOps.fit(im, size, Image.LANCZOS, centering=(0.5, 0.4)).save(tmp, quality=84)
    swap_in(tmp, out)


def swap_in(tmp: Path, out: Path, tries=20):
    """Rename a finished temp file over the real one. Windows refuses while another program has the
    old file open (like the preview server streaming it), so retry for a few seconds."""
    for i in range(tries):
        try:
            os.replace(tmp, out)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.5)


def frame_from_video(src: Path, out: Path, at=0.6):
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1", "-q:v", "2", str(out)])


ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(SEG_CRF), "-pix_fmt", "yuv420p", "-r", str(FPS),
       "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def crossfade_between(a, b, clip=False):
    """Crossfade length between two items of a and b seconds. CROSSFADE_CLIP if either side is a video
    (clip=True), else CROSSFADE. Never over a third of the shorter item (safety cap)."""
    return min(CROSSFADE_CLIP if clip else CROSSFADE, min(a, b) / 3)



def video_plan(dur, max_video=None, trim=None):
    """How to cut one clip: (start, length used from the source, speed, final seconds on screen).
    trim = (start, end) in source seconds from trims.txt, used instead of the automatic Live Photo trim.
    max_video (regular videos only) applies after the trim. (The review page mirrors this in vidSecs().)"""
    if trim:
        a = min(max(trim[0], 0.0), dur)
        b = min(max(trim[1], a), dur)
        ss, length = a, max(b - a, 0.1)
    if dur <= LIVE_MAX:  # Live Photo
        if not trim:
            cut = min(LIVE_TRIM, dur * 0.1)  # very short clips lose less
            ss, length = cut, max(dur - 2 * cut, 0.1)
        speed = LIVE_SPEED
    else:
        if not trim:
            ss, length = 0.0, dur
        if max_video:
            length = min(length, max_video)
        speed = 1.0
    shown = length / speed
    return ss, length, speed, shown


def plan_timeline(entries):
    """Decide still vs video for each Live Photo and work out every item's timing.

    entries: one dict per item in movie order with "kind" (still / live / video), "vidsecs" (seconds
    as video, for live and video) and "mode" (None, "still" or "video" override from modes.txt).
    Returns one dict per item: use, secs, xin, xout, visible, vid_visible, default.
    Converting a Live Photo to a still can grow its neighbors' crossfades, so this repeats until stable.
    (The review page runs the same logic in JavaScript, keep them matching.)
    """
    n = len(entries)
    use = [(e["mode"] or "video") if e["kind"] == "live" else None for e in entries]

    def secs_of(k, as_video=False):
        e = entries[k]
        if e["kind"] == "still":
            return STILL_SECONDS
        if e["kind"] == "live" and use[k] == "still" and not as_video:
            return SHORT_LIVE_STILL_SECONDS
        return e["vidsecs"]

    def is_clip(k):
        return entries[k]["kind"] == "video" or (entries[k]["kind"] == "live" and use[k] == "video")

    while True:
        secs = [secs_of(k) for k in range(n)]
        xf = [crossfade_between(secs[k - 1], secs[k], is_clip(k - 1) or is_clip(k)) for k in range(1, n)]
        changed = False
        for k, e in enumerate(entries):
            if e["kind"] == "live" and not e["mode"] and use[k] == "video":
                xin = xf[k - 1] if k else EDGE_FADE
                xout = xf[k] if k < n - 1 else EDGE_FADE
                if secs[k] - xin - xout < LIVE_AS_STILL_SECONDS:
                    use[k], changed = "still", True
        if not changed:
            break
    out = []
    for k, e in enumerate(entries):
        xin = xf[k - 1] if k else EDGE_FADE
        xout = xf[k] if k < n - 1 else EDGE_FADE
        row = {"use": use[k] or e["kind"], "secs": secs[k], "xin": xin, "xout": xout,
               "visible": secs[k] - xin - xout, "vid_visible": None, "default": None}
        if e["kind"] == "live":  # how it would look as video, given its final neighbors
            v = e["vidsecs"]
            vin = crossfade_between(secs[k - 1], v, True) if k else EDGE_FADE
            vout = crossfade_between(v, secs[k + 1], True) if k < n - 1 else EDGE_FADE
            row["vid_visible"] = v - vin - vout
            row["default"] = "still" if row["vid_visible"] < LIVE_AS_STILL_SECONDS else "video"
        out.append(row)
    return out


def seg_still(img: Path, out: Path, idx: int, secs=None):
    """A photo with a slow zoom. No fades here: the crossfades happen when everything is joined."""
    secs = secs or STILL_SECONDS
    frames = int(secs * FPS)
    # alternate zoom in / zoom out so it doesn't feel repetitive
    if idx % 2 == 0:
        z = "min(1+0.10*on/{f},1.10)".format(f=frames)
    else:
        z = "max(1.10-0.10*on/{f},1.0)".format(f=frames)
    vf = (f"scale=2560:-2,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
          f"format=yuv420p")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(img), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-vf", vf, "-t", f"{secs}", "-shortest", *ENC, str(out)])
    return secs


_ZSCALE = None
def has_zscale():
    global _ZSCALE
    if _ZSCALE is None:
        _ZSCALE = "zscale" in run(["ffmpeg", "-v", "quiet", "-filters"])
    return _ZSCALE


_HAS_FILTER = {}
def has_filter(name):
    if name not in _HAS_FILTER:
        _HAS_FILTER[name] = f" {name} " in run(["ffmpeg", "-v", "quiet", "-filters"])
    return _HAS_FILTER[name]


def audio_chain(speed, length, final, mode=None):
    """Filters for a clip's sound, so it lines up with the (maybe slowed) picture."""
    mode = mode or AUDIO_MODE
    if mode == "rubberband" and not has_filter("rubberband"):
        mode = "atempo"
    if speed == 1 or mode == "natural":
        stretch, real = "", length  # normal speed: sound just runs out early on slowed clips
    elif mode == "rubberband":
        stretch, real = f"rubberband=tempo={speed:.4f}:pitchq=quality:transients=smooth,", length / speed
    else:
        stretch, real = f"atempo={speed:.4f},", length / speed
    # only click guards: the clip's sound starts and stops as-is, then silence until the next cut
    fo = min(AUDIO_CUT_FADE, real / 3)
    return (f"{stretch}aresample=48000,afade=t=in:st=0:d={fo:.3f},"
            f"afade=t=out:st={max(real - fo, 0):.3f}:d={fo:.3f},apad")


def seg_video(src: Path, out: Path, max_video=None, audio_mode=None, trim=None, volume=1.0):
    """A Live Photo clip (trimmed + slowed) or a regular video (full length unless trimmed or max_video is set).
    volume = the clip's sound level from audio.json (0 = muted, 2 = 200%)."""
    dur, has_audio, transfer = probe(src)
    ss, length, speed, final = video_plan(dur, max_video, trim)
    tone = ""
    if transfer in ("arib-std-b67", "smpte2084") and has_zscale():  # iPhone HDR -> normal colors
        tone = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    v = (f"[0:v]{tone}setpts=(PTS-STARTPTS)/{speed},fps={FPS},split[a][b];"
         f"[a]scale={W//4}:{H//4}:force_original_aspect_ratio=increase,crop={W//4}:{H//4},boxblur=6:2,"
         f"scale={W}:{H},eq=brightness=-0.18[bg];"
         f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
         f"[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")
    if has_audio:
        vol = "" if volume == 1 else f",volume={volume:.3f}"
        a = f"[0:a]{audio_chain(speed, length, final, audio_mode)}{vol}[a]"
        inputs = ["-ss", f"{ss}", "-t", f"{length}", "-i", str(src)]
    else:
        a = "[1:a]anull[a]"
        inputs = ["-ss", f"{ss}", "-t", f"{length}", "-i", str(src), "-f", "lavfi", "-t", f"{final}",
                  "-i", "anullsrc=r=48000:cl=stereo"]
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", v + ";" + a,
         "-map", "[v]", "-map", "[a]", "-t", f"{final:.3f}", *ENC, str(out)])
    return final


def look_filter():
    """The dreamy nostalgic grade as one ffmpeg filter chain (input and output are yuv420p video)."""
    if not LOOK_ENABLED:
        return "null"
    w = LOOK_WARMTH
    parts = [
        # warmth: a bit more red, a bit less blue in shadows, midtones and highlights
        f"colorbalance=rs={w*.6:.3f}:bs={-w*.6:.3f}:rm={w:.3f}:bm={-w:.3f}:rh={w*.5:.3f}:bh={-w*.8:.3f}",
        # softer contrast + gently muted color
        f"eq=contrast={LOOK_CONTRAST}:saturation={LOOK_SATURATION}",
        # faded film: lift the blacks, roll off the whites
        f"curves=all='0/{LOOK_FADE} 0.5/0.5 1/{LOOK_HIGHLIGHT_ROLLOFF}'",
    ]
    chain = ",".join(parts)
    if LOOK_GLOW > 0:
        # glow: keep only the bright parts, blur them, and screen them back on top
        chain += (f",format=gbrp,split[base][g];[g]curves=all='0/0 0.55/0 1/1',gblur=sigma={LOOK_GLOW_SIZE}[g2];"
                  f"[base][g2]blend=all_mode=screen:all_opacity={LOOK_GLOW}")
    if LOOK_VIGNETTE > 0:
        chain += f",vignette=angle={LOOK_VIGNETTE}"
    chain += ",format=yuv420p"
    if LOOK_GRAIN > 0:
        chain += f",noise=c0s={LOOK_GRAIN}:c0f=t+u"
    return chain


def join_segments(td: Path, segs, durs, out: Path, music=None, clips=None):
    """Crossfade every segment into the next, grade once, fade the edges, mix music. One encode."""
    n = len(segs)
    clips = clips or [False] * n  # True = this segment is a video (shorter crossfades)
    xfs = [crossfade_between(durs[i - 1], durs[i], clips[i - 1] or clips[i]) for i in range(1, n)]
    total = sum(durs) - sum(xfs)
    g = []
    for i in range(n):
        g.append(f"[{i}:v]settb=AVTB,fps={FPS},format=yuv420p,setsar=1[v{i}]")
        g.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,apad[a{i}]")  # apad: exact slot lengths, no drift
    vlast, length = "v0", durs[0]
    for i in range(1, n):
        xf = xfs[i - 1]
        g.append(f"[{vlast}][v{i}]xfade=transition=fade:duration={xf:.3f}:offset={length - xf:.3f}[vx{i}]")
        vlast, length = f"vx{i}", length + durs[i] - xf
    # audio hard-cuts: each clip's sound plays from the middle of the crossfade before it
    # to the middle of the crossfade after it, with only a tiny click guard at each cut
    parts = []
    for i in range(n):
        a = xfs[i - 1] / 2 if i else 0.0
        b = durs[i] - xfs[i] / 2 if i < n - 1 else durs[i]
        fades = []
        if i:
            fades.append(f"afade=t=in:st=0:d={AUDIO_CUT_FADE}")
        if i < n - 1:
            fades.append(f"afade=t=out:st={max(b - a - AUDIO_CUT_FADE, 0):.4f}:d={AUDIO_CUT_FADE}")
        g.append(f"[a{i}]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS"
                 f"{',' + ','.join(fades) if fades else ''}[ac{i}]")
        parts.append(f"[ac{i}]")
    g.append(f"{''.join(parts)}concat=n={n}:v=0:a=1[ajoined]")
    alast = "ajoined"
    g.append(f"[{vlast}]{look_filter()},fade=t=in:st=0:d={EDGE_FADE},"
             f"fade=t=out:st={total - EDGE_FADE:.3f}:d={EDGE_FADE}[vout]")
    afade = f"afade=t=in:st=0:d={EDGE_FADE},afade=t=out:st={total - EDGE_FADE:.3f}:d={EDGE_FADE}"
    inputs = []
    for s in segs:
        inputs += ["-i", s.name]
    if music:  # dict from movie_music(): path, start, volume (1 = MUSIC_VOLUME), duck (0..1)
        song, start = music["path"], music["start"]
        # the song plays once from `start` (no looping); if it's shorter than the movie it fades out early
        end = max(min(total, probe(song)[0] - start), 0.5)
        mf = min(MUSIC_FADE, end / 3)
        inputs += ["-ss", f"{start:.3f}", "-t", f"{end + 1:.3f}", "-i", str(song)]
        g.append(f"[{n}:a]{loudnorm_filter(song)},aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                 f"volume={MUSIC_VOLUME * music['volume']:.4f},afade=t=in:st=0:d={mf:.3f},"
                 f"afade=t=out:st={end - mf:.3f}:d={mf:.3f},atrim=end={end:.3f},apad=whole_dur={total:.3f}[m]")
        duck = music["duck"]
        if duck > 0:
            # duck under the clip sound as it is in the movie (after each clip's volume, so muted clips don't duck).
            # The sidechain runs DUCK_ATTACK early, so the music is already down when a clip starts talking.
            g.append(f"[{alast}]asplit=2[c][sc0];"
                     f"[sc0]atrim=start={DUCK_ATTACK:.3f},asetpts=PTS-STARTPTS,apad=whole_dur={total:.3f}[sc];"
                     f"[m][sc]sidechaincompress=threshold={DUCK_THRESHOLD}:ratio={1 + 19 * duck:.2f}:knee=6:"
                     f"attack={DUCK_ATTACK * 1000:.0f}:release={DUCK_RELEASE * 1000:.0f}:detection=rms:makeup=1[md]")
            mlabel = "md"
        else:
            g.append(f"[{alast}]anull[c]")
            mlabel = "m"
        g.append(f"[c][{mlabel}]amix=inputs=2:duration=first:normalize=0,{afade}[aout]")
    else:
        g.append(f"[{alast}]{afade}[aout]")
    script = td / "graph.txt"
    script.write_text(";\n".join(g), encoding="utf-8")
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-/filter_complex", script.name,
         "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "medium", "-crf", str(OUTPUT_CRF), "-pix_fmt", "yuv420p", "-r", str(FPS),
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(out.resolve())],
        cwd=td)
    return total


SKIP_FILE = "skip.txt"


def read_skips(folder: Path):
    """Lowercase filenames listed in <folder>/skip.txt (things to leave out of the movie)."""
    f = folder / SKIP_FILE
    if not f.exists():
        return set()
    return {ln.strip().lower() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()}


ORDER_FILE = "order.txt"
MODES_FILE = "modes.txt"


def read_modes(folder: Path):
    """Per-item still/video overrides from <folder>/modes.txt: {heic name lowercase: "still" or "video"}."""
    f = folder / MODES_FILE
    modes = {}
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            parts = ln.strip().rsplit(None, 1)
            if len(parts) == 2 and parts[1].lower() in ("still", "video"):
                modes[parts[0].lower()] = parts[1].lower()
    return modes


def read_order(folder: Path):
    """Item names from <folder>/order.txt in the chosen order (lowercase). Empty list = time order."""
    f = folder / ORDER_FILE
    if not f.exists():
        return []
    return [ln.strip().lower() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]


TRIMS_FILE = "trims.txt"


def read_trims(folder: Path):
    """Per-video trims from <folder>/trims.txt: {video filename lowercase: (start, end)} in source seconds.
    Each line: <filename> <start> <end> (the name can have spaces, the two numbers are at the end)."""
    f = folder / TRIMS_FILE
    trims = {}
    if f.exists():
        for ln in f.read_text(encoding="utf-8").splitlines():
            parts = ln.strip().rsplit(None, 2)
            if len(parts) == 3:
                try:
                    a, b = float(parts[1]), float(parts[2])
                except ValueError:
                    continue
                if b > a >= 0:
                    trims[parts[0].lower()] = (a, b)
    return trims


AUDIO_FILE = "audio.json"


def read_audio(folder: Path):
    """Music + clip volume settings from <folder>/audio.json (set on the review page). Missing keys = defaults:
    song (a file in music/, "" = no music), song_start (seconds), music_volume (1 = MUSIC_VOLUME),
    duck (0..1, default DUCK_AMOUNT), clips {video filename: volume, 0 = muted, 1 = normal, 2 = 200%}."""
    f = folder / AUDIO_FILE
    try:
        a = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        print(f"      warning: {f.relative_to(ROOT)} isn't valid JSON, using defaults")
        a = {}
    return a if isinstance(a, dict) else {}


def clip_volumes(audio):
    """{video filename lowercase: volume} from audio.json."""
    out = {}
    for k, v in (audio.get("clips") or {}).items():
        try:
            out[k.lower()] = min(max(float(v), 0.0), 2.0)
        except (TypeError, ValueError):
            pass
    return out


def music_files():
    return sorted((p for p in MUSIC_DIR.glob("*") if p.is_file() and p.suffix.lower() in MUSIC_EXT),
                  key=lambda p: p.name.lower()) if MUSIC_DIR.exists() else []


def movie_music(src: Path, folder_music=None):
    """The movie's music settings for join_segments, or None for no music. audio.json's song wins; with no song
    set, an old music file in the folder (or raw/music.*) is used, like before."""
    a = read_audio(src)
    if "song" in a:
        if not a["song"]:
            return None
        path = MUSIC_DIR / a["song"]
        if not path.is_file():
            print(f"      warning: song '{a['song']}' isn't in music/, building without music")
            return None
    else:
        path = folder_music or next((p for p in RAW.glob("music.*") if p.suffix.lower() in MUSIC_EXT), None)
        if not path:
            return None
    return {"path": path, **music_settings(a)}


def music_settings(a):
    """start, volume and duck from audio.json (defaults filled in, values kept in range)."""
    def num(key, default, lo, hi):
        try:
            return min(max(float(a.get(key, default)), lo), hi)
        except (TypeError, ValueError):
            return default
    return {"start": num("song_start", 0.0, 0.0, 36000.0), "volume": num("music_volume", 1.0, 0.0, 2.0),
            "duck": num("duck", DUCK_AMOUNT, 0.0, 1.0)}


def loudnorm_filter(song: Path):
    """Two-pass loudnorm: measure the song once (cached), then normalize it linearly to MUSIC_LUFS."""
    cache = ROOT / "tools" / "review-cache"
    cache.mkdir(parents=True, exist_ok=True)
    st = song.stat()
    f = cache / f"loudnorm_{re.sub(r'[^A-Za-z0-9]+', '_', song.stem)}_{int(st.st_mtime)}_{st.st_size}_{MUSIC_LUFS}.json"
    target = f"I={MUSIC_LUFS}:TP=-1.5:LRA=11"
    if f.exists():
        meas = json.loads(f.read_text())
    else:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(song), "-af", f"loudnorm={target}:print_format=json",
                            "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr)
        if not m:
            return f"loudnorm={target}"  # couldn't measure: one-pass loudnorm still normalizes
        meas = json.loads(m.group(0))
        f.write_text(json.dumps(meas))
    return (f"loudnorm={target}:measured_I={meas['input_i']}:measured_TP={meas['input_tp']}:"
            f"measured_LRA={meas['input_lra']}:measured_thresh={meas['input_thresh']}:"
            f"offset={meas['target_offset']}:linear=true")


COVER_FILE = "cover.txt"
COVER_VIDEO_AT = 1.0  # seconds into a regular video for its cover frame


def read_cover(folder: Path):
    """The cover file picked in review (<folder>/cover.txt), or None if not set or the file is gone."""
    f = folder / COVER_FILE
    if not f.exists():
        return None
    name = next((ln.strip() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()), "")
    return folder / name if name and (folder / name).is_file() else None


def write_covers(src: Path, dst: Path, items=None):
    """Make media/<folder>/thumb.jpg (16:9) and poster.jpg (2:3). Picks cover.txt, else an old cover.jpg,
    else the first photo (or a frame of the first video). Returns the file used, or None."""
    if items is None:
        items = collect_items(src)[0]
    pic = read_cover(src)
    if pic is None:
        old = next((p for p in src.iterdir() if p.stem.lower() == "cover" and p.suffix.lower() in IMAGE_EXT), None)
        pic = old or next((still for _, _, still in items if still), None) or (items[0][1] if items else None)
    if pic is None:
        return None
    dst.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        img = pic
        if pic.suffix.lower() in VIDEO_EXT:
            img = Path(td) / "grab.jpg"
            frame_from_video(pic, img, min(COVER_VIDEO_AT, probe(pic)[0] / 2))
        make_cover(img, dst / "thumb.jpg", (W, H))
        make_cover(img, dst / "poster.jpg", (400, 600))
    return pic


def item_name(item):
    """How an item is named in order.txt: the photo (HEIC) for stills and Live Photos, else the video."""
    kind, media, still = item
    return (still or media).name


def apply_order(items, order):
    """Put time-ordered items in the order.txt order. Items not in order.txt (like newly sorted
    photos) go right after the nearest earlier item that is listed, still in time order."""
    if not order:
        return items
    pos = {n: i for i, n in enumerate(order)}
    listed = sorted((it for it in items if item_name(it).lower() in pos), key=lambda it: pos[item_name(it).lower()])
    followers, anchor = {}, None
    for it in items:  # time order
        name = item_name(it).lower()
        if name in pos:
            anchor = name
        else:
            followers.setdefault(anchor, []).append(it)
    out = list(followers.get(None, []))
    for it in listed:
        out.append(it)
        out += followers.get(item_name(it).lower(), [])
    return out


def item_time(p: Path):
    """Capture time. Files from `sort` start with it (20260630_190254_...), so that's fast; else read metadata."""
    m = re.match(r"(\d{8}_\d{6})_", p.name)
    if m:
        return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S")
    return capture_time(p)


def collect_items(folder: Path, use_skips=True, use_order=True):
    """Photos and clips in time order (or order.txt order). A photo with a .MOV twin (Live Photo)
    uses the clip. Anything listed in skip.txt is left out."""
    skips = read_skips(folder) if use_skips else set()
    files = [p for p in folder.iterdir() if p.is_file() and p.name.lower() not in skips]
    vids = {p.stem.lower(): p for p in files if p.suffix.lower() in VIDEO_EXT}
    items, music, cover = [], None, None
    for p in files:
        ext = p.suffix.lower()
        if ext in MUSIC_EXT:
            music = p
        elif p.stem.lower() == "cover" and ext in IMAGE_EXT:
            cover = p
        elif ext in IMAGE_EXT:
            twin = vids.get(p.stem.lower())
            items.append(("live", twin, p) if twin else ("still", p, p))
        elif ext in VIDEO_EXT:
            twins = [q for q in files if q.stem.lower() == p.stem.lower() and q.suffix.lower() in IMAGE_EXT]
            if not twins:
                items.append(("video", p, None))
    items.sort(key=lambda t: (item_time(t[2] or t[1]), t[1].name))
    if use_order:
        items = apply_order(items, read_order(folder))
    return items, music, cover


def build_one(m, force=False):
    src = RAW / m["folder"]
    dst = MEDIA / m["folder"]
    if not src.exists() or not any(src.iterdir()):
        print(f"  {m['id']}: no raw/{m['folder']} yet, skipping")
        return
    out = dst / "episode.mp4"
    # includes skip.txt, order.txt, modes.txt, trims.txt and audio.json, so edits trigger a rebuild. cover.txt doesn't (review remakes the thumbnails itself)
    newest = max((p.stat().st_mtime for p in src.iterdir() if p.name.lower() != COVER_FILE), default=0)
    if out.exists() and out.stat().st_mtime > newest and not force:
        print(f"  {m['id']}: up to date")
        return
    items, music, cover = collect_items(src)
    if not items:
        print(f"  {m['id']}: no photos or videos found")
        return
    dst.mkdir(parents=True, exist_ok=True)
    music = movie_music(src, music)  # audio.json song, else an old music file
    vols = clip_volumes(read_audio(src))
    print(f"  {m['id']}: {len(items)} items{' + music: ' + music['path'].name if music else ''} ...", flush=True)

    # decide still vs video for each Live Photo (rule + modes.txt overrides)
    modes = read_modes(src)
    trims = read_trims(src)
    src_durs = [probe(media)[0] if kind != "still" else 0 for kind, media, still in items]
    entries = [{"kind": kind, "vidsecs": video_plan(d, m.get("max_video"), trims.get(media.name.lower()))[3]
                if kind != "still" else None,
                "mode": modes.get(item_name((kind, media, still)).lower()) if kind == "live" else None}
               for (kind, media, still), d in zip(items, src_durs)]
    plan = plan_timeline(entries)
    as_still = sum(1 for e, p in zip(entries, plan) if e["kind"] == "live" and p["use"] == "still")

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        segs, durs, first_frame, rendered = [], [], None, []
        for i, ((kind, media, still), p) in enumerate(zip(items, plan)):
            seg = td / f"seg{i:04d}.mp4"
            try:
                if kind == "still" or p["use"] == "still":
                    frame = td / f"frame{i:04d}.jpg"
                    compose_still(still, frame)
                    seg_still(frame, seg, i, SHORT_LIVE_STILL_SECONDS if kind == "live" else None)
                    first_frame = first_frame or still
                else:
                    seg_video(media, seg, m.get("max_video"), trim=trims.get(media.name.lower()),
                              volume=vols.get(media.name.lower(), 1.0))
                    if first_frame is None and still:
                        first_frame = still
                segs.append(seg)
                durs.append(probe(seg)[0])  # real length, so the crossfade timing lines up
                rendered.append((kind, media, still, p))
            except Exception as e:
                print(f"      skipped {media.name}: {str(e).splitlines()[-1][:120]}")
            if (i + 1) % 10 == 0:
                print(f"      {i + 1}/{len(items)} clips ready", flush=True)
        if not segs:
            print("      nothing rendered")
            return
        print("      joining with crossfades + look ...", flush=True)
        clips = [k == "video" or (k == "live" and p["use"] == "video") for k, _, _, p in rendered]
        # write to episode.tmp.mp4 and swap it in only when finished, so data/serve never see a half-written file
        tmp = dst / "episode.tmp.mp4"
        try:
            total = join_segments(td, segs, durs, tmp, music, clips)
            swap_in(tmp, out)
        finally:
            if tmp.exists():
                tmp.unlink()
        print_timeline(rendered, durs, clips)

        write_covers(src, dst, items)  # thumbnails: cover.txt, else cover.jpg, else the first photo
    conv = f", {as_still} Live Photo(s) shown as stills" if as_still else ""
    print(f"      -> media/{m['folder']}/episode.mp4  ({total:.1f}s{conv})")
    return total, as_still


def print_timeline(rendered, durs, clips):
    """Every item in order: type, total seconds on screen, and fully visible seconds (between crossfades)."""
    n = len(durs)
    xf = [crossfade_between(durs[k - 1], durs[k], clips[k - 1] or clips[k]) for k in range(1, n)]
    print("      timeline:   #  type            total  visible  file")
    for k, ((kind, media, still, p), d) in enumerate(zip(rendered, durs)):
        xin = xf[k - 1] if k else EDGE_FADE
        xout = xf[k] if k < n - 1 else EDGE_FADE
        if kind == "live":
            t = "live -> still" if p["use"] == "still" else "live video"
            if p["use"] != p["default"]:
                t += "*"
        else:
            t = {"still": "still", "video": "regular video"}[kind]
        print(f"               {k + 1:3d}  {t:<15} {d:5.2f}s  {d - xin - xout:5.2f}s   {(still or media).name}")


def cmd_looktest(args):
    """Before/after of one Live Photo frame: no look on the left, look on the right."""
    need_ffmpeg()
    mems = [m for m in read_memories() if not args.only or m["id"] in args.only]
    for m in mems:
        src = RAW / m["folder"]
        if not src.exists():
            continue
        items, _, _ = collect_items(src)
        pick = next((t for t in items if t[0] == "live"), None) or next((t for t in items if t[0] == "video"), None)
        if not pick:
            continue
        out = ROOT / "tools" / "look-test.jpg"
        with tempfile.TemporaryDirectory() as td:
            seg = Path(td) / "seg.mp4"
            dur = seg_video(pick[1], seg)
            g = f"[0:v]split[a][b];[b]{look_filter()}[l];[a][l]hstack"
            run(["ffmpeg", "-y", "-v", "error", "-ss", f"{dur / 2:.2f}", "-i", str(seg),
                 "-filter_complex", g, "-frames:v", "1", "-q:v", "2", str(out)])
        print(f"Saved {out.relative_to(ROOT)}  (left: original, right: look)  from {m['id']} / {pick[1].name}")
        return
    print("No Live Photo or video found to test with.")


# ---------------------------------------------------------------- review (duplicate finder)
REVIEW_PORT = 8001
REVIEW_CACHE = ROOT / "tools" / "review-cache"
DUPE_SECONDS = 15       # items this close in time can be flagged...
DUPE_HASH_DIST = 12     # ...if their picture hashes differ by at most this many bits (of 64)


def _cache_key(p: Path):
    st = p.stat()
    return re.sub(r"[^A-Za-z0-9]+", "_", f"{p.parent.name}_{p.name}_{int(st.st_mtime)}_{st.st_size}")


def _video_frame(src: Path, out: Path, width):
    run(["ffmpeg", "-y", "-v", "error", "-ss", "0.5", "-i", str(src), "-frames:v", "1",
         "-vf", f"scale={width}:-2", "-q:v", "3", str(out)])


def _dhash(img):
    """64-bit 'difference hash': shrink to 9x8 gray, compare each pixel with its right neighbor."""
    g = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = g.tobytes()  # one byte per pixel (grayscale)
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def _prep_item(kind, media, still):
    """Make the thumbnail, hash and length for one item (cached in tools/review-cache/)."""
    pic = still or media            # Live Photo -> its HEIC, regular video -> the video
    key = _cache_key(pic)
    thumb = REVIEW_CACHE / f"{key}.jpg"
    meta_f = REVIEW_CACHE / f"{key}.json"
    if thumb.exists() and meta_f.exists():
        meta = json.loads(meta_f.read_text())
    else:
        if pic.suffix.lower() in VIDEO_EXT:
            _video_frame(pic, thumb, 480)
            with Image.open(thumb) as im:
                h = _dhash(im)
        else:
            with Image.open(pic) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                h = _dhash(im)
                im.thumbnail((480, 480), Image.LANCZOS)
                im.save(thumb, quality=82)
        dur = probe(media)[0] if kind != "still" else 0
        meta = {"hash": h, "dur": dur}
        meta_f.write_text(json.dumps(meta))
    return key, pic, meta


clips_by_key = {}  # review: Live Photo key -> its .MOV, for the play preview
videos_by_key = {}  # review: key -> the video file (Live Photo .MOV or regular video), for the trim player


def make_full_preview(src: Path, out: Path):
    """Full-length H.264 copy of a video at normal speed (so player time = source time, for trimming).
    Chrome can't play the iPhone's HEVC .MOV, so the trim player uses this."""
    tone = ""
    if probe(src)[2] in ("arib-std-b67", "smpte2084") and has_zscale():
        tone = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    tmp = out.with_name(out.stem + ".tmp.mp4")
    # shrink first, then the HDR color fix (about 3x faster than the other way around)
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", f"scale=-2:540,{tone}format=yuv420p",
         "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-g", "15",  # keyframe every 0.5s so scrubbing is snappy
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp)])
    os.replace(tmp, out)


def make_preview(src: Path, out: Path):
    """Small H.264 MP4 of a Live Photo clip the way the build uses it (trimmed, video at LIVE_SPEED, 1x sound)."""
    ss, length, speed, final = video_plan(probe(src)[0])
    tone = ""
    if probe(src)[2] in ("arib-std-b67", "smpte2084") and has_zscale():
        tone = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ss}", "-t", f"{length}", "-i", str(src),
         "-vf", f"{tone}setpts=(PTS-STARTPTS)/{speed},scale=-2:720,format=yuv420p", "-af", "apad",
         "-t", f"{final:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
         "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])


def review_data(quiet=False):
    """Everything the review page needs, plus a lookup of image keys -> files.
    Rescans raw/ every time, so it's called on each page load (thumbnails are cached, so only new files cost time)."""
    global clips_by_key, videos_by_key
    from concurrent.futures import ThreadPoolExecutor
    REVIEW_CACHE.mkdir(parents=True, exist_ok=True)
    files_by_key, movies, clips, vids = {}, [], {}, {}
    for m in read_memories():
        folder = RAW / m["folder"]
        if not folder.exists():
            continue
        items, fmusic, _ = collect_items(folder, use_skips=False, use_order=False)  # time order for dupe check
        if not items:
            continue
        if not quiet:
            print(f"  {m['id']}: {len(items)} items", flush=True)
        skips = read_skips(folder)
        modes = read_modes(folder)
        trims = read_trims(folder)
        audio = read_audio(folder)
        vols = clip_volumes(audio)
        with ThreadPoolExecutor(4) as pool:
            prepped = list(pool.map(lambda t: _prep_item(*t), items))
        out = []
        for (kind, media, still), (key, pic, meta) in zip(items, prepped):
            files_by_key[key] = pic
            if kind == "live":
                clips[key] = media
            if kind != "still":
                vids[key] = media
            trim = trims.get(media.name.lower()) if kind != "still" else None
            names = [media.name] + ([still.name] if still and still != media else [])
            when = item_time(still or media)
            out.append({
                "key": key, "kind": kind, "files": names, "name": (still or media).name,
                "time": when.strftime("%b %d, %I:%M:%S %p"), "ts": when.timestamp(),
                "dur": round(meta["dur"], 1), "srcdur": meta["dur"], "trim": list(trim) if trim else None,
                "vidsecs": round(video_plan(meta["dur"], m.get("max_video"), trim)[3], 3) if kind != "still" else None,
                "mode": modes.get((still or media).name.lower()) if kind == "live" else None,
                "skip": any(n.lower() in skips for n in names), "hash": meta["hash"],
                "vol": vols.get(media.name.lower()) if kind != "still" else None,
            })
        # neighbors close in time AND similar looking -> same group (group number picks the border color)
        group, dupes = 0, 0
        for i, it in enumerate(out):
            it["group"] = None
            if i and it["ts"] - out[i - 1]["ts"] <= DUPE_SECONDS and \
                    bin(it["hash"] ^ out[i - 1]["hash"]).count("1") <= DUPE_HASH_DIST:
                if out[i - 1]["group"] is None:
                    group += 1
                    out[i - 1]["group"] = group
                    dupes += 1
                it["group"] = out[i - 1]["group"]
                dupes += 1
        for it in out:
            del it["hash"]
        pos = {n: i for i, n in enumerate(read_order(folder))}
        if pos:  # same rule as the build: listed items in order, the rest slotted in after their time neighbor
            by_name = {it["name"]: it for it in out}
            fake = [("x", Path(it["name"]), None) for it in out]
            out = [by_name[f[1].name] for f in apply_order(fake, list(pos))]
        cov = read_cover(folder)
        mus = movie_music(folder, fmusic)
        music = {"song": mus["path"].name if mus and mus["path"].parent == MUSIC_DIR else "", **music_settings(audio)}
        movies.append({"id": m["id"], "title": m["title"], "folder": m["folder"], "maxVideo": m.get("max_video"),
                       "music": music, "description": m["description"], "note": m["note"],
                       "flagged": dupes, "items": out, "cover": cov.name if cov else None,
                       "coverJpg": any(p.stem.lower() == "cover" and p.suffix.lower() in IMAGE_EXT for p in folder.iterdir())})
    movies.sort(key=lambda mv: -mv["flagged"])
    clips_by_key = clips  # swap in whole, so a preview request mid-scan still finds its clip
    videos_by_key = vids
    return movies, files_by_key


def cmd_review(args):
    import threading, webbrowser
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    need_ffmpeg()
    print("Making thumbnails (first run takes a minute, then it's cached) ...")
    movies, files_by_key = review_data()
    state = {"movies": movies, "files": files_by_key, "folders": {mv["folder"] for mv in movies}}
    scan_lock = threading.Lock()

    def rescan():
        """Re-read raw/ (new files, skip/order/modes edits) so a page refresh shows them."""
        with scan_lock:
            mv, fk = review_data(quiet=True)
            state.update(movies=mv, files={**state["files"], **fk}, folders={x["folder"] for x in mv})
            return mv

    consts = {"XF": CROSSFADE, "XFCLIP": CROSSFADE_CLIP, "EDGE": EDGE_FADE, "STILL": STILL_SECONDS, "SHORT": SHORT_LIVE_STILL_SECONDS,
              "THR": LIVE_AS_STILL_SECONDS, "LIVEMAX": LIVE_MAX, "LIVETRIM": LIVE_TRIM, "LIVESPEED": LIVE_SPEED}
    song_durs = {}

    def song_list():
        """Files in music/ right now (re-read every time, so new songs show up without a restart)."""
        out = []
        for p in music_files():
            k = (p.name, p.stat().st_mtime)
            if k not in song_durs:
                song_durs[k] = round(probe(p)[0], 1)
            out.append({"name": p.name, "dur": song_durs[k]})
        return out

    def page_for(mv):
        songs = song_list()
        return (REVIEW_HTML.replace("__DATA__", json.dumps(mv).replace("</", "<\\/"))
                .replace("__CONSTS__", json.dumps({**consts, "DUCK": DUCK_AMOUNT}))
                .replace("__MUSIC__", json.dumps(songs).replace("</", "<\\/")))
    lock = threading.Lock()
    data_lock = threading.Lock()
    full_lock = threading.Lock()  # one data step at a time (rebuilds and cover changes both run it)
    build_state = {"state": "idle", "movie": None, "message": "", "length": None}
    csv_lock = threading.Lock()  # text saves only; separate from everything a build uses
    text_data = {"running": False, "again": False}

    def data_soon():
        """Run the data step in the background after a text save. Saves that land while it runs
        are folded into one more run, so typing never queues up a pile of data steps."""
        with lock:
            if text_data["running"]:
                text_data["again"] = True
                return
            text_data["running"] = True

        def worker():
            while True:
                try:
                    run_data()
                    print("  text saved -> data step done", flush=True)
                except Exception as e:
                    print(f"  data step after a text save failed: {e}", flush=True)
                with lock:
                    if not text_data["again"]:
                        text_data["running"] = False
                        return
                    text_data["again"] = False
        threading.Thread(target=worker, daemon=True).start()

    def run_data():
        """The data step (rewrites memories.json). Raises with the error text if it fails."""
        with data_lock:
            d = subprocess.run([sys.executable, str(Path(__file__).resolve()), "data"], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", cwd=ROOT)
        if d.returncode != 0:
            print((d.stdout + d.stderr).rstrip(), flush=True)
            raise RuntimeError(((d.stderr or d.stdout).strip().splitlines() or ["data step failed"])[-1])

    def run_rebuild(mid):
        """Background: build one movie with --force, then the data step. Updates build_state for the page."""
        script = str(Path(__file__).resolve())
        try:
            r = subprocess.run([sys.executable, "-u", script, "build", "--only", mid, "--force"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=ROOT)
            out = r.stdout + r.stderr
            if r.returncode != 0 or "FAILED" in out or "-> media/" not in out:
                tail = [ln.strip() for ln in out.strip().splitlines() if ln.strip()][-3:]
                raise RuntimeError(" | ".join(tail) or "build failed")
            run_data()
            print(out.rstrip(), flush=True)
            mv = next(x for x in read_memories() if x["id"] == mid)
            length = probe(MEDIA / mv["folder"] / "episode.mp4")[0]
            m2 = re.search(r"(\d+) Live Photo\(s\) shown as stills", out)
            with lock:
                build_state.update(state="done", length=round(length, 1),
                                   message=f"{m2.group(1) if m2 else 0} Live Photo(s) as stills")
        except Exception as e:
            with lock:
                build_state.update(state="failed", message=str(e)[:400])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            # only images/previews may be cached; page, status and JSON replies must always be fresh
            self.send_header("Cache-Control", "max-age=86400" if ctype.startswith(("image/", "video/")) else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_ranged(self, f: Path, ctype):
            """Send a file with HTTP Range support, so the browser's video player can seek."""
            size = f.stat().st_size
            rng = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
            try:
                if rng and (rng.group(1) or rng.group(2)):
                    if rng.group(1):
                        start = int(rng.group(1))
                        end = min(int(rng.group(2)), size - 1) if rng.group(2) else size - 1
                    else:
                        start, end = max(size - int(rng.group(2)), 0), size - 1
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    start, end = 0, size - 1
                    self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                with open(f, "rb") as fh:
                    fh.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = fh.read(min(256 * 1024, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass  # the player dropped this request (normal when scrubbing)

        def fail(self, code, msg):
            """Send an error the page can show: {"ok": false, "error": "..."}."""
            self.send(json.dumps({"ok": False, "error": msg}).encode(), "application/json", code)

        def do_GET(self):
            try:
                self._get()
            except Exception as e:  # one bad request shouldn't take the server down
                print(f"  review server error on GET {self.path}: {e}", flush=True)
                try:
                    self.fail(500, f"server error: {e}")
                except Exception:
                    pass

        def do_POST(self):
            try:
                self._post()
            except Exception as e:
                print(f"  review server error on POST {self.path}: {e}", flush=True)
                try:
                    self.fail(500, f"server error: {e}")
                except Exception:
                    pass

        def _get(self):
            path = self.path.split("?")[0]
            if path == "/":
                return self.send(page_for(rescan()).encode("utf-8"), "text/html; charset=utf-8")
            if path == "/status":
                with lock:
                    return self.send(json.dumps(build_state).encode(), "application/json")
            if path == "/songs":  # fresh list of music/ for the song dropdown
                return self.send(json.dumps(song_list()).encode(), "application/json")
            if path == "/profiles-info":
                return self.send(json.dumps(profiles_info()).encode(), "application/json")
            if path.startswith("/profile-current/"):  # the finished assets/profiles/<key>.jpg
                f = PROFILES_OUT / f"{path.rsplit('/', 1)[1]}.jpg"
                if not f.is_file() or f.parent != PROFILES_OUT:
                    return self.fail(404, "no profile picture yet")
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(body)
            if path.startswith("/profile-img/"):  # a raw/profiles/ photo, upright, as JPEG (HEIC too)
                from urllib.parse import unquote
                name = unquote(path.split("/", 2)[2])
                src = next((p for p in profile_images() if p.name == name), None)
                if not src:
                    return self.fail(404, "not in raw/profiles/")
                big = "size=large" in self.path
                REVIEW_CACHE.mkdir(parents=True, exist_ok=True)
                f = REVIEW_CACHE / f"profile_{_cache_key(src)}_{'large' if big else 'thumb'}.jpg"
                if not f.exists():
                    with Image.open(src) as im:
                        im = ImageOps.exif_transpose(im).convert("RGB")
                        im.thumbnail((1600, 1600) if big else (240, 240), Image.LANCZOS)
                        im.save(f, quality=88)
                return self.send(f.read_bytes(), "image/jpeg")
            kind, _, key = path.strip("/").partition("/")
            if kind == "music":  # /music/<song file name>: for the song start preview player
                from urllib.parse import unquote
                f = next((p for p in music_files() if p.name == unquote(key)), None)
                if not f:
                    return self.fail(404, "song not found in music/")
                ctype = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav"}
                return self.send_ranged(f, ctype.get(f.suffix.lower(), "application/octet-stream"))
            if kind == "cover-img":  # /cover-img/<movie id>/thumb or /poster: the built thumbnail, for the crop preview
                mid, _, which = key.partition("/")
                mv = next((x for x in state["movies"] if x["id"] == mid), None)
                f = MEDIA / mv["folder"] / f"{which}.jpg" if mv and which in ("thumb", "poster") else None
                if not f or not f.exists():
                    return self.fail(404, "no thumbnail yet")
                return self.send(f.read_bytes(), "image/jpeg")
            if kind == "full" and key in videos_by_key:  # full-length 1x H.264 copy for the trim player
                f = REVIEW_CACHE / f"{key}_full.mp4"
                with full_lock:  # the player sends several requests at once; make the file only once
                    if not f.exists():
                        make_full_preview(videos_by_key[key], f)
                return self.send_ranged(f, "video/mp4")
            if kind == "preview" and key in clips_by_key:
                f = REVIEW_CACHE / f"{key}_preview.mp4"
                if not f.exists():
                    make_preview(clips_by_key[key], f)
                return self.send(f.read_bytes(), "video/mp4")
            files_by_key = state["files"]
            if kind in ("thumb", "large") and key in files_by_key:
                f = REVIEW_CACHE / (f"{key}.jpg" if kind == "thumb" else f"{key}_large.jpg")
                if not f.exists():
                    src = files_by_key[key]
                    if src.suffix.lower() in VIDEO_EXT:
                        _video_frame(src, f, 1600)
                    else:
                        with Image.open(src) as im:
                            im = ImageOps.exif_transpose(im).convert("RGB")
                            im.thumbnail((1600, 1600), Image.LANCZOS)
                            im.save(f, quality=88)
                return self.send(f.read_bytes(), "image/jpeg")
            self.send(b"not found", "text/plain", 404)

        def _post(self):
            if self.path.split("?")[0] in ("/profile-upload", "/profile-preview", "/profile-save"):
                return self._profile_post(self.path.split("?")[0])
            if self.path not in ("/skip", "/order", "/reset-order", "/mode", "/rebuild", "/cover", "/trim", "/audio", "/text"):
                return self.fail(404, f"unknown request {self.path}")
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            folder, names, skip = body.get("folder"), body.get("files", []), bool(body.get("skip"))
            if folder not in state["folders"]:
                return self.fail(400, f"unknown movie folder {folder!r} (refresh the page?)")
            if any("/" in n or "\\" in n for n in names):
                return self.fail(400, "bad file name")
            d = RAW / folder
            if self.path == "/text":  # body: description and/or note (plain text, line breaks allowed)
                changes = {}
                for col in ("description", "note"):
                    if col in body:
                        if not isinstance(body[col], str) or len(body[col]) > 20000:
                            return self.fail(400, f"bad {col} text")
                        changes[col] = body[col].replace("\r\n", "\n").replace("\r", "\n").strip()
                if not changes:
                    return self.fail(400, "nothing to save")
                mv = next(x for x in state["movies"] if x["folder"] == folder)
                try:
                    with csv_lock:
                        write_csv_text(mv["id"], changes)
                except PermissionError:
                    return self.fail(500, "memories.csv is locked (open in Excel?). Close it and type again")
                except KeyError as e:
                    return self.fail(400, str(e))
                mv.update(changes)
                data_soon()  # site picks it up in a few seconds; never waits on a build
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/audio":
                # body: set = {song, song_start, music_volume, duck} (any of them), and/or
                # clip = video file name + volume (0..2, null = back to normal). Merged into audio.json.
                changes, clip = body.get("set") or {}, body.get("clip")
                songs = {p.name for p in music_files()}
                clean = {}
                for k, v in changes.items():
                    if k == "song":
                        if v not in songs and v != "":
                            return self.fail(400, f"song {v!r} isn't in music/")
                        clean[k] = v
                    elif k in ("song_start", "music_volume", "duck"):
                        try:
                            v = float(v)
                        except (TypeError, ValueError):
                            return self.fail(400, f"bad {k}")
                        lo, hi = {"song_start": (0, 36000), "music_volume": (0, 2), "duck": (0, 1)}[k]
                        if not lo <= v <= hi:
                            return self.fail(400, f"{k} has to be between {lo} and {hi}")
                        clean[k] = round(v, 3)
                    else:
                        return self.fail(400, f"unknown setting {k!r}")
                if clip is not None:
                    if "/" in clip or "\\" in clip or not (d / clip).is_file() or Path(clip).suffix.lower() not in VIDEO_EXT:
                        return self.fail(400, "that clip isn't a video in this movie")
                    vol = body.get("volume")
                    if vol is not None:
                        try:
                            vol = float(vol)
                        except (TypeError, ValueError):
                            return self.fail(400, "bad clip volume")
                        if not 0 <= vol <= 2:
                            return self.fail(400, "clip volume has to be 0% to 200%")
                with lock:
                    a = read_audio(d)
                    a.update(clean)
                    if clip is not None:
                        cl = {k: v for k, v in (a.get("clips") or {}).items() if k.lower() != clip.lower()}
                        if vol is not None and abs(vol - 1) > 1e-6:
                            cl[clip] = round(vol, 3)
                        a["clips"] = cl
                    if not a.get("clips"):
                        a.pop("clips", None)
                    f = d / AUDIO_FILE
                    if a:
                        f.write_text(json.dumps(a, indent=2) + "\n", encoding="utf-8")
                    elif f.exists():
                        f.unlink()
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/mode":  # body: files = [heic name], mode = "still" / "video" / null (back to the rule)
                mode = body.get("mode")
                if mode not in (None, "still", "video") or len(names) != 1:
                    return self.fail(400, "bad still/video request")
                with lock:
                    f = d / MODES_FILE
                    old = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
                    # keep every other item's line as-is, drop this item's old line, add the new one
                    lines = [ln.strip() for ln in old
                             if ln.strip() and ln.strip().rsplit(None, 1)[0].lower() != names[0].lower()]
                    if mode:
                        lines.append(f"{names[0]} {mode}")
                    if lines:
                        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    elif f.exists():
                        f.unlink()
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/trim":  # body: files = [video name], start/end in seconds, or both null to clear
                start, end = body.get("start"), body.get("end")
                if len(names) != 1 or not (d / names[0]).is_file() or Path(names[0]).suffix.lower() not in VIDEO_EXT:
                    return self.fail(400, "can't trim that file (not a video, or not found)")
                clear = start is None and end is None
                if not clear:
                    try:
                        start, end = float(start), float(end)
                    except (TypeError, ValueError):
                        return self.fail(400, "bad trim times")
                    if not (0 <= start < end):
                        return self.fail(400, "the start has to be before the end")
                with lock:
                    f = d / TRIMS_FILE
                    old = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
                    lines = [ln.strip() for ln in old
                             if ln.strip() and ln.strip().rsplit(None, 2)[0].lower() != names[0].lower()]
                    if not clear:
                        lines.append(f"{names[0]} {start:.3f} {end:.3f}")
                    if lines:
                        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    elif f.exists():
                        f.unlink()
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/cover":  # body: files = [photo/HEIC name, or a regular video's name]
                if len(names) != 1 or not (d / names[0]).is_file() or \
                        Path(names[0]).suffix.lower() not in IMAGE_EXT | VIDEO_EXT:
                    return self.fail(400, f"can't use {names[:1]} as a cover (file not found?)")
                with lock:
                    (d / COVER_FILE).write_text(names[0] + "\n", encoding="utf-8")
                # just the thumbnails + data, no movie rebuild
                try:
                    write_covers(d, MEDIA / folder)
                except Exception as e:
                    return self.fail(500, f"saved the pick, but making the thumbnails failed: {e}")
                try:
                    run_data()
                except Exception as e:
                    print(f"  cover for {folder}: data step failed: {e}", flush=True)
                    return self.fail(500, f"thumbnails made, but the data step failed: {e}")
                print(f"  cover for {folder}: {names[0]}", flush=True)
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/rebuild":
                mv = next(x for x in state["movies"] if x["folder"] == folder)
                with lock:
                    if build_state["state"] == "building":
                        return self.fail(409, f"another movie is still building ({build_state['movie']}), "
                                              "wait for it to finish")
                    build_state.update(state="building", movie=mv["id"], message="", length=None)
                threading.Thread(target=run_rebuild, args=(mv["id"],), daemon=True).start()
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/order":
                with lock:
                    (d / ORDER_FILE).write_text("\n".join(names) + "\n", encoding="utf-8")
                return self.send(b'{"ok": true}', "application/json")
            if self.path == "/reset-order":
                with lock:
                    if (d / ORDER_FILE).exists():
                        (d / ORDER_FILE).unlink()
                return self.send(b'{"ok": true}', "application/json")
            with lock:
                current = [ln.strip() for ln in (d / SKIP_FILE).read_text(encoding="utf-8").splitlines()
                           if ln.strip()] if (d / SKIP_FILE).exists() else []
                low = {n.lower() for n in names}
                kept = [n for n in current if n.lower() not in low]
                if skip:
                    kept += names
                if kept:
                    (d / SKIP_FILE).write_text("\n".join(kept) + "\n", encoding="utf-8")
                elif (d / SKIP_FILE).exists():
                    (d / SKIP_FILE).unlink()
            self.send(json.dumps({"ok": True, "skipped": len(kept)}).encode(), "application/json")

    def profiles_info():
        """Everything the Profiles section needs: each profile's settings and every photo in raw/profiles/."""
        saved = read_profile_settings()
        profs = []
        for key, bird in profile_list():
            out = PROFILES_OUT / f"{key}.jpg"
            profs.append({"key": key, "name": key.capitalize(), "bird": bird, "settings": profile_settings(key, saved),
                          "t": int(out.stat().st_mtime) if out.exists() else None})
        imgs = []
        for p in profile_images():
            try:
                w, h = oriented_size(p)
            except Exception:
                continue  # not a readable image
            imgs.append({"file": p.name, "w": w, "h": h})
        return {"profiles": profs, "images": imgs, "defaultBrightness": PROFILE_BRIGHTNESS}

    profile_lock = threading.Lock()

    def _profile_post(self, path):
        """Profiles section: upload a photo, render a preview, or save (profiles.json + the JPG + data)."""
        n = int(self.headers.get("Content-Length", 0))
        if path == "/profile-upload":  # body: the raw image file; ?name=<original file name>
            from urllib.parse import urlparse, parse_qs
            name = Path(parse_qs(urlparse(self.path).query).get("name", [""])[0]).name
            stem, ext = Path(name).stem, Path(name).suffix.lower()
            if ext not in IMAGE_EXT or not stem:
                return self.fail(400, f"can't use {name!r}: pick a JPG, PNG or HEIC photo")
            if n <= 0 or n > 80 * 1024 * 1024:
                return self.fail(400, "that file is empty or too big (80 MB max)")
            data = self.rfile.read(n)
            stem = re.sub(r"[^\w\- .]+", "_", stem).strip() or "photo"
            PROFILES_DIR.mkdir(parents=True, exist_ok=True)
            with profile_lock:
                dest, i = PROFILES_DIR / f"{stem}{ext}", 2
                while dest.exists():  # never overwrite a photo that's already there
                    dest, i = PROFILES_DIR / f"{stem}-{i}{ext}", i + 1
                tmp = dest.with_name(dest.name + ".upload")
                tmp.write_bytes(data)
                try:
                    with Image.open(tmp) as im:
                        im.load()
                except Exception:
                    tmp.unlink()
                    return self.fail(400, "that file isn't a photo Pillow can open")
                os.replace(tmp, dest)
            print(f"  profile photo added: raw/profiles/{dest.name}", flush=True)
            return self.send(json.dumps({"ok": True, "file": dest.name}).encode(), "application/json")
        body = json.loads(self.rfile.read(n) or b"{}")
        key = body.get("profile")
        birds = dict(profile_list())
        if key not in birds:
            return self.fail(400, f"unknown profile {key!r}")
        want = {"file": body.get("file"), "box": body.get("box"), "brightness": body.get("brightness"),
                "grade": body.get("grade", True)}
        if want["file"] not in {p.name for p in profile_images()}:
            return self.fail(400, "that photo isn't in raw/profiles/")
        s = profile_settings(key, {key: want})  # fills in / clamps everything
        if path == "/profile-preview":
            from io import BytesIO
            buf = BytesIO()
            render_profile(s, birds[key]).save(buf, "JPEG", quality=88)
            return self.send(buf.getvalue(), "image/jpeg")
        with profile_lock:
            allp = read_profile_settings()
            allp[key] = {"file": s["file"], "box": s["box"], "brightness": round(s["brightness"], 3), "grade": s["grade"]}
            PROFILES_FILE.write_text(json.dumps(allp, indent=2) + "\n", encoding="utf-8")
            try:
                make_profile(key, birds[key], s)
            except Exception as e:
                return self.fail(500, f"settings saved, but making the picture failed: {e}")
        try:
            run_data()  # new ?v= for the photo in memories.json
        except Exception as e:
            return self.fail(500, f"picture made, but the data step failed: {e}")
        print(f"  profile {key}: {s['file']} box {s['box']} brightness {s['brightness']} grade {s['grade']}", flush=True)
        return self.send(json.dumps({"ok": True, "settings": allp[key]}).encode(), "application/json")

    Handler._profile_post = _profile_post
    srv = ThreadingHTTPServer(("127.0.0.1", REVIEW_PORT), Handler)
    url = f"http://localhost:{REVIEW_PORT}"
    total_flags = sum(mv["flagged"] for mv in movies)
    print(f"\nReview page ready: {url}   ({len(movies)} movies, {total_flags} items flagged as possible duplicates)")
    print("Clicks save straight to raw/<movie>/skip.txt and order.txt. Press Ctrl+C here to stop the server.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


REVIEW_HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Nestflix review</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { margin: 0; background: #141414; color: #eee; font: 14px/1.4 "Segoe UI", Helvetica, Arial, sans-serif; }
  header { position: sticky; top: 0; z-index: 5; background: #000c; backdrop-filter: blur(6px); padding: 12px 24px; display: flex; gap: 16px; align-items: baseline; }
  header h1 { margin: 0; font-size: 20px; color: #e50914; letter-spacing: .04em; }
  header span { color: #aaa; }
  main { padding: 12px 24px 80px; }
  details { background: #1c1c1c; border-radius: 8px; margin: 12px 0; }
  summary { cursor: pointer; padding: 12px 16px; font-size: 16px; display: flex; gap: 14px; align-items: baseline; flex-wrap: wrap; }
  summary b { font-size: 17px; }
  .stat { color: #bbb; }
  .flag { color: #ffb020; }
  .custom { color: #6cc4ff; font-size: 13px; }
  .reset { font-size: 12px; padding: 4px 10px; background: #2a2a2a; color: #ddd; border: 1px solid #555; border-radius: 4px; cursor: pointer; }
  .reset:hover { border-color: #aaa; }
  .grid { display: flex; flex-wrap: wrap; gap: 12px; padding: 4px 16px 18px; align-items: flex-start; }
  .item { width: 170px; position: relative; cursor: grab; }
  .item.dragging { opacity: .35; }
  .item img { width: 170px; height: 170px; object-fit: cover; border-radius: 6px; display: block; cursor: zoom-in; background: #333; border: 3px solid transparent; box-sizing: border-box; }
  .item.dupe img { border-color: var(--dc); }
  .dupetag { position: absolute; top: 6px; right: 6px; background: var(--dc); color: #000; font-size: 11px; font-weight: 800; padding: 2px 6px; border-radius: 4px; }
  .badge { position: absolute; top: 6px; left: 6px; background: #000b; color: #fff; font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px; }
  .badge.video { background: #e50914cc; }
  .badge.short { background: #ffb020; color: #000; }
  .modebtn { width: 100%; padding: 4px; margin-bottom: 4px; border: 1px solid #555; background: #22303a; color: #cfe8ff; border-radius: 4px; cursor: pointer; font-size: 12px; }
  .modebtn.still { background: #3a2f1c; color: #ffd98a; }
  .modebtn.override { border-color: #6cc4ff; box-shadow: inset 0 0 0 1px #6cc4ff; }
  .modebtn:hover { filter: brightness(1.2); }
  .rebuild { font-size: 12px; padding: 4px 10px; background: #e50914; color: #fff; border: 0; border-radius: 4px; cursor: pointer; }
  .rebuild:disabled { background: #555; cursor: default; }
  .bstat { font-size: 13px; color: #ccc; }
  .bstat.ok { color: #7ee081; } .bstat.bad { color: #ff6b6b; } .bstat.busy { color: #ffb020; }
  .meta { font-size: 11px; color: #999; margin: 4px 0; }
  .skipbtn { width: 100%; padding: 5px; border: 1px solid #555; background: #2a2a2a; color: #ddd; border-radius: 4px; cursor: pointer; }
  .skipbtn:hover { border-color: #aaa; }
  .item.skipped img { opacity: .25; filter: grayscale(1); }
  .item.skipped::after { content: "\2715"; position: absolute; top: 0; left: 0; width: 170px; height: 170px; display: flex; align-items: center; justify-content: center; font-size: 80px; color: #e50914; pointer-events: none; }
  .item.skipped .skipbtn { background: #e50914; border-color: #e50914; color: #fff; }
  #dropline { position: fixed; width: 4px; background: #6cc4ff; border-radius: 2px; box-shadow: 0 0 10px #6cc4ff; pointer-events: none; display: none; z-index: 8; }
  #ov { position: fixed; inset: 0; background: #000e; z-index: 10; display: none; align-items: center; justify-content: center; flex-direction: column; }
  #ov.on { display: flex; }
  #ov > img, #ov video { max-width: 92vw; max-height: 74vh; object-fit: contain; }
  #ov.withprev > img, #ov.withprev video { max-height: 58vh; }
  #ov video { display: none; }
  #ov.playing video { display: block; } #ov.playing > img { display: none; }
  .coverbadge { position: absolute; top: 140px; left: 6px; background: #f5c518; color: #000; font-size: 11px; font-weight: 800; padding: 2px 6px; border-radius: 4px; }
  .coverbadge.auto { background: #f5c51899; }
  .item.iscover img { border-color: #f5c518; }
  #ov .setcover { background: #f5c518; color: #000; font-weight: 700; border-color: #f5c518; }
  #ov .setcover:disabled { opacity: .6; cursor: default; }
  #ov .covprev { margin-top: 10px; display: none; gap: 16px; align-items: flex-end; color: #bbb; font-size: 12px; }
  #ov.withprev .covprev { display: flex; }
  #ov .covprev figure { margin: 0; text-align: center; }
  #ov .covprev img { display: block; height: 120px; width: auto; border: 1px solid #555; border-radius: 4px; background: #222; }
  #ov .playbtn { background: #fff; color: #000; font-weight: 700; }
  #ov .trimbar { display: none; margin-top: 8px; gap: 10px; align-items: center; flex-wrap: wrap; justify-content: center; }
  #ov.playing.cantrim .trimbar { display: flex; }
  #ov .trimbar button { padding: 6px 14px; background: #2a2a2a; color: #eee; border: 1px solid #666; border-radius: 4px; cursor: pointer; }
  #ov .trimbar button:hover { border-color: #ccc; }
  #ov .trimbar .tstart, #ov .trimbar .tend { background: #1d3a2a; border-color: #4caf50; }
  #ov .tinfo { color: #ccc; font-size: 13px; }
  #ov .trimtrack { display: none; position: relative; width: min(92vw, 720px); height: 10px; margin-top: 8px; background: #333; border-radius: 5px; overflow: hidden; }
  #ov.playing.cantrim .trimtrack { display: block; }
  #ov .trimtrack .range { position: absolute; top: 0; bottom: 0; background: #4caf50; }
  #ov .trimtrack .head { position: absolute; top: -2px; bottom: -2px; width: 2px; background: #fff; }
  #ov .playbtn[hidden] { display: none; }
  #ov .cap { margin-top: 10px; color: #ccc; }
  #ov .movebtns { margin-top: 10px; display: flex; gap: 10px; }
  #ov .movebtns button { padding: 6px 14px; background: #2a2a2a; color: #eee; border: 1px solid #666; border-radius: 4px; cursor: pointer; }
  #ov .movebtns button:hover { border-color: #ccc; }
  #ov .nav { position: absolute; top: 50%; font-size: 48px; color: #fff; cursor: pointer; padding: 20px; user-select: none; }
  #ov .prev { left: 10px; } #ov .next { right: 10px; }
  #ov .close { position: absolute; top: 14px; right: 22px; font-size: 34px; cursor: pointer; }
  #ov.skipped > img { opacity: .35; }
  .audiobar { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: center; padding: 0 16px 12px; font-size: 13px; color: #ccc; }
  .audiobar select, .audiobar input[type=number] { background: #2a2a2a; color: #eee; border: 1px solid #555; border-radius: 4px; padding: 4px 6px; }
  .audiobar input[type=number] { width: 70px; }
  .audiobar audio { height: 32px; width: 260px; }
  .audiobar button { font-size: 12px; padding: 4px 10px; background: #2a2a2a; color: #ddd; border: 1px solid #555; border-radius: 4px; cursor: pointer; }
  .audiobar button:hover { border-color: #aaa; }
  .audiobar label { display: inline-flex; gap: 6px; align-items: center; }
  .audiobar .val { min-width: 38px; color: #fff; }
  .audiobar.nomusic .needsong { opacity: .35; pointer-events: none; }
  #profsec { margin: 12px 24px 0; }
  .pcards { display: flex; gap: 22px; padding: 4px 16px 16px; flex-wrap: wrap; }
  .pcard { display: flex; flex-direction: column; align-items: center; gap: 6px; }
  .pcard img { width: 150px; height: 150px; border-radius: 6px; object-fit: cover; background: #333; border: 3px solid transparent; }
  .pcard.on img { border-color: #6cc4ff; }
  .pcard .file { font-size: 11px; color: #888; max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .peditor { display: flex; gap: 24px; padding: 0 16px 18px; flex-wrap: wrap; align-items: flex-start; }
  .peditor[hidden] { display: none; }
  .pcol { display: flex; flex-direction: column; gap: 10px; }
  .phead { display: flex; gap: 10px; align-items: center; }
  .pthumbs { display: flex; gap: 8px; flex-wrap: wrap; max-width: 640px; }
  .pthumbs img { width: 72px; height: 72px; object-fit: cover; border-radius: 4px; cursor: pointer; border: 2px solid transparent; background: #333; }
  .pthumbs img.on { border-color: #6cc4ff; }
  .pstage { position: relative; display: inline-block; user-select: none; touch-action: none; line-height: 0; }
  .pstage img { max-width: min(640px, 60vw); max-height: 62vh; display: block; }
  .pbox { position: absolute; border: 2px solid #fff; box-shadow: 0 0 0 9999px rgba(0,0,0,.55); cursor: move; box-sizing: border-box; }
  .pstage { overflow: hidden; }
  .phandle { position: absolute; right: -7px; bottom: -7px; width: 16px; height: 16px; background: #fff; border-radius: 3px; cursor: nwse-resize; }
  .pside label { display: flex; gap: 8px; align-items: center; font-size: 13px; color: #ccc; }
  .pside input[type=range] { width: 200px; }
  .pprev { position: relative; width: 220px; height: 220px; border-radius: 6px; overflow: hidden; background: #333; }
  .pprev canvas, .pprev img { position: absolute; inset: 0; width: 100%; height: 100%; }
  .pprev img { display: none; } .pprev.exact img { display: block; }
  .pbtn { font-size: 12px; padding: 4px 10px; background: #2a2a2a; color: #ddd; border: 1px solid #555; border-radius: 4px; cursor: pointer; }
  .psave { font-size: 13px; padding: 6px 18px; background: #e50914; color: #fff; border: 0; border-radius: 4px; cursor: pointer; }
  .psave:disabled { background: #555; cursor: default; }
  .pbtns { display: flex; gap: 10px; align-items: center; }
  .textbar { display: flex; flex-wrap: wrap; gap: 14px; padding: 0 16px 14px; }
  .textbar .tf { display: flex; flex-direction: column; gap: 4px; flex: 1 1 320px; font-size: 13px; color: #ccc; }
  .textbar .tf.note { flex: 2 1 420px; }
  .textbar textarea { background: #222; color: #eee; border: 1px solid #555; border-radius: 4px; padding: 8px 10px; font: 14px/1.45 "Segoe UI", Helvetica, Arial, sans-serif; resize: vertical; }
  .textbar textarea:focus { outline: none; border-color: #6cc4ff; }
  .textbar .tfhead { display: flex; gap: 10px; align-items: baseline; }
  .textbar .count { color: #888; font-size: 12px; }
  .textbar .count.long { color: #ffb020; }
  .textbar .saved { margin-left: auto; font-size: 12px; color: #7ee081; }
  .textbar .saved.busy { color: #ffb020; } .textbar .saved.bad { color: #ff6b6b; }
  .spk { position: absolute; top: 140px; right: 6px; background: #000b; color: #fff; font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px; }
  .spk.muted { background: #e50914cc; }
  #ov .volbar { display: none; margin-top: 8px; gap: 10px; align-items: center; color: #ccc; font-size: 13px; }
  #ov.cantrim .volbar { display: flex; }
  #ov .volbar button { padding: 6px 14px; background: #2a2a2a; color: #eee; border: 1px solid #666; border-radius: 4px; cursor: pointer; }
  #ov .volbar button.on { background: #e50914; border-color: #e50914; color: #fff; }
  #ov .volbar input { width: 220px; }
  .ok { position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%); background: #2e7d32; padding: 8px 16px; border-radius: 6px; display: none; z-index: 20; }
  .err { position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%); background: #e50914; padding: 8px 16px; border-radius: 6px; display: none; z-index: 20; }
</style></head>
<body>
<header><h1>NESTFLIX REVIEW</h1><span>Drag to reorder. Click a photo to see it big (left/right arrows to flip, Esc to close). Everything saves right away.</span></header>
<details id="profsec" open><summary><b>Profiles</b><span class="stat">The pictures on the "Who's nesting?" screen. Pick a photo, drag the square to crop, Save.</span></summary>
  <div class="pcards" id="pcards"></div>
  <div class="peditor" id="peditor" hidden>
    <div class="pcol">
      <div class="phead"><b id="pe-title"></b> <span class="stat">Choose photo:</span>
        <button class="pbtn" id="pe-add">+ Add photo</button><input type="file" id="pe-file" accept="image/*,.heic,.heif" hidden></div>
      <div class="pthumbs" id="pe-thumbs"></div>
      <div class="pstage" id="pe-stage"><img id="pe-img" alt="" draggable="false"><div class="pbox" id="pe-box"><div class="phandle" id="pe-handle"></div></div></div>
    </div>
    <div class="pcol pside">
      <div class="pprev"><canvas id="pe-canvas" width="400" height="400"></canvas><img id="pe-exact" alt=""></div>
      <div class="stat" id="pe-prevnote">Live preview</div>
      <label>Size <input type="range" id="pe-size" min="10" max="100" step="1"></label>
      <label>Brightness <input type="range" id="pe-bright" min="0.6" max="2" step="0.05"><span class="val" id="pe-brightv"></span></label>
      <label><input type="checkbox" id="pe-grade"> Warm tint</label>
      <div class="pbtns"><button class="psave" id="pe-save">Save</button><button class="pbtn" id="pe-cancel">Close</button><span class="bstat" id="pe-status"></span></div>
    </div>
  </div>
</details>
<main id="main"></main>
<div id="dropline"></div>
<div id="ov"><span class="close">&times;</span><span class="nav prev">&#8249;</span><img><div class="cap"></div>
<video controls playsinline preload="auto"></video>
  <div class="trimtrack" title="green = the part the movie uses"><div class="range"></div><div class="head"></div></div>
  <div class="trimbar"><button class="tstart">Set start</button><button class="tend">Set end</button><button class="tclear">Clear trim</button><span class="tinfo"></span></div>
  <div class="volbar"><span>Clip volume</span><button class="vmute">Mute</button><input class="cvol" type="range" min="0" max="200" step="5"><span class="cvolv"></span></div>
  <div class="movebtns"><button data-move="-1">&#8592; Move earlier</button><button class="playbtn" hidden>&#9654; Play clip</button><button class="ovmode"></button><button class="setcover">Set as cover</button><button data-move="1">Move later &#8594;</button></div>
  <div class="covprev"><figure><img class="cp-thumb" alt=""><figcaption>thumb (16:9)</figcaption></figure><figure><img class="cp-poster" alt=""><figcaption>poster (2:3)</figcaption></figure><span>Cover crops as they'll look on the site</span></div>
  <span class="nav next">&#8250;</span></div>
<div class="ok" id="ok"></div>
<div class="err" id="err">Couldn't save. Is the review server still running?</div>
<script>
const MOVIES = __DATA__;
let SONGS = __MUSIC__;  // files in music/: {name, dur}, refreshed when the dropdown is hovered or focused
const C = __CONSTS__;  // CROSSFADE, EDGE_FADE, STILL_SECONDS, SHORT_LIVE_STILL_SECONDS, LIVE_AS_STILL_SECONDS
const XF = C.XF;
const f1 = (s) => `${s.toFixed(1)}s`;
const xfBetween = (a, b, clip) => Math.min(clip ? C.XFCLIP : C.XF, Math.min(a, b) / 3);

// Same logic as plan_timeline() in nestflix.py: decides still vs video for each Live Photo
// (fully visible time = length minus crossfade in and out) and fills it.p with the timing.
function plan(mv) {
  const items = mv.items.filter((i) => !i.skip), n = items.length;
  mv.items.forEach((i) => (i.p = null));
  const use = items.map((i) => (i.kind === "live" ? i.mode || "video" : i.kind));
  const secsOf = (k) => { const i = items[k]; return i.kind === "still" ? C.STILL : i.kind === "live" && use[k] === "still" ? C.SHORT : i.vidsecs; };
  const isClip = (k) => items[k].kind === "video" || (items[k].kind === "live" && use[k] === "video");
  let secs, xf;
  for (;;) {
    secs = items.map((_, k) => secsOf(k));
    xf = []; for (let k = 1; k < n; k++) xf.push(xfBetween(secs[k - 1], secs[k], isClip(k - 1) || isClip(k)));
    let changed = false;
    items.forEach((i, k) => {
      if (i.kind === "live" && !i.mode && use[k] === "video") {
        const xin = k ? xf[k - 1] : C.EDGE, xout = k < n - 1 ? xf[k] : C.EDGE;
        if (secs[k] - xin - xout < C.THR) { use[k] = "still"; changed = true; }
      }
    });
    if (!changed) break;
  }
  items.forEach((i, k) => {
    const p = { use: use[k], secs: secs[k] };
    if (i.kind === "live") {
      const v = i.vidsecs;
      const vin = k ? xfBetween(secs[k - 1], v, true) : C.EDGE, vout = k < n - 1 ? xfBetween(v, secs[k + 1], true) : C.EDGE;
      p.vidVisible = v - vin - vout;
      p.def = p.vidVisible < C.THR ? "still" : "video";
    }
    i.p = p;
  });
  const total = Math.max(0, secs.reduce((a, b) => a + b, 0) - xf.reduce((a, b) => a + b, 0));
  return { n, total, asStill: items.filter((i, k) => i.kind === "live" && use[k] === "still").length };
}
// Same as video_plan() in nestflix.py: seconds this clip fills in the movie (trim, then max_video; Live Photos slowed).
function vidSecs(mv, it) {
  const dur = it.srcdur;
  let len;
  if (it.trim) { const a = Math.min(Math.max(it.trim[0], 0), dur), b = Math.min(Math.max(it.trim[1], a), dur); len = Math.max(b - a, 0.1); }
  if (dur <= C.LIVEMAX) {
    if (!it.trim) { const cut = Math.min(C.LIVETRIM, dur * 0.1); len = Math.max(dur - 2 * cut, 0.1); }
    return len / C.LIVESPEED;
  }
  if (!it.trim) len = dur;
  if (mv.maxVideo) len = Math.min(len, mv.maxVideo);
  return len;
}
const COLORS = ["#ffb020", "#ff6fb5", "#7ee081", "#6cc4ff", "#c79bff", "#ff8a5c"];
const fmt = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const byId = (id) => MOVIES.find((m) => m.id === id);
MOVIES.forEach((mv) => { mv.custom = mv.items.some((it, i) => i && it.ts < mv.items[i - 1].ts); });

function stats(mv) {
  const r = plan(mv);
  const st = r.asStill ? ` &middot; ${r.asStill} Live as still` : "";
  return `<span class="stat">${r.n} of ${mv.items.length} items &middot; about ${fmt(r.total)}${st}</span>`;
}

function liveBadge(i) {
  if (!i.p) return '<span class="badge">LIVE</span>';
  const short = i.p.vidVisible < C.THR;
  return `<span class="badge${short ? " short" : ""}" title="fully visible time as video">LIVE ${f1(i.p.vidVisible)}${i.trim ? " (trimmed)" : ""}</span>`;
}
function modeLabel(i) {
  const u = i.p ? i.p.use : i.mode || "video";
  return `${u === "still" ? "Still" : "Video"} ${i.mode ? "(your pick)" : "(auto)"}`;
}
function card(mv, i, idx) {
  const badge = i.kind === "live" ? liveBadge(i)
    : i.kind === "video" ? `<span class="badge video">VIDEO ${i.trim ? `${fmt(i.trim[1] - i.trim[0])} (trimmed)` : fmt(i.dur)}</span>` : "";
  const u = i.p ? i.p.use : i.mode || "video";
  const modeBtn = i.kind === "live" && !i.skip
    ? `<button class="modebtn ${u}${i.mode ? " override" : ""}" title="Click to switch. Matching the auto choice clears your pick.">${modeLabel(i)}</button>` : "";
  const dupe = i.group !== null;
  const cov = coverName(mv) === i.name;
  const covBadge = cov ? `<span class="coverbadge${mv.cover ? "" : " auto"}" title="${mv.cover ? "your pick" : "auto: first photo"}">COVER${mv.cover ? "" : " (auto)"}</span>` : "";
  const style = dupe ? ` style="--dc:${COLORS[(i.group - 1) % COLORS.length]}"` : "";
  const spk = i.vol === null || i.vol === undefined ? ""
    : i.vol === 0 ? '<span class="spk muted" title="clip muted">&#128263; muted</span>'
    : `<span class="spk" title="clip volume">&#128265; ${Math.round(i.vol * 100)}%</span>`;
  return `<div class="item${i.skip ? " skipped" : ""}${dupe ? " dupe" : ""}${cov ? " iscover" : ""}"${style} draggable="true" data-m="${esc(mv.id)}" data-i="${idx}">
    <img loading="lazy" draggable="false" src="/thumb/${i.key}" alt="">${badge}${covBadge}${spk}${dupe ? '<span class="dupetag">dupe?</span>' : ""}
    <div class="meta">${esc(i.time)}</div>${modeBtn}
    <button class="skipbtn">${i.skip ? "Skipped" : "Skip"}</button></div>`;
}

function headInner(mv) {
  const flag = mv.flagged ? `<span class="flag">${mv.flagged} possible duplicates</span>` : "";
  const custom = mv.custom ? '<span class="custom">custom order</span>' : "";
  const b = buildState, mine = b.movie === mv.id;
  let bs = "";
  if (mine && b.state === "building") bs = '<span class="bstat busy">building...</span>';
  else if (mine && b.state === "done") bs = `<span class="bstat ok">built: ${fmt(b.length)} (${esc(b.message)})</span>`;
  else if (mine && b.state === "failed") bs = `<span class="bstat bad">failed: ${esc(b.message)}</span>`;
  const cv = mv.coverMsg ? `<span class="bstat ok">${esc(mv.coverMsg)}</span>` : "";
  return `<b>${esc(mv.title)}</b>${stats(mv)}${flag}${custom}<span style="margin-left:auto"></span>${cv}${bs}
    <button class="rebuild"${b.state === "building" ? " disabled" : ""}>Rebuild this movie</button><button class="reset">Reset to time order</button>`;
}

// Per movie music settings (raw/<folder>/audio.json). Not redrawn by refresh(), so the song player keeps playing.
const songOptions = (cur) => [`<option value="">No music</option>`]
  .concat(SONGS.map((s) => `<option value="${esc(s.name)}"${s.name === cur ? " selected" : ""}>${esc(s.name)} (${fmt(s.dur)})</option>`))
  .concat(cur && !SONGS.some((s) => s.name === cur) ? [`<option value="${esc(cur)}" selected>${esc(cur)} (missing from music/)</option>`] : [])
  .join("");
async function refreshSongs(sel) {  // re-read music/ so new songs show up without restarting the server
  if (refreshSongs.busy) return;
  refreshSongs.busy = true;
  try {
    const list = await (await fetch("/songs", { cache: "no-store" })).json();
    if (Array.isArray(list) && JSON.stringify(list) !== JSON.stringify(SONGS)) {
      SONGS = list;
      document.querySelectorAll(".audiobar select.song").forEach((s) => {
        if (s === document.activeElement && s !== sel) return;
        const mv = byId(s.closest(".audiobar").dataset.m);
        s.innerHTML = songOptions(mv.music.song);
      });
    }
  } catch (e) {}
  refreshSongs.busy = false;
}
document.addEventListener("pointerenter", (e) => { if (e.target.matches && e.target.matches("select.song")) refreshSongs(e.target); }, true);
document.addEventListener("focusin", (e) => { if (e.target.matches && e.target.matches("select.song")) refreshSongs(e.target); });

function audioBar(mv) {
  const m = mv.music;
  return `<div class="audiobar${m.song ? "" : " nomusic"}" data-m="${esc(mv.id)}">
    <label>&#9835; Song <select class="song">${songOptions(m.song)}</select></label>
    <label class="needsong">Start at <input class="sstart" type="number" min="0" step="0.1" value="${m.start}"> s</label>
    <audio class="splayer needsong" controls preload="none"${m.song ? ` src="/music/${encodeURIComponent(m.song)}"` : ""}></audio>
    <button class="setstart needsong">Set start to current position</button>
    <label class="needsong">Music volume <input class="mvol" type="range" min="0" max="200" step="5" value="${Math.round(m.volume * 100)}"><span class="val">${Math.round(m.volume * 100)}%</span></label>
    <label class="needsong" title="How much the music dips under clip sound">Ducking <input class="duck" type="range" min="0" max="100" step="5" value="${Math.round(m.duck * 100)}"><span class="val">${Math.round(m.duck * 100)}%</span></label>
  </div>`;
}
async function saveAudio(mv, set) {
  return post("/audio", { folder: mv.folder, files: [], set });
}
const barOf = (el) => { const b = el.closest(".audiobar"); return b ? { bar: b, mv: byId(b.dataset.m) } : null; };
function cueSong(bar, mv) {  // put the preview player at the song start
  const a = bar.querySelector(".splayer");
  if (a.readyState >= 1) a.currentTime = mv.music.start;
  else a.onloadedmetadata = () => { a.currentTime = mv.music.start; };
}
document.addEventListener("play", (e) => {  // first play: jump to the song start
  const b = e.target.classList && e.target.classList.contains("splayer") && barOf(e.target);
  if (b && !e.target.dataset.cued) { e.target.dataset.cued = "1"; if (e.target.currentTime < 0.5) e.target.currentTime = b.mv.music.start; }
}, true);
document.addEventListener("input", (e) => {  // live slider labels
  const b = barOf(e.target);
  if (b && e.target.type === "range") e.target.nextElementSibling.textContent = `${e.target.value}%`;
  if (e.target.classList.contains("cvol")) ov.querySelector(".cvolv").textContent = `${e.target.value}%`;
});
document.addEventListener("change", async (e) => {
  if (e.target.classList.contains("cvol") && cur) { setClipVol(+e.target.value / 100); return; }
  const b = barOf(e.target);
  if (!b) return;
  const { bar, mv } = b, t = e.target, m = mv.music;
  if (t.classList.contains("song")) {
    if (!(await saveAudio(mv, { song: t.value }))) { t.value = m.song; return; }
    m.song = t.value;
    bar.classList.toggle("nomusic", !m.song);
    const a = bar.querySelector(".splayer");
    a.pause(); delete a.dataset.cued;
    if (m.song) { a.src = `/music/${encodeURIComponent(m.song)}`; cueSong(bar, mv); } else a.removeAttribute("src");
    showOk(`${mv.title}: ${m.song || "no music"}`);
  } else if (t.classList.contains("sstart")) {
    const v = Math.max(0, +t.value || 0);
    if (!(await saveAudio(mv, { song_start: v }))) { t.value = m.start; return; }
    m.start = v; t.value = v; cueSong(bar, mv);
  } else if (t.classList.contains("mvol")) {
    if (await saveAudio(mv, { music_volume: +t.value / 100 })) m.volume = +t.value / 100;
  } else if (t.classList.contains("duck")) {
    if (await saveAudio(mv, { duck: +t.value / 100 })) m.duck = +t.value / 100;
  }
});

// Description + "A note from Justin" (tools/memories.csv). Saves a moment after typing stops, and on click-away.
const DESC_LONG = 160;  // past this the hero blurb gets long (1 to 2 sentences reads best)
const countText = (t) => `${t.length} characters${t.length > DESC_LONG ? " (long for the banner, 1 to 2 sentences reads best)" : ""}`;
function textBar(mv) {
  const d = mv.description || "", n = mv.note || "";
  return `<div class="textbar" data-m="${esc(mv.id)}">
    <label class="tf"><span class="tfhead">Description <span class="count${d.length > DESC_LONG ? " long" : ""}">${countText(d)}</span><span class="saved"></span></span>
      <textarea data-col="description" rows="3" placeholder="One or two sentences, shown on cards, the banner and the details popup">${esc(d)}</textarea></label>
    <label class="tf note"><span class="tfhead">A note from Justin <span class="saved"></span></span>
      <textarea data-col="note" rows="6" placeholder="A longer personal message, shown only in the details popup">${esc(n)}</textarea></label>
  </div>`;
}
function saveTextSoon(ta, now) {
  clearTimeout(ta._t);
  if (now) return saveText(ta);
  ta._t = setTimeout(() => saveText(ta), 900);
}
async function saveText(ta) {
  const mv = byId(ta.closest(".textbar").dataset.m), col = ta.dataset.col, val = ta.value;
  if (val.trim() === (mv[col] || "").trim()) return;
  const st = ta.closest(".tf").querySelector(".saved");
  st.className = "saved busy"; st.textContent = "Saving...";
  const r = await send("/text", { folder: mv.folder, files: [], [col]: val });
  if (!r.ok) { st.className = "saved bad"; st.textContent = "Not saved"; showErr(r.error); return; }
  mv[col] = val.trim();
  if (ta.value === val) { st.className = "saved"; st.textContent = "Saved"; }
  else saveTextSoon(ta);  // kept typing while it saved
}
document.addEventListener("input", (e) => {
  const ta = e.target.closest && e.target.closest(".textbar textarea");
  if (!ta) return;
  if (ta.dataset.col === "description") {
    const c = ta.closest(".tf").querySelector(".count");
    c.textContent = countText(ta.value); c.classList.toggle("long", ta.value.length > DESC_LONG);
  }
  const st = ta.closest(".tf").querySelector(".saved");
  st.className = "saved busy"; st.textContent = "Editing...";
  saveTextSoon(ta);
});
document.addEventListener("focusout", (e) => {
  const ta = e.target.closest && e.target.closest(".textbar textarea");
  if (ta) saveTextSoon(ta, true);
});
window.addEventListener("beforeunload", () => {
  document.querySelectorAll(".textbar textarea").forEach((ta) => { if (ta._t) saveText(ta); });
});

let buildState = { state: "idle" };
function section(mv) {
  return `<details open data-m="${esc(mv.id)}"><summary>${headInner(mv)}</summary>${audioBar(mv)}${textBar(mv)}
    <div class="grid" data-m="${esc(mv.id)}">${mv.items.map((it, idx) => card(mv, it, idx)).join("")}</div></details>`;
}
function render() { document.getElementById("main").innerHTML = MOVIES.map(section).join(""); }
function refresh(mv) {
  const d = document.querySelector(`details[data-m="${CSS.escape(mv.id)}"]`);
  d.querySelector("summary").innerHTML = headInner(mv);
  d.querySelector(".grid").innerHTML = mv.items.map((it, idx) => card(mv, it, idx)).join("");
}

// POST to the review server. Returns {ok, error}; error is the server's own message when it sent one.
async function send(url, body) {
  try {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    let data = {};
    try { data = await r.json(); } catch (e) {}
    if (!r.ok) return { ok: false, error: data.error || `server said ${r.status} ${r.statusText}` };
    return { ok: true };
  } catch (e) {
    return { ok: false, error: "can't reach the review server (is it still running?)" };
  }
}
function showErr(msg) {
  const err = document.getElementById("err");
  err.textContent = `Couldn't save: ${msg}`;
  err.style.display = "block"; clearTimeout(showErr.t); showErr.t = setTimeout(() => (err.style.display = "none"), 6000);
}
async function post(url, body) {
  const r = await send(url, body);
  if (!r.ok) showErr(r.error);
  return r.ok;
}

// Which item the thumbnails come from: cover.txt, else (no old cover.jpg) the first photo that isn't skipped,
// else the first video. Same rule as write_covers() in nestflix.py.
function coverName(mv) {
  if (mv.cover) return mv.cover;
  if (mv.coverJpg) return null;
  const live = mv.items.filter((i) => !i.skip);
  const first = live.find((i) => i.kind !== "video") || live[0];
  return first ? first.name : null;
}
function showOk(msg) {
  const ok = document.getElementById("ok");
  ok.textContent = msg;
  ok.style.display = "block"; clearTimeout(showOk.t); showOk.t = setTimeout(() => (ok.style.display = "none"), 4000);
}
async function setCover(mv, idx) {
  const it = mv.items[idx];
  const b = ov.querySelector(".setcover");
  b.textContent = "Making thumbnails..."; b.disabled = true;
  const r = await send("/cover", { folder: mv.folder, files: [it.name] });
  if (!r.ok) { showErr(r.error); if (cur) show(); return; }
  mv.cover = it.name; mv.coverT = Date.now(); mv.coverMsg = "cover updated";
  refresh(mv);
  showOk(`${mv.title}: cover updated`);
  if (cur && cur.mv === mv) show();
}

async function toggle(mv, idx) {
  const it = mv.items[idx];
  if (!(await post("/skip", { folder: mv.folder, files: it.files, skip: !it.skip }))) return;
  it.skip = !it.skip;
  refresh(mv);
  if (cur && cur.mv === mv && cur.idx === idx) show();
}

async function toggleMode(mv, idx) {
  const it = mv.items[idx];
  const now = it.p ? it.p.use : it.mode || "video";
  const want = now === "still" ? "video" : "still";
  const old = it.mode;
  it.mode = null; plan(mv);                       // what would the rule pick on its own?
  const next = want === it.p.def ? null : want;   // matching the rule = no override needed
  it.mode = old;
  if (!(await post("/mode", { folder: mv.folder, files: [it.name], mode: next }))) return;
  it.mode = next;
  refresh(mv);
  if (cur && cur.mv === mv) show();
}

async function rebuild(mv) {
  if (buildState.state === "building") return;
  buildState = { state: "building", movie: mv.id };
  MOVIES.forEach(refresh);
  const r = await send("/rebuild", { folder: mv.folder, files: [] });
  if (!r.ok) {
    await poll();  // get the server's real state (maybe another movie is building)
    if (buildState.state !== "building") buildState = { state: "failed", movie: mv.id, message: r.error };
    else buildState.message = r.error;
    MOVIES.forEach(refresh);
    if (buildState.state === "building") showErr(r.error);
    return;
  }
  poll();
}
async function poll() {
  try { buildState = await (await fetch("/status", { cache: "no-store" })).json(); } catch (e) {}
  MOVIES.forEach(refresh);
  if (buildState.state === "building") setTimeout(poll, 1500);
}

async function moveItem(mv, from, to) {
  // to = index in the list *before* removing, i.e. "put it in front of item #to"
  if (to === from || to === from + 1) return from;
  const before = mv.items.slice();
  const [it] = mv.items.splice(from, 1);
  const at = to > from ? to - 1 : to;
  mv.items.splice(at, 0, it);
  mv.custom = true;
  refresh(mv);
  if (!(await post("/order", { folder: mv.folder, files: mv.items.map((i) => i.name) }))) {
    mv.items = before; refresh(mv); return from;
  }
  return at;
}

async function resetOrder(mv) {
  if (!(await post("/reset-order", { folder: mv.folder, files: [] }))) return;
  mv.items.sort((a, b) => a.ts - b.ts || a.name.localeCompare(b.name));
  mv.custom = false;
  refresh(mv);
}

/* ---- drag and drop ---- */
const line = document.getElementById("dropline");
let drag = null, target = null;
function dropSpot(grid, x, y) {
  // find the item under the pointer (or closest in its row) and which side of it we're on
  const els = [...grid.querySelectorAll(".item")];
  let best = null, bestD = Infinity;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (y < r.top - 8 || y > r.bottom + 8) continue;
    const d = x < r.left ? r.left - x : x > r.right ? x - r.right : 0;
    if (d < bestD) { bestD = d; best = el; }
  }
  if (!best) return null;
  const r = best.getBoundingClientRect();
  const after = x > r.left + r.width / 2;
  return { idx: +best.dataset.i + (after ? 1 : 0), x: after ? r.right + 4 : r.left - 8, top: r.top, h: r.height };
}
document.addEventListener("dragstart", (e) => {
  const el = e.target.closest && e.target.closest(".item");
  if (!el) return;
  drag = { mv: byId(el.dataset.m), idx: +el.dataset.i, el };
  el.classList.add("dragging");
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", el.dataset.i);
});
document.addEventListener("dragover", (e) => {
  if (!drag) return;
  const grid = e.target.closest && e.target.closest(".grid");
  if (!grid || grid.dataset.m !== drag.mv.id) { line.style.display = "none"; target = null; return; }
  e.preventDefault();
  target = dropSpot(grid, e.clientX, e.clientY);
  if (!target) { line.style.display = "none"; return; }
  Object.assign(line.style, { display: "block", left: `${target.x}px`, top: `${target.top}px`, height: `${target.h}px` });
});
document.addEventListener("drop", (e) => {
  if (!drag) return;
  e.preventDefault();
  if (target) moveItem(drag.mv, drag.idx, target.idx);
});
document.addEventListener("dragend", () => {
  if (drag) drag.el.classList.remove("dragging");
  drag = null; target = null; line.style.display = "none";
});

/* ---- big view ---- */
let cur = null;
const ov = document.getElementById("ov");
const vid = ov.querySelector("video");
function show() {
  const it = cur.mv.items[cur.idx];
  const src = `/large/${it.key}`;
  if (!ov.querySelector(":scope > img").src.endsWith(src)) { ov.classList.remove("playing"); vid.pause(); vid.removeAttribute("src"); }
  ov.querySelector(":scope > img").src = src;
  ov.querySelector(".playbtn").hidden = it.kind === "still";
  ov.classList.toggle("cantrim", it.kind === "video" || (it.kind === "live" && !!it.p && it.p.use === "video"));
  trimUI();
  volUI();
  const mb = ov.querySelector(".ovmode");
  mb.hidden = it.kind !== "live" || it.skip;
  if (it.kind === "live") mb.textContent = modeLabel(it);
  const kind = it.kind === "live" ? (it.p ? `LIVE ${f1(it.p.vidVisible)} visible` : "LIVE") : it.kind === "video" ? `VIDEO ${fmt(it.dur)}` : "PHOTO";
  ov.querySelector(".cap").textContent = `${cur.mv.title}  |  ${cur.idx + 1} / ${cur.mv.items.length}  |  ${kind}  |  ${it.time}${it.group !== null ? "  |  dupe?" : ""}${it.skip ? "  |  SKIPPED" : ""}`;
  const isCov = coverName(cur.mv) === it.name;
  const sc = ov.querySelector(".setcover");
  sc.disabled = isCov && !!cur.mv.cover;
  sc.textContent = isCov && cur.mv.cover ? "\u2605 This is the cover" : "Set as cover";
  const prev = isCov && !!cur.mv.coverT;  // crop previews once a cover was set in this session
  ov.classList.toggle("withprev", prev);
  if (prev) {
    ov.querySelector(".cp-thumb").src = `/cover-img/${encodeURIComponent(cur.mv.id)}/thumb?t=${cur.mv.coverT}`;
    ov.querySelector(".cp-poster").src = `/cover-img/${encodeURIComponent(cur.mv.id)}/poster?t=${cur.mv.coverT}`;
  }
  ov.querySelector('[data-move="-1"]').disabled = cur.idx === 0;
  ov.querySelector('[data-move="1"]').disabled = cur.idx === cur.mv.items.length - 1;
  ov.classList.toggle("skipped", it.skip);
  ov.classList.add("on");
}
function step(d) { if (!cur) return; cur.idx = (cur.idx + d + cur.mv.items.length) % cur.mv.items.length; show(); }
/* ---- trimming ---- */
const ts = (s) => `${Math.floor(s / 60)}:${(s % 60).toFixed(1).padStart(4, "0")}`;
function trimUI() {
  if (!cur) return;
  const it = cur.mv.items[cur.idx];
  if (it.kind === "still") return;
  const dur = it.srcdur;
  const info = ov.querySelector(".tinfo");
  const inMovie = it.p && it.p.use === "video" || it.kind === "video" ? ` (${f1(vidSecs(cur.mv, it))} in the movie)` : "";
  info.textContent = it.trim
    ? `Trim: ${ts(it.trim[0])} to ${ts(it.trim[1])} = ${f1(it.trim[1] - it.trim[0])} of ${f1(dur)}${inMovie}`
    : `No trim: whole clip, ${f1(dur)}${inMovie}`;
  const [a, b] = it.trim || [0, dur];
  const r = ov.querySelector(".trimtrack .range");
  r.style.left = `${(a / dur) * 100}%`; r.style.width = `${((b - a) / dur) * 100}%`;
  ov.querySelector(".trimtrack .head").style.left = `${Math.min((vid.currentTime || 0) / dur, 1) * 100}%`;
}
vid.addEventListener("timeupdate", trimUI);
async function saveTrim(range) {
  const mv = cur.mv, it = mv.items[cur.idx];
  const body = { folder: mv.folder, files: [it.files[0]], start: range ? range[0] : null, end: range ? range[1] : null };
  if (!(await post("/trim", body))) return;
  it.trim = range;
  it.vidsecs = vidSecs(mv, it);
  refresh(mv);  // re-plans the movie, so the length estimate updates
  if (cur && cur.mv === mv) show();
}
function setTrim(which) {
  const it = cur.mv.items[cur.idx], t = Math.round(vid.currentTime * 1000) / 1000, dur = it.srcdur;
  const [a, b] = it.trim || [0, dur];
  const range = which === "start" ? [t, b] : [a, t];
  if (range[1] - range[0] < 0.2) { showErr(which === "start" ? "the start has to be before the end" : "the end has to be after the start"); return; }
  saveTrim(range[0] <= 0.001 && range[1] >= dur - 0.001 ? null : range);  // the whole clip = no trim
}

/* ---- clip volume (audio.json "clips") ---- */
function volUI() {
  if (!cur) return;
  const it = cur.mv.items[cur.idx];
  if (it.kind === "still") return;
  const v = it.vol === null || it.vol === undefined ? 1 : it.vol;
  ov.querySelector(".cvol").value = Math.round(v * 100);
  ov.querySelector(".cvolv").textContent = `${Math.round(v * 100)}%`;
  const mb = ov.querySelector(".vmute");
  mb.classList.toggle("on", v === 0); mb.textContent = v === 0 ? "Muted (click to unmute)" : "Mute";
  vid.muted = v === 0; vid.volume = Math.min(v, 1);  // the preview player can't go over 100%
}
async function setClipVol(v) {
  const mv = cur.mv, it = mv.items[cur.idx];
  v = Math.round(v * 100) / 100;
  if (!(await post("/audio", { folder: mv.folder, files: [], clip: it.files[0], volume: v === 1 ? null : v }))) { volUI(); return; }
  if (v > 0) it.lastVol = v;
  it.vol = v === 1 ? null : v;
  refresh(mv);
  if (cur && cur.mv === mv) show();
}

function closeOv() { ov.classList.remove("on", "playing"); vid.pause(); vid.removeAttribute("src"); cur = null; }
function playClip() {
  const it = cur.mv.items[cur.idx];
  ov.querySelector(".playbtn").textContent = "Loading...";
  // full-length, normal-speed H.264 copy (made on first click), so the player's time = the original's time
  vid.src = `/full/${it.key}`;
  vid.onloadedmetadata = () => { if (it.trim) vid.currentTime = it.trim[0]; trimUI(); };
  vid.oncanplay = () => { ov.querySelector(".playbtn").innerHTML = "&#9654; Play clip"; };
  vid.onerror = () => { ov.querySelector(".playbtn").textContent = "Couldn't make preview"; };
  ov.classList.add("playing");
  vid.play().catch(() => {});
}

document.addEventListener("click", async (e) => {
  const rb = e.target.closest(".rebuild");
  if (rb) { e.preventDefault(); rebuild(byId(rb.closest("details").dataset.m)); return; }
  if (e.target.closest(".playbtn") && cur) { playClip(); return; }
  if (e.target.closest(".ovmode") && cur) { toggleMode(cur.mv, cur.idx); return; }
  if (e.target.closest(".setcover") && cur) { setCover(cur.mv, cur.idx); return; }
  if (e.target.closest(".tstart") && cur) { setTrim("start"); return; }
  if (e.target.closest(".tend") && cur) { setTrim("end"); return; }
  if (e.target.closest(".tclear") && cur) { saveTrim(null); return; }
  if (e.target.closest(".vmute") && cur) {
    const it = cur.mv.items[cur.idx];
    setClipVol(it.vol === 0 ? it.lastVol || 1 : 0); return;
  }
  const ss = e.target.closest(".setstart");
  if (ss) {
    const { bar, mv } = barOf(ss), a = bar.querySelector(".splayer"), inp = bar.querySelector(".sstart");
    const t = Math.round(a.currentTime * 10) / 10;
    if (await saveAudio(mv, { song_start: t })) { mv.music.start = t; inp.value = t; showOk(`${mv.title}: song starts at ${fmt(t)}`); }
    return;
  }
  const reset = e.target.closest(".reset");
  if (reset) { e.preventDefault(); resetOrder(byId(reset.closest("details").dataset.m)); return; }
  const mb = e.target.closest("[data-move]");
  if (mb && cur) {
    const d = +mb.dataset.move, c = cur;
    c.idx = await moveItem(c.mv, c.idx, d < 0 ? c.idx - 1 : c.idx + 2);
    if (cur === c) show();
    return;
  }
  const item = e.target.closest(".item");
  if (item) {
    const mv = byId(item.dataset.m), idx = +item.dataset.i;
    if (e.target.closest(".skipbtn")) toggle(mv, idx);
    else if (e.target.closest(".modebtn")) toggleMode(mv, idx);
    else if (e.target.tagName === "IMG") { cur = { mv, idx }; show(); }
    return;
  }
  if (e.target.closest(".prev")) step(-1);
  else if (e.target.closest(".next")) step(1);
  else if (e.target === ov || e.target.closest(".close")) closeOv();
});
document.addEventListener("keydown", (e) => {
  if (!cur) return;
  if (e.target.tagName === "INPUT" && e.key !== "Escape") return;  // arrows move the volume slider, not the photo
  if (e.key === "ArrowLeft") step(-1);
  else if (e.key === "ArrowRight") step(1);
  else if (e.key === "Escape") closeOv();
});
/* ---- Profiles (raw/profiles/profiles.json -> assets/profiles/<name>.jpg) ---- */
const $id = (i) => document.getElementById(i);
let PINFO = null, PE = null;  // PE: the profile being edited {prof, file, w, h, box: [x, y, size], brightness, grade}
async function loadProfiles() {
  try { PINFO = await (await fetch("/profiles-info", { cache: "no-store" })).json(); } catch (e) { return; }
  $id("pcards").innerHTML = PINFO.profiles.map((p) => `<div class="pcard${PE && PE.prof.key === p.key ? " on" : ""}" data-k="${esc(p.key)}">
    <img src="/profile-current/${encodeURIComponent(p.key)}?t=${p.t || 0}" alt="">
    <b>${esc(p.name)}</b><span class="file">${esc(p.settings ? p.settings.file : "no photo yet")}</span>
    <button class="pbtn pedit">Edit</button></div>`).join("");
}
function openEditor(key) {
  const prof = PINFO.profiles.find((p) => p.key === key);
  const s = prof.settings || { file: PINFO.images[0] && PINFO.images[0].file, box: null, brightness: PINFO.defaultBrightness, grade: true };
  PE = { prof, brightness: s.brightness, grade: s.grade };
  $id("pe-title").textContent = prof.name;
  $id("pe-bright").value = PE.brightness; $id("pe-brightv").textContent = `${(+PE.brightness).toFixed(2)}x`;
  $id("pe-grade").checked = PE.grade;
  $id("pe-status").textContent = ""; $id("pe-status").className = "bstat";
  $id("peditor").hidden = false;
  document.querySelectorAll(".pcard").forEach((c) => c.classList.toggle("on", c.dataset.k === key));
  if (s.file) selectFile(s.file, s.box); else { $id("pe-thumbs").innerHTML = "No photos in raw/profiles/ yet. Use + Add photo."; }
}
function selectFile(file, box) {
  const info = PINFO.images.find((i) => i.file === file);
  if (!info) return;
  PE.file = file; PE.w = info.w; PE.h = info.h;
  const m = Math.min(info.w, info.h);
  PE.box = box ? box.slice() : [(info.w - m) * 0.5, (info.h - m) * 0.4, m];  // default: biggest square, a bit above the middle
  $id("pe-thumbs").innerHTML = PINFO.images.map((i) => `<img src="/profile-img/${encodeURIComponent(i.file)}" title="${esc(i.file)}" data-f="${esc(i.file)}"${i.file === file ? ' class="on"' : ""} alt="">`).join("");
  const img = $id("pe-img");
  img.onload = () => { layoutBox(); drawPreview(); };
  img.src = `/profile-img/${encodeURIComponent(file)}?size=large`;
}
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
function scale() { return $id("pe-img").clientWidth / PE.w; }  // screen px per photo px
function layoutBox() {
  if (!PE || !PE.box) return;
  const [x, y, s] = PE.box, k = scale(), b = $id("pe-box").style;
  b.left = `${x * k}px`; b.top = `${y * k}px`; b.width = b.height = `${s * k}px`;
  $id("pe-size").value = Math.round((s / Math.min(PE.w, PE.h)) * 100);
}
function drawPreview() {  // instant rough preview (crop + brightness); the exact one (grade + bird) follows
  const img = $id("pe-img"), cv = $id("pe-canvas"), ctx = cv.getContext("2d");
  if (!img.naturalWidth) return;
  const k = img.naturalWidth / PE.w, [x, y, s] = PE.box;
  ctx.filter = `brightness(${PE.brightness})`;
  ctx.clearRect(0, 0, 400, 400);
  ctx.drawImage(img, x * k, y * k, s * k, s * k, 0, 0, 400, 400);
  $id("pe-canvas").parentElement.classList.remove("exact");
  $id("pe-prevnote").textContent = "Live preview (rough, final one loading...)";
  clearTimeout(drawPreview.t); drawPreview.t = setTimeout(exactPreview, 350);
}
function peBody() { return { profile: PE.prof.key, file: PE.file, box: PE.box.map((v) => Math.round(v * 10) / 10), brightness: PE.brightness, grade: PE.grade }; }
async function exactPreview() {
  const body = JSON.stringify(peBody()), token = (exactPreview.n = (exactPreview.n || 0) + 1);
  try {
    const r = await fetch("/profile-preview", { method: "POST", headers: { "Content-Type": "application/json" }, body });
    if (!r.ok || token !== exactPreview.n) return;
    const url = URL.createObjectURL(await r.blob()), ex = $id("pe-exact");
    ex.onload = () => { if (token !== exactPreview.n) return; ex.parentElement.classList.add("exact"); $id("pe-prevnote").textContent = "Final picture (as the site will show it)"; };
    if (ex.src.startsWith("blob:")) URL.revokeObjectURL(ex.src);
    ex.src = url;
  } catch (e) {}
}
// drag the square to move it, drag the corner to resize it
let pdrag = null;
$id("pe-box").addEventListener("pointerdown", (e) => {
  e.preventDefault();
  pdrag = { mode: e.target.id === "pe-handle" ? "size" : "move", sx: e.clientX, sy: e.clientY, box: PE.box.slice(), k: scale() };
  $id("pe-box").setPointerCapture(e.pointerId);
});
$id("pe-box").addEventListener("pointermove", (e) => {
  if (!pdrag) return;
  const dx = (e.clientX - pdrag.sx) / pdrag.k, dy = (e.clientY - pdrag.sy) / pdrag.k, [x, y, s] = pdrag.box;
  if (pdrag.mode === "move") PE.box = [clamp(x + dx, 0, PE.w - s), clamp(y + dy, 0, PE.h - s), s];
  else PE.box = [x, y, clamp(s + Math.max(dx, dy), Math.min(PE.w, PE.h) * 0.1, Math.min(PE.w - x, PE.h - y))];
  layoutBox(); drawPreview();
});
$id("pe-box").addEventListener("pointerup", () => { pdrag = null; });
$id("pe-size").addEventListener("input", (e) => {  // resize around the middle of the square
  const [x, y, s] = PE.box, n = (+e.target.value / 100) * Math.min(PE.w, PE.h), cx = x + s / 2, cy = y + s / 2;
  PE.box = [clamp(cx - n / 2, 0, PE.w - n), clamp(cy - n / 2, 0, PE.h - n), n];
  layoutBox(); drawPreview();
});
$id("pe-bright").addEventListener("input", (e) => { PE.brightness = +e.target.value; $id("pe-brightv").textContent = `${PE.brightness.toFixed(2)}x`; drawPreview(); });
$id("pe-grade").addEventListener("change", (e) => { PE.grade = e.target.checked; drawPreview(); });
$id("pe-thumbs").addEventListener("click", (e) => { const f = e.target.dataset && e.target.dataset.f; if (f) selectFile(f, null); });
$id("pcards").addEventListener("click", (e) => { const c = e.target.closest(".pcard"); if (c) openEditor(c.dataset.k); });
$id("pe-cancel").addEventListener("click", () => { PE = null; $id("peditor").hidden = true; document.querySelectorAll(".pcard").forEach((c) => c.classList.remove("on")); });
$id("pe-add").addEventListener("click", () => $id("pe-file").click());
$id("pe-file").addEventListener("change", async (e) => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  const st = $id("pe-status"); st.className = "bstat busy"; st.textContent = `Adding ${f.name}...`;
  try {
    const r = await fetch(`/profile-upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    await loadProfiles();
    st.className = "bstat ok"; st.textContent = `Added ${d.file}`;
    if (PE) selectFile(d.file, null);
  } catch (err) { st.className = "bstat bad"; st.textContent = `Couldn't add it: ${err.message}`; }
});
$id("pe-save").addEventListener("click", async () => {
  const b = $id("pe-save"), st = $id("pe-status");
  b.disabled = true; st.className = "bstat busy"; st.textContent = "Saving + making the picture...";
  const r = await send("/profile-save", peBody());
  b.disabled = false;
  if (!r.ok) { st.className = "bstat bad"; st.textContent = r.error; return; }
  st.className = "bstat ok"; st.textContent = "Saved. Site updated (refresh it to see).";
  const key = PE.prof.key;
  await loadProfiles();
  PE.prof = PINFO.profiles.find((p) => p.key === key);
});
window.addEventListener("resize", layoutBox);
loadProfiles();

render();
poll();  // pick up a build that's still running from before a page reload
</script></body></html>
"""


# ---------------------------------------------------------------- serve (local preview)
def cmd_serve(args):
    """Static file server for the site with HTTP Range support, so videos stream and seeking works."""
    import mimetypes
    from functools import partial
    from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
    mimetypes.add_type("video/mp4", ".mp4")
    mimetypes.add_type("application/json", ".json")

    class RangeHandler(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def end_headers(self):
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-cache")  # always check for a fresh build
            super().end_headers()

        def send_head(self):
            rng = self.headers.get("Range")
            path = self.translate_path(self.path)
            if not rng or not os.path.isfile(path):
                return super().send_head()
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            size = os.path.getsize(path)
            if not m or (not m.group(1) and not m.group(2)):
                return super().send_head()
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:  # "bytes=-500" = last 500 bytes
                start, end = max(size - int(m.group(2)), 0), size - 1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return None
            f = open(path, "rb")
            f.seek(start)
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Last-Modified", self.date_time_string(os.path.getmtime(path)))
            self.end_headers()
            self._remaining = end - start + 1
            return f

        def copyfile(self, source, outputfile):
            left = getattr(self, "_remaining", None)
            if left is None:
                return super().copyfile(source, outputfile)
            try:
                while left > 0:
                    chunk = source.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    outputfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass  # browser stopped this request (normal when seeking)
            finally:
                self._remaining = None

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), partial(RangeHandler, directory=str(ROOT)))
    print(f"Serving {ROOT} at http://localhost:{args.port}  (Range requests on, Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


def cmd_build(args):
    need_ffmpeg()
    if pillow_heif is None:
        print("Note: pillow-heif not installed, so .HEIC photos will fail. Run:  pip install pillow-heif")
    mems = read_memories()
    if args.only:
        mems = [m for m in mems if m["id"] in args.only]
    print(f"Building {len(mems)} episode(s) ...")
    for m in mems:
        try:
            build_one(m, force=args.force)
        except Exception as e:
            print(f"  {m['id']}: FAILED\n{e}")
    print("\nNext:  python tools/nestflix.py data")


# ---------------------------------------------------------------- data
def cmd_data(args):
    mems = read_memories()
    data = json.loads(DATA_PATH.read_text(encoding="utf-8")) if DATA_PATH.exists() else {}
    have_probe = shutil.which("ffprobe") is not None
    # minutes from the last data run, kept if a video can't be read right now
    old_minutes = {e.get("id"): e.get("minutes") for e in data.get("movies", [])}
    for s in data.get("series", {}).get("seasons", []):
        old_minutes.update({e.get("id"): e.get("minutes") for e in s.get("episodes", [])})
    seasons, movies = {}, []
    for m in mems:
        media = MEDIA / m["folder"]
        entry = {
            "id": m["id"], "title": m["title"], "description": m["description"],
            "date": m["start"].strftime("%Y-%m-%d") if m["start"] else "",
            "tags": m["tags"], "folder": m["folder"],
        }
        if m["rating"]:
            entry["rating"] = m["rating"]
        if m["note"]:
            entry["note"] = m["note"]  # "A note from Justin", shown only in the details popup
        ep = media / "episode.mp4"
        if ep.exists():
            entry["video"] = f"media/{m['folder']}/episode.mp4"  # ?v= gets added below with the other files
            if have_probe:
                try:
                    entry["minutes"] = max(1, round(probe(ep)[0] / 60))
                except Exception as e:  # one unreadable video shouldn't stop the whole data step
                    if old_minutes.get(m["id"]):
                        entry["minutes"] = old_minutes[m["id"]]
                    print(f"  warning: couldn't read {ep.relative_to(ROOT)} ({str(e).splitlines()[0][:150]}), "
                          f"{'kept the old minutes' if 'minutes' in entry else 'left minutes out'}")
        for name in ("thumb", "poster"):
            if (media / f"{name}.jpg").exists():
                entry[name] = f"media/{m['folder']}/{name}.jpg"
        if m["season"] is None:
            movies.append(entry)
        else:
            entry["episode"] = m["episode"]
            seasons.setdefault(m["season"], []).append(entry)
    series = data.setdefault("series", {})
    labels = {s.get("number"): s.get("label", "") for s in series.get("seasons", [])}
    series["seasons"] = [
        {"number": n, "label": labels.get(n, ""), "episodes": sorted(eps, key=lambda e: e["episode"])}
        for n, eps in sorted(seasons.items())
    ]
    data["movies"] = movies
    data = version_paths(data)
    DATA_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    n_eps = sum(len(s["episodes"]) for s in series["seasons"])
    print(f"memories.json updated: {len(series['seasons'])} seasons, {n_eps} episodes, {len(movies)} movies.")
    v = stamp_index()
    print(f"index.html: style.css, app.js and memories.json now load with ?v={v}")


def version_paths(node):
    """Cache busting: every path in memories.json that points to a real file (media/..., assets/...) gets
    ?v=<that file's modified time>, so browsers fetch it again only when the file actually changed."""
    if isinstance(node, dict):
        return {k: version_paths(v) for k, v in node.items()}
    if isinstance(node, list):
        return [version_paths(v) for v in node]
    if isinstance(node, str) and not node.startswith(("http:", "https:", "data:", "/")):
        path = node.split("?")[0]
        f = ROOT / path
        if path and "." in path and f.is_file() and f.resolve().is_relative_to(ROOT):
            return f"{path}?v={int(f.stat().st_mtime)}"
    return node


def stamp_index():
    """Puts ?v=<now> on style.css and app.js in index.html (app.js passes the same ?v on to memories.json),
    so after an update the browser loads the new files instead of cached ones."""
    v = str(int(time.time()))
    p = ROOT / "index.html"
    html = p.read_text(encoding="utf-8")
    html = re.sub(r'(href|src)="(style\.css|app\.js)(\?v=\d+)?"', lambda m: f'{m.group(1)}="{m.group(2)}?v={v}"', html)
    p.write_text(html, encoding="utf-8")
    return v


PROFILE_SIZE = 400
PROFILE_BRIGHTNESS = 1.25   # default brightness for profile photos (1 = untouched; lifts midtones, doesn't blow out whites)
PROFILE_WARMTH = 0.08     # "Warm tint" on profile photos: red midtones up, blue midtones down; black and white stay put
PROFILE_BIRD = 0.26         # tiny bird width as a share of the photo (bottom-left corner)
PROFILES_DIR = RAW / "profiles"
PROFILES_FILE = PROFILES_DIR / "profiles.json"
PROFILES_OUT = ROOT / "assets" / "profiles"
# same colors as BIRD_COLORS in app.js
BIRD_COLORS = {
    "blue": {"body": "#8fd3ff", "belly": "#e9f7ff", "wing": "#4aa8e8"},
    "pink": {"body": "#ffb3cf", "belly": "#fff0f5", "wing": "#ff7fae"},
    "yellow": {"body": "#ffe066", "belly": "#fffbe0", "wing": "#ffc933"},
    "green": {"body": "#9be3a8", "belly": "#effff2", "wing": "#5cc779"},
    "purple": {"body": "#c9b5ff", "belly": "#f5f0ff", "wing": "#9d82f0"},
}


def profile_list():
    """[(key, bird)] for the profiles in memories.json, like ("justin", "blue")."""
    data = json.loads(DATA_PATH.read_text(encoding="utf-8")) if DATA_PATH.exists() else {}
    return [(p["name"].lower(), p.get("bird", "blue")) for p in data.get("profiles", []) if p.get("name")]


def profile_images():
    """Images in raw/profiles/ (any format Pillow reads, HEIC too)."""
    if not PROFILES_DIR.exists():
        return []
    return sorted((p for p in PROFILES_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXT),
                  key=lambda p: p.name.lower())


_IMG_SIZES = {}
def oriented_size(p: Path):
    """(width, height) of a photo after its EXIF rotation (cached)."""
    k = (str(p), p.stat().st_mtime)
    if k not in _IMG_SIZES:
        with Image.open(p) as im:
            _IMG_SIZES[k] = ImageOps.exif_transpose(im).size
    return _IMG_SIZES[k]


def read_profile_settings():
    try:
        d = json.loads(PROFILES_FILE.read_text(encoding="utf-8")) if PROFILES_FILE.exists() else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def profile_settings(key, saved=None):
    """A profile's settings from profiles.json, with defaults: its source file (else raw/profiles/<key>.*),
    a square crop box [left, top, size] in pixels of the upright photo (default: as big as fits, centered
    slightly above the middle), brightness and grade on/off. None if there's no photo for it."""
    s = dict((read_profile_settings() if saved is None else saved).get(key) or {})
    files = {p.name: p for p in profile_images()}
    if s.get("file") not in files:
        s["file"] = next((p.name for p in files.values() if p.stem.lower() == key), None)
    if not s["file"]:
        return None
    w, h = oriented_size(files[s["file"]])
    box = s.get("box")
    try:
        x, y, size = (float(v) for v in box)
        size = min(max(size, 16), w, h)
        x, y = min(max(x, 0), w - size), min(max(y, 0), h - size)
    except (TypeError, ValueError):
        size = min(w, h)
        x, y = (w - size) * 0.5, (h - size) * 0.4
    s["box"] = [round(x, 1), round(y, 1), round(size, 1)]
    try:
        s["brightness"] = min(max(float(s.get("brightness", PROFILE_BRIGHTNESS)), 0.5), 2.5)
    except (TypeError, ValueError):
        s["brightness"] = PROFILE_BRIGHTNESS
    s["grade"] = bool(s.get("grade", True))
    return s


def draw_bird(kind, width):
    """The site's round little bird (birdShape in app.js) as an RGBA image, `width` px wide, with a soft
    shadow. kind "pair" = blue + pink facing each other."""
    import math
    from PIL import ImageDraw
    K = 8  # draw big, then shrink, for smooth edges
    birds = [("blue", 0, False), ("pink", 52, True)] if kind == "pair" else [(kind, 0, False)]
    x0, x1 = (-50, 100) if kind == "pair" else (-50, 46)
    y0, y1 = -44, 42
    W, H = (x1 - x0) * K, (y1 - y0) * K
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for name, ox, flip in birds:
        c = BIRD_COLORS.get(name, BIRD_COLORS["blue"])
        P = lambda x, y: (((-x if flip else x) + ox - x0) * K, (y - y0) * K)
        def ell(cx, cy, rx, ry, fill, rot=0.0):
            pts = []
            for i in range(72):
                a = 2 * math.pi * i / 72
                ex, ey = rx * math.cos(a), ry * math.sin(a)
                r = math.radians(rot)
                pts.append(P(cx + ex * math.cos(r) - ey * math.sin(r), cy + ex * math.sin(r) + ey * math.cos(r)))
            d.polygon(pts, fill=fill)
        def quad(p0, p1, p2, n=16):
            return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
                     (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]) for t in (i / n for i in range(n + 1))]
        d.polygon([P(-30, 6), P(-46, -2), P(-44, 14)], fill=c["wing"])          # tail
        ell(0, 0, 32, 30, c["body"])                                             # body
        ell(6, 10, 20, 17, c["belly"])                                           # belly
        ell(-8, 6, 15, 11, c["wing"], -18)                                       # wing
        crest = quad((-4, -28), (0, -40), (8, -36)) + quad((8, -36), (2, -34), (2, -27))
        d.polygon([P(x, y) for x, y in crest], fill=c["wing"])                   # crest
        ell(12, -8, 6.2, 6.2, "#ffffff"); ell(13.5, -8, 3.6, 3.6, "#1a1a1a"); ell(14.6, -9.4, 1.2, 1.2, "#ffffff")  # eye
        d.polygon([P(28, -4), P(42, 0), P(28, 5)], fill="#ffa53a")             # beak
        cheek = Image.new("RGBA", img.size, (0, 0, 0, 0))
        cd = ImageDraw.Draw(cheek)
        pts = [P(20 + 4 * math.cos(2 * math.pi * i / 36), 4 + 2.4 * math.sin(2 * math.pi * i / 36)) for i in range(36)]
        cd.polygon(pts, fill=(255, 143, 171, 140))
        img.alpha_composite(cheek)
        for lx in (-6, 6):                                                       # legs
            d.line([P(lx, 29), P(lx, 36)], fill="#ffa53a", width=3 * K)
    h = round(width * H / W)
    img = img.resize((width, h), Image.LANCZOS)
    shadow = Image.new("RGBA", (width + 8, h + 8), (0, 0, 0, 0))
    a = img.getchannel("A").point(lambda v: v * 0.6)
    shadow.paste(Image.new("RGBA", img.size, (0, 0, 0, 255)), (4, 5), a)
    shadow = shadow.filter(ImageFilter.GaussianBlur(2))
    shadow.alpha_composite(img, (4, 4))
    return shadow


def warm_tint(img, w):
    """A clean warm tint: curves that push red midtones up and blue midtones down a touch. Black stays
    black and white stays white, so contrast and colors stay crisp (unlike the movies' faded look)."""
    curve = lambda g: [round(255 * (v / 255) ** g) for v in range(256)]
    return img.point(curve(1 / (1 + w)) + curve(1 / (1 + w * 0.3)) + curve(1 + w))


def render_profile(s, bird):
    """The finished 400x400 profile picture (PIL image) for settings s: crop, brightness, warm tint, bird."""
    src = PROFILES_DIR / s["file"]
    x, y, size = s["box"]
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        sq = im.crop((round(x), round(y), round(x + size), round(y + size))).resize((PROFILE_SIZE, PROFILE_SIZE), Image.LANCZOS)
    b = s["brightness"]
    if abs(b - 1) > 1e-3:  # lifts the midtones like an exposure tweak, without clipping the whites
        lut = [round(255 * (v / 255) ** (1 / b)) for v in range(256)]
        sq = sq.point(lut * 3)
    if s["grade"]:  # "Warm tint": warmth only (no faded blacks, no contrast / saturation cut, no vignette)
        sq = warm_tint(sq, PROFILE_WARMTH)
    bw = round(PROFILE_SIZE * PROFILE_BIRD * (1.45 if bird == "pair" else 1))
    b_img = draw_bird(bird, bw)
    out = sq.convert("RGBA")
    m = round(PROFILE_SIZE * 0.03)
    out.alpha_composite(b_img, (m, PROFILE_SIZE - b_img.height - m))
    return out.convert("RGB")


def make_profile(key, bird, s):
    """Write assets/profiles/<key>.jpg (temp file, then swapped in)."""
    PROFILES_OUT.mkdir(parents=True, exist_ok=True)
    out = PROFILES_OUT / f"{key}.jpg"
    tmp = out.with_name(out.stem + ".tmp.jpg")
    render_profile(s, bird).save(tmp, quality=90)
    swap_in(tmp, out)
    return out


def cmd_profiles(args):
    """Remake assets/profiles/<name>.jpg for every profile from raw/profiles/ using profiles.json (set on the
    review page; defaults if not set). Also saves a side by side preview (tools/profiles-preview.jpg)."""
    need_ffmpeg()
    made = []
    for key, bird in profile_list():
        s = profile_settings(key)
        if not s:
            print(f"  {key}: no photo in raw/profiles/, skipped")
            continue
        made.append(make_profile(key, bird, s))
        print(f"  {s['file']} -> {made[-1].relative_to(ROOT)}  (brightness {s['brightness']}, warm tint {'on' if s['grade'] else 'off'})")
    if not made:
        print("No profile photos found in raw/profiles/ (name them justin, anjali, us).")
        return
    pad = 16
    sheet = Image.new("RGB", (len(made) * (PROFILE_SIZE + pad) + pad, PROFILE_SIZE + 2 * pad), (20, 20, 20))
    for i, f in enumerate(made):
        with Image.open(f) as im:
            sheet.paste(im, (pad + i * (PROFILE_SIZE + pad), pad))
    prev = ROOT / "tools" / "profiles-preview.jpg"
    sheet.save(prev, quality=90)
    print(f"Preview: {prev.relative_to(ROOT)}   (run data next so the site gets the new ?v=)")


def main():
    ap = argparse.ArgumentParser(description="Nestflix media tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sort"); s.add_argument("--source", required=True)
    s.add_argument("--dry-run", action="store_true", help="show what would be copied, copy nothing")
    b = sub.add_parser("build"); b.add_argument("--only", nargs="*"); b.add_argument("--force", action="store_true")
    sub.add_parser("data")
    sub.add_parser("profiles")
    lt = sub.add_parser("looktest"); lt.add_argument("--only", nargs="*")
    rv = sub.add_parser("review"); rv.add_argument("--no-browser", action="store_true")
    sv = sub.add_parser("serve"); sv.add_argument("--port", type=int, default=8000)
    a = sub.add_parser("all"); a.add_argument("--source", required=True); a.add_argument("--force", action="store_true")
    args = ap.parse_args()
    if args.cmd == "sort":
        cmd_sort(args)
    elif args.cmd == "build":
        cmd_build(args)
    elif args.cmd == "data":
        cmd_data(args)
    elif args.cmd == "profiles":
        cmd_profiles(args)
    elif args.cmd == "looktest":
        cmd_looktest(args)
    elif args.cmd == "review":
        cmd_review(args)
    elif args.cmd == "serve":
        cmd_serve(args)
    else:
        cmd_sort(args); args.only = None; cmd_build(args); cmd_data(args)


if __name__ == "__main__":
    main()
