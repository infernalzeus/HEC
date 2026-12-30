"""Home Entertainment Center: catalogue the film, TV and content folders you choose and serve the dashboard.

Media drives are strictly read-only. The scanner reads folder names, file names, sizes
and dates; ffprobe/ffmpeg (if installed) then open each video read-only for its length,
size, embedded title, channel, date and thumbnail. Nothing on a media drive is ever
renamed, moved or written.

  python shelf.py            scan connected sources once, rebuild the dashboard and Excel
  python shelf.py --serve    run the app on http://127.0.0.1:8790 (Browse.cmd does this)
  python shelf.py --enrich   fetch film details and artwork for new files
  python shelf.py --export   rebuild the dashboard and Excel from saved data only
  python shelf.py --review FOLDER   add FOLDER as a "Review" source
"""
import gzip
import sqlite3
import os, re, sys, json, time, ctypes, shutil, hashlib, difflib, datetime, threading
import platform, tarfile, tempfile
import subprocess, unicodedata, webbrowser, base64
import urllib.request, urllib.parse, urllib.error
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

INSTALLED = getattr(sys, 'frozen', False)   # True in the program made by the installer
ROOT = Path(sys._MEIPASS) if INSTALLED else Path(__file__).resolve().parent
NAME = 'Home Entertainment Center'
# An installed copy keeps your lists outside the program folder, so an update or a removal never touches them.
OS = 'win' if os.name == 'nt' else 'mac' if sys.platform == 'darwin' else 'linux'
APP_VERSION = '1.5.0'   # the version people see in Settings; a release tag must carry the same number


def data_folder():
    if OS == 'win':
        return Path(os.environ['LOCALAPPDATA']) / NAME
    if OS == 'mac':
        return Path.home() / 'Library' / 'Application Support' / NAME
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / NAME


P = Path(os.environ.get('HEC_PRIVATE') or (data_folder() if INSTALLED else ROOT / 'private'))
if OS == 'mac':   # a program started from Finder does not know where Homebrew puts ffmpeg
    os.environ['PATH'] = os.environ.get('PATH', '') + ':/opt/homebrew/bin:/usr/local/bin'
ART = P / 'art'
TMDB = os.environ.get('HEC_TMDB_BASE', 'https://api.themoviedb.org/3/')
TMDB_IMG = os.environ.get('HEC_TMDB_IMG', 'https://image.tmdb.org/t/p/')
OMDB = os.environ.get('HEC_OMDB_BASE', 'https://www.omdbapi.com/')
YOUTUBE = os.environ.get('HEC_YOUTUBE_BASE', 'https://www.googleapis.com/youtube/v3/')
VIDEO = set('.mkv .mp4 .avi .mov .wmv .m4v .ts .m2ts .mpg .mpeg .webm .iso .vob .flv .divx .rmvb .rm'.split())
SUBS = {'.srt', '.ass', '.ssa', '.sub', '.vtt', '.idx'}
KINDS = ('film', 'show', 'content')
SKIP_DIRS = {'system volume information', '$recycle.bin', 'recycler', '_moved to library'}  # the last one holds originals after a move
LOCK = threading.RLock()
EXCEL = threading.Lock()


# ---------- private data files ----------

def read(name, default):
    f = P / name
    try:
        return json.loads(f.read_text('utf-8-sig')) if f.exists() else default
    except ValueError:
        return default


def archive(name, data):
    """Keep a compressed copy before replacing a collection or list."""
    folder = P / 'archive'
    folder.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    path = folder / f'{stamp}-{name}.gz'
    tmp = path.with_suffix('.tmp')
    with gzip.open(tmp, 'wt', encoding='utf8', compresslevel=3) as f:
        json.dump(data, f, ensure_ascii=False)
    tmp.replace(path)


def save(name, data):
    P.mkdir(parents=True, exist_ok=True)
    f = P / name
    if name in ('lists.json', 'sources.json') and f.exists():
        previous = json.loads(f.read_text('utf-8-sig'))
        if previous == data:
            return
        archive(name, previous)
    tmp = f.with_name(f.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf8')
    tmp.replace(f)


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


def is_review(src):
    return src.get('review', src['label'].casefold() == 'review')


def load_sources():
    raw = read('sources.json', {})
    if isinstance(raw, dict) and 'sources' not in raw:
        # First format: {"SERIAL": ["Label", "relative/path"]}. Keep its file IDs.
        raw = {'sources': [dict(id=f'{s}:{path}', serial=s, path=path, label=label, legacy=True,
                                sections=label == 'Main') for s, (label, path) in raw.items()]}
        if raw['sources']:
            save('sources.json', raw)
    sources = raw.get('sources', [])
    for src in sources:
        src.setdefault('review', is_review(src))
        if not src['review'] and src['label'].casefold() == 'main' and src.get('kind', 'film') == 'film':
            src['label'] = 'Movies'
    return sources


def save_sources(sources):
    save('sources.json', {'sources': sources})


def load_inventory(sources=None):
    path = P / 'inventory.json'
    raw = json.loads(path.read_text('utf-8-sig')) if path.exists() else {}
    sources = sources if sources is not None else load_sources()
    changed = False
    for key in list(raw):
        if isinstance(raw[key], list):  # first format: {"SERIAL": [rows]}
            src = next((s for s in sources if s['serial'] == key), None)
            rows = raw.pop(key)
            if src:
                stamp = datetime.datetime.fromtimestamp((P / 'inventory.json').stat().st_mtime)
                raw[src['id']] = dict(scanned=stamp.isoformat(timespec='seconds'),
                                      rows=[r | {'src': src['id']} for r in rows])
            changed = True
    if changed:
        save('inventory.json', raw)
    return raw


def load_meta():
    meta = read('metadata.json', {})
    if 'match' not in meta:
        meta = {'match': {}, 'manual': {}, 'movies': {}}
    meta.setdefault('manual', {})
    meta.setdefault('shows', {})
    meta.setdefault('channels', {})   # content folder -> its YouTube channel and picture
    return meta


def load_keys():
    return read('keys.json', {})


# ---------- drives ----------

VOLUMES = {}   # mounted folder -> (device, (id, name)), so the system is asked once per drive


def mounted(root):
    """The lasting id and the name of a drive on a Mac or on Linux."""
    try:
        device = os.stat(root).st_dev
    except OSError:
        return None, ''
    if VOLUMES.get(root, (None,))[0] != device:
        name, number = Path(root).name or 'Computer', ''
        try:
            if OS == 'mac':
                import plistlib
                info = plistlib.loads(subprocess.run(['diskutil', 'info', '-plist', root], capture_output=True, timeout=20).stdout)
                number, name = info.get('VolumeUUID', ''), info.get('VolumeName') or name
            else:
                got = subprocess.run(['findmnt', '-no', 'UUID', '--target', root], capture_output=True, text=True, timeout=20).stdout.split()
                number = got[0] if got else ''
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        VOLUMES[root] = device, (re.sub(r'[^A-Za-z0-9-]', '', number) or 'NAME-' + re.sub(r'[^A-Za-z0-9]+', '-', name), name)
    return VOLUMES[root][1]


def mount_points():
    """Where a Mac or Linux shows its other drives."""
    if OS == 'mac':
        places = [p for p in Path('/Volumes').glob('*') if not p.is_symlink()]
    else:
        places = [*Path('/media').glob('*'), *Path('/media').glob('*/*'), *Path('/run/media').glob('*/*'), *Path('/mnt').glob('*')]
    return [p for p in places if os.path.ismount(p)]


def volume(root):
    if os.environ.get('HEC_DRIVES'):  # tests only, see drives()
        return next(((k, 'Test ' + k) for k, v in json.loads(os.environ['HEC_DRIVES']).items() if Path(root) == Path(v)), (None, ''))
    if OS != 'win':
        return ('HOME', 'Home folder') if Path(root) == Path.home() else mounted(str(root))
    serial, name = ctypes.c_ulong(), ctypes.create_unicode_buffer(261)
    if ctypes.windll.kernel32.GetVolumeInformationW(str(root), name, 261, ctypes.byref(serial), None, None, None, 0):
        return '%08X' % serial.value, name.value
    return None, ''


def drives():
    if os.environ.get('HEC_DRIVES'):  # tests only: {"SERIAL": "C:/some/temp/folder"} stands in for plugged-in drives
        return {k: dict(serial=k, letter='T:', root=v, label='Test ' + k) for k, v in json.loads(os.environ['HEC_DRIVES']).items()}
    if OS != 'win':   # your own folder, then every other drive
        out = {'HOME': dict(serial='HOME', letter='', root=str(Path.home()), label='Home folder')}
        for p in mount_points():
            number, label = mounted(str(p))
            if number:
                out[number] = dict(serial=number, letter='', root=str(p), label=label)
        return out
    out = {}
    for d in os.listdrives():
        serial, label = volume(d)
        if serial:
            out[serial] = dict(serial=serial, letter=d[:2], root=d, label=label)
    return out


def serial(root):  # kept for older callers
    return volume(root)[0]


def source_root(src, live):
    drive = live.get(src['serial'])
    if not drive:
        return None
    folder = Path(drive['root'])
    rel = Path(src['path'])
    if rel.anchor or '..' in rel.parts:
        return None
    for name in rel.parts:
        folder /= name
        if folder.is_symlink() or folder.is_junction():
            return None
    return folder if folder.is_dir() else None


# ---------- names ----------

def parse_name(text):
    y = re.search(r'(?<!\d)(?:19[2-9]|20[0-3])\d(?!\d)', text[1:])
    q = re.search(r'(?i)2160p|1080[pi]|720p|480p|4k', text)
    title = re.split(r'(?i)\b(?:2160p|1080p|720p|480p|bluray|webrip|web-dl|x264|x265|dvdrip)\b',
                     text[:y.start() + 1] if y else text)[0]
    title = re.sub(r'^\[.*?\]\s*', '', title.replace('.', ' ').replace('_', ' ')).strip(' -[({')
    title = re.split(r'(?i) full movie| ｜| - Anurag Kashyap Movie', title)[0].replace('：', ':')
    return ' '.join(title.split()) or text, y[0] if y else '', q[0].upper() if q else ''


def parse(file):
    title, year, quality = parse_name(file.stem)
    if not quality:
        quality = parse_name(file.parent.name)[2]
    return title, year, '2160P' if quality == '4K' else quality


def file_id(src, rel):
    key = src['serial'] + str(rel) if src.get('legacy') else src['serial'] + src['path'] + '/' + str(rel)
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def guess_kind(folder_name):
    """What a folder holds, from its name. Empty when the name does not say."""
    n = folder_name.lower()
    if re.search(r'\b(tv|shows?|series|serials)\b', n):
        return 'show'
    if re.search(r'\b(content|youtube|yt|clips|videos)\b', n):
        return 'content'
    return 'film' if re.search(r'\b(movies?|films?)\b', n) else ''


SEASON_FIRST = re.compile(r'(?i)^(?:season|s)[ ._-]*\d')
SEASONISH = re.compile(r'(?i)(?:^|[^a-z])season[ ._-]*\d|(?:^|[^a-z0-9])s\d{1,2}(?![a-z0-9])')
SEASON_NO = re.compile(r'(?i)(?:season|(?<![a-z0-9])s)[ ._-]*0*(\d{1,2})(?!\d)')
EXTRA = re.compile(r'(?i)\b(featurettes?|extras?|bonus|deleted scenes|behind the scenes|specials?|samples?|gag reels?|bloopers|trailers?)\b')
EXTRA_FILE = re.compile(r'(?i)\b(sample|ncop|nced|creditless)')
RELEASE = re.compile(r'(?i)[\[(]|\b(?:2160p|1080p|720p|480p|10bit|bluray|brrip|web-?rip|web-?dl|hdtv|amzn|nf|x264|x265|hevc|imdb)\b')
WIDE = str.maketrans('｜：？＂／＊＜＞⧸', '|:?"/*<>/')


def place(src, dirs):
    """Split the folders above a TV episode or content video into section, genre, show/channel and what is below it."""
    i, section, genre = 0, '', ''
    if src['kind'] == 'show' and src.get('sections'):
        if len(dirs) >= 2 and not SEASON_FIRST.search(dirs[1]):
            section, i = dirs[0], 1
        if len(dirs) - i >= 2 and dirs[i].isupper() and not SEASON_FIRST.search(dirs[i + 1]):
            genre, i = dirs[i], i + 1
    elif src['kind'] == 'content' and len(dirs) >= 2 and not SEASONISH.search(dirs[1]):
        section, i = dirs[0], 1
    return section, genre, dirs[:i + 1], dirs[i + 1:]


def show_name(folder_name):
    name, year, _ = parse_name(folder_name)
    name = re.split(r'(?i)[\s(\[-]*\b(?:season|s\d{1,2}|complete|web series)\b', name)[0]
    return re.sub(r'\s*[(\[].*', '', name).strip(' -') or folder_name, year


def episode(stem, below):
    """Season, episode number and episode title from a file name. Number is 0 when there is none."""
    m = re.search(r'(?i)\bS(\d{1,2})[ ._-]*E(\d{1,3})', stem) or re.search(r'\b(\d{1,2})x(\d{2,3})\b', stem)
    if m:
        tail = RELEASE.split(stem[m.end():])[0].replace('.', ' ').replace('_', ' ')
        return int(m[1]), int(m[2]), ' '.join(re.sub(r'(?i)^\s*-?\s*E\d{1,3}\b', '', tail).split()).strip(' -')
    bare = re.sub(r'\[.*?\]|\(.*?\)', ' ', stem).replace('_', ' ')
    m = re.search(r'(?i)(?:\s-\s*|\bep?(?:isode)?\.?\s*)(\d{1,3})(?:v\d)?(?=$|[\s.-])', bare) or \
        re.search(r'\s(\d{1,3})(?:v\d)?\s*(?:$|-)', bare)
    if not m:
        return 0, 0, ''
    season = next((int(x[1]) for x in (SEASON_NO.search(d) for d in reversed(below)) if x), 1)
    return season, int(m[1]), ' '.join(bare[m.end():].split()).strip(' -')


def video_row(src, rel):
    """The extra fields of a TV episode or a content video."""
    section, genre, home, below = place(src, rel.parts[:-1])
    folder_name = home[-1] if home else src['label']
    group, year = show_name(folder_name) if src['kind'] == 'show' else (folder_name, '')
    season, number, name = episode(rel.stem, below)
    if src['kind'] == 'content' and not re.search(r'(?i)S\d{1,2}[ ._-]*E\d', rel.stem):
        season, number, name = 0, 0, ''  # a number in a clip's title is not an episode number
    extra = any(EXTRA.search(d) for d in below) or bool(EXTRA_FILE.search(rel.stem)) or (number > 0 and season == 0)
    if src['kind'] == 'content' and not number:
        extra = False
    if src['kind'] == 'show' and (extra or not number):
        plain = re.sub(r'^\[.*?\]', '', rel.stem).replace('_', ' ')
        plain = plain if ' ' in plain.strip() else plain.replace('.', ' ')
        name = (RELEASE.split(plain)[0].strip(' -') or plain.strip()).translate(WIDE)
    elif extra or not number:
        name = re.sub(r'(?i)[ _]*(2160p|1080p|720p|480p)$', '', rel.stem).translate(WIDE)
    return dict(kind=src['kind'], section=section, genre=genre, group=group, year=year, title=name,
                gid=hashlib.sha256((src['id'] + '//' + '/'.join(home)).encode()).hexdigest()[:20],
                season=season, ep=number, extra=extra,
                part=' / '.join(d for d in below if not SEASONISH.search(d)))


TV_MARK = re.compile(r'(?i)(?<![a-z0-9])(?:s(?:eason)?[ .-]*(\d{1,2})[ .-]*e(?:p(?:isode)?)?[ .-]*(\d{1,4})|(\d{1,2})x(\d{2,3})|e(?:p(?:isode)?)?[ .-]*(\d{1,4}))(?!\d)')
TV_FOLDER = re.compile(r'(?i)\b(?:anime|tv shows?|series|serials|shows)\b')
CONTENT_FOLDER = re.compile(r"(?i)^(?:youtube|yt|content|clips|shorts|music videos|youtube downloads|amv'?s?)$")
NUMBER = re.compile(r'(?i)(?<!\d)(\d{1,3})(?:v\d)?(?!\d|[pi]\b)')
FEATURE = 65  # minutes: numbered files this long are a film series, not episodes
CLIPS = 'Samples and short clips'
JUNK = re.compile(r"(?i)[\s(\[{_-]*(?:\b(?:(?:hd|br|dvd|web|bd|ppv|hc|blu|vhs|tv|cam|ts)[ -]?(?:rip|scr|ray)|hdtv|web-?dl|dvdscr|xvid|divx|"
                  r"h\.?26[45]|x26[45]|ac3|aac|readnfo|r5|dual audio|(?:cd|disc) ?#?\d+|\d ?cds?|must see|yify|etrg|hd(?=$| ?\d{3,4}p| -))|"
                  r"\b(?-i:LIMITED|UNRATED|Unrated|EXTENDED|PROPER|UNCUT)\b|\[(?:eng|extended|special|unrated)\b|\d{3,4}p|\d{3} ?mb\b).*")


def film_title(title, minutes=0):
    """A downloaded film's title without the release words around it."""
    t = re.sub(r'(?i)^(?:\[.*?\]|www[. ]\S+(?: \w+)? ?-|usabit com)\s*', '', title).strip()
    t = re.sub(r'(?i)\s+-\s+full$', '', JUNK.sub('', t))
    if 0 < minutes < FEATURE:  # one half of a film on two discs
        t = re.sub(r'[\s-]+[12]$', '', t)
    t = re.sub(r'[\s\[({,.-]+$', '', t).strip()
    t = t.replace(')', '') if '(' not in t else t
    return t if len(t) > 1 else title


def film_row(r, dirs, minutes):
    """A film from a download folder. A release code such as "grp-thefilm" takes its folder's name."""
    title, alt = film_title(r['title'], minutes), film_title(r.get('alt', ''))
    if len(dirs) > 1 and ' ' not in title and (title.lower() == title or title.isupper() or re.search(r'^\w{2,8}-', title)) \
            or title.startswith('VTS '):
        name, year, _ = parse_name(dirs[-1])
        if film_title(name):
            return dict(r, title=film_title(name), year=r['year'] or year, alt=title)
    return dict(r, title=title, alt=alt)


def classify_review(src, rows, media):
    """Sort a mixed folder into films, series and content, from names, folders and each video's own length.
    Nothing is renamed and file IDs stay the same."""
    prepared, runs, out, homes = [], {}, [], {}
    for r in rows:
        if r['file'].startswith('._'):  # a Mac's companion file, not a video
            continue
        dirs = Path(r['folder']).parts
        bare = re.sub(r'^\[.*?\]\s*', '', Path(r['file']).stem.replace('_', ' ').strip())
        flat, info = bare.replace('.', ' '), media.get(r['id'], {})
        marker, numbers = TV_MARK.search(bare), []
        if marker and marker[5] and r['year'] and info.get('runs', FEATURE) >= FEATURE:
            marker = None  # "Film.2011.XViD-EP1C" is a release name
        if not r['year']:
            for m in NUMBER.finditer(flat):  # "HXH128", "SNS 4", "Show - 01", "[Show][03]", "01 Title"
                key = (dirs, flat[:m.start()].strip(' .-+[(').casefold())
                numbers.append((key, int(m[1]), flat[:m.start()].strip(' .-+[(')))
                run = runs.setdefault(key, (set(), []))
                run[0].add(int(m[1]))
                if info.get('runs'):
                    run[1].append(info['runs'])
        prepared.append((r, dirs, bare, marker, numbers, info))

    def sequence(numbers, series):
        """The number that counts up from file to file, unless those files are as long as films."""
        for key, n, text in numbers:
            values, lengths = runs[key]
            if lengths and sorted(lengths)[len(lengths) // 2] >= FEATURE:
                continue
            if len(values) >= (3 if key[1] else 2) and (lengths or series or not key[1] or key[1][-1] != text[-1:].casefold()
                                                        or len(values) >= 3 and ' ' in text):
                return key, n, text

    for r, dirs, stem, marker, numbers, info in prepared:
        parent = dirs[-1] if dirs else Path(src['path']).name
        folders = [d.replace('_', ' ') for d in dirs]
        season_dir = next((i for i in reversed(range(len(folders))) if SEASON_NO.search(folders[i])), None)
        series = any(TV_FOLDER.search(d) for d in folders)
        if youtube_id(info.get('url', '')) or any(CONTENT_FOLDER.fullmatch(d) for d in folders) \
                or re.search(r'\[[a-zA-Z0-9_-]{11}\]$', stem):
            out.append((r, dict(kind='content', group=info.get('by') or parent, season=0, ep=0, title=stem), None))
            continue
        hit = None if marker else sequence(numbers, series or season_dir is not None)
        if not marker and not hit and season_dir is not None and numbers and not (info.get('runs', 0) >= FEATURE):
            hit = numbers[0]
        if not marker and not hit:
            out.append((r, None, None))
            continue
        season = int(SEASON_NO.search(folders[season_dir])[1]) if season_dir is not None else 1
        base = parent
        if season_dir is not None:
            base = folders[season_dir][:SEASON_NO.search(folders[season_dir]).start()].strip(' .-')
            if not base:
                base = folders[season_dir - 1] if season_dir else Path(src['path']).name
        if marker:
            season, ep = int(marker[1] or marker[3] or season), int(marker[2] or marker[4] or marker[5])
            prefix = stem[:marker.start()].strip(' .-')
            if prefix and not prefix.isdigit() and season_dir is None:
                base = prefix
            title = RELEASE.split(stem[marker.end():])[0].strip(' .-').replace('.', ' ')
        else:
            key, ep, text = hit
            values, title = runs[key][0], ''
            if series and min(values) > 100 and len({v // 100 for v in values}) == 1 and max(v % 100 for v in values) < 31:
                season, ep = divmod(ep, 100)  # "arrow.309" is season 3, episode 9
            if len(dirs) < 2 and len(text) > 3:
                base = text  # loose files in a folder that holds many things
        if base.startswith('['):  # "[Show][01-13][720P]"
            base = next((x for x in re.findall(r'\[(.*?)\]', base) if not re.fullmatch(r'[\d\s-]*', x)), base) \
                if re.fullmatch(r'(\[.*?\]\s*)+', base) else base
        base = re.sub(r'(?i)[\s(-]*\btv series\b.*', '', base) or base
        group = show_name(re.split(r'(?i)\bepisodes?\s*\d', base)[0].strip(' .-') or base)[0] or base
        out.append((r, dict(kind='show', group=group, season=season, ep=ep, title=title), hit and hit[0]))
        if len(dirs) > 1:
            homes.setdefault(dirs, Counter())[group] += 1

    sizes = Counter((x['group'], x['season'], key) for _, x, key in out if key)
    for r, x, key in out:
        stem, minutes = Path(r['file']).stem.replace('_', ' '), media.get(r['id'], {}).get('runs', 0)
        home = homes.get(Path(r['folder']).parts)
        extra, part = False, ''
        if not x and home and sum(home.values()) > 2 and not r['year'] and minutes < FEATURE:
            x, extra = dict(kind='show', group=home.most_common(1)[0][0], season=0, ep=0, title=stem), True
        if not x and (0 < minutes < 20 or minutes < 20 and re.search(r'(?i)\bsample\b', stem + ' ' + r['folder'])):
            x = dict(kind='content', group=CLIPS, season=0, ep=0, title=stem)
        if not x:
            yield film_row(r, Path(r['folder']).parts, minutes)
            continue
        if key and max((n, k) for (*g, k), n in sizes.items() if g == [x['group'], x['season']])[1] != key:
            part, x['title'] = key[1], stem  # a second run in the same folder, such as OVAs: keep its own names
        identity = src['id'] + '/' + x['kind'] + '/' + re.sub(r'[\W_]+', ' ', x['group'].casefold()).strip()
        yield dict(r, **x, gid=hashlib.sha256(identity.encode()).hexdigest()[:20],
                   year=show_name(x['group'])[1] if x['kind'] == 'show' else '',
                   extra=extra or (x['kind'] == 'show' and x['season'] == 0), part=part)


def projected_rows(src, rows, media):
    if src and is_review(src) and src.get('kind', 'film') == 'film':
        return classify_review(src, rows, media)
    return rows


def listing(folder):
    """Yield (folder, files, folders left out) for a whole tree. Windows hands over every size and date
    with the folder listing, so no file is asked about on its own, which is what makes a hard drive slow."""
    inside, files, left = [], [], []
    with os.scandir(folder) as it:
        for e in it:
            if not e.is_dir():
                if not e.name.startswith('._'):   # a Mac leaves these beside the real files on other drives
                    files.append(e)
            elif e.name.startswith(('$', '.')) or e.name.lower() in SKIP_DIRS or e.is_junction() or e.is_symlink():
                left.append(e.name)
            else:
                inside.append(e.name)
    yield Path(folder), sorted(files, key=lambda e: e.name), left
    for name in sorted(inside):
        yield from listing(os.path.join(folder, name))


def scan(src, live, seen=None, progress=lambda n: None, stop=lambda: False):
    """Return one row per video. If given, `seen` is filled with what was left out."""
    ignored, skipped = Counter(), []
    folder = source_root(src, live)
    if not folder:
        raise ValueError(f"{src['label']}: {src['path'] or 'drive root'} is not available")
    rows = []
    for b, files, left in listing(folder):
        if stop():
            raise ValueError(f"{src['label']}: scan stopped. Previous list kept.")
        skipped += [(b / d).relative_to(folder).as_posix() for d in left]
        progress(len(rows))
        has_subs = any(Path(e.name).suffix.lower() in SUBS for e in files)
        for entry in files:
            name = entry.name
            f = b / name
            if f.suffix.lower() not in VIDEO or name.startswith('._') or entry.is_symlink():
                ignored[f.suffix.lower() or '(no extension)'] += 1
                continue
            rel = f.relative_to(folder)
            st = entry.stat(follow_symlinks=False)
            title, year, quality = parse(f)
            if is_review(src) and src.get('kind', 'film') == 'film':
                # Search only inside the chosen source, nearest folder first.
                hints = [f.stem, *reversed(rel.parent.parts), folder.name]
                for hint in hints:
                    hit = re.search(r'(?i)(?<![a-z0-9])(2160p?|1080[pi]?|720p?|480p?|4k|uhd|fhd)(?![a-z0-9])', hint)
                    if hit:
                        tag = hit[1].upper()
                        quality = {'4K': '2160P', 'UHD': '2160P', 'FHD': '1080P'}.get(tag, tag + 'P' if tag.isdigit() else tag)
                        break
                parent_title, parent_year, _ = parse_name(f.parent.name)
                if parent_year and not year and (norm(title) == norm(parent_title) or
                        re.fullmatch(r'(?i)(movie|video|film|main|cd|disc|part)[ _-]*\d*|\d{1,3}', title)):
                    title, year = parent_title, parent_year
            alt, alt_year, _ = parse_name(rel.parent.name) if len(rel.parts) > 1 else ('', '', '')
            parts = rel.parts
            sections = src.get('sections')
            row = dict(
                id=file_id(src, rel), src=src['id'], source=src['label'],
                section=parts[0] if sections and len(parts) > 1 else '',
                genre=parts[1] if sections and len(parts) >= 3 and parts[1].isupper() else '',
                folder=rel.parent.as_posix(), title=title, year=year, quality=quality,
                GB=round(st.st_size / 1e9, 3), bytes=st.st_size, file=name,
                added=datetime.date.fromtimestamp(getattr(st, 'st_birthtime', st.st_mtime)).isoformat(),
                subs=has_subs, alt=alt if alt and alt != title and alt_year in ('', year) else '')
            if src.get('kind', 'film') != 'film':
                row.pop('alt')
                row |= video_row(src, rel)
            rows.append(row)
    if not rows and not is_review(src):
        raise ValueError(f"{src['label']}: no video files found. Previous scan kept.")
    if not source_root(src, live) or volume(live[src['serial']]['root'])[0] != src['serial']:
        raise ValueError(f"{src['label']}: drive changed during the scan. Previous scan kept.")
    if seen is not None:
        seen.update(ignored=dict(ignored.most_common()), skipped=skipped[:50])
    print(src['label'], len(rows), 'video files')
    return rows


# ---------- inside the video files (length, embedded details, thumbnails) ----------

QUIET = getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)


def inverted_pointer():
    """Does Windows draw its pointer inverted? Only read, to give the page a plain one of its own."""
    if OS != 'win':
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\Cursors') as k:
            return 'inverted' in str(winreg.QueryValueEx(k, '')[0]).lower()
    except OSError:
        return False


def open_path(path, show=False):
    """Open a file or folder with the system's own program, or show it in its folder."""
    if OS == 'win':
        subprocess.Popen(['explorer', '/select,', str(path)]) if show else os.startfile(path)
    elif OS == 'mac':
        subprocess.Popen(['open', *(['-R'] if show else []), str(path)])
    else:
        env = {k: v for k, v in os.environ.items() if k != 'LD_LIBRARY_PATH'}   # the installed program's own libraries are not for others
        subprocess.Popen(['xdg-open', str(path.parent if show else path)], env=env)


def have_ffmpeg():
    return bool(shutil.which('ffprobe') and shutil.which('ffmpeg'))


def run_tool(*args, timeout=60):
    return subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, creationflags=QUIET)


def probe(path):
    """Read a video's own details. Returns (details, index of its embedded picture or None)."""
    r = run_tool('ffprobe', '-v', 'error', '-show_entries', 'format=duration:format_tags'
                 ':stream=index,codec_type,width,height:stream_tags=mimetype:stream_disposition=attached_pic',
                 '-of', 'json', str(path))
    data = json.loads(r.stdout.decode('utf8', 'replace') or '{}')
    tags = {k.lower(): v for k, v in data.get('format', {}).get('tags', {}).items()}
    out, picture = {}, None
    for s in data.get('streams', []):
        if s.get('disposition', {}).get('attached_pic') or s.get('tags', {}).get('mimetype', '').startswith('image'):
            picture = s['index'] if picture is None else picture
        elif s.get('codec_type') == 'video' and 'h' not in out:
            out.update(w=s.get('width') or 0, h=s.get('height') or 0)
    try:
        out['runs'] = round(float(data['format']['duration']) / 60, 1)
    except (KeyError, ValueError):
        pass
    url = next((tags[k] for k in ('purl', 'comment') if re.match(r'https?://\S+$', tags.get(k, ''))), '')
    date = re.match(r'(\d{4})-?(\d\d)-?(\d\d)', tags.get('date', ''))
    if url:  # saved by a downloader, so its title, channel and text belong to the video
        out.update(url=url, name=tags.get('title', ''), by=tags.get('artist', ''),
                   date='-'.join(date.groups()) if date else '',
                   about=(tags.get('description') or tags.get('synopsis') or '')[:3000])
    return out, picture


def grab_thumb(path, row_id, picture, minutes):
    """Save the embedded picture, or a frame from the video when it has none. Returns embedded, frame or ''."""
    ART.mkdir(parents=True, exist_ok=True)
    target, tmp = ART / f't{row_id}.jpg', ART / f't{row_id}.tmp.jpg'
    tries = [('frame', ['-ss', str(int(min((minutes or 0) * 12, 300))), '-i', str(path), '-map', '0:v:0',
                        '-vf', 'thumbnail=40,scale=640:-2'])]
    if picture is not None:
        tries.insert(0, ('embedded', ['-i', str(path), '-map', f'0:{picture}', '-vf', 'scale=640:-2']))
    for how, args in tries:
        try:
            run_tool('ffmpeg', '-v', 'error', '-y', *args, '-frames:v', '1', '-q:v', '4', str(tmp))
            if tmp.exists() and tmp.stat().st_size > 500:
                tmp.replace(target)
                return how
        except subprocess.TimeoutExpired:
            pass
    tmp.unlink(missing_ok=True)
    return ''


def media_todo(inv, media, meta, connected):
    """Files still to be read: content first (its thumbnails come from the file), then films, then episodes."""
    out = []
    sources = {s['id']: s for s in load_sources()}
    for src_id, snap in inv.items():
        if src_id in connected:
            rows, first = list(projected_rows(sources.get(src_id), snap['rows'], media)), {}
            for r in rows:
                if r.get('kind') == 'show' and not r['extra'] and meta['match'].get(r['gid']) == 0:
                    first.setdefault(r['gid'], r['id'])  # a show without a poster gets one frame from its first episode
            faces = set(first.values())
            for r in rows:
                kind, old = r.get('kind', 'film'), media.get(r['id'])
                thumb = kind == 'content' or r['id'] in faces or (kind == 'film' and meta['match'].get(r['id']) == 0)
                if not old or old.get('GB') != r['GB'] or (thumb and 'thumb' not in old):
                    out.append((('content', 'film', 'show').index(kind), r, thumb))
    return [(r, thumb) for _, r, thumb in sorted(out, key=lambda x: x[0])]


def unread():
    """How many files have not been opened for their length and thumbnail yet, per source."""
    if not have_ffmpeg():
        return {}
    inv = load_inventory()
    return Counter(r['src'] for r, _ in media_todo(inv, read('media.json', {}), load_meta(), set(inv)))


def read_media(inv, connected, progress=lambda *a: None, stop=lambda: False):
    """Open each new video once, two at a time, and remember what it says in media.json."""
    with LOCK:
        media, meta = read('media.json', {}), load_meta()
    todo = media_todo(inv, media, meta, connected)
    if not todo or not have_ffmpeg():
        return 0
    sources = {s['id']: s for s in load_sources()}

    def one(item):
        r, thumb = item
        if stop():
            return
        folder = source_root(sources[r['src']], drives()) if r['src'] in sources else None
        path = folder / r['folder'] / r['file'] if folder else None
        if not path or not path.is_file():
            return  # unplugged meanwhile: try again next time
        try:
            info, picture = probe(path)
            if thumb:
                info['thumb'] = grab_thumb(path, r['id'], picture, info.get('runs'))
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            print('could not read', r['file'], e)
            info = {'thumb': ''} if thumb else {}
        return r, info

    with ThreadPoolExecutor(2) as pool:
        for i, done in enumerate(pool.map(one, todo)):
            progress(i, len(todo), todo[i][0])
            if done:
                media[done[0]['id']] = done[1] | {'GB': done[0]['GB']}
            if i % 25 == 24 or (i + 1 < len(todo) and todo[i + 1][0].get('kind') != todo[i][0].get('kind')):
                with LOCK:
                    save('media.json', media)
    with LOCK:
        save('media.json', media)
    return len(todo)


# ---------- moving titles from Review to the Library (only when the user confirms) ----------

SIDECARS = ('.srt', '.sub', '.idx', '.ass', '.ssa', '.vtt')
SAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


PARKED = '_Moved to Library'


def park(path, root):
    """Put an original aside on its own drive, in PARKED under the Review folder. A rename: instant and easy to undo."""
    target = Path(root) / PARKED / Path(path).relative_to(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f'{target.stem} ({int(time.time())}){target.suffix}')
    os.replace(path, target)
    return target


def plan_moves(ids, live=None):
    """Where each file of the chosen Review films and shows would go. Nothing is touched here."""
    live = drives() if live is None else live
    sources = {x['id']: x for x in load_sources()}
    films, videos, groups = library()
    wanted, by_id = set(ids), {g['id']: g for g in groups}
    items, notes = [], []
    homes = {k: next((x for x in sources.values() if not is_review(x) and x.get('kind', 'film') == k), None) for k in ('film', 'show')}
    for r in films:
        if r['id'] in wanted and r['review']:
            items.append(('film', r, Path('From Review') / SAFE.sub('', r['folder'].split('/')[-1] if r['folder'] not in ('', '.') else r['title']) / r['file']))
    for v in videos:
        g = by_id.get(v['gid'])
        if g and g['id'] in wanted and v['review'] and v['kind'] == 'show':
            below = 'Extras' if v['extra'] else f"Season {v['season'] or 1}"
            top = Path('From Review') if (homes['show'] or {}).get('sections') else Path()  # a show folder must sit where the layout expects one
            items.append(('show', v, top / SAFE.sub('', g['name']) / below / v['file']))
    out = []
    for kind, r, rel in items:
        src, home = sources.get(r['src']), homes[kind]
        a, b = source_root(src, live) if src else None, source_root(home, live) if home else None
        out.append(dict(id=r['id'], kind=kind, title=r.get('group') or r['title'], GB=r['GB'], file=r['file'],
                        source=src and src['label'], to=home and home['label'], rel=rel.as_posix(),
                        src_path=str(a / r['folder'] / r['file']) if a else '', src_root=str(a) if a else '', dst_path=str(b / rel) if b else '', dst_root=str(b) if b else '',
                        home=home and home['id']))
    need = {k for k, *_ in items}
    for k in need:
        if not homes[k]:
            notes.append(f"There is no Library {'films' if k == 'film' else 'TV shows'} folder to move into. Add one in Settings > Folders.")
    if any(not x['src_path'] for x in out):
        notes.append('Connect the Review drive.')
    if any(x['home'] and not x['dst_path'] for x in out):
        notes.append('Connect the Library drive.')
    free = {}
    for x in out:
        if x['dst_path']:
            root = x['dst_root']
            free.setdefault(root, shutil.disk_usage(root).free / 1e9)
    gb = sum(x['GB'] for x in out)
    if free and gb > min(free.values()) - 1:
        notes.append(f'Not enough free space on the Library drive: {gb:.1f} GB to move, {min(free.values()):.1f} GB free.')
    taken = [x for x in out if x['dst_path'] and Path(x['dst_path']).exists()]
    if taken:
        notes.append(f'{len(taken)} file(s) already exist in the Library under the same name; those are skipped.')
    return dict(files=out, GB=round(gb, 2), notes=notes, ready=bool(out) and not any(n.startswith(('Connect', 'There is no', 'Not enough')) for n in notes),
                free=round(min(free.values()), 1) if free else None)


def copy_checked(a, b, stop=lambda: False, progress=lambda n: None):
    """Copy a to b through a .part file, then read b back and compare. Raises if anything differs."""
    b.parent.mkdir(parents=True, exist_ok=True)
    part = b.with_name(b.name + '.part')
    first = hashlib.sha256()
    try:
        with open(a, 'rb') as fa, open(part, 'wb') as fb:
            while chunk := fa.read(8 << 20):
                if stop():
                    raise InterruptedError('stopped')
                first.update(chunk)
                fb.write(chunk)
                progress(len(chunk))
            fb.flush()
            os.fsync(fb.fileno())
        second = hashlib.sha256()
        with open(part, 'rb') as fb:
            while chunk := fb.read(8 << 20):
                second.update(chunk)
        if second.digest() != first.digest() or part.stat().st_size != a.stat().st_size:
            raise OSError('the copy did not match the original')
        part.replace(b)
    finally:
        part.unlink(missing_ok=True)


# ---------- film and show details (TMDB, OMDb) ----------

class KeyProblem(ValueError):
    pass


def http_json(url, headers=None):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'HomeEntertainmentCenter/2', 'Accept': 'application/json',
                                                       **(headers or {})})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(2 + attempt * 3)
                continue
            raise


WORKED = {}   # service -> when it last answered with our key


def worked(name):
    """Remember that a service accepted the saved key; written to keys.json at most once an hour."""
    last = WORKED.get(name, '')
    WORKED[name] = stamp = now()
    if last[:13] == stamp[:13]:
        return
    with LOCK:
        keys = load_keys()
        if keys.get(name):
            keys.setdefault('info', {}).setdefault(name, {})['checked'] = stamp
            save('keys.json', keys)


def tmdb_key():
    return (load_keys().get('tmdb') or os.environ.get('TMDB_TOKEN', '')).strip()


def tmdb_get(path, key=None, **params):
    mine = not key
    key = key or tmdb_key()
    if not key:
        raise KeyProblem('Add your TMDB key in Settings > API keys first.')
    headers = {}
    if key.startswith('eyJ'):
        headers['Authorization'] = 'Bearer ' + key
    else:
        params['api_key'] = key
    try:
        data = http_json(TMDB + path + '?' + urllib.parse.urlencode(params), headers)
        if mine:
            worked('tmdb')
        return data
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise KeyProblem('TMDB rejected the key.')
        raise


def omdb_get(imdb_id, key, **more):
    try:
        data = http_json(OMDB + '?' + urllib.parse.urlencode(dict(i=imdb_id, apikey=key, **more)))
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        try:
            data = json.load(e)
        except ValueError:
            data = {}
        data.setdefault('Error', 'Invalid API key!')
    error = str(data.get('Error', '')).lower()
    if 'limit' in error:
        raise KeyProblem('OMDb: the free limit of 1,000 lookups a day is used up. Run it again tomorrow.')
    if 'key' in error:
        raise KeyProblem('OMDb rejected the key. A new key only works after you click the activation link in their email.')
    return data


def youtube_id(url):
    try:
        u = urllib.parse.urlsplit(url)
        parts = u.path.strip('/').split('/')
        if u.scheme not in ('https', 'http'):
            return ''
        if u.hostname == 'youtu.be':
            vid = parts[0]
        elif u.hostname in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'):
            if parts == ['watch']:
                vid = urllib.parse.parse_qs(u.query).get('v', [''])[0]
            elif len(parts) == 2 and parts[0] in ('shorts', 'embed', 'live'):
                vid = parts[1]
            else:
                return ''
        else:
            return ''
        return vid if re.fullmatch(r'[\w-]{11}', vid, re.ASCII) else ''
    except ValueError:
        return ''


def youtube_request(key, endpoint, **params):
    if not key:
        raise KeyProblem('Add a YouTube key in Settings > API keys first.')
    try:
        url = YOUTUBE + endpoint + '?' + urllib.parse.urlencode(params)
        return http_json(url, {'X-Goog-Api-Key': key})
    except urllib.error.HTTPError as e:
        if b'commentsDisabled' in e.read():
            raise ValueError('Comments are disabled for this video.') from None
        if e.code == 404:
            raise ValueError('This video is unavailable.') from None
        raise KeyProblem('YouTube refused the request. Check the API key, permissions and quota.') from None
    except (OSError, ValueError):
        raise ValueError('Could not reach YouTube. Try again later.') from None


# ---------- YouTube comment archive ----------
# One SQLite file in private/: every comment and reply is kept once, by YouTube's own ID. A second fetch only adds
# what is new and updates likes and reply counts; an edited comment keeps its earlier text in `edits`; a full re-check
# marks comments that are no longer on YouTube instead of deleting them. Nothing expires.
COMMENTS_DB = 'comments.sqlite'
SCHEMA = """
create table if not exists videos(video_id text primary key, row_id text, title text, channel text,
  first_fetched text, last_fetched text, last_full text);
create table if not exists comments(id text primary key, video_id text not null, parent_id text, author text, author_channel text,
  text text, likes integer default 0, replies integer default 0, published text, updated text,
  first_seen text, last_seen text, gone_since text);
create index if not exists by_thread on comments(video_id, parent_id);
create index if not exists by_time on comments(video_id, published);
create table if not exists edits(comment_id text not null, text text, replaced text);
"""


def cdb():
    con = sqlite3.connect(P / COMMENTS_DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('pragma journal_mode=wal')   # the dashboard can read while a fetch is writing
    con.execute('pragma synchronous=normal')
    con.executescript(SCHEMA)
    if 'partial' not in {r['name'] for r in con.execute('pragma table_info(videos)')}:
        con.execute('alter table videos add column partial integer default 0')   # 1 while a fetch has not reached the end
    return con


def import_old_comments():
    """Comments saved by the old seven-day sampler (no YouTube IDs) go into the archive once; the old file is renamed, not deleted."""
    old = P / 'comments.json'
    if not old.exists():
        return
    try:
        history = json.loads(old.read_text('utf-8-sig'))
    except ValueError:
        return
    con = cdb()
    with con:
        for key, samples in history.items():
            vid = key.split(':')[0]
            for sample in samples:
                when = datetime.datetime.fromtimestamp(sample.get('time', time.time())).isoformat(timespec='seconds')
                for c in sample.get('comments', []):
                    cid = 'old:' + hashlib.sha1((vid + c.get('author', '') + c.get('text', '')).encode()).hexdigest()[:20]
                    con.execute('insert or ignore into comments(id, video_id, author, text, likes, first_seen, last_seen) values(?,?,?,?,?,?,?)',
                                (cid, vid, c.get('author', ''), c.get('text', ''), c.get('likes', 0), when, when))
            con.execute('insert or ignore into videos(video_id, first_fetched, last_fetched) values(?,?,?)', (vid, now(), now()))
    con.close()
    old.replace(P / 'comments.json.imported')


_VIDEO_OF = {}   # row id -> (row, YouTube id): reading the whole inventory for every comment page took about a second


def video_of(row_id):
    if row_id in _VIDEO_OF:
        return _VIDEO_OF[row_id]
    row = find_row(row_id)
    vid = youtube_id(read('media.json', {}).get(row_id, {}).get('url', ''))
    if not row or not vid or (row.get('kind') != 'content' and not any(
            s['id'] == row['src'] and is_review(s) for s in load_sources())):
        raise ValueError('No embedded YouTube link for this video.')
    _VIDEO_OF[row_id] = row, vid
    return row, vid


def keep_comment(con, c, vid, parent, seen, counts):
    """Insert a comment, or bring the stored one up to date. Returns True if it was new or changed."""
    sn = c['snippet']
    con.execute('insert or ignore into seen_now values(?)', (c['id'],))
    old = con.execute('select text, likes, replies from comments where id=?', (c['id'],)).fetchone()
    text, likes, replies = sn.get('textDisplay', ''), int(sn.get('likeCount', 0)), int(c.get('_replies', 0))
    if old is None:
        con.execute('insert into comments values(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (c['id'], vid, parent, sn.get('authorDisplayName', ''), (sn.get('authorChannelId') or {}).get('value', ''),
                     text, likes, replies, sn.get('publishedAt', ''), sn.get('updatedAt', ''), seen, seen, None))
        counts['new'] += 1
        return True
    if old['text'] != text:
        con.execute('insert into edits values(?,?,?)', (c['id'], old['text'], seen))
        counts['edited'] += 1
    con.execute('update comments set text=?, likes=?, replies=?, updated=?, last_seen=?, gone_since=null where id=?',
                (text, likes, replies, sn.get('updatedAt', ''), seen, c['id']))
    return old['text'] != text or old['replies'] != replies


def archive_comments(row_id, full=False, stop=lambda: False, progress=lambda **k: None, pause=.15):
    """Fetch a video's comments and replies into the archive. Without `full`, it stops at the first page that has
    nothing new (comments come newest first). `full` reads everything: updates likes, finds edits and removals.
    Everything is saved as it comes in, so the page can show it and a stop loses nothing; the next run goes on past what is there."""
    row, vid = video_of(row_id)
    key = load_keys().get('youtube')
    media = read('media.json', {}).get(row_id, {})
    seen = now()
    counts = dict(new=0, edited=0, calls=0, threads=0, total=0)
    con = cdb()
    con.execute('create temp table if not exists seen_now(id text primary key)')

    def ask(endpoint, **params):
        counts['calls'] += 1
        return youtube_request(key, endpoint, **params)

    def replies_of(parent):   # only asks; saving happens on this function's caller, one thread at a time
        out, token = [], ''
        while not stop():
            page = ask('comments', part='snippet', parentId=parent, maxResults=100, textFormat='plainText', **({'pageToken': token} if token else {}))
            out += page.get('items', [])
            token = page.get('nextPageToken', '')
            if not token:
                return out, True
            time.sleep(pause)
        return out, False
    try:
        before = con.execute('select last_fetched, partial from videos where video_id=?', (vid,)).fetchone()
        whole = bool(before and before['last_fetched'] and not before['partial'])   # an earlier run got to the end
        with con:
            con.execute('insert or ignore into videos(video_id, first_fetched) values(?,?)', (vid, seen))
            con.execute('update videos set row_id=?, title=?, channel=?, partial=1 where video_id=?',
                        (row_id, row.get('title') or row.get('file', ''), media.get('channel', ''), vid))
        if full or not whole:
            try:
                counts['total'] = int(youtube_request(key, 'videos', part='statistics', id=vid)['items'][0]['statistics'].get('commentCount', 0))
            except (ValueError, KeyError, IndexError):
                pass   # only for the progress bar
        token, finished = '', False
        with ThreadPoolExecutor(4) as pool:
            while not stop():
                page = ask('commentThreads', part='snippet,replies', videoId=vid, order='time', maxResults=100, textFormat='plainText', **({'pageToken': token} if token else {}))
                changed, longer = False, []
                with con:
                    for t in page.get('items', []):
                        total, inline = t['snippet'].get('totalReplyCount', 0), (t.get('replies') or {}).get('comments', [])
                        top = dict(t['snippet']['topLevelComment'], _replies=total)
                        was = con.execute('select replies from comments where id=?', (top['id'],)).fetchone()
                        if total > len(inline) and (full or was is None or was['replies'] != total):
                            longer.append((top['id'], total))
                            top['_replies'] = len(inline)   # the real number goes in once all of them are here
                        changed |= keep_comment(con, top, vid, None, seen, counts)
                        counts['threads'] += 1
                        for r in inline:
                            changed |= keep_comment(con, r, vid, top['id'], seen, counts)
                progress(**counts)
                for (parent, total), (got, all_) in zip(longer, pool.map(lambda x: replies_of(x[0]), longer)):
                    with con:
                        for r in got:
                            changed |= keep_comment(con, r, vid, parent, seen, counts)
                        if all_:
                            con.execute('update comments set replies=? where id=?', (total, parent))
                    progress(**counts)
                token = page.get('nextPageToken', '')
                if stop():
                    break
                if not token or (not full and whole and not changed):
                    finished = True
                    break
                time.sleep(pause)   # gentle on YouTube and on your PC
        with con:
            if finished:
                con.execute('update videos set last_fetched=?, partial=0 where video_id=?', (seen, vid))
            if full and finished:   # anything not seen in a complete read is gone from YouTube; it stays here, marked
                con.execute("update comments set gone_since=? where video_id=? and gone_since is null and id not like 'old:%' and id not in (select id from seen_now)", (seen, vid))
                con.execute('update videos set last_full=? where video_id=?', (seen, vid))
        return dict(counts, finished=finished)
    finally:
        con.close()


def top_comments(n=6, longest=240):
    """The most liked saved comments of every video, short enough for the panel on Home."""
    if not (P / COMMENTS_DB).exists():
        return {}
    con, out = cdb(), {}
    try:
        for r in con.execute("""select * from (select video_id, author, text, likes, row_number() over (partition by video_id order by likes desc, published desc) as n
                from comments where parent_id is null and gone_since is null and length(trim(text)) between 2 and ?) where n <= ?""", (longest, n)):
            out.setdefault(r['video_id'], []).append(dict(author=r['author'], text=r['text'], likes=r['likes']))
    finally:
        con.close()
    return out


def comment_page(row_id, sort='top', q='', offset=0, limit=50):
    """Read the archive for one video: top-level comments, each with its replies."""
    _, vid = video_of(row_id)
    order = {'top': 'likes desc, published desc', 'new': 'published desc', 'old': 'published asc'}.get(sort, 'likes desc')
    con = cdb()
    try:
        info = con.execute('select * from videos where video_id=?', (vid,)).fetchone()
        n = con.execute('select sum(parent_id is null), sum(parent_id is not null), sum(gone_since is not null) from comments where video_id=?', (vid,)).fetchone()
        where, args = 'video_id=? and parent_id is null', [vid]
        if q:
            # a match in a reply brings up its thread
            where += ' and (text like ? or author like ? or id in (select parent_id from comments where video_id=? and (text like ? or author like ?)))'
            like = '%' + q.replace('%', r'\%') + '%'
            args += [like, like, vid, like, like]
        total = con.execute(f'select count(*) from comments where {where}', args).fetchone()[0]
        tops = [dict(r) for r in con.execute(f'select * from comments where {where} order by {order} limit ? offset ?', args + [int(limit), int(offset)])]
        for t in tops:
            t['reply_list'] = [dict(r) for r in con.execute('select * from comments where parent_id=? order by published', (t['id'],))]
            t['edited'] = con.execute('select count(*) from edits where comment_id=?', (t['id'],)).fetchone()[0]
        return dict(video=dict(info) if info else None, comments=tops, total=total,
                    counts=dict(comments=n[0] or 0, replies=n[1] or 0, gone=n[2] or 0))
    finally:
        con.close()


def check_key(name, value):
    """Try a key once. Raises KeyProblem if the service refuses it."""
    if name == 'tmdb':
        tmdb_get('configuration', key=value)
    elif name == 'youtube':
        youtube_request(value, 'i18nLanguages', part='snippet')
    else:
        omdb_get('tt0111161', value)


def save_key(name, value):
    checked = ''
    if value:
        try:
            check_key(name, value)
            checked = now()
        except KeyProblem:
            raise
        except (OSError, ValueError):
            pass  # offline: keep the key, show it as not checked yet
    with LOCK:
        keys = load_keys()
        info = keys.setdefault('info', {})
        if value:
            keys[name] = value
            info[name] = dict(saved=now(), checked=checked)
        else:
            keys.pop(name, None)
            info.pop(name, None)
        save('keys.json', keys)
    return bool(checked)


def used(name):
    """A key saved by an earlier version has no check on record; details it fetched prove that it works."""
    f = P / 'metadata.json'
    if name == 'tmdb' and f.exists() and load_meta()['movies']:
        return datetime.datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec='seconds')
    return ''


def key_status():
    """What the dashboard may know about the keys: never the key, only its last four characters."""
    keys, out = load_keys(), {}
    for name in ('tmdb', 'omdb', 'youtube'):
        value = keys.get(name, '')
        env = '' if value or name != 'tmdb' else os.environ.get('TMDB_TOKEN', '')
        value = value or env
        info = keys.get('info', {}).get(name, {})
        saved = info.get('saved', '')
        if value and not env and not saved:  # saved by an earlier version
            saved = datetime.datetime.fromtimestamp((P / 'keys.json').stat().st_mtime).isoformat(timespec='seconds')
        out[name] = dict(set=bool(value), tail=value[-4:] if len(value) >= 8 else '', saved=saved,
                         checked=info.get('checked', '') or used(name) if value else '', env=bool(env))
    return out


NUMBERS = {'one': '1', 'two': '2', 'three': '3', 'four': '4', 'five': '5', 'six': '6', 'ii': '2', 'iii': '3', 'iv': '4'}


def norm(text):
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().casefold().replace('&', ' and ')
    words = re.sub(r'[^a-z0-9]+', ' ', text).split()
    return ' '.join(NUMBERS.get(w, w) for w in words)


def similar(a, b):
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


def in_series(row):
    """The film's own name when its folder is named after the series: 'The Empire Strikes Back' for
    'Star Wars Episode V - The Empire Strikes Back' in the folder 'Star Wars'. Empty when little is left ('Part 1')."""
    alt = row.get('alt', '')
    m = alt and re.match(re.escape(alt) + r'\W+(?:episode\s+\w+\W+|[ivx]+\s*-\W*)?(.+)', row['title'], re.I)
    return m[1] if m and len(m[1].split()) > 2 else ''


def queries(row):
    out = [row['title'], in_series(row), row.get('alt', '')]
    m = re.match(r'(.+?)\s*\((.+)\)\s*$', row['title'])
    if m:
        out += [m[1], m[2]]
    return [q for i, q in enumerate(out) if q and q not in out[:i]]


def find_match(row):
    year, best, only = row.get('year', ''), None, 0
    words = row['title'].split()
    shorter = [' '.join(words[:n]) for n in range(len(words) - 1, max(len(words) - 4, 1), -1)] if year else []
    for q, wanted in [(q, q) for q in queries(row)] + [(q, row['title']) for q in shorter]:
        if (q in shorter and (best or only)) or (best and q == row.get('alt') and in_series(row)):   # the folder's name would find the first film of the series
            break
        for params in ([dict(query=q, year=year)] if year else []) + ([dict(query=q)] if q not in shorter else []):
            results = tmdb_get('search/movie', **params).get('results', [])
            # One single film for the full title, in the same year: "Holiday" for "Holiday A Soldier Is Never Off Duty"
            if len(results) == 1 and q == row['title'] and 'year' in params \
                    and (results[0].get('release_date') or '')[:4] == year:
                only = results[0]['id']
            for m in results:
                ry = (m.get('release_date') or '')[:4]
                ratio = max(similar(wanted, m.get('title', '')), similar(wanted, m.get('original_title', '')))
                dy = abs(int(ry) - int(year)) if ry and year else None
                ok = (dy == 0 and ratio >= (.85 if q in shorter else .6)) or (dy == 1 and ratio >= .85) or (not year and ratio >= .95)
                score = ratio + (.3 if dy == 0 else .1 if dy == 1 else 0) + min(m.get('popularity') or 0, 100) / 1000
                if ok and (not best or score > best[0]):
                    best = (score, m['id'])
            if best and best[0] >= 1.25:
                return best[1]
    return best[1] if best else only


def match_state(row, meta, runs=0):
    """How a file was matched: new, none, skip, manual, close (worth a look) or exact, plus the reason.
    `runs` is the file's own length in minutes: it settles most doubtful names, and catches wrong films."""
    if row['id'] in meta['manual']:
        return ('manual', 'You set this') if meta['manual'][row['id']] else ('skip', 'You marked it as not a film')
    if row['id'] not in meta['match']:
        return 'new', 'Not looked up yet'
    movie = meta['movies'].get(str(meta['match'][row['id']]))
    if not movie:
        return 'none', 'TMDB has no film with this name'
    length = movie.get('minutes') or 0
    if runs and length:
        if abs(runs - length) > max(12, length * .1):
            return 'close', f'Your file runs {runs:.0f} min, this film {length} min. Often just another cut'
        if abs(runs - length) <= 5 and (not row.get('year')
                                        or abs(int(row['year']) - int((movie.get('released') or '0')[:4] or 0)) <= 1):
            return 'exact', 'Length matches'
    if max(similar(q, movie['tmdb_title']) for q in queries(row)) < .9:
        return 'close', 'Title differs'
    if not row.get('year'):
        return 'close', 'No year in the file name'
    if row['year'] != (movie.get('released') or '')[:4]:
        return 'close', 'Year differs'
    return 'exact', ''


def fetch_art(url, name):
    target = ART / name
    if url and not target.exists():
        ART.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'HomeEntertainmentCenter/2'}),
                                    timeout=30) as r:
            data = r.read()
        tmp = target.with_name(f'{name}.{threading.get_ident()}.tmp')   # two copies of one film can be looked up at once
        tmp.write_bytes(data)
        try:
            tmp.replace(target)
        except OSError:
            tmp.unlink(missing_ok=True)
            if not target.exists():
                raise
    return 'art/' + name if target.exists() else ''


def movie_details(tmdb_id, light=False):
    """`light` (Review) saves a small poster and leaves the backdrop online, so a long list stays a small download."""
    m = tmdb_get(f'movie/{tmdb_id}', append_to_response='credits,release_dates')
    cert = ''
    for country in ('US', 'GB', 'IN'):
        for rel in m.get('release_dates', {}).get('results', []):
            if rel.get('iso_3166_1') == country and not cert:
                cert = next((d['certification'] for d in rel.get('release_dates', []) if d.get('certification')), '')
    poster = TMDB_IMG + 'w500' + m['poster_path'] if m.get('poster_path') else ''
    backdrop = TMDB_IMG + 'w1280' + m['backdrop_path'] if m.get('backdrop_path') else ''
    crew, cast = m.get('credits', {}).get('crew', []), m.get('credits', {}).get('cast', [])
    return dict(
        tmdb_id=m['id'], tmdb_title=m.get('title', ''), tmdb=round(m.get('vote_average') or 0, 1),
        votes=m.get('vote_count') or 0, genres=', '.join(g['name'] for g in m.get('genres', [])),
        minutes=m.get('runtime') or '', plot=m.get('overview') or '', tagline=m.get('tagline') or '',
        director=', '.join(c['name'] for c in crew if c.get('job') == 'Director'),
        cast=', '.join(c['name'] for c in cast[:8]), certification=cert, imdb_id=m.get('imdb_id') or '',
        collection=(m.get('belongs_to_collection') or {}).get('name', ''),
        released=m.get('release_date') or '', poster=poster, backdrop=backdrop,
        poster_file=fetch_art(poster.replace('w500', 'w342') if light else poster, f"p{m['id']}.jpg"),
        backdrop_file=fetch_art('' if light else backdrop, f"b{m['id']}.jpg"))


def find_show(group):
    """The TMDB show for a folder name. Animated folders prefer animation, so "Another" finds the anime."""
    name, year, best = group['name'], group.get('year', ''), None
    animated = re.search(r'(?i)anim', ' '.join((group['section'], group['genre'], group.get('top', ''))))
    names = [name] + [n for n in [re.sub(r'\s+(US|UK)$', '', name)] if n != name]
    for q in names:
        for params in ([dict(query=q, first_air_date_year=year)] if year else []) + [dict(query=q)]:
            for m in tmdb_get('search/tv', **params).get('results', []):
                ratio = max(similar(n, t) for n in names for t in (m.get('name', ''), m.get('original_name', '')))
                ry = (m.get('first_air_date') or '')[:4]
                dy = abs(int(ry) - int(year)) if ry and year else None
                cartoon = 16 in (m.get('genre_ids') or [])
                if ratio < .8 or (dy or 0) > 1:
                    continue
                score = ratio + (.3 if dy == 0 else 0) + (.3 if animated and cartoon else 0) \
                    + min(m.get('popularity') or 0, 100) / 400
                if not best or score > best[0]:
                    best = (score, m['id'])
        if best:
            break
    return best[1] if best else 0


def show_details(tmdb_id, seasons=(), light=False):
    """A show plus the names of the episodes in the seasons you have."""
    extra = ['credits', 'content_ratings', 'external_ids'] + [f'season/{n}' for n in sorted(seasons)[:15]]
    m = tmdb_get(f'tv/{tmdb_id}', append_to_response=','.join(extra))
    ratings = {r.get('iso_3166_1'): r.get('rating') for r in m.get('content_ratings', {}).get('results', [])}
    poster = TMDB_IMG + 'w500' + m['poster_path'] if m.get('poster_path') else ''
    backdrop = TMDB_IMG + 'w1280' + m['backdrop_path'] if m.get('backdrop_path') else ''
    eps = {str(n): {str(e['episode_number']): [e.get('name') or '', e.get('overview') or '', e.get('air_date') or '',
                                             round(e.get('vote_average') or 0, 1) if (e.get('vote_count') or 0) > 2 else 0]
                    for e in m.get(f'season/{n}', {}).get('episodes', [])} for n in seasons}
    return dict(
        tmdb_id=m['id'], tmdb_title=m.get('name', ''), tmdb=round(m.get('vote_average') or 0, 1),
        votes=m.get('vote_count') or 0, genres=', '.join(g['name'] for g in m.get('genres', [])),
        plot=m.get('overview') or '', tagline=m.get('tagline') or '',
        director=', '.join(c['name'] for c in m.get('created_by', [])),
        cast=', '.join(c['name'] for c in m.get('credits', {}).get('cast', [])[:8]),
        certification=next((ratings[c] for c in ('US', 'GB', 'IN') if ratings.get(c)), ''),
        imdb_id=m.get('external_ids', {}).get('imdb_id') or '', released=m.get('first_air_date') or '',
        ended=m.get('last_air_date') or '', state=m.get('status') or '', poster=poster, backdrop=backdrop, eps=eps,
        poster_file=fetch_art(poster.replace('w500', 'w342') if light else poster, f"sp{m['id']}.jpg"),
        backdrop_file=fetch_art('' if light else backdrop, f"sb{m['id']}.jpg"))


def omdb_scores(imdb_id):
    key = load_keys().get('omdb', '').strip()
    if not key or not imdb_id:
        return None
    data = omdb_get(imdb_id, key)
    if data.get('Response') != 'True':
        return {}
    clean = lambda v: '' if not v or v == 'N/A' else v
    rt = next((r['Value'] for r in data.get('Ratings', []) if r.get('Source') == 'Rotten Tomatoes'), '')
    return dict(imdb=clean(data.get('imdbRating')), rt=clean(rt), metascore=clean(data.get('Metascore')))


def season_scores(imdb_id, season):
    """The IMDb score of every episode of one season: one look-up a season."""
    data = omdb_get(imdb_id, load_keys().get('omdb', '').strip(), Season=season)
    return {str(e['Episode']): e['imdbRating'] for e in data.get('Episodes') or []
            if e.get('Episode') and re.fullmatch(r'\d+(\.\d+)?', e.get('imdbRating') or '')}


def scores_due(found, seasons, has_omdb):
    """Does a show you have still miss episode scores that a look-up could bring?"""
    names = found.get('eps', {})
    return any(len(e) < 4 for n in seasons for e in names.get(str(n), {}).values()) \
        or bool(has_omdb and found.get('imdb_id') and not {str(n) for n in seasons} <= set(found.get('ep_imdb', {})))


def enrich(rows, mode='new', progress=lambda *a: None, shows=(), stop=lambda: False):
    """Look titles up, four at a time. mode: new (never tried, no match yet, or scores missing) or refresh (everything).
    Returns how many were checked, how many failed, and a note when scores had to wait."""
    with LOCK:
        meta = load_meta()
    has_omdb = bool(load_keys().get('omdb'))
    fatal, paused, failed = [], [], []

    def wanted(item, shelf):
        if mode == 'refresh':
            return meta['manual'].get(item['id'], 1)
        if item['id'] in meta['manual'] and not meta['manual'][item['id']]:
            return False
        found = meta[shelf].get(str(meta['match'].get(item['id'])))
        return not found or (has_omdb and 'omdb' not in found and found.get('imdb_id')) \
            or (shelf == 'shows' and not {str(n) for n in item['seasons']} <= set(found.get('eps', {}))) \
            or (shelf == 'shows' and scores_due(found, item['seasons'], has_omdb))

    def one(item):
        r, shelf = item
        if fatal or stop():
            return
        try:
            mid = meta['manual'].get(r['id']) or (meta['match'].get(r['id']) if mode != 'refresh' else None)
            if not mid:
                mid = find_match(r) if shelf == 'movies' else find_show(r)
            film = old = meta[shelf].get(str(mid), {}) if mid else {}
            complete = shelf == 'movies' or ({str(n) for n in r['seasons']} <= set(old.get('eps', {})) and not scores_due(old, r['seasons'], False))
            if mid and (mode == 'refresh' or not old or not complete):
                light = r.get('review', False)
                new = movie_details(mid, light) if shelf == 'movies' else show_details(mid, r['seasons'], light)
                if shelf == 'shows':
                    new['eps'] = old.get('eps', {}) | new['eps']
                # keep earlier scores until new ones arrive, so a failed lookup never loses them
                film = {k: old[k] for k in ('imdb', 'rt', 'metascore', 'omdb', 'ep_imdb') if k in old} | new
            if film and has_omdb and not paused and (mode == 'refresh' or 'omdb' not in film):
                try:
                    scores = omdb_scores(film.get('imdb_id'))
                    if scores is not None:
                        film = film | scores | {'omdb': True}
                except KeyProblem as e:  # posters and plots do not need OMDb, so carry on without it
                    paused.append(str(e))
            if film and shelf == 'shows' and has_omdb and film.get('imdb_id'):
                have = {} if mode == 'refresh' else dict(film.get('ep_imdb', {}))
                try:
                    for n in r['seasons']:
                        if str(n) not in have and not paused and not stop():
                            have[str(n)] = season_scores(film['imdb_id'], n)
                except KeyProblem as e:
                    paused.append(str(e))
                except (OSError, ValueError, KeyError) as e:   # the show itself is fine; the next look-up tries its seasons again
                    print('episode scores failed for', r.get('name'), e)
                film = film | {'ep_imdb': film.get('ep_imdb', {}) | have}
            return r['id'], shelf, mid, film
        except KeyProblem as e:
            fatal.append(e)
        except (OSError, ValueError, KeyError) as e:
            failed.append(r['id'])
            print('details failed for', r.get('name') or r['title'], e)

    def keep():
        with LOCK:
            disk = load_meta()  # a match you set yourself while this was running wins
            for key, mid in disk['manual'].items():
                meta['manual'][key] = meta['match'][key] = mid
                for shelf in ('movies', 'shows'):
                    if str(mid) in disk[shelf]:
                        meta[shelf].setdefault(str(mid), disk[shelf][str(mid)])
            save('metadata.json', meta)

    todo = [(r, 'movies') for r in rows if wanted(r, 'movies')] + [(g, 'shows') for g in shows if wanted(g, 'shows')]
    done = 0
    try:
        with ThreadPoolExecutor(4) as pool:
            for i, got in enumerate(pool.map(one, todo)):
                progress(i, len(todo), todo[i][0].get('name') or todo[i][0]['title'])
                if got:
                    key, shelf, mid, film = got
                    done += 1
                    meta['match'][key] = mid
                    if film:
                        meta[shelf][str(mid)] = film
                if i % 25 == 24:
                    keep()
    finally:
        keep()
    if fatal:
        raise fatal[0]
    progress(len(todo), len(todo), '')
    return done, len(failed), paused[0] if paused else ''


# ---------- what is missing ----------
# TMDB says which films belong to a series and which episodes a show has. That is kept in gaps.json; what you own is
# compared with it each time, so a scan updates the page without asking TMDB again.

GAPS = 'gaps.json'
# Albums on the Missing page: worlds that reach over several series. One shows up once you have two of its films, or a folder with its name.
SAGAS = {'Marvel': dict(folders=['marvel'], keyword=180547, series={   # TMDB collection -> a folder name to suggest
    131292: 'Iron Man', 131296: 'Thor', 131295: 'Captain America', 86311: 'Avengers', 284433: 'Guardians of the Galaxy', 422834: 'Ant-Man',
    618529: 'Doctor Strange', 529892: 'Black Panther', 623911: 'Captain Marvel',
    531241: 'Spider-Man (Tom Holland)', 556: 'Spider-Man (Tobey Maguire)', 125574: 'Spider-Man (Andrew Garfield)', 573436: 'Spider-Man (Spider-Verse)',
    558216: 'Venom', 448150: 'Deadpool', 748: 'X-Men', 453993: 'Wolverine', 9744: 'Fantastic Four', 735: 'Blade', 90306: 'Ghost Rider'}),
    'DC': dict(folders=['dc', 'dc comics', 'dc universe', 'dceu'], keyword='229266|312528', series={
        263: 'Batman (Christian Bale)', 948485: 'Batman (Robert Pattinson)', 120794: 'Batman (1989 to 1997)', 209131: 'Man of Steel', 1540907: 'Superman (David Corenswet)', 8537: 'Superman (Christopher Reeve)',
        468552: 'Wonder Woman', 573693: 'Aquaman', 724848: 'Shazam', 531242: 'Suicide Squad', 987044: 'Joker'},
        films=[[314, 'Catwoman', '2004-07-22'], [561, 'Constantine', '2005-02-08'], [13183, 'Watchmen', '2009-03-04'], [44912, 'Green Lantern', '2011-06-14']]),   # films TMDB does not tie to the world
    'Star Wars': dict(folders=['star wars'], series={10: 'Star Wars'}, films=[[330459, 'Rogue One: A Star Wars Story', '2016-12-14'], [348350, 'Solo: A Star Wars Story', '2018-05-15']]),
    'Middle-earth': dict(folders=['middle-earth', 'middle earth', 'tolkien'], series={119: 'The Lord of the Rings', 121938: 'The Hobbit'}),
    'Wizarding World': dict(folders=['wizarding world'], series={1241: 'Harry Potter', 435259: 'Fantastic Beasts'}),
    'The Conjuring': dict(folders=['the conjuring universe', 'conjuring universe'], series={313086: 'The Conjuring', 402074: 'Annabelle', 968052: 'The Nun'}),
    'MonsterVerse': dict(folders=['monsterverse'], keyword=380322, series={1539140: 'Godzilla x Kong'}),
    'Alien & Predator': dict(folders=['alien & predator', 'alien and predator'], series={8091: 'Alien', 135416: 'Alien prequels', 399: 'Predator', 115762: 'Alien vs. Predator'}),
    'Star Trek': dict(folders=['star trek'], series={151: 'Star Trek (original crew)', 115570: 'Star Trek (The Next Generation)', 115575: 'Star Trek (2009 onwards)'}),
    'Planet of the Apes': dict(folders=['planet of the apes'], series={1709: 'Planet of the Apes (1968 to 1973)', 173710: 'Planet of the Apes (2011 onwards)'})}


def look_up_gaps(progress=lambda *a: None, stop=lambda: False):
    """Ask TMDB about the series your films belong to, the sagas above, and the shows in your Library."""
    with LOCK:
        films, _, groups = library()
        old = read(GAPS, {})
    of_film = {k: v for k, v in old.get('of_film', {}).items()}   # one film of a series -> the series' number, which never changes
    out = dict(of_film=of_film, series=dict(old.get('series', {})), shows=dict(old.get('shows', {})), singles=dict(old.get('singles', {})))
    fatal, failed = [], []
    first = {}
    for m in films:
        if m.get('collection') and m.get('tmdb_id'):
            first.setdefault(m['collection'], str(m['tmdb_id']))
    jobs = [('film', name, mid) for name, mid in first.items()]
    jobs += [('series', name, cid) for saga in SAGAS.values() for cid, name in saga['series'].items()]
    jobs += [('singles', name, saga['keyword']) for name, saga in SAGAS.items() if saga.get('keyword')]
    jobs += [('show', g['name'], g['tmdb_id']) for g in groups if g['tv'] and g.get('tmdb_id') and not g['review'] and g['kind'] == 'show']

    def series(cid):
        c = tmdb_get(f'collection/{cid}')
        out['series'][str(cid)] = dict(name=c.get('name', ''), parts=[[p['id'], p.get('title') or '', p.get('release_date') or ''] for p in c.get('parts', [])])

    def one(job):
        what, name, number = job
        if fatal or stop():
            return name
        try:
            if what == 'film':
                if number not in of_film:
                    of_film[number] = ((tmdb_get(f'movie/{number}').get('belongs_to_collection') or {}).get('id')) or 0
                if of_film[number]:
                    series(of_film[number])
            elif what == 'series':
                series(number)
            elif what == 'singles':   # films of the saga that belong to no series; shorts and making-ofs are left out
                got, page, pages = [], 1, 1
                while page <= pages and page <= 10:
                    d = tmdb_get('discover/movie', with_keywords=number, without_genres=99, sort_by='primary_release_date.asc', page=page, **{'with_runtime.gte': 70})
                    got += [[p['id'], p.get('title') or '', p.get('release_date') or ''] for p in d.get('results', [])]
                    page, pages = page + 1, d.get('total_pages', 1)
                out['singles'][name] = got
            else:
                t = tmdb_get(f'tv/{number}')
                ep = lambda e: e and [e.get('season_number'), e.get('episode_number'), e.get('air_date') or '', e.get('name') or '']
                out['shows'][str(number)] = dict(state=t.get('status') or '', last=ep(t.get('last_episode_to_air')), next=ep(t.get('next_episode_to_air')),
                                                 seasons={str(s['season_number']): [s.get('episode_count') or 0, s.get('air_date') or ''] for s in t.get('seasons', []) if s.get('season_number')})
        except KeyProblem as e:
            fatal.append(e)
        except (OSError, ValueError, KeyError) as e:
            failed.append(name)
            print('missing films: look-up failed for', name, e)
        return name

    with ThreadPoolExecutor(4) as pool:
        for i, name in enumerate(pool.map(one, jobs)):
            progress(i, len(jobs), name)
    if fatal:
        raise fatal[0]
    out['checked'] = now()
    with LOCK:
        save(GAPS, out)
    return len(jobs), len(failed)


def season_gaps(have, files, known):
    """What is missing of one show: [(season, [episodes] or None for the whole season, how many)], or None when its files are numbered another way."""
    last, out = known.get('last') or [0, 0, '', ''], []
    for n, (count, aired) in sorted(known['seasons'].items(), key=lambda x: int(x[0])):
        n = int(n)
        total = 0 if n > last[0] else last[1] if n == last[0] else count
        mine = have.get(n, set())
        if mine and max(mine) > max(count, total):
            return None
        absent = [e for e in range(1, total + 1) if e not in mine
                  and not any(re.search(rf'(?i)[-&+e]\s*0*{e}(?!\d)', re.sub(r'(?i)^.*?s\d+', '', f)) for x, f in files.get(n, {}).items() if 0 < e - x < 4)]   # a file can hold two or three episodes
        if absent:
            out.append((n, absent if mine else None, len(absent)))
    return None if set(have) - {int(n) for n in known['seasons']} else out


def gaps(films=None, videos=None, groups=None):
    """Films missing from series you have started, and episodes missing from the shows in your Library."""
    known = read(GAPS, {})
    if not known.get('checked'):
        return dict(checked='', series=[], shows=[])
    if films is None:
        films, videos, groups = library()
    today, own = datetime.date.today().isoformat(), {}
    for m in films:
        if m.get('tmdb_id') and (m['tmdb_id'] not in own or not m['review']):
            own[m['tmdb_id']] = m
    parents = lambda m: [p for p in m['folder'].split('/') if p not in ('', '.')]
    roots = {}   # saga -> the folder in your Library that is called like it
    for name, saga in SAGAS.items():
        for m in films:
            path = parents(m)
            at = next((i for i, p in enumerate(path) if p.lower().strip() in saga['folders']), None)
            if at is not None and not m['review']:
                roots[name] = path[:at + 1]
                break
    out, done = [], set()

    def series_home(path, m):   # the folder of the series, without the film's own folder, which carries its year
        return path[:-1] if path and m.get('year') and m['year'] in path[-1] else path

    def add(cid, title, parts, saga='', suggest=''):
        mine = [own[p[0]] for p in parts if p[0] in own]
        lost = [p for p in parts if p[0] not in own and p[1]]
        gone, soon = [p for p in lost if p[2] and p[2] <= today], [p for p in lost if not p[2] or p[2] > today]
        waiting = any(m['review'] for m in mine) and any(not m['review'] for m in mine)   # part of the series still lies in Review
        if not (gone or soon or waiting) or not (mine or saga):
            return
        kept, place, new = [m for m in mine if not m['review']], '', False
        if saga and roots.get(saga):
            deep = len(roots[saga])
            inside = [home for m in kept if parents(m)[:deep] == roots[saga] for home in [series_home(parents(m), m)] if len(home) > deep]   # whatever you called it, and however deep it lies
            place, new = '/'.join(inside[0] if inside else roots[saga] + [suggest]), not inside
        elif saga and not kept:   # no folder for this album yet, and nothing of the series in the Library: suggest both
            place, new = f'{saga}/{suggest}' if suggest != saga else saga, True
        elif len(kept) > 1:
            up = {'/'.join(parents(m)[:-1]) for m in kept}
            here = up.pop() if len(up) == 1 else ''
            same = {m['folder'] for m in kept}
            here = same.pop() if len(same) == 1 else here   # all films of the series lie in one folder
            place = here if here and set(norm(here.split('/')[-1]).split()) & (set(norm(title).split()) - {'the', 'collection', 'and', 'of'}) else ''
        slim = lambda l: [dict(id=p[0], title=p[1], date=p[2]) for p in sorted(l, key=lambda p: p[2] or '9999')]
        out.append(dict(key=str(cid), name=re.sub(r' Collection$', '', title), saga=saga, have=[m['id'] for m in sorted(mine, key=lambda m: m.get('released') or m['year'])],
                        missing=slim(gone), soon=slim(soon), place=place, new=new, suggest=suggest))

    for name, saga in SAGAS.items():
        ids = {p[0] for c in saga['series'] for p in known['series'].get(str(c), {}).get('parts', [])}
        singles = [p for p in known['singles'].get(name, []) + saga.get('films', []) if p[0] not in ids]
        done |= {str(c) for c in saga['series']}
        wanted = name in roots or sum(i in own for i in ids | {p[0] for p in singles}) > 1
        for cid, suggest in saga['series'].items():
            c = known['series'].get(str(cid))
            if c:
                add(cid, c['name'], c['parts'], name if wanted else '', suggest)
        if wanted and singles:
            add('singles-' + name, f'Other {name} films', singles, name, f'Other {name} films')
    for cid, c in known['series'].items():
        if cid not in done:
            add(cid, c['name'], c['parts'])
    shows, odd = [], 0
    for g in groups:
        k = known['shows'].get(str(g.get('tmdb_id')))
        if not k or g['review'] or g['kind'] != 'show':
            continue
        have, files = {}, {}
        for v in videos:
            if v['gid'] == g['id'] and v['ep'] and not v['extra']:
                have.setdefault(v['season'], set()).add(v['ep'])
                files.setdefault(v['season'], {})[v['ep']] = v['file']
        lost = season_gaps(have, files, k)
        if lost is None:
            odd += 1
            lost = []
        nxt = k['next'] if k.get('next') and (k['next'][2] or '9999') >= today else None
        if lost or nxt:
            fresh = bool(k.get('last') and k['last'][2] >= (datetime.date.today() - datetime.timedelta(60)).isoformat() and any(n == k['last'][0] for n, *_ in lost))
            shows.append(dict(id=g['id'], missing=[dict(season=n, eps=e, count=c) for n, e, c in lost], next=nxt, fresh=fresh, last=k.get('last')))
    order = list(SAGAS)
    out.sort(key=lambda s: (order.index(s['saga']) if s['saga'] else len(order), -len(s['have']) if not s['saga'] else 0, not s['have'], s['name']))
    return dict(checked=known['checked'], series=out, shows=sorted(shows, key=lambda s: (not s['fresh'], not s['missing'])), odd=odd)


# ---------- suggestions ----------
# TMDB says which titles go with the ones you own. Kept in suggestions.json; what you own, rate and love decides the order each time.

IDEAS = 'suggestions.json'
GENRES = {28: 'Action', 12: 'Adventure', 16: 'Animated', 35: 'Comedy', 80: 'Crime', 18: 'Drama', 14: 'Fantasy', 27: 'Horror', 9648: 'Mystery', 10749: 'Romance', 878: 'Science Fiction', 53: 'Thriller'}
STUDIOS = {3: 'Pixar', 6125: 'Disney Animation', 521: 'DreamWorks', 10342: 'Studio Ghibli', 6704: 'Illumination', 2251: 'Sony Animation', 11537: 'Laika', 297: 'Aardman', 41077: 'A24', 3172: 'Blumhouse'}   # studios with a style of their own; one shows up once you have two of its films


def look_up_ideas(progress=lambda *a: None, stop=lambda: False):
    """Ask TMDB what goes with the films and shows in your Library: similar titles, new ones of the same kind, and more from the same studios and directors."""
    with LOCK:
        films, _, groups = library()
        old = read(IDEAS, {})
    today = datetime.date.today()
    fresh = (today - datetime.timedelta(30)).isoformat()
    titles, seeds, lists = dict(old.get('titles', {})), {}, {}
    mine = {('movie', str(m['tmdb_id'])): m['tmdb_title'] for m in films if m.get('tmdb_id') and not m['review']}
    mine |= {('tv', str(g['tmdb_id'])): g['name'] for g in groups if g['tv'] and g.get('tmdb_id') and not g['review'] and g['kind'] == 'show'}
    fatal, failed, count = [], [], [0, 0]

    def keep(kind, results):
        ids = []
        for p in results:
            date = p.get('release_date') or p.get('first_air_date') or ''
            if not date or not (p.get('title') or p.get('name')):
                continue
            key = f"{kind}{p['id']}"
            titles[key] = dict(title=p.get('title') or p.get('name'), date=date, vote=round(p.get('vote_average') or 0, 1), votes=p.get('vote_count') or 0, genres=p.get('genre_ids') or [],
                               poster=p.get('poster_path') or '', plot=(p.get('overview') or '')[:260])
            ids.append(key)
        return ids

    def seed(job):
        (kind, number), _ = job
        have = old.get('seeds', {}).get(kind + number)
        if have and have['at'] >= fresh:
            return have
        d = tmdb_get(f'{kind}/{number}', append_to_response='recommendations,credits' if kind == 'movie' else 'recommendations')
        return dict(at=today.isoformat(), genres=[g['id'] for g in d.get('genres', [])], studios=[c['id'] for c in d.get('production_companies', []) if c['id'] in STUDIOS],
                    directors=[[c['id'], c['name']] for c in d.get('credits', {}).get('crew', []) if c.get('job') == 'Director'], recs=keep(kind, d.get('recommendations', {}).get('results', [])))

    def discover(job):
        key, params = job
        if key.startswith('director-'):
            made = {p['id']: p for p in tmdb_get(f'person/{params}/movie_credits').get('crew', []) if p.get('job') == 'Director'}
            return keep('movie', sorted(made.values(), key=lambda p: -(p.get('vote_count') or 0))[:40])
        return keep('movie', tmdb_get('discover/movie', **params).get('results', []))

    def all_of(ask, jobs, name, put):
        count[1] += len(jobs)

        def one(job):
            if fatal or stop():
                return
            try:
                put(job, ask(job))
            except KeyProblem as e:
                fatal.append(e)
            except (OSError, ValueError, KeyError) as e:
                failed.append(name(job))
                print('suggestions: look-up failed for', name(job), e)
            count[0] += 1
            progress(count[0], count[1], name(job))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, jobs))
        if fatal:
            raise fatal[0]

    all_of(seed, list(mine.items()), lambda j: j[1], lambda j, r: seeds.__setitem__(''.join(j[0]), r))
    own = [s for k, s in seeds.items() if k.startswith('movie')]
    genres, studios = Counter(g for s in own for g in s['genres'] if g in GENRES), Counter(c for s in own for c in s['studios'])
    people = Counter(tuple(d) for s in own for d in s['directors'])
    # new: what people watch now; best: the highest rated of the last three years, which finds films such as Ne Zha 2
    jobs = [(f'{what}-{g}', {'with_genres': g, 'sort_by': by, 'primary_release_date.gte': (today - datetime.timedelta(days)).isoformat(), 'primary_release_date.lte': today.isoformat(), 'vote_count.gte': votes, 'vote_average.gte': 6.5})
            for g, n in genres.items() if n > 4 for what, by, days, votes in (('new', 'popularity.desc', 730, 150), ('best', 'vote_average.desc', 1095, 300))]
    jobs += [(f'studio-{c}', {'with_companies': c, 'sort_by': 'vote_count.desc', 'without_genres': 99, 'with_runtime.gte': 60}) for c, n in studios.items() if n > 1]
    jobs += [(f'director-{number}-{name}', number) for (number, name), n in people.most_common(12) if n > 2]
    all_of(discover, jobs, lambda j: 'new films' if j[0][:3] in ('new', 'bes') else STUDIOS[int(j[0][7:])] if j[0][:3] == 'stu' else j[0].split('-', 2)[2], lambda j, r: lists.__setitem__(j[0], r))
    if stop():
        seeds, lists = {**old.get('seeds', {}), **seeds}, {**old.get('lists', {}), **lists}
    used = {k for s in seeds.values() for k in s['recs']} | {k for l in lists.values() for k in l}
    with LOCK:
        save(IDEAS, dict(checked=now(), seeds=seeds, lists=lists, titles={k: v for k, v in titles.items() if k in used}))
    return count[1], len(failed)


def ideas(films, groups, marks):
    """Suggestions in groups, best first. Titles you own, on either side, are left out; what you rate high or watch again counts for more."""
    known = read(IDEAS, {})
    if not known.get('checked'):
        return dict(checked='', groups=[], titles={})
    T, today = known['titles'], datetime.date.today().isoformat()
    owned = {'movie' + str(m['tmdb_id']) for m in films if m.get('tmdb_id')} | {'tv' + str(g['tmdb_id']) for g in groups if g.get('tmdb_id')}
    names = {norm(m.get('tmdb_title') or m['title']) for m in films} | {norm(g['name']) for g in groups if g['kind'] == 'show'}
    mine = {}
    for kind, l in (('movie', films), ('tv', groups)):
        for m in l:
            if m.get('tmdb_id') and not m['review']:
                mark = marks.get(m['id'], {})
                weight = 1 + ((float(mark['rating']) - 60) / 40 if str(mark.get('rating', '')).replace('.', '', 1).isdigit() else 0) + (.5 if mark.get('fav') else 0)
                mine[kind + str(m['tmdb_id'])] = (max(weight, .1), m.get('tmdb_title') or m['name'])
    score, why = Counter(), {}
    for key, s in known['seeds'].items():
        if key in mine:
            for rank, k in enumerate(s['recs']):
                score[k] += mine[key][0] * (1 - rank / 30)
                why.setdefault(k, []).append(mine[key])

    def good(k, votes=80, vote=6.2):
        t = T.get(k)
        return t and k not in owned and t['date'] <= today and t['votes'] >= votes and t['vote'] >= vote and norm(t['title']) not in names
    ranked = sorted((k for k in score if good(k)), key=lambda k: -score[k] * T[k]['vote'])
    films_, out = [k for k in ranked if k.startswith('movie')], [('you', 'For you', '')]
    lists = {'you': films_[:36]}
    new = []
    for g in GENRES:   # one people watch now, one of the highest rated, and so on
        a, b = ([k for k in known['lists'].get(f'{what}-{g}', []) if good(k, 150)] for what in ('new', 'best'))
        new.append((g, list(dict.fromkeys(k for i in range(max(len(a), len(b))) for k in a[i:i + 1] + b[i:i + 1]))))
    recent = Counter(k for _, l in new for k in l)
    lists['new'] = sorted(recent, key=lambda k: -(score[k] + recent[k]) * T[k]['vote'])[:36]
    out.append(('new', 'New releases', ''))
    lists['tv'] = [k for k in ranked if k.startswith('tv')][:36]
    out.append(('tv', 'TV shows', ''))
    size = Counter(g for key, s in known['seeds'].items() if key in mine and key.startswith('movie') for g in s['genres'])
    for g, l in sorted(new, key=lambda x: -size[x[0]]):
        alike, late = [k for k in films_ if g in T[k]['genres']][:24], l[:12]
        mix = []
        while alike or late:   # two that go with yours, then one of the newest
            mix += alike[:2] + late[:1]
            alike, late = alike[2:], late[1:]
        if size[g] > 4:
            lists[f'genre-{g}'] = list(dict.fromkeys(mix))
            out.append((f'genre-{g}', GENRES[g], 'Genres'))
    have = Counter(x for key, s in known['seeds'].items() if key in mine for x in [f'studio-{c}' for c in s['studios']] + [f'director-{n}-{name}' for n, name in s['directors']])
    for key, l in sorted(known['lists'].items(), key=lambda x: (x[0][0] != 's', -have[x[0]])):
        what, _, rest = key.partition('-')
        if what in ('studio', 'director') and have[key] > 1:
            lists[key] = [k for k in l if good(k, 400)][:30]
            out.append((key, STUDIOS.get(int(rest), '') if what == 'studio' else rest.partition('-')[2], 'Studios' if what == 'studio' else 'Directors'))
    groups_ = [dict(key=k, name=n, part=p, items=lists[k]) for k, n, p in out if len(lists[k]) > 2]
    shown = {k for g in groups_ for k in g['items']}
    return dict(checked=known['checked'], groups=groups_,
                titles={k: dict(T[k], like=[n for _, n in sorted(why.get(k, []), key=lambda x: -x[0])[:2]]) for k in shown})


def channel_video(videos):
    """The YouTube link that speaks for a content folder: from the channel the folder is named after, else from the
    channel most of its videos come from. A folder that mixes channels has none."""
    links = [(norm(v.get('by', '')), youtube_id(v.get('url', ''))) for v in videos]
    links = [(by, vid) for by, vid in links if by and vid]
    if not links:
        return ''
    top, n = Counter(by for by, _ in links).most_common(1)[0]
    name = norm(videos[0]['group'])
    pick = name if any(by == name for by, _ in links) else top if n * 2 > len(links) else ''
    return next((vid for by, vid in links if by == pick), '')


def channels_due(videos=None):
    """Content folders whose channel picture was never asked for: gid -> a video of that channel."""
    if not load_keys().get('youtube'):
        return {}
    done, folders = load_meta()['channels'], {}
    for v in library()[1] if videos is None else videos:
        if v['kind'] == 'content' and v['gid'] not in done:
            folders.setdefault(v['gid'], []).append(v)
    found = {gid: channel_video(l) for gid, l in folders.items()}
    return {gid: vid for gid, vid in found.items() if vid}


def channel_pictures():
    """Name and picture of each channel. Two small requests for up to 50 folders; only video and channel ids are sent."""
    due, key, got = list(channels_due().items()), load_keys().get('youtube'), 0
    for i in range(0, len(due), 50):
        part = due[i:i + 50]
        rows = youtube_request(key, 'videos', part='snippet', id=','.join(sorted({vid for _, vid in part})), maxResults=50).get('items', [])
        of = {r['id']: r['snippet']['channelId'] for r in rows}
        ids = sorted(set(of.values()))
        infos = {r['id']: r['snippet'] for r in youtube_request(key, 'channels', part='snippet', id=','.join(ids), maxResults=50).get('items', [])} if ids else {}
        found = {}
        for gid, vid in part:
            info = infos.get(of.get(vid), {})
            sizes = info.get('thumbnails', {})
            url = next((sizes[k]['url'] for k in ('high', 'medium', 'default') if sizes.get(k, {}).get('url')), '')
            try:
                picture = fetch_art(url, f'c{gid}.jpg') if url else ''
            except OSError:
                continue   # try this one again next time
            found[gid] = dict(channel=of.get(vid, ''), name=info.get('title', ''), poster_file=picture)
            got += bool(picture)
        with LOCK:
            meta = load_meta()
            meta['channels'].update(found)
            save('metadata.json', meta)
    return got


def set_match(row_id, tmdb_id, group=None):
    """Set the film (or, for a group, the show) yourself. 0 means there is none."""
    shelf = 'shows' if group else 'movies'
    movie = None
    if tmdb_id:
        movie = show_details(tmdb_id, group['seasons']) if group else movie_details(tmdb_id)
        try:
            scores = omdb_scores(movie.get('imdb_id'))
        except (KeyProblem, OSError):   # the daily limit or a bad key must not lose the match; scores come with the next fetch
            scores = None
        if scores is not None:
            movie.update(scores, omdb=True)
    with LOCK:   # read it again here: a running fetch may have saved more in the meantime
        meta = load_meta()
        if movie:
            meta[shelf][str(tmdb_id)] = movie
        meta['manual'][row_id] = meta['match'][row_id] = tmdb_id
        save('metadata.json', meta)


# ---------- outputs ----------

def sharpness(w, h):
    return '2160P' if w > 2600 or h > 1500 else '1080P' if w > 1400 or h > 800 else '720P' if w > 1000 or h > 600 else '480P'


def library(inv=None):
    """Everything the dashboard shows: films, videos (episodes and content) and groups (shows and channels)."""
    with LOCK:
        inv = load_inventory() if inv is None else inv
        meta, media = load_meta(), read('media.json', {})
        registered = {s['id']: s for s in load_sources()}
        has_omdb = bool(load_keys().get('omdb'))
    films, videos, groups = [], [], {}
    for src_id, snap in inv.items():
        src = registered.get(src_id)
        for r in projected_rows(src, snap['rows'], media):
            info = media.get(r['id'], {})
            r = dict(r, source=src['label'] if src else r['source'],
                     review=is_review(src) if src else r['source'] == 'Review', runs=info.get('runs', 0))
            if (not r['quality'] or r['review']) and info.get('h') and info.get('w'):
                r['quality'] = sharpness(info['w'], info['h'])
            if info.get('thumb'):
                r['thumb_file'] = f"art/t{r['id']}.jpg"
            if r.get('kind', 'film') == 'film':
                mid = meta['match'].get(r['id'])
                how, why = match_state(r, meta, r['runs'])
                films.append(r | (meta['movies'].get(str(mid), {}) if mid else {})
                             | dict(kind='film', match=how, match_why=why))
                continue
            if r['kind'] == 'content':
                r['youtube'] = bool(youtube_id(info.get('url', '')))
                r |= {k: info[k] for k in ('by', 'date', 'url', 'about') if info.get(k)}
                if info.get('name'):
                    r['title'] = info['name']
            g = groups.setdefault(r['gid'], dict(id=r['gid'], kind=r['kind'], review=r['review'], name=r['group'], year=r['year'], src=src_id,
                                                 source=r['source'], section=r['section'], genre=r['genre'],
                                                 top=r['folder'].split('/')[0] if r['review'] else '',
                                                 count=0, extras=0, numbered=0, seasons=set(), GB=0, added=''))
            g['extras' if r['extra'] else 'count'] += 1
            g['GB'] = round(g['GB'] + r['GB'], 3)
            g['added'] = max(g['added'], r['added'])
            if r.get('thumb_file') and r['kind'] == 'show':
                g.setdefault('thumb_file', r['thumb_file'])
            if r['ep'] and not r['extra']:
                g['numbered'] += 1
                g['seasons'].add(r['season'])
            videos.append(r)
    for g in groups.values():
        # Content can hold a real series too (numbered episodes): look that one up like a show.
        g['tv'] = g['kind'] == 'show' or g['numbered'] > g['count'] * .6
        g['seasons'] = sorted(g['seasons'])
        if g['kind'] == 'content' and meta['channels'].get(g['id'], {}).get('poster_file'):
            g['channel_file'] = meta['channels'][g['id']]['poster_file']
        if not g['tv']:
            continue
        if g['numbered']:  # openings, webisodes and the like, kept apart from the episodes
            g['extras'] += g['count'] - g['numbered']
            g['count'] = g['numbered']
        found = meta['shows'].get(str(meta['match'].get(g['id'])), {})
        g |= {k: v for k, v in found.items() if k not in ('eps', 'ep_imdb')}
        g['ep_due'] = bool(found) and scores_due(found, g['seasons'], has_omdb)
        if g['id'] in meta['manual']:
            how = ('manual', 'You set this') if found else ('skip', 'You marked it as not a show')
        elif g['id'] not in meta['match']:
            how = 'new', 'Not looked up yet'
        elif not found:
            how = 'none', 'TMDB has no show with this name'
        elif similar(re.sub(r'\s+(US|UK)$', '', g['name']), found['tmdb_title']) < .75:
            how = 'close', 'Name differs'
        else:
            how = 'exact', ''
        g['match'], g['match_why'] = how
    for gid in channels_due(videos):
        groups[gid]['face_due'] = True
    for r in videos:
        g = groups[r['gid']]
        if g['tv'] and g['numbered'] and not r['ep']:
            r['extra'] = True
        if g['tv'] and r['ep'] and not r['extra'] and not (r['review'] and r['part']):
            show = meta['shows'].get(str(g.get('tmdb_id')), {})
            found = show.get('eps', {}).get(str(r['season']), {}).get(str(r['ep']))
            if found:
                r['title'], r['about'], r['date'] = found[0] or r['title'], found[1], found[2]
            score = show.get('ep_imdb', {}).get(str(r['season']), {}).get(str(r['ep']))
            if score:
                r['ep_imdb'] = score
            elif found and len(found) > 3 and found[3]:
                r['ep_tmdb'] = found[3]
        r['title'] = r['title'] or (f"Episode {r['ep']}" if r['ep'] else r['file'])
    films.sort(key=lambda r: (r['title'].lower(), r['year']))
    videos.sort(key=lambda r: (r['group'].lower(), r['extra'], r['season'], r['part'] if r['review'] else '', r['ep'], r['title'].lower()))
    return films, videos, sorted(groups.values(), key=lambda g: g['name'].lower())


def catalogue(inv=None):
    return library(inv)[0]


def own_name():
    """A private name for this PC, from _local/brand.json (ignored by Git). Without that file the app is HEC everywhere."""
    try:
        return json.loads((ROOT / '_local' / 'brand.json').read_text('utf-8-sig'))
    except (OSError, ValueError):
        return {}


def renamed(text):
    own = own_name()
    return text.replace(NAME, own['name']).replace('>HEC<', f">{own['short']}<") if own else text


def template():
    html, own = renamed((ROOT / 'index.html').read_text('utf8')), own_name()
    if own:
        html = re.sub('<!--brand-->.*?<!--/brand-->', lambda _: own['logo'], html, count=1, flags=re.S).replace('<head>', '<head>' + own.get('head', ''), 1)
    if INSTALLED:
        html = html.replace('start Browse.cmd again', 'open HEC again').replace('Close its black window', 'Close HEC with the cross at the top right').replace('Browse.cmd', 'HEC')
    return html


def page(data):
    return template().replace('/*DATA*/null', json.dumps(data, ensure_ascii=False).replace('<', r'\u003c'), 1)


def offline(html):
    """A page opened straight from disk cannot ask the app for its icon, so carry it inside."""
    icon = base64.b64encode((ROOT / 'icon.svg').read_bytes()).decode()
    return html.replace('href="icon.svg"', f'href="data:image/svg+xml;base64,{icon}"', 1)


def source_status(live=None, scanning=(), errors=None, connected=(), found=None):
    """The saved state of every source. `connected` comes from the last drive check, so this never touches a drive."""
    with LOCK:
        inv, sources = load_inventory(), load_sources()
    out = []
    for s in sources:
        drive = (live or {}).get(s['serial'])
        snap = inv.get(s['id'], {})
        rows = snap.get('rows', [])
        if s.get('kind', 'film') == 'film':
            titles = len({(r['title'].casefold().strip(), r.get('year', '')) for r in rows})
        else:
            titles = len({r['gid'] for r in rows if r.get('gid')})
        out.append(dict(id=s['id'], titles=titles, review=is_review(s), label=s['label'], path=s['path'], serial=s['serial'],
                        kind=s.get('kind', 'film'), name=s.get('name') or (drive['label'] if drive else ''),
                        sections=bool(s.get('sections')), letter=drive['letter'] if drive else '',
                        connected=s['id'] in connected, live=live is not None, found=(found or {}).get(s['id'], 0),
                        scanned=snap.get('scanned'), count=len(snap.get('rows', [])), seen=snap.get('seen'),
                        scanning=s['id'] in scanning, error=(errors or {}).get(s['id'], '')))
    return out


def export(inv=None, excel=True):
    """Write the copies of the catalogue: catalog.json, the offline page and Excel."""
    with LOCK:
        rows, videos, groups = library(inv)
        save('catalog.json', dict(movies=rows, videos=videos, groups=groups))
        data = dict(server=False, generated=now(), movies=rows, videos=videos, groups=groups,
                    sources=source_status(), lists=read('lists.json', {'films': {}, 'wishes': []}))
    (P / 'Browse.html').write_text(offline(page(data)), encoding='utf8')
    return export_excel(rows, videos, groups) if excel else ''


def export_excel(rows=None, videos=(), groups=()):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    if rows is None:
        rows, videos, groups = library()
    rows, videos, shows = [dict(r) for r in rows], [dict(v) for v in videos], {g['id']: g for g in groups}
    with LOCK:
        state = read('lists.json', {})
    w = Workbook(write_only=True)
    fields = ('title year section genre source quality GB status rating notes added subs tmdb imdb rt metascore genres minutes runs '
              'director cast collection series_rating plot folder file').split()
    widths = dict(title=44, folder=56, file=65, plot=70, about=70, url=46, channel=24, show=30, cast=48, notes=40, director=28, genres=30, collection=30, GB=12)

    def sheet(name, cols, values):
        ws = w.create_sheet(name)
        ws.freeze_panes = 'B2'
        ws.sheet_view.showGridLines = False
        ws.row_dimensions[1].height = 28
        for i, c in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(i)].width = widths.get(c, 15)
        ws.auto_filter.ref = f'A1:{get_column_letter(len(cols))}{len(values) + 1}'

        def style(**look):
            c = WriteOnlyCell(ws)
            for k, v in look.items():
                setattr(c, k, v)
            return c._style

        def cell(value, look):
            c = WriteOnlyCell(ws, value)
            c._style = look
            if c.data_type == 'f':  # a file name that starts with "=" is text, not a formula
                c.data_type = 's'
            return c

        head = style(font=Font(bold=True, color='FFFFFF'), fill=PatternFill('solid', fgColor='14181D'))
        stripes = [[style(fill=PatternFill('solid', fgColor=colour), alignment=Alignment(vertical='center'),
                          number_format='0.000' if c == 'GB' else 'General') for c in cols] for colour in ('F4F1EA', 'FFFFFF')]
        ws.append([cell(c.upper(), head) for c in cols])
        for n, v in enumerate(values):
            ws.append([cell('Yes' if x is True else '' if x is False else ILLEGAL_CHARACTERS_RE.sub('', x) if isinstance(x, str)
                            else x, look) for x, look in zip(v, stripes[n % 2])])

    everything = rows + videos
    tally = Counter((r['source'], r['section']) for r in everything)
    sheet('Overview', ['source', 'section', 'files', 'GB'],
          [[a, b, n, round(sum(r['GB'] for r in everything if (r['source'], r['section']) == (a, b)), 3)]
           for (a, b), n in sorted(tally.items())]
          + [['Total', '', len(everything), round(sum(r['GB'] for r in everything), 3)]])
    for r in everything:
        r.update(state.get('films', {}).get(r['id'], {}), added=r['added'][:10])
    mine = lambda key: state.get('films', {}).get(key, {}).get('rating', '')   # noqa: E731
    for r in rows:
        r['series_rating'] = mine('series~' + r['collection']) if r.get('collection') else ''
    said = {'keep': 'To Library', 'skip': 'Skip'}   # how a Review mark reads in Excel
    for r in everything:
        r['decision'] = said.get(r.get('decision'), '')
    for name, test in [('Library', lambda r: not r['review']), ('Watchlist', lambda r: r.get('status') == 'Watchlist'),
                       ('Watched', lambda r: r.get('status') == 'Watched'), ('Review', lambda r: r['review'])]:
        cols = ['decision'] + fields if name == 'Review' else fields
        sheet(name, cols, [[r.get(c, '') for c in cols] for r in rows if test(r)])
    for v in videos:
        v.update(show=shows[v['gid']].get('tmdb_title') or v['group'], channel=v['group'], episode=v['ep'] or '', episode_imdb=v.get('ep_imdb', ''),
                 imdb=shows[v['gid']].get('imdb', ''))
        v['show_rating'], v['season_rating'] = mine(v['gid']), mine(f"{v['gid']}~s{v['season']}") if v['ep'] else ''
        v['season'] = v['season'] if v['ep'] else ''
        v['decision'] = said.get(state.get('films', {}).get(v['gid'], {}).get('decision'), '')
        v['added'] = v['added'][:10]
    tv = 'show season episode title section genre extra status rating season_rating show_rating notes quality GB runs date added subs episode_imdb imdb about folder file'.split()
    sheet('TV Shows', tv, [[v.get(c, '') for c in tv] for v in videos if v['kind'] == 'show' and not v['review']])
    cols = ['decision'] + tv
    sheet('Review TV', cols, [[v.get(c, '') for c in cols] for v in videos if v['kind'] == 'show' and v['review']])
    cols = 'channel part title date by status rating notes quality GB runs url source section added about folder file'.split()
    sheet('Content', cols, [[v.get(c, '') for c in cols] for v in videos if v['kind'] == 'content'])
    sheet('Wishlist', ['title', 'matches'],
          [[t, ', '.join(sorted({r['source'] for r in rows if r['title'].lower() == t.lower()})) or 'Missing']
           for t in state.get('wishes', [])])
    tmp = P / 'Movies.tmp.xlsx'
    try:
        with EXCEL:
            w.save(tmp)
            tmp.replace(P / 'Movies.xlsx')
    except PermissionError:
        tmp.unlink(missing_ok=True)
        return 'Movies.xlsx is open in Excel. Close it, then use Update Excel.'
    return ''


# ---------- the app ----------

KEPT = [
    ('art', 'Posters, thumbnails, channel pictures'),
    ('metadata.json', 'Film and show details, and matches'),
    ('media.json', 'Length, size and link of each video'),
    ('inventory.json', 'File names from the last scan'),
    ('lists.json', 'Your ratings, marks and notes'),
    ('comments.sqlite', 'YouTube comments and replies'),
    ('sources.json', 'Your folders'),
    ('keys.json', 'Your API keys'),
    ('gaps.json', 'Films in each series, and episodes of each show'),
    ('suggestions.json', 'Titles that go with yours'),
    ('archive', 'Older versions of your lists and scans'),
    ('catalog.json', 'Titles and details, no videos'),
    ('Browse.html', 'Page that opens without the app'),
    ('Movies.xlsx', 'Excel copy'),
]


def storage():
    out, known = [], {name for name, _ in KEPT}
    others = sorted(f.name for f in P.iterdir() if f.name not in known and not f.name.endswith('.tmp')) if P.exists() else []
    for name, what in KEPT + [(n, 'Older backup') for n in others]:
        f = P / name
        if not f.exists():
            out.append(dict(name=name, what=what, size=0, files=0, changed=''))
            continue
        files = [x for x in f.rglob('*') if x.is_file()] if f.is_dir() else [f]
        changed = max((x.stat().st_mtime for x in files), default=f.stat().st_mtime)
        out.append(dict(name=name + ('/' if f.is_dir() else ''), what=what, size=sum(x.stat().st_size for x in files),
                        files=len(files) if f.is_dir() else 0,
                        changed=datetime.datetime.fromtimestamp(changed).isoformat(timespec='seconds')))
    return dict(folder=str(P.resolve()), items=out)


def record_scan(inv, src, rows, seen):
    key, stamp = src['id'], now()
    old = inv.get(key, {})
    missing = {r['id']: r for r in old.get('missing', [])}
    current = {r['id'] for r in rows}
    if old:   # a copied file keeps the date it was made, so what counts as added is the scan that first saw it
        known = missing | {r['id']: r for r in old['rows']}
        for r in rows:
            seen_at = known[r['id']].get('seen_at') if r['id'] in known else stamp
            if seen_at:
                r['seen_at'] = r['added'] = seen_at
    if old and old['rows'] != rows:
        archive('source.json', dict(source=src, snapshot=old))
    for row in old.get('rows', []):
        if row['id'] not in current:
            missing[row['id']] = dict(row, missing_since=stamp, review=is_review(src))
    inv[key] = dict(scanned=stamp, rows=rows, seen=seen,
                    missing=[r for k, r in missing.items() if k not in current])
    save('inventory.json', inv)


def missing_files():
    inv = load_inventory()
    sources = {s['id']: s for s in load_sources()}
    notes = read('lists.json', {}).get('films', {})
    main = {}
    for key, snap in inv.items():
        if key not in sources or is_review(sources[key]):
            continue
        for r in snap['rows']:
            if r.get('kind', 'film') == 'film' and r.get('bytes'):
                main.setdefault(r['bytes'], []).append(r)
    result = []
    for key, snap in inv.items():
        for r in snap.get('missing', []):
            candidates = []
            if r['review'] and r.get('kind', 'film') == 'film':
                for m in main.get(r.get('bytes'), []):
                    if m['file'].casefold() == r['file'].casefold() or (
                            r['year'] and r['year'] == m['year'] and norm(m['title']) == norm(r['title'])):
                        candidates.append(m['id'])
            result.append(dict(id=r['id'], title=r['title'], file=r['file'], folder=r['folder'],
                               source=r['source'], review=r['review'], since=r['missing_since'],
                               saved=notes.get(r['id'], {}), candidates=candidates))
    return sorted(result, key=lambda x: x['since'], reverse=True)


class App:
    def __init__(self):
        ratings_to_100()
        import_old_comments()
        self.cjob = dict(running=False)
        self.stop_comments = threading.Event()
        self.version = 1
        self.live = {}
        self.connected = set()
        self.scanning = set()
        self.found = {}
        self.errors = {}
        self.excel = ''
        self.stopping = False
        self.update, self.ready = {}, None   # an update that is running, and what it hands over at the end
        self.stop_scan = self.stop_reading = self.stop_details = False
        self.kept = {}   # when a scan last carried marks over to renamed or replaced files
        self.checked = threading.Event()
        self.publishing, self.stale = threading.Lock(), False
        self.reading = threading.Lock()
        self.media = dict(running=False, done=0, total=0, current='')
        self.job = dict(running=False, done=0, total=0, current='', message='')
        self.moving = dict(running=False, done=0, total=0, GB=0, moved=0, current='', message='')
        self.stop_move = False

    def bump(self):
        self.version += 1

    def add_siblings(self, live):
        """Once per film folder from before TV and content were supported: add the folders beside it, such as TV Shows."""
        with LOCK:
            sources, added = load_sources(), []
            for s in sources:
                if 'kind' in s or is_review(s) or not source_root(s, live):
                    continue
                s['kind'] = 'film'
                parent = Path(s['path']).parent
                if guess_kind(Path(s['path']).name) == 'film' and parent != Path('.'):
                    added += folders_by_kind(s['serial'], parent.as_posix(), live, sources + added)
            save_sources(sources + added)
        return [s['id'] for s in added]

    def check(self):
        """See which drives and folders are there. This never lists or opens files."""
        live = drives()
        with LOCK:
            sources = load_sources()
        self.live, self.connected = live, {s['id'] for s in sources if source_root(s, live)}
        if any(not s.get('name') and live.get(s['serial'], {}).get('label') for s in sources):
            with LOCK:  # remember the drive's name, so it can be shown while it is unplugged
                stored = load_sources()
                for s in stored:
                    s['name'] = s.get('name') or live.get(s['serial'], {}).get('label', '')
                save_sources(stored)
        self.checked.set()

    def poll(self, ids):
        """Scan the given sources now, if their drives are there."""
        self.check()
        if any('kind' not in s and not is_review(s) and s['id'] in self.connected for s in load_sources()):
            ids = [*ids, *self.add_siblings(self.live)]
            self.check()
        self.scan([s for s in load_sources() if s['id'] in ids and s['id'] in self.connected])

    def background(self, work, *args):
        """Run a job the user asked for, then refresh the saved copies."""
        def run():
            try:
                work(*args)
            except Exception as e:  # report, never kill the server
                print(e)
            self.publish()
        threading.Thread(target=run, daemon=True).start()

    def publish(self):
        """Rewrite the offline page, catalog.json and Excel. The dashboard itself does not wait for these."""
        self.stale = True
        while self.stale and self.publishing.acquire(blocking=False):
            try:
                self.stale = False
                self.excel = export()
            except Exception as e:
                print('saving copies:', e)
            finally:
                self.publishing.release()

    def read_files(self):
        """Open new video files for their length, details and thumbnail. Only runs when asked."""
        if not have_ffmpeg():
            raise ValueError('ffmpeg was not found on this PC.')
        if not self.reading.acquire(blocking=False):
            raise ValueError('Video files are already being read.')
        self.stop_reading = False
        with LOCK:
            inv, connected = load_inventory(), set(self.connected)
        self.media = dict(running=True, done=0, total=0, current='')

        def progress(done, total, row):
            kind = row.get('kind', 'film')
            if self.media.get('kind') == 'content' and kind != 'content':
                self.bump()  # thumbnails are in: show them without waiting for the rest
            self.media.update(running=True, done=done, total=total, kind=kind, current=row['title'])

        def work():
            try:
                read_media(inv, connected, progress, lambda: self.stopping or self.stop_reading)
            except Exception as e:  # report, never kill the server
                print('reading files:', e)
            finally:
                self.media = dict(running=False, done=0, total=0, current='')
                self.reading.release()
                self.bump()

        self.background(work)

    def scan(self, targets):
        if not self.scanning:
            self.stop_scan = False
        films, videos, _ = library()
        before = {r['id']: r for r in films + videos}
        for s in targets:
            self.errors.pop(s['id'], None)
            self.found[s['id']] = 0
            self.scanning.add(s['id'])
        for s in targets:
            try:
                seen = {}
                rows = scan(s, self.live, seen, lambda n: self.found.update({s['id']: n}),
                            lambda: self.stop_scan or self.stopping)
                with LOCK:
                    inv = load_inventory()
                    if not any(x['id'] == s['id'] and x.get('kind', 'film') == s.get('kind', 'film') and
                               x.get('sections') == s.get('sections') and is_review(x) == is_review(s)
                               for x in load_sources()):
                        raise ValueError('Folder settings changed during scan. Scan again.')
                    record_scan(inv, s, rows, seen)
                self.connected.add(s['id'])
            except (OSError, ValueError) as e:
                self.errors[s['id']] = str(e)
                print(e)
            finally:
                self.scanning.discard(s['id'])
                self.bump()
        if targets:
            kept = carry_over(before)
            if kept:
                self.kept = dict(count=len(kept), at=now())
                self.bump()

    def state(self):
        with LOCK:
            films, videos, groups = library()
            return dict(server=True, api=9, os=OS, inverted=inverted_pointer(), release=APP_VERSION, installed=INSTALLED, started=STARTED, kept=self.kept, missing=missing_files(), generated=now(), version=self.version, movies=films, videos=videos, groups=groups,
                        media=self.media, ffmpeg=have_ffmpeg(), unread=unread(), checked=self.checked.is_set(),
                        sources=self.sources(), lists=read('lists.json', {'films': {}, 'wishes': []}),
                        keys=key_status(),
                        gaps=gaps(films, videos, groups), ideas=ideas(films, groups, read('lists.json', {}).get('films', {})), job=self.job, excel=self.excel)

    def sources(self):
        return source_status(self.live, self.scanning, self.errors, self.connected, self.found)

    def status(self):
        return dict(folder=str(P.resolve()), version=self.version, checked=self.checked.is_set(), job=self.job, media=self.media,
                    sources=self.sources(), excel=self.excel, moving=self.moving, cjob=self.cjob,
                    update=self.update, started=STARTED)

    def busy(self):
        return bool(self.scanning or self.job['running'] or self.media['running'] or self.moving['running'] or self.cjob.get('running'))

    def run_update(self, shutdown):
        """Download, check and install the newest version, then open it. `shutdown` ends the server."""
        if not INSTALLED:
            raise ValueError('This copy runs from its source folder. Get the new version with Git.')
        if self.update.get('running'):
            return
        if self.busy():
            raise ValueError('Something is still running, such as a scan or a move. Update when it is done.')
        self.stop_update = False
        self.update = dict(running=True, step='Looking for the new version', done=0, total=0)

        def work():
            folder = None
            try:
                place = program_place()
                rel = newest_release()
                if not rel['newer']:
                    raise ValueError('You already have the newest version.')
                self.update.update(step='Downloading', version=rel['version'], total=rel['size'])
                folder = tempfile.mkdtemp(prefix='hec-update-')
                file = download_release(rel, folder, lambda n: self.update.update(done=n), lambda: self.stop_update or self.stopping)
                self.update.update(step='Installing')
                self.ready = dict(file=str(file)) if OS == 'win' else dict(place=str(place), fresh=str(unpack_release(file, place, folder)))
                if self.busy():
                    raise ValueError('Something started in the meantime. Update when it is done.')
                self.update.update(step='Restarting')
                self.stopping = True
                time.sleep(1.5)   # let the page see this step
                shutdown()
            except (OSError, ValueError, subprocess.SubprocessError, StopIteration, tarfile.TarError) as e:
                self.ready = None
                self.update = dict(running=False, error=str(e) if isinstance(e, ValueError) else 'The update did not work. Nothing was changed. ' + str(e)[:160])
                if folder:
                    shutil.rmtree(folder, ignore_errors=True)
        threading.Thread(target=work, daemon=True).start()

    def run_comments(self, row_id, full=False):
        if self.cjob.get('running'):
            raise ValueError('Comments are already being fetched for another video. Stop it first.')
        video_of(row_id)
        self.stop_comments.clear()
        self.cjob = dict(running=True, id=row_id, full=full, new=0, edited=0, calls=0, threads=0, message='Starting…')

        def go():
            try:
                r = archive_comments(row_id, full, self.stop_comments.is_set, lambda **k: self.cjob.update(k))
                self.cjob.update(r, running=False, message=('Stopped; everything so far is kept. Get new comments goes on from here. ' if not r['finished'] else '') +
                                 f"{r['new']:,} new, {r['edited']:,} edited · {r['calls']:,} requests to YouTube")
            except Exception as e:
                self.cjob.update(running=False, error=True, message=str(e))
            self.publish()
        threading.Thread(target=go, daemon=True).start()
        return self.cjob

    def run_moves(self, ids):
        """Move the confirmed Review titles into the Library: copy, check, then the original is set aside in _Moved to Library."""
        if self.moving['running']:
            raise ValueError('A move is already running.')
        plan = plan_moves(ids)
        if not plan['ready']:
            raise ValueError(' '.join(plan['notes']) or 'Nothing to move.')
        todo = [x for x in plan['files'] if not Path(x['dst_path']).exists()]
        old_gid = {v['id']: v['gid'] for v in library()[1]}
        self.stop_move = False
        self.moving = dict(running=True, done=0, total=len(todo), GB=round(sum(x['GB'] for x in todo), 2), moved=0, current='', message='')

        def work():
            moved, failed, done_bytes = {}, [], [0]
            try:
                for x in todo:
                    if self.stop_move or self.stopping:
                        break
                    self.moving.update(current=x['title'])
                    a, b = Path(x['src_path']), Path(x['dst_path'])
                    try:
                        copy_checked(a, b, lambda: self.stop_move or self.stopping,
                                     lambda n: (done_bytes.__setitem__(0, done_bytes[0] + n), self.moving.update(moved=round(done_bytes[0] / 1e9, 2))))
                        for side in a.parent.glob(glob_escape(a.stem) + '*'):
                            if side.suffix.lower() in SIDECARS and side.is_file() and not (b.parent / side.name).exists():
                                copy_checked(side, b.parent / side.name)
                                park(side, x['src_root'])
                        moved[x['id']] = (x['home'], x['rel'])
                        park(a, x['src_root'])
                    except InterruptedError:
                        break
                    except OSError as e:
                        failed.append(f"{x['file']}: {e}")
                    self.moving.update(done=self.moving['done'] + 1)
                touched = {x['home'] for x in todo} | {s['id'] for s in load_sources() if is_review(s) and s['id'] in self.connected}
                self.check()
                self.scan([s for s in load_sources() if s['id'] in touched and s['id'] in self.connected])
                carry_lists(moved, old_gid)
                self.moving.update(running=False, finished=now(), message=('Stopped. ' if self.stop_move else 'Finished. ')
                                   + f'{len(moved)} of {len(todo)} files are now in your Library.'
                                   + (f" The originals are in the '{PARKED}' folder on the Review drive; delete it yourself once you are happy." if moved else '')
                                   + (' Failed: ' + '; '.join(failed[:3]) if failed else ''), error=bool(failed))
            except Exception as e:  # report, never kill the server
                self.moving.update(running=False, message='Stopped: ' + str(e), error=True)
            finally:
                self.bump()

        self.background(work)
        self.bump()

    def run_enrich(self, mode, where=''):
        """Look up posters and details. `where` is library, review or empty for both, library first."""
        if self.job['running']:
            return
        self.stop_details = False

        def chosen():
            films, _, groups = library()
            mine = lambda m: not where or m['review'] == (where == 'review')
            return sorted(filter(mine, films), key=lambda m: m['review']), sorted((g for g in groups if g['tv'] and mine(g)), key=lambda g: g['review'])
        rows, shows = chosen()
        self.job = dict(running=True, done=0, total=0, current='', message='Starting…', mode=mode, where=where)

        def progress(done, total, current):
            self.job.update(done=done, total=total, current=current, message='')

        def work():
            try:
                pictures = 0
                if where != 'review' and channels_due():
                    try:
                        self.job.update(current='channel pictures')
                        pictures = channel_pictures()
                        self.bump()   # show them now, before the longer look-ups
                    except (KeyProblem, ValueError) as e:   # films and shows do not wait for YouTube
                        print('channel pictures:', e)
                done, failed, note = enrich(rows, mode, progress, shows, lambda: self.stop_details or self.stopping)
                films, groups = chosen()
                matched, found = sum(1 for r in films if r.get('tmdb_id')), sum(1 for g in groups if g.get('tmdb_id'))
                self.job.update(running=False, finished=now(), message=('Stopped. ' if self.stop_details else 'Finished. ')
                                + f'{matched} of {len(rows)} films' + (f' and {found} of {len(shows)} shows' if shows else '') + ' have details.' + (f' {pictures} new channel pictures.' if pictures else '')
                                + (f' {failed} failed (network); try again later.' if failed else '') + (f' {note}' if note else ''))
            except KeyProblem as e:
                self.job.update(running=False, message=str(e), error=True)
            except Exception as e:  # report, never kill the server
                self.job.update(running=False, message='Stopped: ' + str(e), error=True)
            finally:
                self.bump()

        self.background(work)
        self.bump()

    def run_gaps(self, what='gaps'):
        """Ask TMDB which films and episodes are missing, or ('ideas') what to suggest. Only runs when asked."""
        if self.job['running']:
            raise ValueError('Another look-up is running. Wait for it or stop it first.')
        if not tmdb_key():
            raise KeyProblem('Add your TMDB key in Settings > API keys first.')
        self.stop_details = False
        self.job = dict(running=True, done=0, total=0, current='', message='Starting…', mode=what, where='')

        def work():
            try:
                _, failed = (look_up_ideas if what == 'ideas' else look_up_gaps)(lambda i, n, t: self.job.update(done=i, total=n, current=t, message=''), lambda: self.stop_details or self.stopping)
                films = sum(len(x['missing']) for x in gaps()['series'] if x['have']) if what == 'gaps' else 0
                self.job.update(running=False, message=('Suggestions are ready' if what == 'ideas' else f"{films} films missing from series you have started") + (f'. {failed} look-ups failed; try again later.' if failed else ''))
            except KeyProblem as e:
                self.job.update(running=False, message=str(e), error=True)
            except Exception as e:  # report, never kill the server
                self.job.update(running=False, message='Stopped: ' + str(e), error=True)
            finally:
                self.bump()

        threading.Thread(target=work, daemon=True).start()
        self.bump()

    def watch(self):
        """Keep the drive status current. Nothing is scanned here."""
        next_cleanup = 0
        while True:
            try:
                self.check()
            except Exception as e:
                print('watch:', e)
            time.sleep(10)


def glob_escape(text):
    return re.sub(r'([\[\]*?])', r'[\1]', text)


def carry_lists(moved, old_gid):
    """Your ratings, notes and ticks follow a moved file (and a moved show) to its new place.
    The Review mark is done with, so it is dropped. `moved`: old id -> (library source id, new relative path)."""
    if not moved:
        return {}
    inv = load_inventory()
    where = {(src_id, r['folder'] + '/' + r['file']): r['id'] for src_id, snap in inv.items() for r in snap['rows']}
    new = {old: where.get((home, rel)) for old, (home, rel) in moved.items()}
    _, videos, _ = library()
    new_gid = {v['id']: v['gid'] for v in videos}
    with LOCK:
        lists = read('lists.json', {'films': {}, 'wishes': []})
        films = lists.setdefault('films', {})

        def carry(a, b):
            entry = films.pop(a, None)
            if entry:
                entry.pop('decision', None)
                if entry and b:
                    films.setdefault(b, {}).update(entry)
        for old, now_id in new.items():
            if now_id:
                carry(old, now_id)
        for old, now_id in new.items():
            if now_id and old_gid.get(old) and new_gid.get(now_id) and old_gid[old] != new_gid[now_id]:
                a, b = old_gid[old], new_gid[now_id]
                carry(a, b)
                for key in [k for k in films if k.startswith(a + '~s')]:   # the ratings of its seasons
                    carry(key, b + key[len(a):])
        save('lists.json', lists)
    return new


def carry_over(before):
    """After a scan: a file that vanished and is clearly back under another name keeps everything you gave it.
    Clearly the same: the very same size to the byte (renamed or moved), or the same film (title and year, or TMDB entry),
    the same episode of the same show, or the same clip of the same channel (replaced by another version).
    Only a single candidate counts, and what the new file already has of its own always wins.
    `before`: id -> row, as shown before the scan. Returns {old id: new id}."""
    films, videos, groups = library()
    current = {r['id']: r for r in films + videos}
    with LOCK:
        inv, meta, media, lists = load_inventory(), load_meta(), read('media.json', {}), read('lists.json', {'films': {}, 'wishes': []})
    mine = lists.setdefault('films', {})
    gone = {r['id']: before.get(r['id'], r) for snap in inv.values() for r in snap.get('missing', []) if r['id'] not in current}
    if not gone:
        return {}

    def names(r):
        """Everything this row can be recognised by, strongest first."""
        kind, out = r.get('kind', 'film'), []
        if r.get('bytes'):
            out.append(('bytes', kind, r['bytes']))
        if kind == 'film':
            tmdb = meta['match'].get(r['id'])
            if tmdb:
                out.append(('tmdb', tmdb))
            if r.get('year'):
                out.append(('film', norm(r['title']), r['year']))
        elif kind == 'show' and r.get('ep') and not r.get('extra'):
            out.append(('ep', norm(r['group']), r['season'], r['ep']))
        elif kind == 'content':
            url = youtube_id(media.get(r['id'], {}).get('url', ''))
            out += [('clip', url)] if url else []
            out.append(('file', norm(r['group']), norm(Path(r['file']).stem)))
        return out
    index = {}
    for r in current.values():
        for k in names(r):
            index.setdefault(k, []).append(r['id'])
    pairs, same = {}, set()
    for old, r in gone.items():
        for k in names(r):
            found = index.get(k, [])
            if len(found) == 1:
                pairs[old] = found[0]
                if k[0] == 'bytes':
                    same.add(old)
                break
    if not pairs:
        return {}

    def carry(a, b, drop=False):
        entry = mine.pop(a, None)
        if entry:
            if drop:
                entry.pop('decision', None)
            entry |= mine.get(b, {})
            if entry:
                mine[b] = entry
        if a in meta['manual'] and b not in meta['manual']:
            meta['manual'][b] = meta['match'][b] = meta['manual'][a]
        elif a in meta['match'] and not meta['match'].get(b):
            meta['match'][b] = meta['match'][a]
    left, homes = {v['gid'] for v in videos}, {}
    for old, new in pairs.items():
        a, b = gone[old], current[new]
        crossed = bool(a.get('review')) and not b['review']   # a Review mark is done with once the file is in the Library
        carry(old, new, crossed)
        if old in same and new not in media and old in media:   # the same bytes: length, link and picture still hold
            media[new] = dict(media[old])
            if media[new].get('thumb') and (ART / f't{old}.jpg').exists():
                shutil.copyfile(ART / f't{old}.jpg', ART / f't{new}.jpg')
        if a.get('gid') and b.get('gid') and a['gid'] != b['gid'] and a['gid'] not in left:
            homes.setdefault(a['gid'], []).append((b['gid'], crossed))
    for a, l in homes.items():   # the folder itself was renamed or moved: its rating, its seasons and its match
        (b, crossed), n = Counter(l).most_common(1)[0]
        if n * 2 > len(l):
            carry(a, b, crossed)
            for key in [k for k in mine if k.startswith(a + '~s')]:
                carry(key, b + key[len(a):])
    with LOCK:
        came_from = {new: gone[old] for old, new in pairs.items()}
        for snap in inv.values():
            snap['missing'] = [r for r in snap.get('missing', []) if r['id'] not in pairs]
            for r in snap['rows']:   # a new name or a better version is not a new title; coming over from Review is
                was = came_from.get(r['id'])
                if was and r.get('seen_at') and (current[r['id']]['review'] or not was.get('review')):
                    r['added'] = was.get('added') or r['added']
                    r['seen_at'] = was.get('seen_at') or r['added']
        save('lists.json', lists)   # the previous lists go to archive/ first
        save('metadata.json', meta)
        save('media.json', media)
        save('inventory.json', inv)
    return pairs


def ratings_to_100():
    """Your ratings were out of 10 until 21 Dec 2026; they are out of 100 now. Done once, with a copy of the old file."""
    with LOCK:
        lists = read('lists.json', None)
        if not lists or lists.get('scale') == 100:
            return
        save('lists.before-100.json', lists)
        for entry in lists.get('films', {}).values():
            try:
                if entry.get('rating') and float(entry['rating']) <= 10:
                    entry['rating'] = str(round(float(entry['rating']) * 10))
            except (TypeError, ValueError):
                pass
        lists['scale'] = 100
        save('lists.json', lists)


def find_row(row_id):
    for snap in load_inventory().values():
        for r in snap['rows']:
            if r['id'] == row_id:
                return r


def overlap(sources, serial_no, rel):
    for s in sources:
        a, b = s['path'].casefold(), rel.casefold()
        if s['serial'] == serial_no and (a == b or not a or not b or a.startswith(b + '/') or b.startswith(a + '/')):
            return s


def folders_by_kind(serial_no, parent, live, sources):
    """New sources for the folders inside `parent` whose names say what they hold (Movies, TV Shows, Content)."""
    out, root = [], Path(live[serial_no]['root'])
    for d in sorted((root / parent).iterdir()):
        rel, kind = d.relative_to(root).as_posix(), guess_kind(d.name)
        if kind and d.is_dir() and not d.is_junction() and not d.is_symlink() and not overlap(sources, serial_no, rel):
            out.append(dict(id=f'{serial_no}:{rel}', serial=serial_no, path=rel, label=d.name[:30], kind=kind,
                            name=live[serial_no]['label'], sections=True))
    return out


class Handler(BaseHTTPRequestHandler):
    app: App = None
    last = time.monotonic()   # when a page last asked for something

    def log_message(self, *a):
        pass

    def send(self, code, body, kind='application/json; charset=utf-8', cache='no-store'):
        if not isinstance(body, bytes):
            body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode('utf8')
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def allowed(self, api):
        Handler.last = time.monotonic()
        host = (self.headers.get('Host') or '').rsplit(':', 1)[0]
        if host not in ('127.0.0.1', 'localhost'):
            return False
        return not api or self.headers.get('X-HEC') == '1'

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        api = url.path.startswith('/api/')
        if not self.allowed(api):
            return self.send(403, {'error': 'forbidden'})
        q = dict(urllib.parse.parse_qsl(url.query))
        try:
            if url.path in ('/', '/index.html'):
                self.app.checked.wait(.7)  # usually instant; a sleeping drive must not hold the page back
                return self.send(200, page(self.app.state()), 'text/html; charset=utf-8')
            m = re.fullmatch(r'/fonts/(oxanium-latin(?:-ext)?\.woff2)', url.path)
            if m:   # the page font, shipped with the app
                return self.send(200, (ROOT / 'fonts' / m[1]).read_bytes(), 'font/woff2', 'max-age=31536000')
            if url.path == '/lab.js':   # the private effects lab, only if lab/lab.js exists (it is not in Git)
                f = ROOT / 'lab' / 'lab.js'
                return self.send(200, f.read_bytes(), 'text/javascript; charset=utf-8') if f.exists() else self.send(404, {})
            if url.path == '/icon.svg':
                return self.send(200, (ROOT / 'icon.svg').read_bytes(), 'image/svg+xml')
            m = re.fullmatch(r'/art/((?:s?[pb]\d+|[ct][0-9a-f]{20})\.jpg)', url.path)
            if m:
                f = ART / m[1]
                return self.send(200, f.read_bytes(), 'image/jpeg', 'max-age=604800') if f.exists() else self.send(404, {})
            if url.path == '/api/state':
                return self.send(200, self.app.state())
            if url.path == '/api/status':
                return self.send(200, self.app.status())
            if url.path == '/api/shortcuts':
                return self.send(200, shortcuts())
            if url.path == '/api/storage':
                return self.send(200, storage())
            if url.path == '/api/drives':
                live = drives()
                out = []
                for d in live.values():
                    try:
                        usage = shutil.disk_usage(d['root'])
                        d |= dict(total=usage.total, free=usage.free)
                    except OSError:
                        pass
                    out.append(d)
                return self.send(200, sorted(out, key=lambda d: (d['letter'], d['serial'] != 'HOME', d['label'].lower())))
            if url.path == '/api/folders':
                return self.send(200, self.folders(q.get('serial', ''), q.get('path', '')))
            return self.send(404, {'error': 'not found'})
        except (OSError, ValueError) as e:
            return self.send(400, {'error': str(e)})

    def folders(self, serial_no, path):
        drive = drives().get(serial_no)
        if not drive:
            raise ValueError('That drive is not connected.')
        root = Path(drive['root'])
        folder = source_root(dict(serial=serial_no, path=path), {serial_no: drive})
        if not folder:
            raise ValueError('Folder is outside the drive.')
        dirs, videos = [], 0
        with os.scandir(folder) as it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False) and not e.name.startswith(('$', '.')) \
                            and e.name.lower() not in SKIP_DIRS and not Path(e.path).is_junction():
                        dirs.append(e.name)
                    elif e.is_file(follow_symlinks=False) and Path(e.name).suffix.lower() in VIDEO:
                        videos += 1
                except OSError:
                    pass
        rel = folder.relative_to(root).as_posix()
        return dict(serial=serial_no, letter=drive['letter'], label=drive['label'],
                    path='' if rel == '.' else rel, dirs=sorted(dirs, key=str.lower), videos=videos,
                    kind=guess_kind(folder.name), split=[[d, guess_kind(d)] for d in sorted(dirs) if guess_kind(d)])

    def do_POST(self):
        if not self.allowed(True):
            return self.send(403, {'error': 'forbidden'})
        try:
            size = int(self.headers.get('Content-Length') or 0)
            if size > 2_000_000:
                raise ValueError('Request too large')
            body = json.loads(self.rfile.read(size) or b'{}')
            return self.send(200, self.post(urllib.parse.urlsplit(self.path).path, body) or {'ok': True})
        except KeyProblem as e:
            return self.send(400, {'error': str(e)})
        except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError) as e:
            return self.send(400, {'error': str(e)})

    def post(self, path, body):
        app = self.app
        if path == '/api/sources':
            live = drives()
            serial_no, rel = body['serial'], str(body.get('path', '')).strip('/')
            label = str(body.get('label', '')).strip()[:30]
            if serial_no not in live:
                raise ValueError('That drive is not connected.')
            kind = body.get('kind') if body.get('kind') in KINDS else 'film'
            if not label and not body.get('split'):
                raise ValueError('Give the folder a label, for example Movies or Downloads.')
            if not rel or rel == '.' or Path(rel).as_posix() != rel:
                raise ValueError('Choose a specific folder, not the whole drive.')
            if not source_root(dict(serial=serial_no, path=rel), live):
                raise ValueError('Folder not found.')
            with LOCK:
                sources = load_sources()
                if body.get('split'):  # one folder holding Movies, TV Shows, Content: add each as its own type
                    new = folders_by_kind(serial_no, rel, live, sources)
                    if not new:
                        raise ValueError('Those folders are already added.')
                else:
                    s = overlap(sources, serial_no, rel)
                    if s:
                        raise ValueError(f"That folder overlaps the {s['label']} source ({s['path'] or 'whole drive'}).")
                    new = [dict(id=f'{serial_no}:{rel}', serial=serial_no, path=rel, label=label, kind=kind,
                                review=bool(body.get('review', label.casefold() == 'review')),
                                name=live[serial_no]['label'], sections=bool(body.get('sections')))]
                save_sources(sources + new)
            app.live = live
            app.background(app.scan, new)
            return {'ok': True, 'id': new[0]['id'], 'added': len(new)}
        if path == '/api/sources/remove':
            with LOCK:
                save_sources([s for s in load_sources() if s['id'] != body['id']])
                inv = load_inventory()
                if body['id'] in inv:
                    archive('removed.json', {body['id']: inv.pop(body['id'])})
                save('inventory.json', inv)
                app.connected.discard(body['id'])
            app.bump()
            app.background(lambda: None)
            return
        if path == '/api/sources/update':
            with LOCK:
                sources = load_sources()
                for s in sources:
                    if s['id'] == body['id']:
                        if 'label' in body and str(body['label']).strip():
                            s['label'] = str(body['label']).strip()[:30]
                        if body.get('kind') in KINDS:
                            s['kind'] = body['kind']
                        if 'sections' in body:
                            s['sections'] = bool(body['sections'])
                save_sources(sources)
            src = next(s for s in load_sources() if s['id'] == body['id'])
            if ('kind' in body or 'sections' in body) and source_root(src, app.live):
                app.background(app.scan, [src])  # these change how the folder is read
            else:  # a new label applies to the saved list without touching the drive
                with LOCK:
                    inv = load_inventory()
                    for r in inv.get(src['id'], {}).get('rows', []):
                        r['source'] = src['label']
                    save('inventory.json', inv)
                app.bump()
                app.background(lambda: None)
            return
        if path == '/api/scan':
            ids = [body['id']] if body.get('id') else [s['id'] for s in load_sources()]
            if app.scanning:
                raise ValueError('A scan is already running.')
            live = drives()
            if not any(s['id'] in ids and source_root(s, live) for s in load_sources()):
                raise ValueError('No selected folder is connected. Saved snapshots kept.')
            app.background(app.poll, ids)
            return
        if path == '/api/read-files':
            return app.read_files()
        if path == '/api/stop':
            if body.get('what') == 'read':
                app.stop_reading = True
            elif body.get('what') == 'details':
                app.stop_details = True
            else:
                app.stop_scan = True
            return
        if path == '/api/lists':
            films, wishes = body.get('films'), body.get('wishes')
            if not isinstance(films, dict) or not isinstance(wishes, list):
                raise ValueError('Lists must have films and wishes.')
            with LOCK:
                save('lists.json', dict(films=films, wishes=[str(w)[:200] for w in wishes], scale=100))
            return
        if path == '/api/comments':
            return comment_page(body['id'], body.get('sort', 'top'), str(body.get('q', ''))[:200], int(body.get('offset', 0)), min(200, int(body.get('limit', 50))))
        if path == '/api/comments/top':
            return top_comments()
        if path == '/api/comments/fetch':
            return app.run_comments(body['id'], bool(body.get('full')))
        if path == '/api/comments/stop':
            app.stop_comments.set()
            if app.cjob.get('running'):
                app.cjob['stopping'] = True
            return
        if path == '/api/keys':
            name = body['name']
            if name not in ('tmdb', 'omdb', 'youtube'):
                raise ValueError('Unknown service')
            if body.get('test'):
                value = tmdb_key() if name == 'tmdb' else load_keys().get(name, '')
                check_key(name, value)
                if load_keys().get(name):
                    with LOCK:
                        keys = load_keys()
                        keys.setdefault('info', {}).setdefault(name, dict(saved=key_status()[name]['saved']))['checked'] = now()
                        save('keys.json', keys)
                app.bump()
                return {'ok': True, 'checked': True, 'keys': key_status()}
            checked = save_key(name, str(body.get('value', '')).strip())
            app.bump()
            return {'ok': True, 'checked': checked, 'keys': key_status()}
        if path == '/api/enrich':
            app.run_enrich(body.get('mode', 'new'), body.get('where', ''))
            return
        if path == '/api/gaps':
            app.run_gaps()
            return
        if path == '/api/ideas':
            app.run_gaps('ideas')
            return
        if path == '/api/match':
            m = re.search(r'(\d+)', str(body.get('tmdb', '')))
            group = next((g for g in library()[2] if g['id'] == body['id']), None)
            set_match(body['id'], int(m[1]) if m else 0, group)
            app.bump()
            app.background(lambda: None)
            return
        if path == '/api/excel':
            app.excel = export_excel()
            app.bump()
            return {'ok': not app.excel, 'message': app.excel}
        if path == '/api/open-data':
            open_path(P.resolve())
            return
        if path == '/api/open-excel':
            app.excel = export_excel()
            open_path((P / 'Movies.xlsx').resolve())
            return
        if path == '/api/moves/plan':
            return plan_moves([str(i) for i in body.get('ids', [])][:5000])
        if path == '/api/moves/run':
            if body.get('confirm') is not True:
                raise ValueError('Confirm the move first.')
            app.run_moves([str(i) for i in body.get('ids', [])][:5000])
            return {'ok': True}
        if path == '/api/moves/stop':
            app.stop_move = True
            return
        if path == '/api/open':
            row = find_row(body['id'])
            src = next((s for s in load_sources() if row and s['id'] == row['src']), None)
            folder = source_root(src, drives()) if src else None
            if not folder:
                raise ValueError('Connect the drive that holds this file first.')
            target = folder / row['folder'] / row['file']
            if not target.is_file():
                raise ValueError('File not found. Scan the drive again.')
            if body.get('action') == 'folder':
                open_path(target, show=True)
            else:
                open_path(target)
            return
        if path == '/api/shortcuts':
            set_shortcut(str(body.get('key')), bool(body.get('on')))
            return shortcuts()
        if path == '/api/update/check':
            return {k: v for k, v in newest_release().items() if k in ('version', 'notes', 'size', 'newer')}
        if path == '/api/update/run':
            return app.run_update(self.server.shutdown)
        if path == '/api/update/stop':
            app.stop_update = True
            return
        if path == '/api/quit':
            app.stopping = True
            threading.Timer(.4, self.server.shutdown).start()
            return
        raise ValueError('Unknown action')


class Server(ThreadingHTTPServer):
    # Windows lets two programs share a port when address reuse is on, so a second copy would mix with the first.
    allow_reuse_address = OS != 'win'   # elsewhere it only skips the wait after a restart


# ---------- shortcuts ----------
# Desktop, Start menu and "open when the computer starts". Nothing is made unless somebody asks for it in Settings or in the installer.

def shortcut_folder(key):
    """Where this system keeps that kind of shortcut, or None when it has no such thing."""
    if os.environ.get('HEC_SHORTCUTS'):   # tests only: stand-in folders
        return Path(os.environ['HEC_SHORTCUTS']) / key
    if OS == 'win':
        import uuid
        known = dict(desktop='B4BFCC3A-DB2C-424C-B029-7FE99A87C641', menu='A77F5D77-2E2B-44C3-A6A2-ABA601054A51', startup='B97D20BB-F46A-4C97-BA10-5E3608430854')[key]
        out = ctypes.c_wchar_p()   # asked by number, because OneDrive can move the desktop
        if ctypes.windll.shell32.SHGetKnownFolderPath(uuid.UUID(known).bytes_le, 0, None, ctypes.byref(out)):
            return None
        try:
            return Path(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)
    if OS == 'mac':   # the app itself sits in Applications, so there is no menu to add
        return dict(desktop=Path.home() / 'Desktop', startup=Path.home() / 'Library/LaunchAgents').get(key)
    if key == 'desktop':
        try:
            return Path(subprocess.run(['xdg-user-dir', 'DESKTOP'], capture_output=True, text=True, check=True).stdout.strip())
        except (OSError, subprocess.SubprocessError):
            return Path.home() / 'Desktop'
    return Path.home() / ('.local/share/applications' if key == 'menu' else '.config/autostart')


def shortcut_target():
    if not INSTALLED:
        return ROOT / 'Browse.cmd' if OS == 'win' else None
    exe = Path(sys.executable).resolve()
    return exe.parents[2] if OS == 'mac' else exe


def shortcut_file(key):
    name = renamed(NAME)
    if OS == 'win':
        return shortcut_folder(key) / f'{name}.lnk'
    if OS == 'mac':
        return shortcut_folder(key) / (f'{name}.app' if key == 'desktop' else 'io.github.infernalzeus.hec.plist')
    return shortcut_folder(key) / 'home-entertainment-center.desktop'


def find_shortcuts(key):
    """The shortcuts of that kind that open this copy, also when somebody gave them another name."""
    folder, target = shortcut_folder(key), shortcut_target()
    if not folder or not target or not folder.is_dir():
        return []
    if OS == 'mac' and key == 'desktop':
        return [f for f in [shortcut_file(key)] if f.is_symlink() and f.resolve() == target]
    kind = dict(win='*.lnk', mac='io.github.infernalzeus.hec.plist', linux='*.desktop')[OS]
    # a Windows shortcut holds the path in the PC's own letters or in UTF-16; on a shared drive it starts with the share's name instead of the letter
    rest_ = str(target)[len(target.anchor):].lower()
    marks = [rest_.encode('utf-16-le'), rest_.encode('mbcs', 'replace')] if OS == 'win' else [str(target).encode()]
    out = []
    for f in folder.glob(kind):
        try:
            data = f.read_bytes()
        except OSError:
            continue
        if any(m in (data.lower() if OS == 'win' else data) for m in marks):
            out.append(f)
    return out


def shortcuts():
    """For Settings: each kind this system has, and whether it is there already."""
    if not shortcut_target():
        return []
    names = dict(desktop='Desktop', menu='Start menu' if OS == 'win' else 'App menu', startup='Open when the computer starts')
    return [dict(key=k, name=n, on=bool(find_shortcuts(k))) for k, n in names.items() if shortcut_folder(k)]


def set_shortcut(key, on):
    if key not in ('desktop', 'menu', 'startup') or not shortcut_target() or not shortcut_folder(key):
        raise ValueError('This system has no such shortcut.')
    if not on:
        for f in find_shortcuts(key):   # only ones that open this copy
            f.unlink()
        return
    if find_shortcuts(key):
        return
    target, f = shortcut_target(), shortcut_file(key)
    f.parent.mkdir(parents=True, exist_ok=True)
    if OS == 'win':
        icon = str(target) if INSTALLED else str(next((i for i in (ROOT / '_local/brand.ico', ROOT / 'installer/HEC.ico') if i.exists()), ''))
        script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:HEC_LNK); $s.TargetPath=$env:HEC_TARGET; $s.WorkingDirectory=$env:HEC_DIR;"
                  "if($env:HEC_ICON){$s.IconLocation=$env:HEC_ICON+',0'}; $s.WindowStyle=[int]$env:HEC_STYLE; $s.Save()")
        env = dict(os.environ, HEC_LNK=str(f), HEC_TARGET=str(target), HEC_DIR=str(target.parent), HEC_ICON=icon, HEC_STYLE='1' if INSTALLED else '7')   # from source: its black window starts minimised
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script], env=env, capture_output=True, creationflags=QUIET, timeout=60)
        if r.returncode or not f.exists():
            raise ValueError('Windows did not allow the shortcut.')
    elif OS == 'mac' and key == 'desktop':
        if f.is_symlink():
            f.unlink()
        f.symlink_to(target)
    elif OS == 'mac':
        import plistlib
        f.write_bytes(plistlib.dumps(dict(Label='io.github.infernalzeus.hec', ProgramArguments=['/usr/bin/open', '-a', str(target)], RunAtLoad=True)))
    else:
        quoted = re.sub(r'(["`$\\\\])', r'\\\1', str(target))
        f.write_text(f'[Desktop Entry]\nType=Application\nName={renamed(NAME)}\nExec="{quoted}"\nIcon={ROOT / "icon.svg"}\nCategories=AudioVideo;\nTerminal=false\n', 'utf8')
        f.chmod(0o755)


# ---------- updates ----------
# GitHub holds every version. The app asks it which is newest for this system, and on a click downloads that file, checks it
# against the fingerprint GitHub gives for it, closes, puts it in place and opens again. Lists and posters live elsewhere and are not touched.

RELEASES = os.environ.get('HEC_RELEASES', 'https://api.github.com/repos/infernalzeus/Home-Entertainment-Center/releases?per_page=30')
FILES_AT = os.environ.get('HEC_RELEASE_FILES', 'https://github.com/infernalzeus/Home-Entertainment-Center/releases/download/')
STARTED = f'{os.getpid()}-{time.time():.0f}'   # changes with every start, so an open page notices that a new copy answers


def release_file():
    if OS == 'win':
        return 'Home-Entertainment-Center-Setup.exe'
    if OS == 'linux':
        return 'Home-Entertainment-Center-Linux.tar.gz'
    return f"Home-Entertainment-Center-Mac-{'Apple-chip' if platform.machine() == 'arm64' else 'Intel'}.dmg"


def newest_release():
    """The newest version that has a file for this system: version, notes, url, size, sha."""
    number, best = lambda v: tuple(map(int, v.split('.'))), None
    for r in http_json(RELEASES):
        tag = re.fullmatch(r'v(\d+(?:\.\d+)+)', r.get('tag_name') or '')
        f = next((a for a in r.get('assets', []) if a.get('name') == release_file()), None)
        if tag and f and not r.get('draft') and not r.get('prerelease') and (not best or number(tag[1]) > number(best['version'])):
            best = dict(version=tag[1], notes=(r.get('body') or '')[:4000], url=f['browser_download_url'], size=f['size'], sha=(f.get('digest') or '').removeprefix('sha256:'))
    if not best:
        raise ValueError('GitHub has no version for this system.')
    return best | dict(newer=number(best['version']) > number(APP_VERSION))


def program_place():
    """What an update replaces: the program folder (Linux) or the app itself (Mac). Raises when it cannot be replaced."""
    exe = Path(sys.executable).resolve()
    place = exe.parents[2] if OS == 'mac' else exe.parent
    if OS == 'mac' and (place.suffix != '.app' or 'AppTranslocation' in str(place) or str(place).startswith('/Volumes/')):
        raise ValueError('Drag Home Entertainment Center into Applications first, open it from there, then update.')
    if OS != 'win' and not os.access(place.parent, os.W_OK):
        raise ValueError(f'This copy cannot replace itself in {place.parent}. Download the new version from the web page instead.')
    return place


def download_release(rel, folder, progress=lambda done: None, stop=lambda: False):
    """Fetch the file and make sure it is the very one GitHub lists."""
    if not rel['url'].startswith(FILES_AT) or not re.fullmatch('[0-9a-f]{64}', rel['sha']):
        raise ValueError('GitHub gave no fingerprint for this file, so it is not installed. Use the web page instead.')
    target, sha, done = Path(folder) / release_file(), hashlib.sha256(), 0
    with urllib.request.urlopen(urllib.request.Request(rel['url'], headers={'User-Agent': 'HomeEntertainmentCenter/2'}), timeout=30) as r, open(target, 'wb') as f:
        while block := r.read(1 << 18):
            if stop():
                raise ValueError('Update stopped. Nothing was changed.')
            f.write(block)
            sha.update(block)
            done += len(block)
            if done > rel['size']:
                break
            progress(done)
    if done != rel['size'] or sha.hexdigest() != rel['sha']:
        raise ValueError('The download did not arrive in one piece. Nothing was changed; try again.')
    return target


def unpack_release(file, place, folder):
    """Mac and Linux: put the new program next to the old one, ready to swap. Returns its path."""
    fresh = place.with_name(place.name + '.new')
    shutil.rmtree(fresh, ignore_errors=True)
    if OS == 'mac':
        disk = Path(folder) / 'disk'
        disk.mkdir()
        subprocess.run(['hdiutil', 'attach', '-nobrowse', '-readonly', '-mountpoint', str(disk), str(file)], check=True, capture_output=True)
        try:
            subprocess.run(['ditto', str(next(disk.glob('*.app'))), str(fresh)], check=True, capture_output=True)
        finally:
            subprocess.run(['hdiutil', 'detach', '-force', str(disk)], capture_output=True)
        subprocess.run(['codesign', '--verify', '--deep', str(fresh)], check=True, capture_output=True)
        ok = fresh / 'Contents/MacOS/HEC'
    else:
        inner = Path(folder) / 'inner'
        with tarfile.open(file) as t:
            t.extractall(inner, filter='data')
        shutil.move(str(inner / 'HEC'), str(fresh))
        ok = fresh / 'HEC'
    if not ok.is_file():
        shutil.rmtree(fresh, ignore_errors=True)
        raise ValueError('The new version is incomplete. Nothing was changed.')
    return fresh


def finish_update(ready):
    """The very last thing this program does: hand over to the new version."""
    env = {k: v for k, v in os.environ.items() if k != 'HEC_CHILD' and not k.startswith('_PYI')} | {'PYINSTALLER_RESET_ENVIRONMENT': '1'}
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    if OS == 'win':   # the installer waits for this program to end, keeps the folder you chose, and starts the new one
        subprocess.Popen([ready['file'], '/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-', '/FORCECLOSEAPPLICATIONS', '/REOPEN',
                          '/MERGETASKS=' + ('desktop' if find_shortcuts('desktop') else '!desktop')], creationflags=0x208, **quiet)   # detached, own group
        return
    place, fresh = Path(ready['place']), Path(ready['fresh'])
    old = place.with_name(place.name + '.old')
    shutil.rmtree(old, ignore_errors=True)
    place.rename(old)
    try:
        fresh.rename(place)
    except OSError:
        old.rename(place)
    subprocess.Popen([str(place / ('Contents/MacOS/HEC' if OS == 'mac' else 'HEC')), '--no-browser'], start_new_session=True, **quiet)
    shutil.rmtree(old, ignore_errors=True)


def claim_port():
    """Take the first free port, or return the address of a copy already serving this private folder."""
    for port in range(8790, 8801):
        try:
            return Server(('127.0.0.1', port), Handler), ''
        except OSError:
            pass
        try:
            req = urllib.request.Request(f'http://127.0.0.1:{port}/api/status', headers={'X-HEC': '1'})
            with urllib.request.urlopen(req, timeout=3) as r:
                found = json.load(r)
        except (OSError, ValueError):
            continue
        if not isinstance(found, dict):
            continue
        if found.get('folder') == str(P.resolve()):
            return None, f'http://127.0.0.1:{port}/'
        if 'folder' not in found and 'version' in found and 'HEC_PRIVATE' not in os.environ:
            raise SystemExit('An older copy of this app is still running. Close its black window, then start this again.')
    raise SystemExit('Ports 8790-8800 are busy.')


def rest(server, app, quiet=900):
    """The installed program has no window to close, so it ends by itself when no page has been open for 15 minutes and no work is running."""
    while not app.stopping:
        time.sleep(15)
        if app.busy() or app.update.get('running'):
            Handler.last = time.monotonic()
        elif time.monotonic() - Handler.last > quiet:
            before = Handler.last
            time.sleep(90)   # a PC that just woke up: give an open page time to ask again
            if Handler.last == before:
                app.stopping = True
                return server.shutdown()


def serve():
    server, already = claim_port()
    if already:
        print(renamed(NAME) + ' is already running at', already)
        if '--no-browser' not in sys.argv:
            webbrowser.open(already)
        return
    app = Handler.app = App()
    threading.Thread(target=app.watch, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    print(renamed(NAME) + ' is running at', url)
    print('It shows your saved list. Drives are only scanned when you press Scan drives.')
    print('Keep this window open while you use it. Close it to stop.')
    if INSTALLED:
        for d in Path(tempfile.gettempdir()).glob('hec-update-*'):   # what the last update downloaded
            shutil.rmtree(d, ignore_errors=True)
        threading.Thread(target=rest, args=(server, app), daemon=True).start()
    if '--no-browser' not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    with app.publishing:  # finish a save in progress, then put your latest lists in the offline copy
        try:
            export(excel=False)
        except (OSError, ValueError) as e:
            print('offline copy:', e)
    if app.ready:
        server.server_close()
        finish_update(app.ready)


def main():
    args = sys.argv[1:]
    if INSTALLED and OS == 'mac' and 'HEC_CHILD' not in os.environ:   # hand over and end, or a second click on the icon would do nothing
        subprocess.Popen([sys.executable, *args], env={**os.environ, 'HEC_CHILD': '1', 'PYINSTALLER_RESET_ENVIRONMENT': '1'}, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    if '--serve' in args or INSTALLED:
        return serve()
    if '--review' in args:
        folder = Path(args[args.index('--review') + 1]).absolute()
        serial_no = volume(folder.anchor)[0]
        rel = folder.relative_to(folder.anchor).as_posix()
        sources = load_sources()
        if not serial_no or rel == '.' or overlap(sources, serial_no, rel) or not source_root(
                dict(serial=serial_no, path=rel), {serial_no: dict(root=folder.anchor)}):
            raise ValueError('Choose a movie folder that is not registered yet.')
        save_sources(sources + [dict(id=f'{serial_no}:{rel}', serial=serial_no, path=rel, label='Review', kind='film',
                                     name=volume(folder.anchor)[1], sections=False)])
    if '--export' in args:
        print(export() or 'Exported.')
        return
    if '--enrich' in args:
        rows, _, groups = library()
        done, failed, note = enrich(rows, 'new', lambda i, n, t: print(f'{i}/{n} {t}') if t else None,
                                    [g for g in groups if g['tv']])
        print(f'Checked {done}, failed {failed}.', note, export())
        return
    app = App()
    app.poll([s['id'] for s in load_sources()])
    print(export() or ('Done.' if app.connected else 'No source drive connected. Dashboard rebuilt from saved data.'))


if __name__ == '__main__':
    main()
