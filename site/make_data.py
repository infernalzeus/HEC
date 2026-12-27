"""Turn a run of the app on the invented films into site/demo.json and docs/demo/art. Usage: make_data.py state.json art-folder
Everything in it is made up. Nothing here reads a real collection."""
import hashlib, json, sys
from pathlib import Path
from PIL import Image
HERE = Path(__file__).resolve().parent; OUT = HERE.parent / 'docs/demo/art'
state, art = json.loads(Path(sys.argv[1]).read_text('utf8')), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
uid = lambda t: hashlib.sha1(t.encode()).hexdigest()[:20]
def shrink(src, name, width, crop=None, quality=80):
    im = Image.open(src).convert('RGB')
    if crop:
        w, h = im.size; im = im.crop([int(w * crop[0]), int(h * crop[1]), int(w * crop[2]), int(h * crop[3])])
    im.resize((width, round(im.height * width / im.width)), Image.LANCZOS).save(OUT / name, quality=quality, optimize=True, progressive=True)
for f in art.glob('*.jpg'):
    shrink(f, f.name, 480 if 'p' in f.stem else 1100)
SRC = dict(id='D1:Channels', titles=4, review=False, label='Channels', path='Channels', serial='D1', kind='content', name='Film drive', sections=False, letter='D:',
           connected=True, live=True, found=0, scanned='2026-12-24T19:27:25', count=0, seen=dict(ignored={}, skipped=[]), scanning=False, error='')
CHANNELS = {
    'Harbour Workshop': ('b9001', ['Rebuilding a sunken rowing boat', 'Twelve joints, one chisel', 'The lamp that came with the lighthouse', 'Steam-bending without a steam box', 'A workshop tour, finally tidy']),
    'Small Planet Astronomy': ('b9002', ['Finding Orbit Nine with a cheap telescope', 'Why the night is not black', 'A year of the same moon', 'Photographing rings from a balcony', 'The comet nobody ordered']),
    'Slow Road Cooking': ('b9006', ['One pan, one desert, one stew', 'Bread over an engine block', 'What to cook when it never stops raining', 'Seven soups for seven lanterns', 'Market day at the last town']),
    'Clockwork Games': ('b9008', ['Beating the hardest map without moving', 'The puzzle that took me nine years', 'We built a city out of doors', 'Ranking every clock in the game', 'One hour of perfect jumps'])}
SAY = [('Wren Okoro', 'I came for five minutes and stayed for the whole series.', 1840), ('paperlantern', 'The bit at the end made me pause and just look out of the window.', 962), ('Tomas V.', 'Somebody give this person a bigger workshop.', 711),
       ('Ines Aalto', 'Saved this to watch again on a rainy Sunday.', 455), ('northbound_bus', 'Three years later and I still quote this at dinner.', 318), ('Bao', 'This is the calmest corner of the internet.', 204)]
videos, groups, comments = [], [], {}
for ci, (name, (pic, titles)) in enumerate(CHANNELS.items()):
    gid = uid('channel ' + name); shrink(art / (pic + '.jpg'), f'c{gid}.jpg', 360, (.22, 0, .78, 1))
    groups.append(dict(id=gid, kind='content', review=False, name=name, year='', src=SRC['id'], source='Channels', section='', genre='', top='', count=len(titles), extras=0, numbered=0,
                       seasons=[], GB=round(.6 * len(titles), 2), added='2026-12-20', tv=False, channel_file=f'art/c{gid}.jpg'))
    for i, t in enumerate(titles):
        vid, yt = uid(name + t), f'hecdemo{ci}{i:03d}'; b = art / f'b90{(ci * 7 + i * 5 + 3) % 32:02d}.jpg'; x = .04 * i
        shrink(b, f't{vid}.jpg', 640, (x, .02, .8 + x, .82))
        videos.append(dict(id=vid, src=SRC['id'], source='Channels', section='', genre='', folder=name, title=t, year='', quality=['1080P', '2160P', '720P'][(ci + i) % 3], GB=.6, bytes=64, file=t + '.mp4',
                           added=f'2026-12-{20 - i:02d}', subs=False, kind='content', group=name, gid=gid, season=0, ep=0, extra=False, part='', review=False, runs=9 + (ci * 5 + i * 7) % 34, youtube=True,
                           by=name, date=f'2026-{11 - i:02d}-0{ci + 1}', url='https://www.youtube.com/watch?v=' + yt, about='An invented video for the demo.', thumb_file=f'art/t{vid}.jpg'))
        k = (ci + i) % 3
        comments[yt] = [dict(id=f'{yt}-{n}', author=a, text=s, likes=l // (i + 1), published=f'2026-0{9 - n}-1{n}T10:00:00Z', updated='', gone_since='2026-11-02' if n == 5 else None,
                             reply_list=[dict(id=f'{yt}-{n}r', author=name, text='Thank you, that means a lot.', likes=88, published=f'2026-0{9 - n}-2{n}T10:00:00Z', updated='', gone_since=None)] if n % 2 == 0 else [])
                        for n, (a, s, l) in enumerate(SAY[k:] + SAY[:k])]
SRC['count'] = len(videos)
for s in state['sources']:
    s['letter'] = 'D:' if s['serial'] == 'D1' else 'E:'
    s['name'] = 'Film drive' if s['serial'] == 'D1' else 'Downloads'
keep = ('api', 'version', 'movies', 'videos', 'groups', 'media', 'lists', 'job')
out = {k: state[k] for k in keep}
out |= dict(server=True, kept=0, missing=[], generated='2026-12-26T12:00:00', ffmpeg=True, unread=0, checked=True, excel='', sources=[state['sources'][0], state['sources'][1], SRC, state['sources'][2]],
            keys={k: dict(set=True, tail='demo', saved='2026-12-20T10:00:00', checked='2026-12-26T09:00:00', env=False) for k in ('tmdb', 'omdb', 'youtube')}, demoComments=comments)
out['videos'], out['groups'] = out['videos'] + videos, out['groups'] + groups
id_of = lambda t: next(m['id'] for m in out['movies'] if m['title'] == t); show_of = lambda t: next(g['id'] for g in out['groups'] if g['name'] == t)
P = lambda n, t, d: dict(id=n, title=t, date=d)
S = lambda key, name, have, missing, soon, place='', new=False: dict(key=key, name=name, saga='', have=[id_of(t) for t in have], missing=missing, soon=soon, place=place, new=new, suggest='')
out['gaps'] = dict(checked='2026-12-26T09:00:00', odd=0, series=[
    S('1', 'Neon Harbor', ['Neon Harbor'], [P(1, 'Neon Harbor: Low Water', '2023-05-12')], [P(2, 'Neon Harbor: Last Crossing', '2027-10-08')], 'Science Fiction/Neon Harbor'),
    S('2', 'The Lantern Stories', ['Seven Lanterns', 'Kingdom of Kites'], [P(3, 'The Eighth Lantern', '2018-12-01')], []),
    S('3', 'Orbit', ['Orbit Nine'], [P(4, 'Orbit Seven', '2016-03-04'), P(5, 'Orbit Eight', '2020-06-19')], [P(6, 'Orbit Ten', '')]),
    S('4', 'Bell Harbour', ['The Last Lighthouse', 'Harbour of Bells'], [], [], 'Drama/Bell Harbour'),
    dict(key='5', name='Tidewater', saga='Tidewater Universe', have=[], missing=[P(7, 'Tidewater', '2012-04-01'), P(8, 'Tidewater Rising', '2015-04-01')], soon=[], place='Action/Tidewater Universe/Tidewater (first cast)', new=True, suggest='Tidewater (first cast)')],
    shows=[dict(id=show_of('Station Zero'), fresh=True, last=[4, 6, '2026-12-19', ''], next=[4, 7, '2027-01-02', ''], missing=[dict(season=4, eps=None, count=6)]),
           dict(id=show_of('Cold Ember'), fresh=False, last=[3, 8, '2025-02-01', ''], next=None, missing=[dict(season=3, eps=None, count=8)])])
T = lambda title, date, vote, genres, plot, like=(): dict(title=title, date=date, vote=vote, votes=900, genres=genres, poster='', plot=plot, like=list(like))
out['ideas'] = dict(checked='2026-12-26T09:00:00', titles={
    'movie1': T('The Paper Submarine', '2025-03-14', 7.9, [16], 'A girl folds a boat that can really dive, and follows a lost whale home.', ['Kingdom of Kites', 'Seven Lanterns']),
    'movie2': T('Clockwork Orchard', '2024-10-02', 7.6, [16], 'Every tree in the valley bears one ticking apple. One of them stops.', ['Seven Lanterns']),
    'movie3': T('Low Orbit', '2025-08-22', 7.2, [878], 'Two mechanics share one spacesuit and forty minutes of air.', ['Orbit Nine']),
    'movie4': T('Harbour Lights', '2023-11-17', 7.8, [18], 'The last ferry pilot of an island learns who has been paying for the lamp.', ['Harbour of Bells', 'The Last Lighthouse']),
    'movie5': T('The Quiet Signal', '2026-05-08', 7.4, [878], 'A radio station receives its own broadcast, one day early.', ['Orbit Nine', 'Neon Harbor']),
    'movie6': T('Midnight Cartographers', '2026-09-18', 8.1, [12], 'They draw the maps of a city that moves at night.', ['Neon Harbor']),
    'tv7': T('Salt Line', '2025-01-10', 8.0, [18], 'A coast guard crew keeps finding the same empty boat.', ['Station Zero'])},
    groups=[dict(key='you', name='For you', part='', items=['movie1', 'movie6', 'movie4', 'movie5', 'movie3', 'movie2']), dict(key='new', name='New releases', part='', items=['movie6', 'movie5', 'movie3', 'movie1']), dict(key='tv', name='TV shows', part='', items=['tv7']),
            dict(key='genre-16', name='Animated', part='Genres', items=['movie1', 'movie2']), dict(key='genre-878', name='Science Fiction', part='Genres', items=['movie5', 'movie3'])])
for k, t in out['ideas']['titles'].items():
    t['poster'] = f'art/i{k}.jpg'   # drawn once, kept in docs/demo/art
for t, c in (('Neon Harbor', 'Neon Harbor Collection'), ('Seven Lanterns', 'The Lantern Stories Collection'), ('Kingdom of Kites', 'The Lantern Stories Collection'), ('Orbit Nine', 'Orbit Collection')):
    next(m for m in out['movies'] if m['title'] == t)['collection'] = c
text = json.dumps(out, ensure_ascii=False)
assert not any(w in text for w in ('C:\\', 'Users', 'AppData', 'N:')), 'a path from this PC got in'
(HERE / 'demo.json').write_text(text, 'utf8'); print(len(text) // 1024, 'KB,', len(list(OUT.iterdir())), 'pictures,', sum(f.stat().st_size for f in OUT.iterdir()) // 1024, 'KB')
