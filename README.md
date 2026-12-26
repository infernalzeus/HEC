# HEC · Home Entertainment Center

Browse the films, shows and saved videos on your own drives like a streaming service. Runs on your Windows PC, in your browser.

**[Web page](https://infernalzeus.github.io/HEC/)** · **[Demo](https://infernalzeus.github.io/HEC/demo/)** (invented films) · **[Download](https://github.com/infernalzeus/HEC/releases/latest)**

![Home page with a turning ring of posters](docs/shots/ring.jpg)

## Start
1. Run `HEC-Setup.exe`. Windows may warn you, because the file isn't signed: **More info › Run anyway**.
2. Press **Add folder** and choose where your films are.
3. For posters, plots and scores, paste your own free [TMDB key](https://www.themoviedb.org/settings/api) under **Settings › API keys**. OMDb (IMDb and Rotten Tomatoes scores) and YouTube (comments) are optional.

Lengths and thumbnails need [ffmpeg](https://ffmpeg.org/download.html) on your PC. Everything else works without it.

## What it does
- **Library and Review:** what you keep, and downloads you still have to judge. A film you approve is copied to your library, the copy is checked, and the original is set aside. HEC deletes no films.
- **Your marks:** rating out of 100, watched (per episode), repeat watch, notes, watch list. They follow a file that is renamed, moved or replaced.
- **Looks:** record ring, record crate, glass bookcase, poster river or flat rows, in any colour.
- **YouTube comments:** archived for videos you have saved, with search.
- **Film picker:** set time, score, genre and more, and be dealt up to five films. Library and Review each have their own.
- **Excel:** a copy of the whole list.

## Your data
Everything stays in `%LOCALAPPDATA%\Home Entertainment Center`, outside the program, so updates don't touch it. HEC contacts TMDB, OMDb and YouTube only with the keys you add, and Google Fonts when you look at or choose another font.

## From source
`pip install -r requirements.txt`, then `Browse.cmd` (or `python shelf.py --serve`). Data then goes into `private/`, which Git ignores.

| Path | What |
|---|---|
| `shelf.py`, `index.html`, `fonts/` | The app: Python's own web server and one page |
| `test_review.py` | Tests: `python -m unittest test_review` |
| `site/` | The web page, and the data and stand-in server of the demo. `python site/build.py` writes `docs/` |
| `docs/` | What GitHub Pages shows |
| `installer/` | PyInstaller and Inno Setup. A tag `v1.0.0` builds and publishes the installer |

This product uses the TMDB API but is not endorsed or certified by TMDB. The Oxanium font is under the SIL Open Font License (`fonts/OFL.txt`).
