# Home Entertainment Center (HEC)

Browse the films, shows and saved videos on your own drives like a streaming service. Runs on your own computer (Windows, Mac or Linux) and shows itself in your browser.

**[Web page](https://infernalzeus.github.io/Home-Entertainment-Center/)** · **[Demo](https://infernalzeus.github.io/Home-Entertainment-Center/demo/)** (invented films) · **[Download](https://github.com/infernalzeus/Home-Entertainment-Center/releases/latest)**

![Home page with a turning ring of posters](docs/shots/ring.jpg)

## Start
1. Download it and open it. It isn't signed, so the first time your computer warns you:
   - **Windows** (`Home-Entertainment-Center-Setup.exe`): **More info › Run anyway**.
   - **Mac** (`Home-Entertainment-Center-Mac-Apple-chip.dmg` or `Home-Entertainment-Center-Mac-Intel.dmg`): drag Home Entertainment Center into Applications, open it once, then **System Settings › Privacy & Security › Open Anyway**.
   - **Linux** (`Home-Entertainment-Center-Linux.tar.gz`): unpack and run `HEC/HEC`.
2. Press **Add folder** and choose where your films are.
3. For posters, plots and scores, paste your own free [TMDB key](https://www.themoviedb.org/settings/api) under **Settings › API keys**. OMDb (IMDb and Rotten Tomatoes scores) and YouTube (comments) are optional.

Lengths and thumbnails need [ffmpeg](https://ffmpeg.org/download.html) on your PC. Everything else works without it.

## What it does
- **Library and Review:** what you keep, and downloads you still have to judge. A film you approve is copied to your library, the copy is checked, and the original is set aside. HEC deletes no films.
- **Your marks:** rating out of 100, watched (per episode), repeat watch, notes, watch list. They follow a file that is renamed, moved or replaced.
- **Looks:** record ring, record crate, glass bookcase, poster river or flat rows, in any colour.
- **YouTube comments:** archived for videos you have saved, with search.
- **Missing:** films you lack from series you have started, albums such as Marvel, DC and Star Wars with suggested folder names, and new episodes. Shown without posters; HEC downloads nothing.
- **Suggestions:** titles you do not own that go with yours, by genre, studio and director, led by your own ratings.
- **Film picker:** set time, score, genre and more, and be dealt up to five films. Library and Review each have their own.
- **Excel:** a copy of the whole list.

## Your data
Everything stays on your computer in a folder called `Home Entertainment Center`, outside the program, so updates don't touch it: `%LOCALAPPDATA%` on Windows, `~/Library/Application Support` on a Mac, `~/.local/share` on Linux. HEC contacts TMDB, OMDb and YouTube only with the keys you add, Google Fonts when you look at or choose another font, and GitHub at most once a day to see if there is a newer version (you can switch that off at the bottom of Settings).

## From source
`pip install -r requirements.txt`, Python 3.12 or newer, then `python shelf.py --serve` (or `Browse.cmd` on Windows). Data then goes into `private/`, which Git ignores.

| Path | What |
|---|---|
| `shelf.py`, `index.html`, `fonts/` | The app: Python's own web server and one page |
| `test_review.py` | Tests: `python -m unittest test_review` |
| `site/` | The web page, and the data and stand-in server of the demo. `python site/build.py` writes `docs/` |
| `docs/` | What GitHub Pages shows |
| `installer/` | Makes the downloads. Nothing is built by itself: `gh workflow run Installers --ref v1.4.0` makes the Windows, Intel Mac and Linux files, and `mac.command`, double-clicked on a Mac, makes the file for that Mac |

## Licence
[MIT](LICENSE): use it, change it and share it, as long as the notice stays with it. The Oxanium font has its own, the SIL Open Font License (`fonts/OFL.txt`).

This product uses the TMDB API but is not endorsed or certified by TMDB.
