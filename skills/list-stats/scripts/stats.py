#!/usr/bin/env python3
"""Helper for the list-stats skill: numbers about a list of songs (a vote for the Top 2000 or the SNOB 2000, a year-end list...)
and a card to share. Dutch by default, English too (scripts/locales/<lang>.json).

Standard library only (Python 3.9+). It reads a LOCAL list file (it never fetches a page itself), looks the songs up on
Spotify through the Spotify desktop app's `spotify_cli` (read-only), and writes files only where it is told to. It never
changes anything in Spotify and stores nothing. The voter's name is only used on the card when the user gives one.

Commands:
  collect --file FILE [--order artist-title|title-artist] | --selection FILE   --out DATA [--workers N]
              read the list, find every song on Spotify (a Spotify link in the list wins), look up length, release date,
              plays, tempo and key per song and the monthly listeners per artist, write one data file;
              without a year in the list, the earliest release of the song on Spotify gives the year
  report  --data DATA [--lang nl|en] [--compare FILE] [--order ...]
              print the stats, as numbers and as sentences in the chosen language; --compare puts the list next to a
              (published) ranked list such as the final Top 2000
  card    --data DATA --out FILE.svg [--lang nl|en] [--title TEXT] [--name TEXT] [--compare FILE]
              draw a card to share (SVG, 1080 x 1350) and, when the computer can, convert it to PNG next to it
"""
import argparse
import csv
import difflib
import html
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor

TRACK_URI = re.compile(r"spotify:track:[A-Za-z0-9]{22}")
PLAYLIST_URI = re.compile(r"spotify:playlist:[A-Za-z0-9]+")
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 500  # a vote has a few dozen songs; this is for lists of that size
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


def read_list(path, order, max_rows=None):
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
    if len(rows) > (max_rows or MAX_ROWS):
        die("The list has %d rows; the limit is %d." % (len(rows), max_rows or MAX_ROWS), 5)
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


def norm(s):
    s = re.sub("[‘’ʼ'`]", "", str(s))  # don't, don’t and dont are the same word
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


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


def write_private(path, data):
    if os.path.islink(path):
        die("%s is a symbolic link; refusing to write through it." % path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)




# ---------------------------------------------------------------- texts and number formats (one file per language)

LOCALE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
YEAR_OK = ("list", "spotify_earliest")  # year sources good enough for the card
PLAYS_LIMIT = 10000000  # "less well known": fewer streams than this
LOOKUP_FIELDS = "duration,release_date,total_plays,bpm,key,mode"
ARTIST_URI = re.compile(r"spotify:artist:[A-Za-z0-9]{22}")


def load_locale(lang):
    if not re.fullmatch(r"[a-z]{2,3}", str(lang)):
        die("--lang must be a language code such as nl or en.", 5)
    try:
        with open(os.path.join(LOCALE_DIR, lang + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        have = sorted(n[:-5] for n in os.listdir(LOCALE_DIR) if n.endswith(".json"))
        die("No texts for language %r. Available: %s." % (lang, ", ".join(have)), 5)


def fmt_num(x, loc, decimals=0):
    n = loc["number"]
    whole, _, frac = ("%.*f" % (decimals, x)).partition(".")
    whole = "{:,}".format(int(whole)).replace(",", n["thousands"])
    return whole + (n["decimal"] + frac if frac else "")


def fmt_big(x, loc):
    """12345678 -> '12 million', 850000 -> '850 thousand' (in the language's own words)."""
    n = loc["number"]
    if x >= 1e9:
        return "%s %s" % (fmt_num(x / 1e9, loc, 1), n["billion"])
    if x >= 1e6:
        v = x / 1e6
        return "%s %s" % (fmt_num(v, loc, 1 if v < 10 else 0), n["million"])
    if x >= 1e3:
        return "%s %s" % (fmt_num(x / 1e3, loc), n["thousand"])
    return fmt_num(x, loc)


def fmt_dur(ms, loc):
    hours, minutes = divmod(int(round(ms / 60000.0)), 60)
    t = loc["time"]
    return "%d %s %d %s" % (hours, t["hour"], minutes, t["minute"]) if hours else "%d %s" % (minutes, t["minute"])


def fmt_clock(ms):
    m, s = divmod(int(round(ms / 1000.0)), 60)
    return "%d:%02d" % (m, s)


def song_plays(s):
    """Streams of a song: those of its most streamed version on Spotify (plays are split over re-releases and compilations)."""
    return s.get("plays_song") or s.get("plays") or 0


def label(s):
    return "%s - %s" % (s["artist"], s["title"])


# ---------------------------------------------------------------- collect: find the songs and look them up

def lookup_entities(uris, fields):
    """{uri: {'name', 'contributors': [uri...], 'meta': {field: value}}} for the uris Spotify can resolve."""
    out = {}
    for i in range(0, len(uris), 20):
        try:
            data = cli_json("lookup", *uris[i:i + 20], "--fields", fields)
        except CliError as e:
            die("Spotify lookup failed: %s" % e, 8)
        for e in data.get("entities", []) if isinstance(data, dict) else []:
            if not isinstance(e, dict) or not clean_text(e.get("name", "")):
                continue  # an uri Spotify could not resolve comes back without a name
            out[e.get("uri", "")] = {
                "name": clean_text(e["name"]),
                "contributors": [c.get("uri", "") for c in e.get("contributors", []) if isinstance(c, dict)],
                "meta": {m.get("field"): m.get("value") for m in e.get("metadata", []) if isinstance(m, dict)}}
    return out


def version_uris(song):
    """The matched track and the other recordings of the same song by the same artist on Spotify (same strict match: the title and
    every artist agree, no live or remix versions): re-releases and compilations as well as the original, to find the earliest."""
    found = {song["uri"]}
    for query in search_queries(song["artist"], song["title"])[:2]:
        try:
            tracks = cli_json("search", query, "--type", "track", "--limit", "30").get("tracks", [])
        except CliError:
            continue
        for t in tracks:
            if not isinstance(t, dict) or not TRACK_URI.fullmatch(str(t.get("uri", ""))):
                continue
            artists = [clean_text(a) for a in t.get("artists", [])]
            if artist_matches(song["artist"], artists) and title_rank(clean_text(t.get("name", "")), song["title"]) is not None:
                found.add(t["uri"])
        if len(found) > 1:
            break
    return sorted(found)[:25]


def artist_catalog(name):
    """{normalized title: [plays, song name]} for the artist's songs that a search for the artist's name returns: studio versions
    whose first credited artist is the artist. A part of the catalogue for big artists, which is enough to rank a song among them."""
    try:
        tracks = cli_json("search", name, "--type", "track", "--limit", "50").get("tracks", [])
    except CliError:
        return {}
    want, picked = norm(name), {}
    for t in tracks:
        if not isinstance(t, dict) or not TRACK_URI.fullmatch(str(t.get("uri", ""))):
            continue
        artists, title = [clean_text(a) for a in t.get("artists", [])], clean_text(t.get("name", ""))
        if artists and norm(artists[0]) == want and not _BAD.search(split_title(title)[2]):
            picked[t["uri"]] = title
    try:
        plays = lookup_entities(sorted(picked), "total_plays")
    except SystemExit:  # a failed lookup must not stop the other artists
        return {}
    cat = {}
    for uri, title in picked.items():
        n = num(plays.get(uri, {}).get("meta", {}).get("total_plays"), int)
        key = norm(split_title(title)[1])
        if n and (key not in cat or n > cat[key][0]):
            cat[key] = [n, title]
    return cat


def num(value, kind=float):
    try:
        return kind(float(value))
    except (TypeError, ValueError):
        return None


def cmd_collect(args):
    if bool(args.file) == bool(args.selection):
        die("Give either --file (a list) or --selection (from ranked-list-to-playlist).", 5)
    songs = []
    if args.file:
        _fmt, rows, _skipped, _extra, _rank_source = read_list(args.file, args.order)
        songs = [{k: r[k] for k in ("rank", "artist", "title", "year", "spotify_uri") if k in r} for r in rows]
        todo, done, lock = list(songs), {"n": 0}, threading.Lock()

        def work(s):
            track, why = find_track(s)
            with lock:
                done["n"] += 1
                if done["n"] % 10 == 0 or done["n"] == len(todo):
                    print("matched %d of %d" % (done["n"], len(todo)), file=sys.stderr)
            if track:
                s.update(matched=True, uri=track["uri"], name=track["name"], artists=track["artists"])
            else:
                s.update(matched=False, reason=why)
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as pool:
            list(pool.map(work, todo))
    else:
        try:
            with open(args.selection, encoding="utf-8") as f:
                sel = json.load(f)
        except (OSError, ValueError) as e:
            die("Cannot read the selection file: %s" % e, 5)
        for r in sel.get("rows", []) if isinstance(sel, dict) else []:
            s = {k: r[k] for k in ("rank", "artist", "title", "year") if k in r}
            uri = str(r.get("uri", ""))
            if r.get("status") == "matched" and TRACK_URI.fullmatch(uri):
                s.update(matched=True, uri=uri, name=clean_text(r.get("spotify", "")), artists=[])
            else:
                s.update(matched=False, reason=clean_text(r.get("reason", "not matched")))
            songs.append(s)
        if not songs:
            die("The selection has no rows.", 5)
        if len(songs) > MAX_ROWS:
            die("The list has %d songs; the limit is %d." % (len(songs), MAX_ROWS), 5)
    matched = [s for s in songs if s["matched"]]
    info = lookup_entities([s["uri"] for s in matched], LOOKUP_FIELDS)
    artist_uris = []
    for s in matched:
        e = info.get(s["uri"])
        if not e:
            s.update(matched=False, reason="the track could not be looked up on Spotify")
            continue
        m = e["meta"]
        s["name"] = e["name"]
        date = re.match(r"(\d{4})", str(m.get("release_date", "")))
        s.update(duration_ms=num(m.get("duration"), int), release_year=int(date.group(1)) if date else None,
                 plays=num(m.get("total_plays"), int), bpm=num(m.get("bpm")), key=clean_text(m.get("key", ""), 4) or None,
                 mode=str(m.get("mode", "")).lower() if str(m.get("mode", "")).lower() in ("major", "minor") else None)
        first = next((u for u in e["contributors"] if ARTIST_URI.fullmatch(str(u))), None)
        if first:
            s["artist_uri"] = first
            artist_uris.append(first)
    need = [s for s in songs if s["matched"]]  # the other versions of each song: the earliest gives the year, the most streamed the streams
    if need:
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as pool:
            versions = list(pool.map(version_uris, need))
        dates = lookup_entities(sorted({u for v in versions for u in v}), "release_date,total_plays")
        for s, v in zip(need, versions):
            years, plays = [], [s.get("plays") or 0]
            for u in v:
                meta = dates.get(u, {}).get("meta", {})
                m = re.match(r"(\d{4})", str(meta.get("release_date", "")))
                if m and int(m.group(1)) >= 1900:
                    years.append(int(m.group(1)))
                plays.append(num(meta.get("total_plays"), int) or 0)
            if years:
                s["earliest_year"], s["versions_checked"] = min(years), len(years)
            s["plays_song"] = max(plays)
    if not args.no_deep_cuts:  # where does the song stand among the artist's songs by streams: a hit, or a deep cut?
        todo = [s for s in songs if s["matched"] and song_plays(s)]
        names = {norm(first_artist(s["artist"])): first_artist(s["artist"]) for s in todo}
        with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as pool:
            cats = dict(zip(names, pool.map(artist_catalog, names.values())))
        for s in todo:
            entries = {k: list(v) for k, v in cats.get(norm(first_artist(s["artist"])), {}).items()}
            key = norm(split_title(s["name"])[1])
            entries[key] = [max(song_plays(s), entries.get(key, [0])[0]), s["name"]]
            if len(entries) >= 8:  # with fewer songs found, "deep cut" would mean nothing
                mine = entries[key][0]
                s["artist_rank"] = 1 + sum(1 for k, v in entries.items() if k != key and v[0] > mine)
                s["artist_titles"] = len(entries)
    arts = lookup_entities(sorted(set(artist_uris)), "monthly_listeners")
    for s in songs:
        a = arts.get(s.get("artist_uri", ""))
        if a:
            s["artist_listeners"] = num(a["meta"].get("monthly_listeners"), int)
    data = {"version": 1, "songs": songs, "list_has_year": any("year" in s for s in songs)}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), mode=0o700, exist_ok=True)
    write_private(args.out, data)
    print(json.dumps({"songs": len(songs), "matched": sum(1 for s in songs if s["matched"]),
                      "matched_by_link": sum(1 for s in songs if s["matched"] and s.get("spotify_uri") == s.get("uri")),
                      "not_matched": [{"rank": s["rank"], "artist": s["artist"], "title": s["title"], "reason": s.get("reason")}
                                      for s in songs if not s["matched"]][:100],
                      "data_file": os.path.abspath(args.out)}, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- the numbers

def first_artist(name):
    return _FIRST_ARTIST.split(name, maxsplit=1)[0]


def load_data(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        die("Cannot read the data file: %s" % e, 5)
    if not isinstance(data, dict) or not isinstance(data.get("songs"), list) or not data["songs"]:
        die("The data file has no songs. Run collect first.", 5)
    return data


def compare_with(songs, final_rows):
    """Which of the songs are in a published ranked list, matched on first artist and main title (accents and case ignored), and how they did."""
    index = {}
    for r in final_rows:
        key = (norm(first_artist(r["artist"])), norm(split_title(r["title"])[1]))
        if key not in index or r["rank"] < index[key]["rank"]:
            index[key] = r
    hits, misses = [], []
    for s in songs:
        r = index.get((norm(first_artist(s["artist"])), norm(split_title(s["title"])[1])))
        (hits if r else misses).append(dict(s, final_rank=r["rank"]) if r else s)
    hits.sort(key=lambda s: s["final_rank"])
    out = {"in": len(hits), "total": len(songs), "best": hits[0] if hits else None, "hits": hits, "misses": misses,
           "list_size": len(final_rows)}
    if hits:
        ranks = [s["final_rank"] for s in hits]
        out.update(avg_rank=statistics.mean(ranks), median_rank=statistics.median(ranks),
                   bands=[(n, sum(1 for r in ranks if r <= n)) for n in (100, 500, 1000) if n <= len(final_rows)])
        known = [s for s in hits if song_plays(s)]
        out["unlikely"] = min(known, key=song_plays) if len(hits) >= 2 and known else None
    final_artists = {norm(first_artist(r["artist"])) for r in final_rows}
    out["misses_artist_in_list"] = [s for s in misses if norm(first_artist(s["artist"])) in final_artists]
    return out


def compute_stats(data, compare=None):
    songs = data["songs"]
    matched = [s for s in songs if s.get("matched")]
    st = {"total": len(songs), "matched": len(matched),
          "not_matched": [{"rank": s["rank"], "artist": s["artist"], "title": s["title"], "reason": s.get("reason")} for s in songs if not s.get("matched")]}
    counts = {}
    for s in songs:
        k = norm(first_artist(s["artist"]))
        counts.setdefault(k, [first_artist(s["artist"]), 0])[1] += 1
    st["artists"] = len(counts)
    st["multi_artists"] = sorted(([n, c] for n, c in counts.values() if c > 1), key=lambda x: (-x[1], x[0]))
    durs = [s for s in matched if s.get("duration_ms")]
    if durs:
        st["time"] = {"total_ms": sum(s["duration_ms"] for s in durs), "avg_ms": statistics.mean(s["duration_ms"] for s in durs),
                      "longest": max(durs, key=lambda s: s["duration_ms"]), "shortest": min(durs, key=lambda s: s["duration_ms"]), "n": len(durs)}
    list_years = [(s["year"], s) for s in songs if s.get("year")]
    spot_years = [(s["release_year"], s) for s in matched if s.get("release_year")]
    early_years = [(s["earliest_year"], s) for s in matched if s.get("earliest_year")]
    use_list = len(list_years) >= max(1, len(songs) // 2)
    use_early = not use_list and len(early_years) >= max(1, len(matched) // 2)
    pairs = list_years if use_list else early_years if use_early else spot_years
    if pairs:
        ys = sorted(y for y, _ in pairs)
        dec = {}
        for y in ys:
            dec[y // 10 * 10] = dec.get(y // 10 * 10, 0) + 1
        st["years"] = {"source": "list" if use_list else "spotify_earliest" if use_early else "spotify", "oldest": min(pairs, key=lambda p: p[0]), "newest": max(pairs, key=lambda p: p[0]),
                       "median": int(statistics.median(ys)), "mean": int(round(statistics.mean(ys))), "decades": sorted(dec.items()), "n": len(ys)}
    plays = [s for s in matched if song_plays(s)]
    if plays:
        pl = sorted(song_plays(s) for s in plays)
        st["plays"] = {"median": statistics.median(pl), "under_limit": sum(1 for p in pl if p < PLAYS_LIMIT) / float(len(pl)),
                       "top": max(plays, key=song_plays), "low": min(plays, key=song_plays), "n": len(pl)}
    bpms = [s for s in matched if s.get("bpm")]
    if bpms:
        st["tempo"] = {"avg": statistics.mean(s["bpm"] for s in bpms), "slow": min(bpms, key=lambda s: s["bpm"]),
                       "fast": max(bpms, key=lambda s: s["bpm"]), "n": len(bpms)}
    modes = [s["mode"] for s in matched if s.get("mode")]
    if modes:
        st["mode"] = {"minor": modes.count("minor") / float(len(modes)), "major": modes.count("major") / float(len(modes)), "n": len(modes)}
    seen, lis = set(), []
    for s in matched:
        if s.get("artist_listeners") and s.get("artist_uri") not in seen:
            seen.add(s["artist_uri"])
            lis.append((s["artist_listeners"], first_artist(s["artist"])))
    if lis:
        st["listeners"] = {"median": statistics.median(v for v, _ in lis), "big": max(lis), "small": min(lis), "n": len(lis)}
    deep = [s for s in matched if s.get("artist_rank")]
    if len(deep) >= 3:
        st["deep"] = {"n": len(deep), "top3": sum(1 for s in deep if s["artist_rank"] <= 3), "number_one": sum(1 for s in deep if s["artist_rank"] == 1),
                      "deep_cuts": sum(1 for s in deep if s["artist_rank"] > 10), "deepest": max(deep, key=lambda s: (s["artist_rank"], -song_plays(s)))}
    if compare is not None:
        st["compare"] = compare
    return st


def load_compare(args, songs):
    if not args.compare:
        return None
    _fmt, rows, _sk, _ex, _rs = read_list(args.compare, args.order, max_rows=10000)  # a published list is long: the Top 2000 has 2000 rows
    return compare_with(songs, rows)


def sentences(st, loc, list_name=""):
    """The stats as sentences in the language of loc. Returns (lines, notes)."""
    L = loc
    f = lambda key, **kw: L[key].format(**kw)
    lines, notes = [], []
    lines.append(f("r_songs", n=st["total"], a=st["artists"]))
    if st["multi_artists"]:
        lines.append(f("r_multi", list=", ".join("%s (%d)" % (n, c) for n, c in st["multi_artists"][:6])))
    if "compare" in st:
        c = st["compare"]
        name = list_name or "list"
        if c["best"]:
            lines.append(f("r_compare", n=c["in"], total=c["total"], list=name, rank=c["best"]["final_rank"], song=label(c["best"])))
        else:
            lines.append(f("r_compare_none", total=c["total"], list=name))
        if c.get("avg_rank"):
            bands = ", ".join(f("band", n=n, k=k) for n, k in c["bands"])
            lines.append(f("r_compare_avg" if bands else "r_compare_avg_short", avg=fmt_num(c["avg_rank"], L), median=fmt_num(c["median_rank"], L), bands=bands))
        if c.get("unlikely"):
            u = c["unlikely"]
            lines.append(f("r_compare_unlikely", song=label(u), rank=u["final_rank"], plays=fmt_big(song_plays(u), L)))
        if c["misses"]:
            lines.append(f("r_compare_missing", list=", ".join(label(s) for s in c["misses"][:8])))
        if c["misses_artist_in_list"]:
            lines.append(f("r_compare_artist", n=len(c["misses_artist_in_list"]), m=len(c["misses"])))
    if "time" in st:
        t = st["time"]
        lines.append(f("r_time", d=fmt_dur(t["total_ms"], L), avg=fmt_dur(t["avg_ms"], L),
                       longest="%s (%s)" % (label(t["longest"]), fmt_clock(t["longest"]["duration_ms"])),
                       shortest="%s (%s)" % (label(t["shortest"]), fmt_clock(t["shortest"]["duration_ms"]))))
    if "years" in st:
        y = st["years"]
        src = L["year_src_" + {"list": "list", "spotify_earliest": "earliest", "spotify": "spotify"}[y["source"]]]
        lines.append(f("r_years", src=src, oldest="%d (%s)" % (y["oldest"][0], label(y["oldest"][1])),
                       newest="%d (%s)" % (y["newest"][0], label(y["newest"][1])), median=y["median"]))
        lines.append(f("r_decades", list=", ".join("%s: %d" % (L["decade"].format(d=d), n) for d, n in y["decades"])))
        if y["source"] != "list":
            notes.append(L["note_year_earliest" if y["source"] == "spotify_earliest" else "note_year_spotify"])
    if "tempo" in st:
        t = st["tempo"]
        lines.append(f("r_tempo", avg=fmt_num(t["avg"], L), slow="%s (%s)" % (fmt_num(t["slow"]["bpm"], L), label(t["slow"])),
                       fast="%s (%s)" % (fmt_num(t["fast"]["bpm"], L), label(t["fast"]))))
        notes.append(L["note_bpm"])
    if "mode" in st:
        lines.append(f("r_mode", major=fmt_num(st["mode"]["major"] * 100, L), minor=fmt_num(st["mode"]["minor"] * 100, L)))
        if L["note_bpm"] not in notes:
            notes.append(L["note_bpm"])
    if "plays" in st:
        p = st["plays"]
        lines.append(f("r_plays", median=fmt_big(p["median"], L), pct=fmt_num(p["under_limit"] * 100, L), limit=fmt_big(PLAYS_LIMIT, L),
                       top="%s (%s)" % (label(p["top"]), fmt_big(song_plays(p["top"]), L)), low="%s (%s)" % (label(p["low"]), fmt_big(song_plays(p["low"]), L))))
        notes.append(L["note_plays"])
    if "listeners" in st:
        li = st["listeners"]
        lines.append(f("r_listeners", median=fmt_big(li["median"], L), big="%s (%s)" % (li["big"][1], fmt_big(li["big"][0], L)),
                       small="%s (%s)" % (li["small"][1], fmt_big(li["small"][0], L))))
    if "deep" in st:
        d = st["deep"]
        lines.append(f("r_deep", n=d["n"], top3=d["top3"], first=d["number_one"], deep=d["deep_cuts"], song=label(d["deepest"]),
                       rank=d["deepest"]["artist_rank"], titles=d["deepest"]["artist_titles"], artist=first_artist(d["deepest"]["artist"])))
        notes.append(L["note_deep"])
    lines.append(f("r_coverage", n=st["matched"], total=st["total"], missing=st["total"] - st["matched"]))
    return lines, notes


def cmd_report(args):
    data, loc = load_data(args.data), load_locale(args.lang)
    st = compute_stats(data, load_compare(args, data["songs"]))
    lines, notes = sentences(st, loc, clean_text(args.compare_name or "", 60) or loc["default_list"])
    print(json.dumps({"language": loc["language"], "lines": lines, "notes": notes, "coverage": {"matched": st["matched"], "total": st["total"]},
                      "not_matched": st["not_matched"], "stats": st}, indent=2, ensure_ascii=False, default=str))


# ---------------------------------------------------------------- the card (SVG, and PNG when the computer can)

W, H = 1080, 1350
BG, PANEL, ACCENT, TEXT, MUTED = "#14213d", "#1f2f56", "#fca311", "#ffffff", "#9fb3d9"
FONT = "Helvetica Neue, Helvetica, Arial, sans-serif"

# The look of a card. "top2000" and "snob" echo the colours and layout of the vote pages of the NPO Radio 2 Top 2000 and the Pinguin Radio
# SNOB 2000; no logos or fonts of theirs are used (their fonts are not on a computer by default, so the card falls back to a plain sans-serif).
THEMES = {
    "default": dict(font=FONT, bg=BG, tile=PANEL, tile_edge=None, tile_shadow=None, tile_bar=None, value=TEXT, label=ACCENT, label_upper=False, sub=MUTED,
                    bar="#3d5a94", bar_hi=ACCENT, count=TEXT, hl=TEXT, bullet=ACCENT, bullet_text=BG, muted=MUTED, header="plain"),
    "top2000": dict(font='NPO Nova Text, Open Sans, Helvetica Neue, Helvetica, Arial, sans-serif', bg="#f5f5f5", tile="#ffffff", tile_edge=None,
                    tile_shadow="#e3e4e8", tile_bar=None, value="#101113", label="#da161c", label_upper=False, sub="#74757b",
                    bar="#c4c5ca", bar_hi="#da161c", count="#101113", hl="#101113", bullet="#da161c", bullet_text="#ffffff", muted="#74757b", header="gradient"),
    "snob": dict(font='sofia-pro, Helvetica Neue, Helvetica, Arial, sans-serif', bg="#f9fafb", tile="#ffffff", tile_edge="#e5e7eb",
                 tile_shadow=None, tile_bar="#ed1f24", value="#0a073f", label="#6b7280", label_upper=True, sub="#6b7280",
                 bar="#0a073f", bar_hi="#ed1f24", count="#0a073f", hl="#0a073f", bullet="#0a073f", bullet_text="#ffffff", muted="#6b7280", header="card"),
}


def pick_theme(style, *names):
    """The look for --style: 'auto' picks it from the list's name (a name with 'snob' gets the SNOB look, one with 'top 2000' the Top 2000 look)."""
    if style != "auto":
        return style
    text = " ".join(names).lower()
    return "snob" if "snob" in text else "top2000" if re.search(r"top\s*2000", text) else "default"


def fit(text, max_w, size, min_size=18, bold=False, wide=False):
    """(text, font size) that fits in max_w pixels: the size shrinks to min_size, then the text is cut with an ellipsis."""
    k = (0.60 if bold else 0.55) * (1.25 if wide else 1)
    text = clean_text(text, 200)
    while len(text) * size * k > max_w and size > min_size:
        size -= 2
    while len(text) * size * k > max_w and len(text) > 3:
        text = text[:-2].rstrip() + "…"
    return text, size


def svg_text(x, y, text, size, fill, bold=False, anchor="start", max_w=None, min_size=18, font=None, spacing=0, wide=False):
    if max_w:
        text, size = fit(text, max_w, size, min_size, bold, wide)
    return '<text x="%d" y="%d" font-family="%s" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s"%s>%s</text>' % (
        x, y, html.escape(font or FONT, quote=True), size, "700" if bold else "400", fill, anchor,
        ' letter-spacing="%s"' % spacing if spacing else "", html.escape(clean_text(text, 200), quote=True))


def card_tiles(st, loc, list_name):
    """Up to six (value, label, sub) tiles, the most telling first; a tile is left out when the data is too thin (fewer than 3 songs).
    Spotify's key (major or minor) is a rough estimate and is not put on the card. A year is: from the list itself, or the earliest release
    of the song that was found on Spotify; a plain Spotify release date (YEAR_OK leaves it out) is too often a re-release."""
    L, tiles = loc, []
    if "compare" in st:
        c = st["compare"]
        tiles.append((L["tile_compare_val"].format(n=c["in"], total=c["total"]), L["tile_compare"].format(list=list_name),
                      L["tile_compare_sub"].format(rank=c["best"]["final_rank"]) if c["best"] else ""))
        if c["in"] >= 2:
            tiles.append(("#" + fmt_num(c["avg_rank"], L), L["tile_compare_avg"], L["tile_compare_avg_sub"].format(median=fmt_num(c["median_rank"], L))))
    tiles.append((fmt_num(st["total"], L), L["tile_songs"], L["tile_songs_sub"].format(n=st["artists"])))
    if "time" in st and st["time"]["n"] >= 3:
        t = st["time"]
        tiles.append((fmt_dur(t["total_ms"], L), L["tile_time"], L["tile_time_sub"].format(avg=fmt_dur(t["avg_ms"], L))))
    if "years" in st and st["years"]["source"] in YEAR_OK and st["years"]["n"] >= 3:
        y = st["years"]
        tiles.append((str(y["mean"]), L["tile_year"], L["tile_year_sub"].format(oldest=y["oldest"][0], newest=y["newest"][0])))
    elif "listeners" in st and st["listeners"]["n"] >= 3:
        tiles.append((fmt_big(st["listeners"]["median"], L), L["tile_listeners"], L["tile_listeners_sub"]))
    if "deep" in st:
        d = st["deep"]
        if d["deep_cuts"] >= 1:
            tiles.append((L["tile_deep_val"].format(n=d["deep_cuts"], total=d["n"]), L["tile_deep"], L["tile_deep_sub"]))
        else:
            tiles.append((L["tile_deep_val"].format(n=d["top3"], total=d["n"]), L["tile_hits"], L["tile_hits_sub"]))
    if "plays" in st and st["plays"]["n"] >= 3:
        p = st["plays"]
        tiles.append((fmt_big(p["median"], L), L["tile_plays"], L["tile_plays_sub"].format(pct=fmt_num(p["under_limit"] * 100, L), limit=fmt_big(PLAYS_LIMIT, L))))
    if "tempo" in st and st["tempo"]["n"] >= 3:  # last: Spotify's tempo is an estimate
        t = st["tempo"]
        tiles.append((L["tile_tempo_val"].format(v=fmt_num(t["avg"], L)), L["tile_tempo"],
                      L["tile_tempo_sub"].format(slow=fmt_num(t["slow"]["bpm"], L), fast=fmt_num(t["fast"]["bpm"], L))))
    return tiles[:6]


def card_highlights(st, loc):
    L, out = loc, []
    if "compare" in st and st["compare"]["best"]:
        b = st["compare"]["best"]
        out.append(L["hl_top"].format(rank=b["final_rank"], song=label(b)))
        u = st["compare"].get("unlikely")
        if u and u is not b:
            out.append(L["hl_unlikely"].format(rank=u["final_rank"], song=label(u)))
    if "years" in st and st["years"]["source"] in YEAR_OK:
        y = st["years"]["oldest"]
        out.append(L["hl_oldest"].format(song=label(y[1]), year=y[0]))
    elif "time" in st:
        t = st["time"]["longest"]
        out.append(L["hl_longest"].format(song=label(t), duration=fmt_clock(t["duration_ms"])))
    if "deep" in st and st["deep"]["deep_cuts"] >= 1:
        d = st["deep"]["deepest"]
        out.append(L["hl_deep"].format(title=d["title"], rank=d["artist_rank"], artist=first_artist(d["artist"])))
    elif "plays" in st and st["plays"]["n"] >= 3:
        low = st["plays"]["low"]
        out.append(L["hl_obscure"].format(song=label(low), plays=fmt_big(song_plays(low), loc)))
    return out[:3]


def decade_bars(st):
    """[(decade, count)] from the first to the last decade, the empty ones in between included, or None when a chart is not worth drawing."""
    y = st.get("years")
    if not y or y["source"] not in YEAR_OK or y["n"] < 3:
        return None
    d = dict(y["decades"])
    bars = [(x, d.get(x, 0)) for x in range(min(d), max(d) + 10, 10)][-10:]
    return bars if len(bars) >= 2 else None


def draw_chart(bars, loc, th, top, base, x0=60, width=960):
    """Bars per decade: the title at `top`, the bars standing on `base`, the decades under them."""
    f = th["font"]
    out = [svg_text(x0, top, loc["chart_decades"], 26, th["muted"], font=f)]
    pitch, biggest, room = width / float(len(bars)), max(c for _, c in bars), 105
    bw = min(84, pitch - 14)
    for i, (dec, count) in enumerate(bars):
        cx = x0 + pitch * i + pitch / 2
        h = 5 if count == 0 else 10 + (room - 10) * count / float(biggest)
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="6" fill="%s"/>' % (cx - bw / 2, base - h, bw, h, th["bar_hi"] if count == biggest else th["bar"]))
        if count:
            out.append(svg_text(int(cx), int(base - h - 9), str(count), 24, th["count"], True, anchor="middle", font=f))
        out.append(svg_text(int(cx), base + 30, loc["decade"].format(d=dec), 22, th["muted"], anchor="middle", max_w=pitch - 4, min_size=14, font=f))
    return out


def draw_header(st, loc, th, style, title, name, list_name):
    """The top of the card, 0 to about 200 pixels; every look has its own."""
    f, full = th["font"], loc["card_title"].format(list=title or list_name)
    if th["header"] == "gradient":  # a dark band with a red-to-green-to-red wash, as on the Top 2000 page
        out = ['<defs><linearGradient id="hd" x1="0" y1="0" x2="1" y2="0.4"><stop offset="0" stop-color="#6c090d"/><stop offset="0.5" stop-color="#213b35"/>'
               '<stop offset="1" stop-color="#351014"/></linearGradient></defs>', '<rect width="%d" height="200" fill="url(#hd)"/>' % W]
        out.append(svg_text(60, 118, full, 56, "#ffffff", True, max_w=W - 120, min_size=32, font=f))
        if name:
            out.append(svg_text(60, 168, loc["card_by"].format(name=name), 32, "#e7d9d9", max_w=W - 120, font=f))
        return out
    if th["header"] == "card":  # a navy card with a small spaced label above the title, the number of songs in red, as on the SNOB page
        label = (title or list_name).upper() + ("  ·  " + loc["card_by"].format(name=name).upper() if name else "")
        out = ['<rect x="40" y="36" width="%d" height="158" rx="22" fill="#0a073f"/>' % (W - 80),
               svg_text(76, 84, label, 20, "#a5a3cf", True, max_w=W - 150, min_size=14, font=f, spacing=3, wide=True)]
        head = html.escape(clean_text(loc["card_title_snob"].format(n="\ue000"), 80))
        left, right = head.split("\ue000")
        size = 54 if len(left + right) < 28 else 44
        out.append('<text x="76" y="156" font-family="%s" font-size="%d" font-weight="700" fill="#ffffff">%s<tspan fill="#ed1f24">%d</tspan>%s</text>'
                   % (html.escape(f, quote=True), size, left, st["total"], right))
        return out
    out = ['<rect x="60" y="56" width="120" height="10" rx="5" fill="%s"/>' % th["bullet"], svg_text(60, 140, full, 60, ACCENT, True, max_w=W - 120, min_size=34, font=f)]
    if name:
        out.append(svg_text(60, 190, loc["card_by"].format(name=name), 32, th["muted"], max_w=W - 120, font=f))
    return out


def draw_card(st, loc, title, name, list_name, style="default"):
    th = THEMES[style]
    f = th["font"]
    p = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (W, H, W, H),
         '<rect width="%d" height="%d" fill="%s"/>' % (W, H, th["bg"])]
    p.extend(draw_header(st, loc, th, style, title, name, list_name))
    for i, (value, lab, sub) in enumerate(card_tiles(st, loc, list_name)):
        x, y = 60 + (i % 2) * 500, 225 + (i // 2) * 215
        if th["tile_shadow"]:
            p.append('<rect x="%d" y="%d" width="480" height="200" rx="16" fill="%s"/>' % (x, y + 4, th["tile_shadow"]))
        p.append('<rect x="%d" y="%d" width="480" height="200" rx="%d" fill="%s"%s/>' % (
            x, y, 16 if th["tile_shadow"] or th["tile_edge"] else 22, th["tile"], ' stroke="%s" stroke-width="2"' % th["tile_edge"] if th["tile_edge"] else ""))
        if th["tile_bar"]:
            p.append('<rect x="%d" y="%d" width="8" height="200" rx="4" fill="%s"/>' % (x, y, th["tile_bar"]))
        tx = x + (38 if th["tile_bar"] else 30)
        p.append(svg_text(tx, y + 88, value, 66, th["value"], True, max_w=410, min_size=34, font=f))
        p.append(svg_text(tx, y + 132, lab.upper() if th["label_upper"] else lab, 22 if th["label_upper"] else 28, th["label"], th["label_upper"],
                          max_w=410, min_size=14, font=f, spacing=2 if th["label_upper"] else 0, wide=th["label_upper"]))
        if sub:
            p.append(svg_text(tx, y + 168, sub, 23, th["sub"], max_w=410, min_size=17, font=f))
    bars = decade_bars(st)
    if bars:
        p.extend(draw_chart(bars, loc, th, top=906, base=1066))
    y = 1155 if bars else 910
    for i, line in enumerate(card_highlights(st, loc)):
        if style == "snob":  # a numbered square, the first one red, like the list on the page
            p.append('<rect x="60" y="%d" width="32" height="32" rx="6" fill="%s"/>' % (y + i * 44 - 25, "#ed1f24" if i == 0 else th["bullet"]))
            p.append(svg_text(76, y + i * 44 - 2, str(i + 1), 20, th["bullet_text"], True, anchor="middle", font=f))
        else:
            p.append('<circle cx="70" cy="%d" r="7" fill="%s"/>' % (y + i * 44 - 10, th["bullet"]))
        p.append(svg_text(106 if style == "snob" else 92, y + i * 44, line, 28, th["hl"], max_w=W - (166 if style == "snob" else 152), min_size=19, font=f))
    p.append(svg_text(60, 1293, loc["card_basis"].format(n=st["matched"], total=st["total"]), 24, th["muted"], max_w=W - 120, font=f))
    p.append(svg_text(60, 1329, loc["card_credit"], 22, th["muted"], max_w=W - 120, min_size=15, font=f))
    p.append("</svg>")
    return "\n".join(p)


def run_quiet(cmd, timeout=90):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def to_png(svg_path, png_path):
    """Convert the card to PNG with a tool that is already on the computer. Returns the tool's name, or None."""
    tmp = tempfile.mkdtemp(prefix="list-stats-")
    try:
        attempts = []
        if shutil.which("rsvg-convert"):
            attempts.append(("rsvg-convert", ["rsvg-convert", "-w", str(W), "-o", png_path, svg_path], png_path))
        if shutil.which("magick"):
            attempts.append(("ImageMagick", ["magick", "-background", "none", "-density", "144", svg_path, png_path], png_path))
        if sys.platform == "darwin" and shutil.which("qlmanage") and shutil.which("sips"):
            # Quick Look only makes square thumbnails and scales the picture to fill them: put the card in the middle of a
            # square of its own and cut it out again afterwards
            with open(svg_path, encoding="utf-8") as f:
                inner = f.read().split(">", 1)[1].rsplit("</svg>", 1)[0]
            wrapper = os.path.join(tmp, "square.svg")
            with open(wrapper, "w", encoding="utf-8") as f:
                f.write('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d"><rect width="%d" height="%d" fill="%s"/>'
                        '<g transform="translate(%d 0)">%s</g></svg>' % (H, H, H, H, H, H, BG, (H - W) // 2, inner))
            attempts.append(("Quick Look", ["qlmanage", "-t", "-s", str(H), "-o", tmp, wrapper], os.path.join(tmp, "square.svg.png")))
        browsers = [shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "chrome")]
        browsers += [p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                                 r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                 r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if os.path.exists(p)]
        for b in [b for b in browsers if b][:1]:
            shot = os.path.join(tmp, "shot.png")
            attempts.append(("headless browser", [b, "--headless", "--disable-gpu", "--hide-scrollbars", "--screenshot=" + shot,
                                                   "--window-size=%d,%d" % (W, H), "file://" + os.path.abspath(svg_path).replace(os.sep, "/")], shot))
        for name, cmd, produced in attempts:
            if run_quiet(cmd) and os.path.isfile(produced) and os.path.getsize(produced) > 1000:
                with open(produced, "rb") as f:
                    if f.read(8) != b"\x89PNG\r\n\x1a\n":
                        continue
                if name == "Quick Look":
                    run_quiet(["sips", "--cropToHeightWidth", str(H), str(W), produced])
                if os.path.abspath(produced) != os.path.abspath(png_path):
                    shutil.move(produced, png_path)
                return name
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_card(args):
    data, loc = load_data(args.data), load_locale(args.lang)
    st = compute_stats(data, load_compare(args, data["songs"]))
    if st["matched"] < 3:
        die("Fewer than 3 songs were found on Spotify, so there is nothing worth a card.", 5)
    out = os.path.abspath(args.out)
    if not out.lower().endswith(".svg"):
        die("--out must end in .svg (the PNG is written next to it).", 5)
    png = out[:-4] + ".png"
    for path in (out, png):
        if os.path.islink(path):
            die("%s is a symbolic link; refusing to write through it." % path)
        if os.path.exists(path) and not args.force:
            die("%s exists already. Choose another name, or use --force to replace it." % path, 5)
    list_name = clean_text(args.compare_name or "", 60) or loc["default_list"]
    style = pick_theme(args.style, args.title or "", args.compare_name or "")
    svg = draw_card(st, loc, clean_text(args.title or "", 60), clean_text(args.name or "", 40), list_name, style)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(svg)
    tool = to_png(out, png)
    notes = sentences(st, loc, list_name)[1]
    print(json.dumps({"svg": out, "png": png if tool else None, "png_made_with": tool,
                      "style": style, "year_source": st.get("years", {}).get("source"), "notes_for_the_user": notes,
                      "hint": None if tool else "No tool for PNG was found. Open the SVG in a browser and take a screenshot, or install rsvg-convert or ImageMagick."},
                     indent=2, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def order_arg(sp):
        sp.add_argument("--order", choices=["artist-title", "title-artist"], default="artist-title",
                        help="for lines such as '12. A - B': which comes first (default artist-title)")

    def lang_args(sp):
        sp.add_argument("--lang", default="nl", help="language of the texts: nl (default) or en")
        sp.add_argument("--compare", metavar="FILE", help="a published ranked list (the same file formats) to put the songs next to")
        sp.add_argument("--compare-name", metavar="TEXT", help="name of that list, for example 'Top 2000'")
        order_arg(sp)

    sp = sub.add_parser("collect")
    sp.add_argument("--file", help="the list, as a local file (CSV/TSV, lines, or JSON)")
    sp.add_argument("--selection", help="or a selection file made by ranked-list-to-playlist (its matches are reused)")
    sp.add_argument("--workers", type=int, default=4)
    sp.add_argument("--no-deep-cuts", action="store_true", help="skip the hit or deep cut check (it needs about one extra search per artist)")
    sp.add_argument("--out", required=True, help="where to write the data file (a private folder)")
    order_arg(sp)
    sp.set_defaults(fn=cmd_collect)

    sp = sub.add_parser("report")
    sp.add_argument("--data", required=True)
    lang_args(sp)
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser("card")
    sp.add_argument("--data", required=True)
    sp.add_argument("--out", required=True, help="where to write the card, ending in .svg; a PNG is written next to it")
    sp.add_argument("--title", help="name of the list on the card, for example 'Top 2000 stemlijst'")
    sp.add_argument("--name", help="a name to show on the card; only when the user asks for it")
    sp.add_argument("--force", action="store_true", help="replace an existing card")
    sp.add_argument("--style", choices=["auto", "default", "top2000", "snob"], default="auto",
                    help="the look: top2000 and snob echo the vote pages of those lists; auto picks from the list name (--title)")
    lang_args(sp)
    sp.set_defaults(fn=cmd_card)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
