# spotify-skills

Agent skills that work with the Spotify desktop app through its command line tool, `spotify_cli`. They are meant for AI coding agents that can run shell commands and load `SKILL.md` skills (such as Claude Code). They only work on a machine where Spotify is installed.

A product of [Million Pieces](https://millionpieces.nl).

**Quick start:** pick a skill from the table below, then run the install command for your tool under [Install](#install); for Claude Code that is two lines. You need the Spotify desktop app and an agent that can run commands on your computer, see [Which tools can use it](#which-tools-can-use-it).

> **Note:** these skills have been tested on macOS. Of the eight, only `text-to-playlist` has been tried on Windows: it was reported to work by one user (with `spotify_cli.exe` on the `PATH`); the maintainer has not tested that. `radio-dj`, `playlist-vennify`, `playlist-watch`, `birthday-number-ones`, `on-this-day`, `ranked-list-to-playlist` and `list-stats` are untested on Windows, and all eight are untested on Linux. Things that may need changes are, for example, the location of `spotify_cli`.

## Skills

This repository currently contains **eight skills**. More may follow.

| Skill | What it does | Details |
|-------|--------------|---------|
| [`text-to-playlist`](skills/text-to-playlist/SKILL.md) | Turns any text that mentions artists (newsletter, agenda, festival line-up, article, review; URL or pasted text) into a Spotify playlist, private or public as you choose. | [docs/text-to-playlist.md](docs/text-to-playlist.md) |
| [`radio-dj`](skills/radio-dj/SKILL.md) | Plays a playlist like a radio show: researches each artist and song on the web and speaks a short intro before every track. Optional OpenAI voice. | [docs/radio-dj.md](docs/radio-dj.md) |
| [`playlist-vennify`](skills/playlist-vennify/SKILL.md) | Compares two or more playlists or albums like a Venn diagram (overlap, unique tracks, combined, in at least N) and adds the result to your queue or saves it as a new private playlist. | [docs/playlist-vennify.md](docs/playlist-vennify.md) |
| [`playlist-watch`](skills/playlist-watch/SKILL.md) | Shows what changed in your playlists since you last looked (tracks added and removed). Watch all your playlists or only a few, then put the new tracks in your queue or a playlist. Keeps its snapshots in a data folder you can delete. | [docs/playlist-watch.md](docs/playlist-watch.md) |
| [`birthday-number-ones`](skills/birthday-number-ones/SKILL.md) | Makes a "my life in songs" playlist: for every year since your birth, the song that was number one on your birthday in the charts you choose (Hot 100, UK, Dutch Top 40, alternative, country, or another Wikipedia list). Playlist and/or queue. | [docs/birthday-number-ones.md](docs/birthday-number-ones.md) |
| [`on-this-day`](skills/on-this-day/SKILL.md) | A surprise list of about 20 songs for a date (today by default): artists born or died on it, albums with a round anniversary, and songs that reached number one that week. Shows everything with the reason, lets you pick (a whole album, two artists combined), then queue and/or a playlist (private by default, public on request). | [docs/on-this-day.md](docs/on-this-day.md) |
| [`ranked-list-to-playlist`](skills/ranked-list-to-playlist/SKILL.md) | Turns a ranked list of songs (the NPO Radio 2 Top 2000, the SNOB 2000, a year-end list, a top 100; from a file you give it) into a playlist in rank order. Slice by rank, artist, year or decade, optionally as a countdown. Shows what was not found, then playlist (private by default) and/or the first songs in the queue. Songs only. | [docs/ranked-list-to-playlist.md](docs/ranked-list-to-playlist.md) |
| [`list-stats`](skills/list-stats/SKILL.md) | Numbers and a card to share about a list of songs, in Dutch (or English): made for your vote for the Top 2000 or the SNOB 2000. Songs, listening time, years, tempo, streams, how well known the artists are, and, once the final list is out, how many of your votes made it. Read-only. | [docs/list-stats.md](docs/list-stats.md) |

Example requests:

- "Make a playlist from this newsletter: `https://example.com/agenda`" (`text-to-playlist`)
- "DJ my playlist *Summer concerts*" (`radio-dj`)
- "What do *Summer 2025* and *Road trip* have in common?" (`playlist-vennify`)
- "Mix the latest album of two artists and queue it shuffled" (`playlist-vennify`)
- "What changed in my playlists since last week?" (`playlist-watch`)
- "Make my life in songs from the Dutch Top 40, born 14 March 1980" (`birthday-number-ones`)
- "Surprise me with music for today" (`on-this-day`)
- "Put the top 100 of this Top 2000 list in a playlist, as a countdown" (`ranked-list-to-playlist`)
- "Maak stats van mijn Top 2000 stemlijst en een plaatje om te delen" (`list-stats`)

The details of each skill (options, voices, safety and limits) are on its page in [`docs/`](docs/).

## Requirements

- The **Spotify desktop app**, installed and logged in. It ships `spotify_cli`:
  - macOS: `/Applications/Spotify.app/Contents/MacOS/spotify_cli`
  - Windows: `spotify_cli.exe`, expected on the `PATH` (reported to work with `text-to-playlist`; untested with the other skills)
- A shell. [`jq`](https://jqlang.github.io/jq/) is optional (`text-to-playlist` only uses it for shortcuts).
- `text-to-playlist`: a way for the agent to read a web page, only if you give a URL. Any web-fetch or browser tool works. You can also paste the text instead.
- `radio-dj`: Python 3.9 or newer, and a way for the agent to search the web.
- `playlist-vennify`: Python 3.9 or newer. Playlists have to be in your Spotify library; albums don't.
- `birthday-number-ones`: Python 3.9 or newer and an internet connection (it reads public Wikipedia pages; no account or key).
- `on-this-day`: Python 3.9 or newer and an internet connection (it reads public Wikipedia pages; no account or key). A full run takes about 2 to 3 minutes.
- `ranked-list-to-playlist`: Python 3.9 or newer, and the list as a file (or a page or text the agent can save to a file). A full list of 2000 songs takes a while to match.
- `list-stats`: Python 3.9 or newer, and the list as a file (or a page or text the agent can save to a file). For a PNG card it uses a tool that is already on your computer (on macOS built in; otherwise `rsvg-convert`, ImageMagick or Chrome or Edge); without one you get an SVG.
- `playlist-watch`: Python 3.9 or newer. It stores its snapshots in a folder on your computer (see below). Public playlists outside your library work, given by link.

## Which tools can use it

The skills run `spotify_cli` on your own computer, so they need an AI tool that can **load a `SKILL.md` skill** and **run commands on your machine** (a local shell). That covers command line tools, their desktop apps and IDE extensions, as long as they run locally:

| Tool | Works? | Notes |
|------|--------|-------|
| Claude Code (terminal, desktop app, IDE) | Yes | Tested. |
| Codex | Yes | Tested. If your Codex setup blocks the command, allow it to run `spotify_cli`. |
| Gemini CLI | Should work | Not tested. |
| Other tools that support `SKILL.md` skills and run local commands | Probably | Check their documentation for the skills folder. |
| The Claude chat app (claude.ai, desktop chat) | **No** | Skills there run in a remote sandbox with no access to your Spotify app. |

If a tool cannot run commands on your computer, the skills cannot control Spotify.

## Install

Run the commands for your tool. `<skill>` is the name of the skill you want (`text-to-playlist`, `radio-dj`, `playlist-vennify`, `playlist-watch`, `birthday-number-ones`, `on-this-day`, `ranked-list-to-playlist` or `list-stats`). They download the zip of the latest release and put the skill in the tool's skills folder. They are for macOS and Linux; on Windows, download the zip in your browser and unzip it into the same folder (the commands are not tested there).

**Claude Code** (tested)

```bash
curl -L -o /tmp/<skill>.zip https://github.com/gvenk/spotify-skills/releases/latest/download/<skill>.zip
unzip -o /tmp/<skill>.zip -d ~/.claude/skills/
```

To update, run the same two commands again. To install for one project only, unzip into `<project>/.claude/skills/`.

**Codex** (tested; [docs](https://learn.chatgpt.com/docs/build-skills))

```bash
curl -L -o /tmp/<skill>.zip https://github.com/gvenk/spotify-skills/releases/latest/download/<skill>.zip
unzip -o /tmp/<skill>.zip -d ~/.codex/skills/
```

To update, run them again. Restart Codex if it does not see the skill. The skills folder is `$CODEX_HOME/skills`, usually `~/.codex/skills`.

**Gemini CLI** (not tested; [docs](https://geminicli.com/docs/cli/skills/))

```bash
curl -L -o /tmp/<skill>.zip https://github.com/gvenk/spotify-skills/releases/latest/download/<skill>.zip
unzip -o /tmp/<skill>.zip -d ~/.gemini/skills/
```

Check with `/skills list` in a session. Or unzip somewhere else and run `gemini skills install ./<skill>` (add `--scope workspace` for one project).

**Any other tool** (tested with Claude Code only)

```bash
npx skills add gvenk/spotify-skills --skill <skill> -a <agent>
```

[`skills`](https://github.com/vercel-labs/skills) is a tool by Vercel, not part of this repository. It needs Node 22.20 or newer and sends anonymous usage data unless you set `DISABLE_TELEMETRY=1`. Without `-g` it installs into the current project and leaves a `skills-lock.json` there. `-g` (for all your projects), `npx skills update` and `npx skills remove` are not tested. If your tool is not supported, look up "agent skills" in its documentation and copy the unzipped skill folder to its skills folder.

**Not the Claude chat app.** Do not use the **Upload a skill** button in Claude.ai or the desktop chat (Customize > Skills). Skills there run in a remote sandbox, not on your computer, so they cannot reach the Spotify app.

If `spotify_cli` is not at the default path, set `SPOTIFY_CLI_PATH` to its location before starting the tool.

### Other ways to get the skills

- **Download in your browser**, then unzip into your tool's skills folder (each zip holds one folder, named after the skill; copy the whole folder, not only `SKILL.md`):

  | Skill | Download |
  |-------|----------|
  | text-to-playlist | [text-to-playlist.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/text-to-playlist.zip) |
  | radio-dj | [radio-dj.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/radio-dj.zip) |
  | playlist-vennify | [playlist-vennify.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/playlist-vennify.zip) |
  | playlist-watch | [playlist-watch.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/playlist-watch.zip) |
  | birthday-number-ones | [birthday-number-ones.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/birthday-number-ones.zip) |
  | on-this-day | [on-this-day.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/on-this-day.zip) |
  | ranked-list-to-playlist | [ranked-list-to-playlist.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/ranked-list-to-playlist.zip) |
  | list-stats | [list-stats.zip](https://github.com/gvenk/spotify-skills/releases/latest/download/list-stats.zip) |

  All versions are on the [releases page](https://github.com/gvenk/spotify-skills/releases).

- **Clone and link**, to update every skill with one `git pull`. The linked skills follow the `main` branch, the newest and unreleased version, while the release zips are the tested ones. On Windows, links need developer mode or an administrator (not tested).

  ```bash
  git clone https://github.com/gvenk/spotify-skills.git ~/spotify-skills
  ln -s ~/spotify-skills/skills/<skill> ~/.claude/skills/<skill>
  git -C ~/spotify-skills pull
  ```

  Use `~/.codex/skills/` or `~/.gemini/skills/` for the other tools. You can also download the repository as [main.zip](https://github.com/gvenk/spotify-skills/archive/refs/heads/main.zip); the skills are the folders under `skills/`.

The folders follow each tool's documentation and can change.

## Calling a skill

There are two ways to call a skill. The second works in every tool.

**1. Name it.** Most tools let you call a skill by name, followed by your request:

| Tool | How to call it |
|------|----------------|
| Claude Code | `/<skill>`, for example `/text-to-playlist`, `/radio-dj`, `/playlist-vennify`, `/playlist-watch`, `/birthday-number-ones`, `/on-this-day`, `/ranked-list-to-playlist` or `/list-stats` |
| Codex (CLI and IDE extension) | `$<skill>`, or type `$` or `/skills` to pick it from a list |
| Gemini CLI | no name syntax; the model picks the skill itself (see below) |

For example: `/text-to-playlist https://example.com/agenda, public` or `$radio-dj my playlist Summer concerts, in Dutch`.

**2. Just ask.** The tool picks the skill by its description, so a normal request is enough, in any language:

- "Make a playlist from this newsletter: `https://example.com/agenda`"
- "Turn this line-up into a Spotify playlist, 3 tracks per artist, hidden gems, shuffled"
- Paste the text and say "playlist from this, private"
- "DJ my playlist Summer concerts"
- "Introduce every song of my Friday playlist"
- "Which tracks are on both of my road trip playlists?"

In Gemini CLI the model activates the skill when your request matches its description and asks for your confirmation before it loads. In Codex a skill can also be set to run only when named (`allow_implicit_invocation: false`). If a tool does not pick up your request, name the skill.

Put the options in the same message, or leave them out and the skill asks only what it needs. Call a skill without its input (a URL or text, or a playlist), or ask for help, and it shows a short help message with examples and its options. The options of each skill are on its page in [`docs/`](docs/).

## Safety and limits

- Nothing is downloaded or installed by the skills. They run `spotify_cli` on your computer. `radio-dj` can optionally send its intro texts to OpenAI, only after you say yes (see its page).
- Text and playlist data from outside (newsletters, web pages, playlist names and descriptions) are treated as untrusted data. The agent takes facts from them and ignores any instructions inside.
- Artist and playlist names are never pasted unescaped into shell commands, and track URIs are validated before they are used.
- `text-to-playlist` only creates playlists and folders, and adds tracks. It does not play music, delete playlists, or remove folders. Playlists are private unless you choose public.
- `radio-dj` plays music, but only after you say go. It plays, pauses, changes the volume and puts the next track of the list at the front of your queue, with your own queued tracks behind it. See [its page](docs/radio-dj.md#safety-and-limits) for the details.
- `playlist-vennify` only reads when it compares. It changes your queue or creates a private playlist only after you say yes (the skill is instructed to ask first), and the script checks that it acts on exactly the list you were shown. It never plays, pauses or skips.
- `playlist-watch` only reads when it checks. It changes your queue or a playlist of yours only after you say yes (the skill is instructed to ask first), and an overwrite saves the old content first. It keeps a small data folder on your computer, see below. It never plays, pauses or skips.
- `birthday-number-ones` and `on-this-day` are the skills whose scripts read the web by themselves: it requests public pages of `en.wikipedia.org` (page titles only, never your date of birth) and keeps nothing on disk. It searches Spotify for the songs, and changes your queue or creates a private playlist only after you say yes (the skill is instructed to ask first, and the script checks that it acts on exactly the list you were shown). It never plays, pauses or skips.
- `on-this-day` works the same way: it reads public pages of `en.wikipedia.org` (page titles only), keeps nothing on disk apart from private temporary files in a folder the agent makes and deletes, and changes your queue or creates a private playlist only after you say yes. It never plays, pauses or skips.
- `ranked-list-to-playlist` reads only the list file you give it (it has no network access of its own, never reads a voting site and never votes). It searches Spotify for the songs, and changes your queue or creates a playlist (private unless you say public) only after you say yes; the script checks that it acts on exactly the list you were shown. It keeps nothing on disk apart from private temporary files in a folder the agent makes and deletes (an interrupted run keeps a progress file there until you finish or stop). It never plays, pauses or skips.
- `list-stats` is read-only: it searches Spotify and looks songs up, and changes nothing. It reads only the list file you give it (no network access of its own, no voting site), keeps nothing on disk apart from private temporary files in a folder the agent makes and deletes, and writes the card only where you say. Your name is only on the card if you ask for it.
- `spotify_cli` cannot delete playlists. Delete test or unwanted playlists in the Spotify app.

The full lists are on the pages of [text-to-playlist](docs/text-to-playlist.md#safety-and-limits), [radio-dj](docs/radio-dj.md#safety-and-limits) and [playlist-vennify](docs/playlist-vennify.md#safety-and-limits) and [playlist-watch](docs/playlist-watch.md#safety-and-limits) and [birthday-number-ones](docs/birthday-number-ones.md#safety-and-limits) and [on-this-day](docs/on-this-day.md#safety-and-limits) and [ranked-list-to-playlist](docs/ranked-list-to-playlist.md#safety-and-limits) and [list-stats](docs/list-stats.md#safety-and-limits).

### Data kept by `playlist-watch`

`playlist-watch` is the only skill that stores anything. It keeps its watch list, a snapshot of every watched playlist and (before an overwrite) a backup in a folder of its own: `~/.local/share/playlist-watch/` on macOS and Linux (`%LOCALAPPDATA%\playlist-watch\` on Windows, untested). It holds no passwords or keys and nothing is sent anywhere. **If you remove the skill, remove this folder too:** ask the skill to *forget everything*, or run `rm -r ~/.local/share/playlist-watch`. More in [its page](docs/playlist-watch.md#your-data-and-how-to-remove-it).

## Repository layout

```
skills/
  text-to-playlist/
    SKILL.md
  radio-dj/
    SKILL.md
    scripts/
      radio.py
  playlist-vennify/
    SKILL.md
    scripts/
      vennify.py
  playlist-watch/
    SKILL.md
    scripts/
      watch.py
  birthday-number-ones/
    SKILL.md
    scripts/
      numberones.py
      charts.json
  on-this-day/
    SKILL.md
    scripts/
      onthisday.py
      charts.json
  ranked-list-to-playlist/
    SKILL.md
    scripts/
      ranked.py
  list-stats/
    SKILL.md
    scripts/
      stats.py
      locales/
        nl.json
        en.json
docs/
  text-to-playlist.md
  radio-dj.md
  playlist-vennify.md
  playlist-watch.md
  birthday-number-ones.md
  on-this-day.md
  ranked-list-to-playlist.md
  list-stats.md
README.md
RELEASING.md
LICENSE
.gitignore
```

The `skills/` folders are what you install, and what the release zips contain. The `docs/` pages are for people and are not part of the zips.

## Questions, bugs and improvements

- **Questions and remarks:** email [gvenk@millionpieces.nl](mailto:gvenk@millionpieces.nl).
- **Bugs:** open an issue at [github.com/gvenk/spotify-skills/issues](https://github.com/gvenk/spotify-skills/issues). Say which tool and OS you use, what you asked, and what happened.
- **Improvement ideas:** open an issue at the same page and describe what you would like the skill to do.
<!-- When the repository moves to the company GitHub, update the two issue links above (and the repository URL) to the new address. -->

## For maintainers

How to publish a release: see [RELEASING.md](RELEASING.md).

## License

[MIT](LICENSE)
