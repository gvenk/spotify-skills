#!/usr/bin/env python3
"""Helper for the ranked-list-to-playlist skill: a ranked list of songs (the Top 2000, a year-end list...) as a Spotify playlist.

Standard library only (Python 3.9+). It reads a LOCAL file (it never fetches a page itself), finds the songs on Spotify
through the Spotify desktop app's `spotify_cli`, and, only with the user's yes, adds them to the queue or saves them as a
playlist (private unless the user asks for a public one).

Commands:
  inspect  --file FILE [--order artist-title|title-artist]      show how the file is read: format, rows, skipped lines, rank gaps
  build    --file FILE [--order ...] [--from N] [--to N] [--years A-B | --decade D] [--artist NAME ...] [--reverse]
           [--title TEXT] [--resume] [--workers N] --out FILE
                                                                 match the (sliced) rows on Spotify, write the selection
  queue    --selection FILE --confirm CODE [--first N] [--position end|front] [--max-tracks 75] [--dry-run]
  playlist --selection FILE --confirm CODE [--name NAME] [--public] [--max-tracks 2000] [--dry-run]

Files it reads: CSV or TSV with a header (rank, artist, title, optional year; other columns are kept), lines such as
"12. Artist - Title", or JSON (a list of objects, or {"rows": [...]}). Songs only: a list of albums is refused.
"""
import argparse
import csv
import difflib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

TRACK_URI = re.compile(r"spotify:track:[A-Za-z0-9]{22}")
PLAYLIST_URI = re.compile(r"spotify:playlist:[A-Za-z0-9]+")
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 10000
MAX_EXTRA_COLUMNS = 20


def die(msg, code=1):
    print("error: " + msg, file=sys.stderr)
    sys.exit(code)


BIDI_CONTROLS = set("‪‫‬‭‮⁦⁧⁨⁩")


def clean_text(value, limit=300):
    """Untrusted text (a cell of the file, a track title) made safe to print and to write back to Spotify:
    control characters and text-direction overrides are removed, whitespace becomes single spaces, length is capped."""
    kept = []
    for ch in str(value):
        if ch.isspace():
            kept.append(" ")
        elif unicodedata.category(ch) != "Cc" and ch not in BIDI_CONTROLS:
            kept.append(ch)
    return " ".join("".join(kept).split())[:limit]


# ---------------------------------------------------------------- reading the list file

RANK_NAMES = {"rank", "position", "pos", "positie", "plaats", "nr", "no", "number", "place", "#", "ranking"}
ARTIST_NAMES = {"artist", "artists", "artiest", "artiesten", "uitvoerende", "performer", "band", "act"}
TITLE_NAMES = {"title", "titel", "song", "songtitle", "song title", "track", "nummer", "name", "single", "naam"}
YEAR_NAMES = {"year", "jaar", "release year", "releasejaar", "released", "year released", "jaar van uitgave"}
ALBUM_NAMES = {"album", "albumtitel", "album title", "lp"}
LINK_NAMES = {"spotify", "spotify link", "spotify_link", "spotify url", "spotify uri", "spotify track", "sp", "link", "url", "uri"}
TRACK_LINK = re.compile(r"(?:https?://open\.spotify\.com/(?:intl-[a-z]+/)?track/|spotify:track:)([A-Za-z0-9]{22})(?![A-Za-z0-9])")
SEPARATORS = (" - ", " – ", " — ", "\t")
LINE = re.compile(r"^\s*#?(\d{1,5})(?:\s*[.):]\s*|\s+)(.+?)\s*$")
YEAR_AT_END = re.compile(r"\s*[\(\[]\s*((?:1[0-9]|20)\d\d)\s*[\)\]]\s*$")


def column_key(name):
    return re.sub(r"\s+", " ", str(name).strip().lower().lstrip("﻿"))


def map_columns(names):
    """Which column is the rank, artist, title and year. Returns (mapping, extra column names). Dies for an album list."""
    keys = {n: column_key(n) for n in names}
    found = {}
    for want, options in (("rank", RANK_NAMES), ("artist", ARTIST_NAMES), ("title", TITLE_NAMES), ("year", YEAR_NAMES), ("link", LINK_NAMES)):
        for n, k in keys.items():
            if k in options and n not in found.values():
                found[want] = n
                break
    if "title" not in found and any(k in ALBUM_NAMES for k in keys.values()):
        die("This looks like a list of albums (there is an album column but no song title column). "
            "This skill handles songs only. Tell the user; do not treat album names as song titles.", 5)
    if "title" not in found or "artist" not in found:
        die("The file needs a title column and an artist column; found: %s." % ", ".join(clean_text(n, 40) for n in names), 5)
    extra = [n for n in names if n not in found.values() and str(n).strip()][:MAX_EXTRA_COLUMNS]
    return found, extra


def to_int(text, low, high):
    m = re.fullmatch(r"\s*#?(\d{1,6})\s*[.)]?\s*", str(text))
    if not m:
        return None
    v = int(m.group(1))
    return v if low <= v <= high else None


def row_from_cells(cells, cols, extra, line_no, rows, skipped):
    artist, title = clean_text(cells.get(cols["artist"], ""), 200), clean_text(cells.get(cols["title"], ""), 200)
    if not artist or not title:
        skipped.append({"line": line_no, "text": clean_text(" | ".join(str(v) for v in cells.values()), 80), "why": "no artist or no title"})
        return
    rank = None
    if "rank" in cols:
        rank = to_int(cells.get(cols["rank"], ""), 1, 99999)
        if rank is None:
            skipped.append({"line": line_no, "text": clean_text(" | ".join(str(v) for v in cells.values()), 80), "why": "no usable rank"})
            return
    year = to_int(cells.get(cols["year"], ""), 1000, 2999) if "year" in cols else None
    row = {"rank": rank, "artist": artist, "title": title}
    link = TRACK_LINK.search(str(cells.get(cols["link"], ""))) if "link" in cols else None
    if link:  # a Spotify track link in the list itself: used as an exact match (other values in that column are ignored)
        row["spotify_uri"] = "spotify:track:" + link.group(1)
    if year is not None:
        row["year"] = year
    ex = {clean_text(n, 40): clean_text(cells.get(n, ""), 120) for n in extra if clean_text(cells.get(n, ""), 120)}
    if ex:
        row["extra"] = ex
    rows.append(row)


def split_line(rest, order):
    for sep in SEPARATORS:
        if sep in rest:
            if order == "artist-title":
                artist, title = rest.split(sep, 1)  # a title may hold " - " ("Song - 2011 Remaster"), an artist rarely does
            else:
                title, artist = rest.rsplit(sep, 1)
            if artist.strip() and title.strip():
                return artist.strip(), title.strip()
    return None


def read_lines(text, order):
    rows, skipped = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = LINE.match(line)
        parts = split_line(m.group(2), order) if m else None
        if not m or not parts:
            skipped.append({"line": n, "text": clean_text(line, 80), "why": "not like '12. Artist - Title'"})
            continue
        artist, title = parts
        year = None
        ym = YEAR_AT_END.search(title)
        if ym:
            year, title = int(ym.group(1)), title[:ym.start()]
        artist, title = clean_text(artist, 200), clean_text(title, 200)
        if not artist or not title:
            skipped.append({"line": n, "text": clean_text(line, 80), "why": "no artist or no title"})
            continue
        row = {"rank": int(m.group(1)), "artist": artist, "title": title}
        if year:
            row["year"] = year
        rows.append(row)
    return rows, skipped, []


def read_table(text):
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    delim = max(("\t", ";", ","), key=first.count)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    try:
        header = next(r for r in reader if any(c.strip() for c in r))
    except StopIteration:
        die("The file is empty.", 5)
    cols, extra = map_columns(header)
    rows, skipped = [], []
    for r in reader:
        if not any(c.strip() for c in r):
            continue
        cells = {h: (r[i] if i < len(r) else "") for i, h in enumerate(header)}
        row_from_cells(cells, cols, extra, reader.line_num, rows, skipped)
    return rows, skipped, extra


def read_json(text):
    try:
        data = json.loads(text)
    except ValueError as e:
        die("The file looks like JSON but cannot be read: %s" % e, 5)
    if isinstance(data, dict):
        data = data.get("rows")
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data) or not data:
        die('JSON must be a list of objects, or {"rows": [...]}.', 5)
    names = []
    for x in data[:200]:
        for k in x:
            if k not in names:
                names.append(k)
    cols, extra = map_columns(names)
    rows, skipped = [], []
    for i, x in enumerate(data, 1):
        row_from_cells({k: ("" if v is None else v) for k, v in x.items() if not isinstance(v, (dict, list))}, cols, extra, i, rows, skipped)
    return rows, skipped, extra


def read_list(path, order):
    """Read the list file. Returns (format, rows in file order, skipped lines, extra columns)."""
    if not os.path.isfile(path):
        die("%s is not a file." % path, 5)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        die("The file is %d bytes; the limit is %d." % (size, MAX_FILE_BYTES), 5)
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    stripped = text.lstrip()
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if stripped[:1] in "[{":
        fmt, (rows, skipped, extra) = "json", read_json(text)
    else:
        header_like = [column_key(c) for c in re.split(r"[\t;,]", first)]
        if len(header_like) > 1 and any(k in TITLE_NAMES | ALBUM_NAMES for k in header_like) and any(k in ARTIST_NAMES for k in header_like):
            fmt, (rows, skipped, extra) = "csv/tsv", read_table(text)
        else:
            fmt, (rows, skipped, extra) = "lines", read_lines(text, order)
    if len(rows) > MAX_ROWS:
        die("The list has %d rows; the limit is %d." % (len(rows), MAX_ROWS), 5)
    if not rows:
        die("No rows could be read from the file (%d lines skipped). Run inspect to see why." % len(skipped), 5)
    for i, r in enumerate(rows):
        r["index"] = i  # position in the file, stable for --resume
    if any(r["rank"] is None for r in rows):
        for i, r in enumerate(rows, 1):
            r["rank"] = i
        rank_source = "file order (no rank column)"
    else:
        rank_source = "rank column" if fmt != "lines" else "numbers at the start of the lines"
    return fmt, rows, skipped, extra, rank_source


def rank_report(rows):
    ranks = sorted(r["rank"] for r in rows)
    seen, dups = set(), []
    for x in ranks:
        if x in seen and x not in dups:
            dups.append(x)
        seen.add(x)
    gaps = []
    for a, b in zip(ranks, ranks[1:]):
        if b - a > 1:
            gaps.append("%d-%d" % (a + 1, b - 1) if b - a > 2 else str(a + 1))
    return {"lowest": ranks[0], "highest": ranks[-1], "duplicate_ranks": dups[:20], "duplicate_rank_count": len(dups),
            "missing_ranks": gaps[:20], "missing_rank_runs": len(gaps)}


def brief(r):
    return {k: r[k] for k in ("rank", "artist", "title", "year", "spotify_uri") if k in r}


def cmd_inspect(args):
    fmt, rows, skipped, extra, rank_source = read_list(args.file, args.order)
    years = [r["year"] for r in rows if "year" in r]
    print(json.dumps({
        "format": fmt, "rank_from": rank_source, "rows": len(rows), "skipped_lines": len(skipped), "skipped_sample": skipped[:10],
        "ranks": rank_report(rows), "year_column": bool(years), "rows_with_year": len(years),
        "rows_with_spotify_link": sum(1 for r in rows if "spotify_uri" in r),
        "years": [min(years), max(years)] if years else None, "extra_columns": extra,
        "first_rows": [brief(r) for r in rows[:5]], "last_rows": [brief(r) for r in rows[-5:]],
        "order_used_for_lines": args.order if fmt == "lines" else None}, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- the slice

def parse_years(text):
    m = re.fullmatch(r"\s*(\d{4})\s*(?:-\s*(\d{4}))?\s*", text)
    if not m:
        die("--years must look like 1975 or 1975-1979.", 5)
    a, b = int(m.group(1)), int(m.group(2) or m.group(1))
    if a > b:
        die("--years: the first year is after the last.", 5)
    return a, b


def parse_decade(text):
    m = re.fullmatch(r"\s*(\d{3})0s?\s*", text) or re.fullmatch(r"\s*(\d{2})s\s*", text)
    if not m:
        die("--decade must look like 1980 or 1980s.", 5)
    if len(m.group(1)) == 2:  # '80s: 1900s or 2000s is ambiguous, so refuse
        die("--decade needs four digits, such as 1980s.", 5)
    start = int(m.group(1)) * 10
    return start, start + 9


def norm(s):
    s = re.sub("[‘’ʼ'`]", "", str(s))  # don't, don’t and dont are the same word
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def make_slice(rows, args):
    """The rows the user asked for, in rank order, plus a plain description of the slice."""
    out, parts = list(rows), []
    if args.rank_from is not None or args.rank_to is not None:
        lo, hi = args.rank_from or 1, args.rank_to or 10 ** 6
        out = [r for r in out if lo <= r["rank"] <= hi]
        parts.append("rank %s-%s" % (lo, args.rank_to if args.rank_to is not None else "end"))
    span = parse_years(args.years) if args.years else parse_decade(args.decade) if args.decade else None
    if span:
        if not any("year" in r for r in rows):
            die("The list has no year column, so it cannot be sliced by year or decade. Years are not guessed from Spotify. "
                "Tell the user; they can add a year column to the file, or slice by rank or artist.", 5)
        out = [r for r in out if "year" in r and span[0] <= r["year"] <= span[1]]
        parts.append("%d-%d" % span if span[0] != span[1] else str(span[0]))
    if args.artist:
        wanted = [" %s " % norm(a) for a in args.artist if norm(a)]
        out = [r for r in out if any(w in " %s " % norm(r["artist"]) for w in wanted)]
        parts.append("artist: " + ", ".join(clean_text(a, 40) for a in args.artist))
    out.sort(key=lambda r: (r["rank"], r["index"]))
    return out, ", ".join(parts) if parts else "whole list"


# ---------------------------------------------------------------- matching a list row to a Spotify track

def spotify_cli():
    path = os.environ.get("SPOTIFY_CLI_PATH")
    if path:
        return path
    if sys.platform == "darwin":
        return "/Applications/Spotify.app/Contents/MacOS/spotify_cli"
    return "spotify_cli.exe" if os.name == "nt" else "spotify_cli"


class CliError(Exception):
    pass


def cli(*args):
    try:
        r = subprocess.run([spotify_cli()] + list(args), capture_output=True, text=True)
    except FileNotFoundError:
        die("spotify_cli was not found. Install the Spotify desktop app, or set SPOTIFY_CLI_PATH.", 3)
    if r.returncode != 0:
        raise CliError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def cli_json(*args):
    out = cli(*args, "--format", "json")
    try:
        return json.loads(out)
    except ValueError:
        raise CliError("unexpected answer: " + out.strip()[:200])


_FEAT = re.compile(r"\s*[\(\[]\s*(?:feat\.?|featuring|ft\.?|with)\b[^\)\]]*[\)\]]", re.I)
_BAD = re.compile(r"\b(live|remix|mix|karaoke|instrumental|cover|version|acoustic|demo|edit|tribute|session|sessions|reprise|rework|"
                  r"re-?record\w*|sped|slowed|nightcore|orchestral|unplugged|a cappella|radio|extended|dub|bootleg|medley|mashup)\b", re.I)
_GOOD_VERSION = re.compile(r"\b(single|album|original|stereo|mono) version\b", re.I)
_REMASTER = re.compile(r"\b(remaster\w*|deluxe|anniversary|expanded|digital)\b", re.I)
_FROM = re.compile(r"^\s*from\b", re.I)


def split_title(t):
    """(whole title without feat., main part, qualifiers) of a track title such as 'Song - 2011 Remaster' or 'Song (Live)'."""
    t0 = _FEAT.sub("", t).strip()
    t0 = re.sub(r"\s+(?:feat\.?|featuring|ft\.?)\s+.*$", "", t0, flags=re.I)
    parts = re.split(r"\s+-\s+|\s*[\(\[]", t0, maxsplit=1)
    main = parts[0]
    return t0, main, t0[len(main):].strip(" -([])") if len(parts) > 1 else ""


def title_rank(spotify_title, list_title):
    """0 = the same title, 1 = the same song with a harmless note (remaster, 'from ...'), 2 = some other note, None = no match."""
    s_full, s_main, s_qual = split_title(spotify_title)
    c_full, c_main, c_qual = split_title(list_title)
    if norm(s_full) == norm(c_full):
        return 0
    if norm(s_main) != norm(c_main):
        return None
    if _GOOD_VERSION.search(s_qual):
        return 1
    for bad in _BAD.findall(s_qual):
        word = bad if isinstance(bad, str) else bad[0]
        if not re.search(r"\b" + re.escape(word) + r"\b", c_qual, re.I):
            return None  # the list's own note (not its title) has to carry the same word
    if _REMASTER.search(s_qual) or _FROM.match(s_qual):
        return 1
    return 2


_JOINERS = ("and", "with", "featuring", "feat", "ft", "vs", "x")


def artist_matches(list_artist, spotify_artists):
    """Strict where it matters: the first artist agrees, and every artist the list names is credited on the Spotify track,
    so a solo version never stands in for a duet. The track may credit more artists than the list (a band member, a guest)."""
    a = norm(list_artist)
    names = [norm(x) for x in spotify_artists if norm(x)]
    if not a or not names:
        return False
    if a == names[0]:
        return True
    if not a.startswith(names[0] + " "):
        return False
    rest = " " + a + " "
    for n in sorted(set(names), key=len, reverse=True):
        rest = rest.replace(" " + n + " ", " ")
    return not [w for w in rest.split() if w not in _JOINERS]


_FIRST_ARTIST = re.compile(r"\s+\(?(?:featuring|feat\.?|ft\.?|with|and|&|vs\.?|x)\s+|\s*,\s*", re.I)


def search_queries(artist, title):
    """The searches to try for one row, most specific first: the whole artist, the first artist, the title alone."""
    first = _FIRST_ARTIST.split(artist, maxsplit=1)[0]
    queries = []
    for q in ("%s %s" % (artist, title), "%s %s" % (first, title), title):
        q = clean_text(q.lstrip("- "), 200)
        if q and q not in queries:
            queries.append(q)
    return queries


def close_title(spotify_title, list_title):
    """True when two titles differ only by spacing or a small typo ('Each And Everyone' and 'Each And Every One')."""
    a, b = norm(split_title(spotify_title)[1]), norm(split_title(list_title)[1])
    if not a or not b or a == b:
        return False
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    return min(len(a), len(b)) >= 6 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def search_track(row):
    """The best Spotify track for a list row: (track dict or None, reason). The match itself is strict: the title and
    the artist have to agree with the list, whatever the search returns. The reason of a miss may carry a hint about a
    close result (other credits, a title one typo away); a hint is never used as a match."""
    artist, title = row["artist"], row["title"]
    other_versions, near, near_credit, near_title = False, None, None, None
    wanted = norm(artist)
    for query in search_queries(artist, title):
        try:
            tracks = cli_json("search", query, "--type", "track", "--limit", "10").get("tracks", [])
        except CliError as e:
            return None, "search failed: %s" % clean_text(str(e), 120)
        best = None
        for i, t in enumerate(tracks):
            if not isinstance(t, dict) or not TRACK_URI.fullmatch(str(t.get("uri", ""))):
                continue
            name, artists = clean_text(t.get("name", "")), [clean_text(a) for a in t.get("artists", [])]
            label = "%s - %s" % (", ".join(artists), name)
            if not artist_matches(artist, artists):
                if title_rank(name, title) is not None:
                    if near is None and artists and norm(artists[0]) and wanted.startswith(norm(artists[0])):
                        near = label  # the same song, credited to other artists
                    elif near_credit is None and wanted in [norm(x) for x in artists[1:]]:
                        near_credit = label  # the list's artist is a guest, not the first credited artist
                continue
            rank = title_rank(name, title)
            if rank is None:
                if norm(split_title(name)[1]) == norm(split_title(title)[1]):
                    other_versions = True
                elif near_title is None and close_title(name, title):
                    near_title = label
                continue
            if best is None or (rank, i) < best[0]:
                best = ((rank, i), {"uri": t["uri"], "name": name, "artists": artists})
        if best:
            return best[1], None
    if near:
        return None, "not matched: found %r, but its artist credits differ from the list's" % near
    if near_credit:
        return None, "not matched: found %r, but the list's artist is not the first artist credited" % near_credit
    if near_title:
        return None, "not matched: Spotify has a close title, %r (not used, because titles must agree; add it by hand if it is the same song)" % near_title
    return None, "only live, remix or other versions found" if other_versions else "not found on Spotify"


def track_from_link(uri):
    """The track a Spotify link in the list points to, or None when it cannot be resolved."""
    try:
        data = cli_json("lookup", uri)
    except CliError:
        return None
    for e in data.get("entities", []) if isinstance(data, dict) else []:
        if isinstance(e, dict) and e.get("uri") == uri and clean_text(e.get("name", "")):
            return {"uri": uri, "name": clean_text(e["name"]),
                    "artists": [clean_text(c.get("name", "")) for c in e.get("contributors", []) if isinstance(c, dict)], "by": "link"}
    return None


def find_track(row):
    """A Spotify link in the list wins (it is the list's own answer); without one, or when it does not resolve, search."""
    if row.get("spotify_uri"):
        track = track_from_link(row["spotify_uri"])
        if track:
            return track, None
    return search_track(row)


# ---------------------------------------------------------------- build

def confirm_code(uris, extra=""):
    return hashlib.sha256(json.dumps({"uris": uris, "extra": extra}).encode("utf-8")).hexdigest()[:12]


def write_private(path, data):
    if os.path.islink(path):
        die("%s is a symbolic link; refusing to write through it." % path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def row_key(r):
    return "%d:%s:%s" % (r["index"], norm(r["artist"]), norm(r["title"]))


def load_progress(path):
    done = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    x = json.loads(line)
                    done[x["key"]] = (x.get("track"), x.get("reason"))
                except (ValueError, KeyError, TypeError):
                    continue  # a half-written last line after an interruption
    except OSError:
        pass
    return done


def cmd_build(args):
    fmt, rows, skipped, extra, rank_source = read_list(args.file, args.order)
    chosen, slice_text = make_slice(rows, args)
    if not chosen:
        die("The slice (%s) has no rows. The list has ranks %d-%d." % (slice_text, min(r["rank"] for r in rows), max(r["rank"] for r in rows)), 5)
    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    progress_path = os.path.abspath(args.out) + ".progress"
    if os.path.islink(progress_path):
        die("%s is a symbolic link; refusing to write through it." % progress_path)
    done = load_progress(progress_path) if args.resume else {}
    if not args.resume and os.path.exists(progress_path):
        os.remove(progress_path)
    todo = [r for r in chosen if row_key(r) not in done]
    if args.resume:
        print("resuming: %d of %d rows already matched" % (len(chosen) - len(todo), len(chosen)), file=sys.stderr)
    lock, state = threading.Lock(), {"n": 0, "fail_run": 0, "stop": False}
    fd = os.open(progress_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    progress = os.fdopen(fd, "a", encoding="utf-8")

    def work(r):
        if state["stop"]:
            return
        track, why = find_track(r)
        failed = bool(why and why.startswith("search failed"))
        with lock:
            state["n"] += 1
            state["fail_run"] = state["fail_run"] + 1 if failed else 0
            if state["fail_run"] >= 10:
                state["stop"] = True
            if not failed:  # a failed search is tried again on --resume
                done[row_key(r)] = (track, why)
                progress.write(json.dumps({"key": row_key(r), "track": track, "reason": why}, ensure_ascii=False) + "\n")
                progress.flush()
            if state["n"] % 25 == 0 or state["n"] == len(todo):
                print("matched %d of %d" % (state["n"], len(todo)), file=sys.stderr)

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as pool:
            list(pool.map(work, todo))
    except KeyboardInterrupt:
        progress.close()
        print("interrupted. Progress is kept in %s; run build again with --resume." % progress_path, file=sys.stderr)
        sys.exit(130)
    progress.close()
    if state["stop"] or any(row_key(r) not in done for r in chosen):
        missing = sum(1 for r in chosen if row_key(r) not in done)
        print("error: Spotify stopped answering searches (%d rows still open). Check that the Spotify desktop app is running, "
              "then run build again with --resume. Progress is kept in %s" % (missing, progress_path), file=sys.stderr)
        sys.exit(8)

    ordered = list(reversed(chosen)) if args.reverse else chosen
    out_rows, tracks, seen = [], [], {}
    for r in ordered:
        track, why = done[row_key(r)]
        item = {k: r[k] for k in ("rank", "artist", "title", "year", "extra") if k in r}
        if track is None:
            item.update(status="not_matched", reason=why)
        else:
            item.update(status="matched", spotify="%s - %s" % (", ".join(track["artists"]), track["name"]), uri=track["uri"])
            if track.get("by") == "link":
                item["matched_by"] = "the Spotify link in the list"
            if track["uri"] in seen:
                item["note"] = "same track as rank %d; added once" % seen[track["uri"]]
            else:
                seen[track["uri"]] = r["rank"]
                tracks.append(dict({k: v for k, v in track.items() if k != "by"}, rank=r["rank"]))
        out_rows.append(item)
    title = clean_text(args.title, 80) if args.title else ""
    uris = [t["uri"] for t in tracks]
    selection = {"version": 1, "confirm_code": confirm_code(uris), "confirm_code_public": confirm_code(uris, "public"),
                 "title": title, "slice": slice_text, "reverse": bool(args.reverse), "rows_in_slice": len(chosen),
                 "rows": out_rows, "tracks": tracks}
    write_private(args.out, selection)
    try:
        os.remove(progress_path)
    except OSError:
        pass
    not_matched = [{k: x[k] for k in ("rank", "artist", "title", "reason")} for x in out_rows if x["status"] == "not_matched"]
    print(json.dumps({
        "title": title, "slice": slice_text, "order": "countdown (highest rank number first)" if args.reverse else "rank 1 first",
        "rows_in_slice": len(chosen), "matched": sum(1 for x in out_rows if x["status"] == "matched"), "not_matched": len(not_matched),
        "matched_by_link": sum(1 for x in out_rows if x.get("matched_by")), "tracks": len(tracks), "duplicates": sum(1 for x in out_rows if x.get("note")),
        "confirm_code": selection["confirm_code"], "confirm_code_public": selection["confirm_code_public"],
        "selection_file": os.path.abspath(args.out),
        "first_tracks": [dict(rank=t["rank"], track="%s - %s" % (", ".join(t["artists"]), t["name"])) for t in tracks[:10]],
        "not_matched_list": not_matched[:200], "not_matched_more": max(0, len(not_matched) - 200)}, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- changing the user's Spotify (as in birthday-number-ones)

def load_selection(path, confirm, public=False):
    try:
        with open(path, encoding="utf-8") as f:
            sel = json.load(f)
    except (OSError, ValueError) as e:
        die("Cannot read the selection file: %s" % e)
    uris = [t.get("uri", "") for t in sel.get("tracks", [])] if isinstance(sel, dict) else []
    for u in uris:
        if not TRACK_URI.fullmatch(str(u)):
            die("The selection contains an invalid track URI: %r" % u)
    if len(set(uris)) != len(uris):
        die("The selection contains a track twice.")
    if not uris:
        die("The selection is empty: there is nothing to add.")
    if confirm != confirm_code(uris, "public" if public else ""):
        die("The confirmation code does not match this list%s. Run `build` again, show the user the result, "
            "ask again, and use the code from that run." % (" and visibility" if public else ""), 2)
    return sel, uris


def queue_entries():
    return cli_json("queue", "list").get("next_tracks", [])


def cmd_queue(args):
    sel, uris = load_selection(args.selection, args.confirm)
    if args.first is not None:
        if args.first < 1:
            die("--first must be at least 1.")
        uris = uris[:args.first]
    if len(uris) > args.max_tracks:
        die("%d tracks is over the limit of %d for the queue. Use --first N to take the first N tracks of the list, "
            "or raise --max-tracks only if the user agrees." % (len(uris), args.max_tracks), 4)
    before = queue_entries()
    mine = sum(1 for e in before if e.get("provider") == "queue")
    if args.dry_run:
        print(json.dumps({"would_add": len(uris), "position": args.position, "already_in_queue": mine}))
        return
    added = 0
    try:
        for u in uris:
            cli("queue", "add", u)
            added += 1
    except CliError as e:
        print("error: the queue stopped accepting tracks after %d of %d: %s" % (added, len(uris), e), file=sys.stderr)
        print(json.dumps({"added": added, "requested": len(uris)}))
        sys.exit(8)
    moved = False
    if args.position == "front" and mine > 0:
        after = queue_entries()
        if [e.get("uri") for e in after[mine:mine + added]] == uris[:added]:
            for i in range(added):
                cli("queue", "move", str(mine + i), str(i))
            moved = True
        else:
            print("warning: the queue did not look as expected, so the tracks stay at the end of it.", file=sys.stderr)
    elif args.position == "front":
        moved = True
    print(json.dumps({"added": added, "position": "front" if moved else "end", "your_own_queued_tracks_before": mine}))


def run_batch(ops):
    d = tempfile.mkdtemp(prefix="ranked-list-to-playlist-")
    path = os.path.join(d, "batch.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ops": ops}, f, ensure_ascii=False)
        out = cli("library", "batch", "--from-file", path, "--stop-on-error", "--format", "json")
    finally:
        try:
            os.remove(path)
            os.rmdir(d)
        except OSError:
            pass
    results = []
    for line in out.splitlines():
        try:
            results.append(json.loads(line))
        except ValueError:
            continue
    return results


def default_name(sel):
    base = clean_text(sel.get("title") or "Ranked list", 60)
    sl = clean_text(sel.get("slice", ""), 40)
    name = base if not sl or sl == "whole list" else "%s (%s)" % (base, sl)
    return (name + (", countdown" if sel.get("reverse") else ""))[:100]


def default_description(sel, count):
    total = sel.get("rows_in_slice") or count
    order = "countdown order" if sel.get("reverse") else "rank 1 first"
    src = clean_text(sel.get("title") or "a ranked list", 80)
    return clean_text("%d of %s songs from %s, %s (%s) - ranked-list-to-playlist." % (count, total, src, sel.get("slice", "whole list"), order), 300)


def cmd_playlist(args):
    sel, uris = load_selection(args.selection, args.confirm, args.public)
    if len(uris) > args.max_tracks:
        die("%d tracks is over the limit of %d for a playlist. Tell the user, and raise --max-tracks only if they agree." % (len(uris), args.max_tracks), 4)
    name = (args.name or default_name(sel)).strip()[:100]
    if not name:
        die("The playlist needs a name.")
    if args.dry_run:
        print(json.dumps({"would_create": name, "private": not args.public, "tracks": len(uris),
                          "batches_of_100": [len(uris[i:i + 100]) for i in range(0, len(uris), 100)],
                          "description": default_description(sel, len(uris))}, ensure_ascii=False))
        return
    try:
        res = run_batch([{"op": "playlist_create", "name": name}])
        new_uri = (res[0].get("result") or {}).get("uri") if res else None
        if not new_uri or not PLAYLIST_URI.fullmatch(str(new_uri)):
            die("The playlist could not be created: %s" % (res[:1],), 8)
        for i in range(0, len(uris), 100):
            r = run_batch([{"op": "playlist_add", "playlist_uri": new_uri, "track_uris": uris[i:i + 100]}])
            if not r or not r[0].get("ok", True):
                raise CliError("playlist_add failed after %d tracks: %s" % (i, r[:1]))
        run_batch([{"op": "playlist_update", "playlist_uri": new_uri, "description": default_description(sel, len(uris)),
                    "public": bool(args.public)}])
        check = cli_json("playlist", "get", new_uri, "--no-tracks")
    except CliError as e:
        die("Spotify refused: %s" % e, 8)
    print(json.dumps({"created": name, "uri": new_uri, "private": not args.public, "tracks_added": len(uris),
                      "track_count_in_spotify": check.get("track_count")}, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def list_args(sp):
        sp.add_argument("--file", required=True, help="the list, as a local file (CSV/TSV, lines, or JSON)")
        sp.add_argument("--order", choices=["artist-title", "title-artist"], default="artist-title",
                        help="for lines such as '12. A - B': which comes first (default artist-title)")

    sp = sub.add_parser("inspect")
    list_args(sp)
    sp.set_defaults(fn=cmd_inspect)

    sp = sub.add_parser("build")
    list_args(sp)
    sp.add_argument("--from", dest="rank_from", type=int, metavar="N", help="first rank to include")
    sp.add_argument("--to", dest="rank_to", type=int, metavar="N", help="last rank to include")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--years", metavar="A-B", help="only songs from these years (needs a year column)")
    g.add_argument("--decade", metavar="1980s", help="only songs from this decade (needs a year column)")
    sp.add_argument("--artist", action="append", metavar="NAME", help="only this artist; repeatable")
    sp.add_argument("--reverse", action="store_true", help="countdown order: the highest rank number first")
    sp.add_argument("--title", help="name of the list, for the playlist name and description (for example 'Top 2000 2025')")
    sp.add_argument("--resume", action="store_true", help="continue an interrupted run with the same --out")
    sp.add_argument("--workers", type=int, default=4, help="parallel Spotify searches (1-8)")
    sp.add_argument("--out", required=True, help="where to write the selection (a private folder)")
    sp.set_defaults(fn=cmd_build)

    sp = sub.add_parser("queue")
    sp.add_argument("--selection", required=True)
    sp.add_argument("--confirm", required=True, metavar="CODE", help="the confirm_code of the list the user agreed to")
    sp.add_argument("--first", type=int, metavar="N", help="only the first N tracks of the list")
    sp.add_argument("--position", choices=["end", "front"], default="end")
    sp.add_argument("--max-tracks", type=int, default=75)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(fn=cmd_queue)

    sp = sub.add_parser("playlist")
    sp.add_argument("--selection", required=True)
    sp.add_argument("--confirm", required=True, metavar="CODE", help="confirm_code, or confirm_code_public with --public")
    sp.add_argument("--name", help="name of the new playlist")
    sp.add_argument("--public", action="store_true", help="only when the user asked for a public playlist")
    sp.add_argument("--max-tracks", type=int, default=2000)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(fn=cmd_playlist)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
