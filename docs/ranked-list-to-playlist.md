# ranked-list-to-playlist

Turns a ranked list of songs into a Spotify playlist in the order of the list. Made for lists such as the NPO Radio 2 Top 2000 and the SNOB 2000, but it works for any ranked list of songs: a year-end list, a magazine's best songs, a top 100. You see what was found and what was not, and only after you say yes it is saved as a playlist (private unless you say public) and/or the first songs are put in your queue.

Install, requirements and how to call a skill are in the [main README](../README.md). The skill's instructions for the agent are in [`SKILL.md`](../skills/ranked-list-to-playlist/SKILL.md).

## How it works

1. You give the list: a file, or a web page or text that the agent saves to a file. The script reads only that local file; it never fetches a page itself and never touches a voting site.
2. `inspect` shows how the file is read: the format, the number of rows, skipped lines, gaps or duplicates in the ranks, whether there is a year column, and the first and last rows. You confirm it was read right.
3. You choose a slice (or the whole list) and the order.
4. The script searches every song on Spotify and matches it strictly (see below).
5. It shows how many songs were matched, and every song that was not found with its rank and the reason.
6. You choose: a playlist, the queue (up to 75 songs), both, or nothing.

Example requests:

- "Top 2000 as a playlist, only the top 100"
- "Make a playlist of the songs from 1975 to 1979 in this list"
- "All songs by Queen in this list, as a countdown"
- "SNOB 2000, ranks 1 to 200, name it Snob top 200"

## The list file

| Format | Looks like | Notes |
|--------|------------|-------|
| CSV or TSV with a header | `rank;artist;title;year` | Column names in English or Dutch are recognised (`positie`, `artiest`, `titel`, `jaar`...). Other columns are kept in the selection. Without a rank column the order of the file is the rank. |
| Lines | `12. Artist - Title` or `12) ...`, `#12 ...`, with an optional year at the end, `(1975)` | If the lines are written title first, say so (`--order title-artist`). The first ` - ` splits artist and title, so a title such as `Song - 2011 Remaster` stays whole. |
| JSON | a list of objects, or `{"rows": [...]}` | Same fields as the CSV. |

A column with Spotify track links (`spotify_link`, `spotify`, `link`..., either `https://open.spotify.com/track/...` or `spotify:track:...`) is used as an exact match: the list's own answer wins over a search. A link that cannot be resolved falls back to searching.

**Vote pages.** Pages such as an NPO Radio 2 Top 2000 vote page or a Pinguin Radio SNOB 2000 vote page show one person's selection. They are built with JavaScript, so the list is not in the page text; it sits in data inside the page source (a Next.js payload on NPO, an Angular `ng-state` block on Pinguin Radio, which also has the year and a Spotify link per song). The agent can pull it out into a CSV. A vote page is a selection, not a ranking, so the order is the order shown.

Limits: 5 MB and 10000 rows. A list of albums (an album column and no song title column) is refused; this skill handles songs only.

## Slices and order

Slices use only what the list contains:

| Slice | Option | Needs |
|-------|--------|-------|
| Ranks | `--from N --to M` | nothing |
| Artist | `--artist NAME` (repeatable) | nothing; the name has to appear in the artist field, ignoring case and accents |
| Years or a decade | `--years 1975-1979`, `--decade 1980s` | a year column in the list |

Years are never guessed from Spotify (the release year of a remaster or a compilation is often wrong). Without a year column the skill says so and offers rank or artist instead. Language, nationality and album filters are not built in; columns like that are kept in the selection for later.

Order: rank 1 first by default; `--reverse` gives the countdown (the highest rank number first), which is how the Top 2000 is broadcast.

## A long list

A full list of 2000 songs means several thousand searches, a few at a time. Progress goes to stderr. The skill offers a slice first, and the whole list as an option.

If a run is interrupted (the session ends, Spotify is closed), the matches so far are kept in a progress file next to the selection file, in the private folder the agent made. `build --resume` continues from there. The folder is deleted when the run is finished or you say to stop.

## Matching on Spotify

Matching is strict on purpose, because a list with a wrong song is worse than one with a gap:

- **The title** has to be the same as in the list, ignoring case, accents, punctuation and "feat." notes.
- **Versions:** the plain title is preferred over a remaster. Results with a live, remix, karaoke, instrumental, acoustic, cover, edit or similar note are never chosen when the list's title does not carry that note.
- **The artists:** the first artist has to agree, and every artist the list names has to be credited on the Spotify track, so a solo version does not stand in for a duet. A track that credits one more artist than the list does is accepted.
- **No match:** the song is left out and reported with its rank ("not found on Spotify", "only live, remix or other versions found", or a hint that names a close result: the artist credits differ from the list's, the list's artist is a guest and not the first credited artist, or the title is one typo or space away). A hint is never used automatically. Nothing is replaced by a guess; you can add such a track by hand. Typos in a list, such as a voter's own spelling, are a common reason for a miss. The playlist description says how many songs of the slice are in it, for example "87 of 100".
- **The same track twice** (two ranks that match one Spotify track) is added once, and the selection notes it.

## The playlist and the queue

- **Playlist:** the name is "<list title> (<slice>)", with ", countdown" for `--reverse`, or the name you type. Private unless you say public. Up to 2000 tracks by default. Every run creates a new playlist; the skill cannot update or delete one (`spotify_cli` cannot delete playlists, so remove test playlists in the Spotify app).
- **Queue:** up to 75 songs. For a longer list the skill offers the first songs in the order of the list (`--first N`), at the end of the queue or in front ("play next"). It cannot take tracks out of the queue again. It never plays, pauses or skips.

## Safety and limits

- `inspect` and `build` only read (the local file and Spotify's search). Only `playlist` and `queue` change Spotify, and only with your yes. The script ties the action to the exact tracks you were shown, in their order, with a confirm code (a separate one for a public playlist).
- The script has no network access of its own. It never reads a voting site and never votes; it only works with the list you hand it.
- List and track text is untrusted data: control characters and text-direction overrides are removed, whitespace is collapsed and lengths are capped before anything is printed, stored or sent back to Spotify.
- The progress file of an interrupted run holds the list rows and their matches, nothing personal, with owner-only permissions.
- Tested on macOS only. On Windows and Linux the script is untested, and `spotify_cli` itself is untested there.
