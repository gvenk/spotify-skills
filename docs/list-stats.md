# list-stats

Numbers and a shareable card about a list of songs, in Dutch by default and in English on request. Made for the songs a person voted for in the NPO Radio 2 Top 2000 or the SNOB 2000 (the page people share after voting), but it works for any list of songs from a file. It only reads: nothing changes in Spotify and nothing is stored.

Install, requirements and how to call a skill are in the [main README](../README.md). The skill's instructions for the agent are in [`SKILL.md`](../skills/list-stats/SKILL.md).

## How it works

1. You give the list: a vote page link, a file, or pasted text. The agent saves it to a file; the script reads only that file.
2. The script finds each song on Spotify (strict matching, the same as in [ranked-list-to-playlist](ranked-list-to-playlist.md); a Spotify link in the list is used directly) and looks up the length, release date, plays, tempo and key per song and the monthly listeners per artist.
3. It shows the stats as sentences, with the number of songs each is based on.
4. Once the final list is published, you can add it to see how your votes did.
5. It can draw a card to share.

Example requests:

- "Maak stats van mijn Top 2000 stemlijst: https://npo.nl/luister/stem/..."
- "Hoeveel van mijn Snob 2000 stemmen staan in de uitslag?" (with the published list as a file)
- "Make a card in English with my first name on it"

## The stats

| Stat | From | Notes |
|------|------|-------|
| Songs, artists, artists with more than one song | the list | |
| Listening time, average, longest and shortest song | Spotify | |
| Oldest, newest and middle year, per decade | the list's year column, else the earliest release of the song found on Spotify | Spotify's plain release date is often that of a compilation or re-release, so the earliest of the song's versions is used. It is usually the original year, but can be later (checked on 17 songs with a known original year: 16 within a year). The report says which source is used. |
| Tempo: average, slowest, fastest | Spotify | An estimate; it can be double or half of what you hear. |
| Major or minor key | Spotify | A rough estimate; shown in the report with a caveat, not on the card. |
| Streams: the median (half of the songs have more), share under 10 million, most and least streamed | Spotify | Plays of the most streamed version of the song that was found (plays are split over re-releases and compilations). |
| Hits and less well-known songs: how many songs are in the artist's top 3 by streams, how many outside the top 10, the most surprising pick (the song that ranks lowest among its artist's songs) | Spotify | Ranked among the artist's songs that a search returns (about 30 to 50), so for big catalogues an estimate; left out for artists with fewer than 8 songs found. Costs one extra search per artist. |
| Monthly listeners per artist: the middle artist, biggest, smallest | Spotify | |
| How many votes are in the published list, highest, average and middle position, how many in the top 100, 500 and 1000, the unlikeliest hit, votes not in it and how many of those have the artist in the list with another song | the final list you give it | Matched on first artist and title, ignoring case and accents. The final list can have up to 10000 rows. |

Genre, artist nationality, language and gender are not offered: they are not in the data, and guessing them would make the numbers unreliable.

## Vote pages

The pages people share after voting show one person's selection, in the order shown (not a ranking). They are built with JavaScript, so the list is not in the page text; it sits in data in the page source. The agent pulls it out into a CSV. The NPO pages have artist and title; the SNOB pages also have a year and a Spotify link per song, and the songs the voter typed in themselves. The page shows the voter's first name, which is not copied anywhere unless you ask for it on the card.

## The card

A 1080 x 1350 card (it fits WhatsApp and Instagram) with up to six numbers (songs, listening time, average year, less well-known songs, streams per song and tempo; with a final list also how many votes made it and the average position), a bar chart of songs per decade, and up to three highlights (the oldest song, the most surprising pick, and with a final list your highest position and the unlikeliest hit). It ends with how many songs the numbers are based on.

- **Look:** the card takes the look of the list's own vote page. A list name with "Top 2000" in `--title` gives the light Top 2000 look (red, a dark header with a colour wash); a name with "Snob" gives the SNOB 2000 look (a navy header with the number of songs in red, small spaced capitals, numbered squares); anything else gives a dark default. `--style default|top2000|snob` overrides this. Only colours and layout are echoed: no logos, and the fonts of those sites are not on your computer, so a plain sans-serif is used. The card ends with "Gemaakt met de list-stats skill van Million Pieces · millionpieces.nl" ("Made with the list-stats skill by Million Pieces" in English), so it is clearly not an official card. The credit text is in the language files, so a new language needs its own line.
- **Format:** the script draws an SVG, using only the standard library, and converts it to PNG with a tool that is already on the computer: Quick Look on macOS, otherwise `rsvg-convert`, ImageMagick, or Chrome or Edge. If none is found, you get the SVG and the advice to open it in a browser and take a screenshot.
- **Name:** no name unless you ask for one.
- **Left off the card:** Spotify's key, because it is a rough estimate. The card carries no caveats; the agent tells you where the year comes from, and that tempo is an estimate, after making it.
- **Saved where you say.** It never replaces a file that exists, unless you say so, and it is never uploaded anywhere.

## Languages

All texts and number formats live in one file per language in `skills/list-stats/scripts/locales/`: `nl.json` (default) and `en.json`. To add a language, copy `en.json` to a new two-letter code, translate the values (keep the `{placeholders}`) and set the number separators and the words for million and billion. Use it with `--lang <code>`.

## Safety and limits

- Read-only for Spotify: it only searches and looks up. No playlists, queue or playback.
- The script has no network access of its own and never reads a voting site; it works with the file you hand it (at most 500 songs). It writes the data file in a private folder the agent makes and deletes, and the card where you say.
- List and track text is untrusted data: control characters and text-direction overrides are removed, lengths are capped and the text is escaped before it goes into the SVG.
- Every number says how many songs it is based on. Songs that were not found on Spotify are left out, not guessed.
- Tested on macOS only. On Windows and Linux the script is untested, and `spotify_cli` itself is untested there.
