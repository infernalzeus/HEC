"""Regression tests using only temporary media names and local snapshots."""
import datetime
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import shelf


class ReviewTests(unittest.TestCase):
    def test_what_the_page_gets_can_be_sent(self):
        """The version is plain text such as 1.2.0, never something the page cannot receive."""
        sent = json.loads(json.dumps({'release': shelf.APP_VERSION}))
        self.assertRegex(sent['release'], r'^\d+\.\d+\.\d+$')

    def test_mixed_folder_and_disconnected_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = root / 'private'
            src = dict(id='queue', serial='TEST', path='Incoming', label='Downloads',
                       kind='film', review=True, sections=False)
            live = {'TEST': dict(root=str(root), label='Test', letter='R:')}
            names = [
                'Single (2020).mkv', 'Nested/Deep/Alone (2008).mp4',
                'Anime pack/Orbit/001-480.mp4', 'Anime pack/Orbit/002-360.mp4',
                'Anime pack/Orbit/Standalone (2001).mp4',
                'Nebula.S01E03.mkv', 'Other/Nebula.S02E01.mkv',
                'YouTube/Artist/Clip.mp4', 'Random/Season 1/01.mp4',
                'Random/Season 1/02.mp4', 'Collection/Drama 2 (2010).mkv',
            ]
            for name in names:
                file = root / src['path'] / name
                file.parent.mkdir(exist_ok=True, parents=True)
                file.touch()
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), \
                    patch.object(shelf, 'volume', return_value=('TEST', 'Test')):
                shelf.save_sources([src])
                raw = shelf.scan(src, live)
                shelf.record_scan({}, src, raw, {})
                state = shelf.App().state()
                self.assertFalse(state['sources'][0]['connected'])
                films, videos, groups = state['movies'], state['videos'], state['groups']
                self.assertEqual({m['file'] for m in films}, {Path(names[i]).name for i in (0, 1, 4, 10)})
                self.assertEqual({g['name']: g['count'] for g in groups if g['kind'] == 'show'},
                                 {'Orbit': 2, 'Nebula': 2, 'Random': 2})
                self.assertEqual([v['ep'] for v in videos if v['group'] == 'Orbit'], [1, 2])
                self.assertEqual([v['file'] for v in videos if v['kind'] == 'content'], ['Clip.mp4'])
                self.assertEqual({m['id'] for m in films + videos}, {m['id'] for m in raw})
                self.assertTrue(all(m['review'] for m in films + videos + groups))
                self.assertEqual(len(films) + len(videos), len(names))

    def test_nothing_is_scanned_until_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, private = Path(tmp), Path(tmp) / 'private'
            (root / 'Films').mkdir()
            (root / 'Films' / 'One (2001).mkv').touch()
            src = dict(id='films', serial='TEST', path='Films', label='Films', kind='film', sections=False)
            live = {'TEST': dict(root=str(root), label='Test', letter='R:')}
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), \
                    patch.object(shelf, 'volume', return_value=('TEST', 'Test')), patch.object(shelf, 'drives', return_value=live):
                shelf.save_sources([src])
                app = shelf.App()
                with patch.object(shelf, 'scan', side_effect=AssertionError('scanned')), \
                        patch.object(shelf, 'read_media', side_effect=AssertionError('read')):
                    app.check()  # what start-up and the 10-second drive check do
                self.assertEqual(app.connected, {'films'})
                self.assertEqual(app.state()['movies'], [])
                app.poll(['films'])  # what the Scan button does
                self.assertEqual([m['title'] for m in app.state()['movies']], ['One'])

    def library_of(self, names, minutes=None, meta=None):
        """Scan made-up files in a Review folder; `minutes` gives lengths by file name."""
        with tempfile.TemporaryDirectory() as tmp:
            root, private = Path(tmp), Path(tmp) / 'private'
            src = dict(id='queue', serial='TEST', path='Incoming', label='Downloads', kind='film', review=True, sections=False)
            for name in names:
                file = root / 'Incoming' / name
                file.parent.mkdir(exist_ok=True, parents=True)
                file.touch()
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), \
                    patch.object(shelf, 'volume', return_value=('TEST', 'Test')):
                shelf.save_sources([src])
                raw = shelf.scan(src, {'TEST': dict(root=str(root), label='Test', letter='R:')})
                shelf.record_scan({}, src, raw, {})
                media = {r['id']: dict(GB=r['GB'], minutes=(minutes or {}).get(r['file'], 24)) for r in raw}
                shelf.save('media.json', media)
                state = shelf.App().state()
                todo = []
                if meta is not None:
                    shows = {g['name']: g['id'] for g in state['groups'] if g['kind'] == 'show'}
                    matches = {shows[k]: v for k, v in meta.items()}
                    todo = shelf.media_todo(shelf.load_inventory(), media, {'match': matches, 'manual': {}, 'movies': {}, 'shows': {}}, {'queue'})
                return state, todo

    def test_numbered_files_are_episodes_but_film_series_stay_films(self):
        names = [f'Comet Club/Comet Club {i:02}.mkv' for i in range(1, 5)] + [f'Harbour/harbour{i}.avi' for i in range(1, 4)]
        state, _ = self.library_of(names, {f'harbour{i}.avi': 118 for i in range(1, 4)})
        self.assertEqual({g['name']: g['count'] for g in state['groups'] if g['kind'] == 'show'}, {'Comet Club': 4})
        self.assertEqual(len(state['movies']), 3)

    def test_film_titles_are_cleaned(self):
        state, _ = self.library_of(['Quiet.River.2009.720p.BluRay.x264-GROUP.mkv'], {'Quiet.River.2009.720p.BluRay.x264-GROUP.mkv': 101})
        self.assertEqual([(m['title'], m['year']) for m in state['movies']], [('Quiet River', '2009')])

    def test_show_without_a_poster_gets_one_picture(self):
        names = [f'Comet Club/Comet Club {i:02}.mkv' for i in range(1, 5)]
        self.assertEqual(self.library_of(names, meta={})[1], [])
        todo = self.library_of(names, meta={'Comet Club': 0})[1]
        self.assertEqual([(r['ep'], thumb) for r, thumb in todo], [(1, True)])


class LookupTests(unittest.TestCase):
    def fetch(self, rows, details, scores):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), \
                patch.object(shelf, 'load_keys', return_value={'tmdb': 'x', 'omdb': 'x'}), \
                patch.object(shelf, 'find_match', side_effect=lambda r: int(r['id'])), \
                patch.object(shelf, 'movie_details', side_effect=details), patch.object(shelf, 'omdb_scores', side_effect=scores):
            result = shelf.enrich(rows)
            shelf.set_match('99', 5)
            return result, shelf.load_meta()

    def test_score_limit_keeps_posters_coming(self):
        rows = [dict(id=str(i), title=f'Film {i}', review=True) for i in range(1, 9)]
        limit = shelf.KeyProblem('limit')
        (done, failed, note), meta = self.fetch(rows, lambda mid, light=False: dict(tmdb_id=mid, imdb_id='tt1'), lambda _: (_ for _ in ()).throw(limit))
        self.assertEqual((done, failed, note), (8, 0, 'limit'))
        self.assertEqual(len(meta['movies']), 8)
        self.assertEqual(meta['manual'], {'99': 5})  # setting a match by hand works during the limit too


class CommentTests(unittest.TestCase):
    """The comment archive: every comment and reply kept once by its YouTube ID, nothing expires."""

    @staticmethod
    def fake_youtube(store):
        def c(cid, text, likes=0, when='2024-01-01T00:00:00Z'):
            return dict(id=cid, snippet=dict(authorDisplayName='Viewer ' + cid, textDisplay=text, likeCount=likes,
                                             publishedAt=when, updatedAt=when))

        def ask(key, endpoint, **q):
            if endpoint == 'commentThreads':
                threads = [dict(snippet=dict(topLevelComment=c(t, store['text'].get(t, 'Comment ' + t), store['likes'].get(t, 1)),
                                             totalReplyCount=store['replies'].get(t, 0)),
                                replies=dict(comments=[c(f'{t}.r{k}', 'Reply') for k in range(min(5, store['replies'].get(t, 0)))]))
                           for t in store['threads']]
                page = int(q.get('pageToken') or 0)
                part = threads[page * 2:page * 2 + 2]
                return dict(items=part, **({'nextPageToken': str(page + 1)} if page * 2 + 2 < len(threads) else {}))
            if endpoint == 'comments':
                n = store['replies'][q['parentId']]
                return dict(items=[c(f"{q['parentId']}.r{k}", 'Reply') for k in range(n)])
            if endpoint == 'videos':
                return dict(items=[dict(statistics=dict(commentCount=str(len(store['threads']) + sum(store['replies'].values()))))])
            raise AssertionError(endpoint)
        return ask

    def test_a_stopped_fetch_keeps_what_it_has_and_goes_on_later(self):
        store = dict(threads=list('abcdef'), replies={'a': 9, 'e': 8}, text={}, likes={})
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), \
                patch.object(shelf, 'find_row', return_value={'kind': 'content', 'src': 's', 'title': 'Clip'}), \
                patch.object(shelf, 'load_keys', return_value={'youtube': 'x'}), \
                patch.object(shelf, 'youtube_request', side_effect=self.fake_youtube(store)) as ask:
            shelf.save('media.json', {'v': {'url': 'https://www.youtube.com/watch?v=abcdefghijk'}})
            halt, told = [], []
            def progress(**k):
                told.append(k['new']); halt.append(1)      # pressed right after the first page came in
            part = shelf.archive_comments('v', stop=lambda: bool(halt), progress=progress, pause=0)
            self.assertFalse(part['finished'])
            self.assertEqual(shelf.comment_page('v')['counts'], dict(comments=2, replies=5, gone=0))      # saved at once: two comments and the five replies YouTube includes
            self.assertEqual(told[0], 7)
            rest = shelf.archive_comments('v', pause=0)
            self.assertTrue(rest['finished']); self.assertEqual(rest['total'], 23)
            self.assertEqual(shelf.comment_page('v')['counts'], dict(comments=6, replies=17, gone=0))      # nothing skipped, also not the replies that were cut off
            calls = ask.call_count; shelf.archive_comments('v', pause=0); self.assertEqual(ask.call_count - calls, 1)

    def test_archive_keeps_everything_once(self):
        store = dict(threads=['a', 'b', 'c'], replies={'b': 2, 'c': 12}, text={}, likes={})
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), \
                patch.object(shelf, 'find_row', return_value={'kind': 'content', 'src': 's', 'title': 'Clip'}), \
                patch.object(shelf, 'load_keys', return_value={'youtube': 'x'}), \
                patch.object(shelf, 'youtube_request', side_effect=self.fake_youtube(store)) as ask:
            shelf.save('media.json', {'v': {'url': 'https://www.youtube.com/watch?v=abcdefghijk'}})
            first = shelf.archive_comments('v', pause=0)
            self.assertEqual(first['new'], 3 + 2 + 12)          # all comments and every reply, even past the 5 YouTube includes
            page = shelf.comment_page('v')
            self.assertEqual(page['counts'], dict(comments=3, replies=14, gone=0))
            self.assertEqual(len([t for t in page['comments'] if t['id'] == 'c'][0]['reply_list']), 12)
            # nothing new: one request, no duplicates
            calls = ask.call_count
            again = shelf.archive_comments('v', pause=0)
            self.assertEqual((again['new'], ask.call_count - calls), (0, 1))
            # an edit is kept as history, likes update, a deleted comment is marked, not lost
            store['text']['a'] = 'Comment a, edited'; store['likes']['a'] = 50; store['threads'].remove('b')
            full = shelf.archive_comments('v', full=True, pause=0)
            self.assertEqual(full['edited'], 1)
            page = shelf.comment_page('v')
            self.assertEqual(page['counts']['gone'], 3)            # comment b and its two replies
            self.assertEqual(page['comments'][0]['id'], 'a')      # most liked first
            self.assertEqual(page['comments'][0]['text'], 'Comment a, edited')
            self.assertEqual(page['comments'][0]['edited'], 1)
            self.assertEqual(shelf.comment_page('v', q='Comment b')['total'], 1)   # removed ones stay searchable
            self.assertEqual(shelf.comment_page('v', q='Reply')['total'], 2)       # a match in a reply finds its thread

    def test_old_sampler_file_is_imported_once(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), \
                patch.object(shelf, 'find_row', return_value={'kind': 'content', 'src': 's'}):
            shelf.save('media.json', {'v': {'url': 'https://www.youtube.com/watch?v=abcdefghijk'}})
            shelf.save('comments.json', {'abcdefghijk:time': [dict(time=1, comments=[dict(author='A', text='Hi', likes=2)])] * 2})
            shelf.import_old_comments()
            self.assertFalse((Path(tmp) / 'comments.json').exists())
            self.assertTrue((Path(tmp) / 'comments.json.imported').exists())
            self.assertEqual(shelf.comment_page('v')['counts']['comments'], 1)


class RatingScaleTests(unittest.TestCase):
    def test_episode_scores_are_fetched_once_a_season_and_kept(self):
        calls = []

        def omdb(imdb_id, key, **more):
            calls.append(more)
            if more.get('Season') == 2:
                raise shelf.KeyProblem('daily limit')
            return {'Response': 'True', 'Episodes': [{'Episode': '1', 'imdbRating': '8.4'}, {'Episode': '2', 'imdbRating': 'N/A'}]} if more else {'Response': 'True', 'imdbRating': '9.0'}
        old = {'tmdb_id': 7, 'tmdb_title': 'Comet Club', 'imdb_id': 'tt1', 'omdb': True, 'eps': {'1': {'1': ['a', '', '']}, '2': {}}}   # saved before scores existed
        new = dict(old, eps={'1': {'1': ['a', '', '', 7.9], '2': ['b', '', '', 7.1]}, '2': {}})
        group = {'id': 'g', 'name': 'Comet Club', 'seasons': [1, 2]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), patch.object(shelf, 'load_keys', return_value={'omdb': 'k'}), \
                patch.object(shelf, 'omdb_get', side_effect=omdb), patch.object(shelf, 'show_details', return_value=new):
            shelf.save('metadata.json', {'movies': {}, 'shows': {'7': old}, 'match': {'g': 7}, 'manual': {}})
            _, _, note = shelf.enrich([], shows=[group])
            got = shelf.load_meta()['shows']['7']
            self.assertEqual(got['ep_imdb'], {'1': {'1': '8.4'}})   # season 2 hit the limit, so it stays due
            self.assertIn('limit', note)
            self.assertEqual(got['eps']['1']['2'][3], 7.1)
            self.assertTrue(shelf.scores_due(got, [1, 2], True))
            self.assertFalse(shelf.scores_due(got, [1], True))
            calls.clear()
            shelf.enrich([], shows=[group])
            self.assertEqual(calls, [{'Season': 2}])   # season 1 is not asked for again

    def test_a_title_without_an_imdb_page_is_not_looked_up_for_ever(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), patch.object(shelf, 'load_keys', return_value={'omdb': 'k'}), \
                patch.object(shelf, 'omdb_get', side_effect=AssertionError('nothing to ask for')):
            shelf.save('metadata.json', {'movies': {'5': {'tmdb_id': 5, 'tmdb_title': 'Quiet Comet', 'imdb_id': ''}}, 'shows': {}, 'match': {'m': 5}, 'manual': {}})
            self.assertEqual(shelf.enrich([{'id': 'm', 'title': 'Quiet Comet', 'year': ''}])[0], 0)

    def test_old_ratings_become_out_of_100_once(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)):
            shelf.save('lists.json', dict(films={'a': dict(rating='8'), 'b': dict(rating='10'), 'c': dict(status='Watched'), 'd': dict(rating='x')}, wishes=[]))
            shelf.ratings_to_100()
            films = shelf.read('lists.json', {})['films']
            self.assertEqual((films['a']['rating'], films['b']['rating'], films['d']['rating']), ('80', '100', 'x'))
            self.assertNotIn('rating', films['c'])
            self.assertEqual(shelf.read('lists.before-100.json', {})['films']['a']['rating'], '8')
            shelf.ratings_to_100()   # a second start changes nothing: 80 stays 80
            self.assertEqual(shelf.read('lists.json', {})['films']['a']['rating'], '80')


class CarryTests(unittest.TestCase):
    def test_renamed_and_replaced_files_keep_your_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); disk, private = tmp / 'disk', tmp / 'private'
            live = {'L1': dict(serial='L1', root=str(disk), label='Films', letter='L:')}
            sources = [dict(id='L1:Movies', serial='L1', path='Movies', label='Movies', kind='film', sections=False),
                       dict(id='L1:TV', serial='L1', path='TV', label='TV', kind='show', sections=False),
                       dict(id='L1:YT', serial='L1', path='YT', label='YT', kind='content', sections=False)]
            files = {'Movies/Quiet River (2009) 720p.mkv': b'a' * 700, 'Movies/Old Name (1999).mkv': b'b' * 811, 'Movies/Two Cuts (2001).mkv': b'c' * 555, 'Movies/Stays (2002).mkv': b's' * 91,
                     'TV/Comet Club/S1/Comet Club S01E01.mkv': b'd' * 301, 'TV/Comet Club/S1/Comet Club S01E02.mkv': b'e' * 302, 'YT/Some Channel/Clip one.mp4': b'f' * 403}

            def put(name, data):
                f = disk / name; f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(data)
            for n, d in files.items():
                put(n, d)
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), patch.object(shelf, 'drives', return_value=live), \
                    patch.object(shelf, 'have_ffmpeg', return_value=False), patch.object(shelf, 'volume', return_value=('L1', 'Films')):
                shelf.save_sources(sources)
                app = shelf.App(); app.check(); app.scan(shelf.load_sources())
                find = lambda st, text: next(x for x in st['movies'] + st['videos'] if text in x['file'])
                st = app.state()
                river, old, cuts, stays, e1, clip = (find(st, t) for t in ('Quiet', 'Old Name', 'Two Cuts', 'Stays', 'S01E01', 'Clip one'))
                (private / 'art').mkdir(exist_ok=True); (private / 'art' / f"t{clip['id']}.jpg").write_bytes(b'jpg')
                shelf.save('lists.json', {'films': {river['id']: {'rating': '91', 'fav': True, 'status': 'Watched'}, old['id']: {'notes': 'mine'}, cuts['id']: {'rating': '50'}, stays['id']: {'rating': '60'},
                                                    e1['id']: {'status': 'Watched'}, e1['gid']: {'rating': '80'}, e1['gid'] + '~s1': {'fav': True}, clip['gid']: {'rating': '70'}, clip['id']: {'rating': '71'}}, 'wishes': []})
                shelf.save('metadata.json', {'match': {river['id']: 5, old['id']: 6, e1['gid']: 7}, 'manual': {old['id']: 6}, 'movies': {}, 'shows': {}})
                shelf.save('media.json', {clip['id']: {'GB': clip['GB'], 'url': 'https://youtu.be/abcdefghijk', 'thumb': 'yes'}, river['id']: {'GB': river['GB'], 'h': 720, 'w': 1280}})
                (disk / 'Movies/Quiet River (2009) 720p.mkv').unlink(); put('Movies/Quiet River (2009) 2160p.mkv', b'z' * 999)      # a better version
                (disk / 'Movies/Old Name (1999).mkv').rename(disk / 'Movies/New Name.mkv')                                        # renamed
                (disk / 'Movies/Two Cuts (2001).mkv').unlink(); put('Movies/A/Two Cuts (2001).mkv', b'1' * 21); put('Movies/B/Two Cuts (2001).mkv', b'2' * 22)   # not clear which
                (disk / 'TV/Comet Club').rename(disk / 'TV/Comet Club (2010)'); (disk / 'YT/Some Channel').rename(disk / 'YT/Channel, new name')
                app.scan(shelf.load_sources()); st = app.state()
                films, meta, media = shelf.read('lists.json', {})['films'], shelf.load_meta(), shelf.read('media.json', {})
                river2, new, e, c = find(st, '2160p'), find(st, 'New Name'), find(st, 'S01E01'), find(st, 'Clip one')
                self.assertEqual(films[river2['id']], {'rating': '91', 'fav': True, 'status': 'Watched'})
                self.assertEqual(meta['match'][river2['id']], 5)
                self.assertNotIn(river2['id'], media)            # another file: its length and picture size are read again
                self.assertEqual((films[new['id']], meta['manual'][new['id']]), ({'notes': 'mine'}, 6))
                self.assertEqual((films[e['id']], films[e['gid']], films[e['gid'] + '~s1'], meta['match'][e['gid']]), ({'status': 'Watched'}, {'rating': '80'}, {'fav': True}, 7))
                self.assertEqual((films[c['id']], films[c['gid']], media[c['id']]['url']), ({'rating': '71'}, {'rating': '70'}, 'https://youtu.be/abcdefghijk'))
                self.assertTrue((private / 'art' / f"t{c['id']}.jpg").exists())
                self.assertEqual((films[cuts['id']], films[stays['id']]), ({'rating': '50'}, {'rating': '60'}))   # two candidates: nothing is guessed, nothing is lost
                self.assertEqual([x['id'] for x in st['missing']], [cuts['id']])
                app.scan(shelf.load_sources()); self.assertEqual(shelf.read('lists.json', {})['films'], films)    # a second scan changes nothing


class AddedTests(unittest.TestCase):
    def test_a_file_with_an_old_date_is_new_when_first_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp); disk, private = tmp / 'disk', tmp / 'private'
            live = {'L1': dict(serial='L1', root=str(disk), label='Films', letter='L:')}
            (disk / 'Movies').mkdir(parents=True)
            put = lambda name, data: (disk / 'Movies' / name).write_bytes(data)
            put('First (2001).mkv', b'a' * 10); put('Second (2002).mkv', b'b' * 11)
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), patch.object(shelf, 'drives', return_value=live), \
                    patch.object(shelf, 'have_ffmpeg', return_value=False), patch.object(shelf, 'volume', return_value=('L1', 'Films')):
                shelf.save_sources([dict(id='L1:Movies', serial='L1', path='Movies', label='Movies', kind='film', sections=False)])
                app = shelf.App(); app.check()
                look = lambda: (app.scan(shelf.load_sources()), {r['title']: r['added'] for r in app.state()['movies']})[1]
                with patch.object(shelf, 'now', return_value='2030-01-01T10:00:00'):
                    one = look(); self.assertEqual(len(one['First']), 10)      # a first scan can only go by the files' own dates
                put('Copied (1999).mkv', b'c' * 12)
                with patch.object(shelf, 'now', return_value='2030-02-01T10:00:00'):
                    self.assertEqual(look(), one | {'Copied': '2030-02-01T10:00:00'})
                (disk / 'Movies/Copied (1999).mkv').rename(disk / 'Movies/Better name (1999).mkv')
                (disk / 'Movies/First (2001).mkv').unlink(); put('First (2001) 2160p.mkv', b'd' * 40)
                with patch.object(shelf, 'now', return_value='2030-03-01T10:00:00'):
                    want = {'First': one['First'], 'Second': one['Second'], 'Better name': '2030-02-01T10:00:00'}
                    self.assertEqual(look(), want); self.assertEqual(look(), want)      # neither a new name nor a better version is a new film


class SeriesFolderTests(unittest.TestCase):
    def test_a_folder_named_after_the_series_does_not_make_every_film_the_first_one(self):
        world = [dict(id=11, title='Star Wars', release_date='1977-05-25', popularity=90), dict(id=1891, title='The Empire Strikes Back', release_date='1980-05-20', popularity=10),
                 dict(id=140607, title='Star Wars: The Force Awakens', release_date='2015-12-15', popularity=10), dict(id=5, title='Kingdom of Heaven', release_date='2005-05-03')]
        find = lambda title, alt: shelf.find_match(dict(title=title, alt=alt, year=''))
        with patch.object(shelf, 'tmdb_get', side_effect=lambda path, **k: {'results': [m for m in world if shelf.norm(k['query']) in shelf.norm(m['title'])]}):
            self.assertEqual(find('Star Wars EPISODE V -THE EMPIRE STRIKES BACK', 'Star Wars'), 1891)
            self.assertEqual(find('Star Wars The Force Awakens', 'Star Wars'), 140607)
            self.assertEqual(find('Kingdom Of Heaven Part1', 'Kingdom Of Heaven'), 5)      # here the folder does name the film


class IdeaTests(unittest.TestCase):
    def test_suggestions_come_from_what_you_own_and_like(self):
        today = datetime.date.today(); late, early = (today - datetime.timedelta(40)).isoformat(), '2010-01-01'
        hit = lambda n, title, date=early, genre=16, votes=5000: dict(id=n, title=title, release_date=date, vote_average=8, vote_count=votes, genre_ids=[genre], overview='x' * 400)
        films = [dict(id=f'f{n}', tmdb_id=n, tmdb_title=f'Mine {n}', title=f'Mine {n}', review=n == 9) for n in (1, 2, 3, 4, 5, 9)]

        def tmdb(path, **k):
            if path.startswith('movie/'):
                n = int(path[6:])
                return dict(genres=[{'id': 16}], production_companies=[{'id': 3}, {'id': 999}], credits={'crew': [dict(id=7, name='A Director', job='Director')]},
                            recommendations={'results': [hit(50, 'Liked by one')] if n == 1 else [hit(51, 'Liked by two'), hit(9, 'In Review'), hit(2, 'Mine 2')]})
            if path.startswith('person/'):
                return {'crew': [dict(hit(60 + n, f'Directed {n}'), job='Director') for n in range(4)] + [dict(hit(70, 'Only wrote'), job='Writer')]}
            if 'with_companies' in k:
                return {'results': [hit(80 + n, f'Studio {n}') for n in range(3)]}
            return {'results': [hit(90, 'Brand new', late), hit(91, 'Not out', '2999-01-01'), hit(92, 'Nobody saw it', late, votes=3)]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), patch.object(shelf, 'library', return_value=(films, [], [])), patch.object(shelf, 'tmdb_get', side_effect=tmdb) as asked:
            self.assertEqual(shelf.ideas(films, [], {})['groups'], [])      # nothing before you ask
            shelf.look_up_ideas(); n = asked.call_count
            of = lambda marks: {g['name']: [out['titles'][k]['title'] for k in g['items']] for out in [shelf.ideas(films, [], marks)] for g in out['groups']}
            plain = of({})
            self.assertEqual(plain['Animated'], ['Liked by two', 'Liked by one', 'Brand new'])
            self.assertEqual(plain['Pixar'], ['Studio 0', 'Studio 1', 'Studio 2']); self.assertEqual(plain['A Director'], [f'Directed {n}' for n in range(4)])
            self.assertEqual(of({f'f{n}': {'rating': '10'} for n in (2, 3, 4, 5)} | {'f1': {'rating': '100', 'fav': True}})['Animated'][0], 'Liked by one')      # your ratings decide the order
            shelf.look_up_ideas(); self.assertEqual(asked.call_count - n, 4)      # films already asked about this month are not asked again


class UpdateTests(unittest.TestCase):
    def test_only_a_newer_file_for_this_system_that_matches_its_fingerprint(self):
        import hashlib, http.server, functools, threading
        with tempfile.TemporaryDirectory() as tmp:
            web = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=tmp))
            threading.Thread(target=web.serve_forever, daemon=True).start(); site = f'http://127.0.0.1:{web.server_port}/'
            name, data = shelf.release_file(), b'program' * 999; (Path(tmp) / name).write_bytes(data)
            asset = dict(name=name, size=len(data), browser_download_url=site + name, digest='sha256:' + hashlib.sha256(data).hexdigest())
            rel = lambda tag, assets=(asset,), **k: dict(tag_name=tag, draft=False, prerelease=False, body='', assets=list(assets)) | k
            with patch.object(shelf, 'FILES_AT', site), patch.object(http.server.SimpleHTTPRequestHandler, 'log_message', lambda *a: None):
                look = lambda *l: patch.object(shelf, 'http_json', return_value=list(l))
                with look(rel('v1.9.0'), rel('v1.10.0'), rel('v99.0.0', assets=()), rel('v98.0.0', prerelease=True), rel('v97.0.0', draft=True), rel('nightly')):
                    new = shelf.newest_release()
                    self.assertEqual((new['version'], new['newer']), ('1.10.0', True))      # 10 is more than 9; no file, drafts and tries do not count
                with look(rel('v' + shelf.APP_VERSION)):
                    self.assertFalse(shelf.newest_release()['newer'])
                self.assertEqual(shelf.download_release(new, tempfile.mkdtemp(dir=tmp)).read_bytes(), data)
                for change in (dict(sha='0' * 64), dict(sha=''), dict(size=5), dict(url='https://example.com/' + name)):
                    with self.assertRaises(ValueError):
                        shelf.download_release(new | change, tempfile.mkdtemp(dir=tmp))
            web.shutdown(); web.server_close()


class ShortcutTests(unittest.TestCase):
    @unittest.skipUnless(shelf.OS == 'win', 'the others are tried by installer/update_smoke.py')
    def test_shortcuts_are_found_made_once_and_only_ours_are_removed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', HEC_SHORTCUTS=tmp):
            on = lambda: {x['key']: x['on'] for x in shelf.shortcuts()}
            self.assertEqual(on(), dict(desktop=False, menu=False, startup=False))
            shelf.set_shortcut('desktop', True); made = shelf.shortcut_file('desktop')
            self.assertEqual(on(), dict(desktop=True, menu=False, startup=False))
            made.rename(made.with_name('My own name.lnk')); shelf.set_shortcut('desktop', True)
            other = made.with_name('Something else.lnk'); other.write_bytes(b'another program')
            self.assertEqual(sorted(x.name for x in made.parent.iterdir()), ['My own name.lnk', 'Something else.lnk'])
            shelf.set_shortcut('desktop', False)
            self.assertEqual([x.name for x in made.parent.iterdir()], ['Something else.lnk'])
            with self.assertRaises(ValueError):
                shelf.set_shortcut('../elsewhere', True)


class ChannelTests(unittest.TestCase):
    def test_channel_picture_comes_from_the_channel_the_folder_is_named_after(self):
        v = lambda gid, group, by, vid: dict(kind='content', gid=gid, group=group, by=by, url='https://youtu.be/' + vid if vid else '')
        a, b, c = 'aaaaaaaaaaa', 'bbbbbbbbbbb', 'ccccccccccc'
        self.assertEqual(shelf.channel_video([v('g', 'Orbit', 'Orbit Music', a), v('g', 'Orbit', 'Orbit Music', a), v('g', 'Orbit', 'Orbit', b)]), b)
        self.assertEqual(shelf.channel_video([v('g', 'Clips', 'One', a), v('g', 'Clips', 'One', b), v('g', 'Clips', 'Two', c)]), a)
        self.assertEqual(shelf.channel_video([v('g', 'Mix', 'One', a), v('g', 'Mix', 'Two', b)]), '')   # a mixed folder has no single picture
        self.assertEqual(shelf.channel_video([v('g', 'Old', '', '')]), '')

        def ask(key, endpoint, **q):
            ids = q['id'].split(',')
            return dict(items=[dict(id=i, snippet=dict(channelId='C' + i)) if endpoint == 'videos' else
                               dict(id=i, snippet=dict(title='Name', thumbnails=dict(high=dict(url='https://example.test/x.jpg')))) for i in ids])
        videos = [v('1' * 20, 'Orbit', 'Orbit', a), v('2' * 20, 'Mix', 'One', a), v('2' * 20, 'Mix', 'Two', b)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), patch.object(shelf, 'ART', Path(tmp) / 'art'), \
                patch.object(shelf, 'library', return_value=([], videos, [])), patch.object(shelf, 'youtube_request', side_effect=ask) as calls, \
                patch.object(shelf, 'fetch_art', side_effect=lambda url, name: 'art/' + name):
            self.assertEqual(shelf.channels_due(), {})   # no key, nothing to do
            shelf.save('keys.json', {'youtube': 'k' * 20})
            self.assertEqual(shelf.channel_pictures(), 1)
            self.assertEqual(shelf.load_meta()['channels']['1' * 20]['poster_file'], 'art/c' + '1' * 20 + '.jpg')
            self.assertEqual((shelf.channels_due(), calls.call_count), ({}, 2))   # asked once, then never again


class MoveTests(unittest.TestCase):
    def test_move_to_library_copies_checks_and_sets_originals_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            rev, lib, private = tmp / 'rev', tmp / 'lib', tmp / 'private'
            live = {'R1': dict(serial='R1', root=str(rev), label='Downloads', letter='R:'), 'L1': dict(serial='L1', root=str(lib), label='Films', letter='L:')}
            review = dict(id='R1:In', serial='R1', path='In', label='In', kind='film', review=True, sections=False)
            films = dict(id='L1:Movies', serial='L1', path='Movies', label='Movies', kind='film', sections=False)
            shows = dict(id='L1:TV', serial='L1', path='TV', label='TV Shows', kind='show', sections=False)
            (lib / 'Movies').mkdir(parents=True); (lib / 'TV').mkdir()
            names = {'Quiet River (2009)/Quiet River (2009).mkv': b'film' * 1000, 'Quiet River (2009)/Quiet River (2009).srt': b'subs',
                     'Comet Club/Comet Club S01E01.mkv': b'one' * 500, 'Comet Club/Comet Club S01E02.mkv': b'two' * 500,
                     'Other (2001).mkv': b'other'}
            for name, data in names.items():
                f = rev / 'In' / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(data)
            with patch.object(shelf, 'P', private), patch.object(shelf, 'ART', private / 'art'), \
                    patch.object(shelf, 'drives', return_value=live), patch.object(shelf, 'have_ffmpeg', return_value=False), \
                    patch.object(shelf, 'volume', side_effect=lambda root: next(((k, v['label']) for k, v in live.items() if str(root).startswith(v['root'])), (None, ''))):
                shelf.save_sources([review, films, shows])
                app = shelf.App(); app.check(); app.scan(shelf.load_sources()); app.publish = lambda: None
                st = app.state()
                film = next(m for m in st['movies'] if m['title'] == 'Quiet River')
                show = next(g for g in st['groups'] if g['name'] == 'Comet Club')
                ep = next(v for v in st['videos'] if v['gid'] == show['id'])
                shelf.save('lists.json', {'films': {film['id']: {'decision': 'keep', 'rating': '9', 'notes': 'great'},
                                                    show['id']: {'decision': 'keep', 'rating': '7'}, show['id'] + '~s1': {'rating': '80'}, ep['id']: {'status': 'Watched'}}, 'wishes': []})
                plan = shelf.plan_moves([film['id'], show['id']])
                self.assertTrue(plan['ready'], plan['notes'])
                self.assertEqual(len(plan['files']), 3)
                app.run_moves([film['id'], show['id']])
                for _ in range(200):
                    if not app.moving['running']:
                        break
                    time.sleep(.05)
                self.assertFalse(app.moving.get('error'), app.moving['message'])
                self.assertEqual((lib / 'Movies/From Review/Quiet River (2009)/Quiet River (2009).mkv').read_bytes(), b'film' * 1000)
                self.assertTrue((lib / 'Movies/From Review/Quiet River (2009)/Quiet River (2009).srt').exists())
                self.assertTrue((lib / 'TV/Comet Club/Season 1/Comet Club S01E02.mkv').exists())
                self.assertFalse((rev / 'In/Quiet River (2009)/Quiet River (2009).mkv').exists())
                self.assertTrue((rev / 'In' / shelf.PARKED / 'Quiet River (2009)/Quiet River (2009).mkv').exists())  # set aside, not deleted
                self.assertTrue((rev / 'In/Other (2001).mkv').exists())  # not marked, not touched
                st = app.state()
                self.assertEqual([m['title'] for m in st['movies'] if m['review']], ['Other'])  # the set-aside folder is not scanned
                moved = next(m for m in st['movies'] if m['title'] == 'Quiet River' and not m['review'])
                new_show = next(g for g in st['groups'] if g['name'] == 'Comet Club' and not g['review'])
                lists = shelf.read('lists.json', {})['films']
                self.assertEqual(lists[moved['id']], {'rating': '9', 'notes': 'great'})
                self.assertEqual(lists[new_show['id']], {'rating': '7'})
                self.assertEqual(lists[new_show['id'] + '~s1'], {'rating': '80'})  # a season's rating follows its show
                self.assertNotIn(show['id'] + '~s1', lists)
                self.assertIn({'status': 'Watched'}, lists.values())
                self.assertNotIn(film['id'], lists)

    def test_nothing_moves_without_both_drives(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)), \
                patch.object(shelf, 'library', return_value=([dict(id='f', review=True, src='R1:In', folder='A', file='a.mkv', title='A', GB=1)], [], [])):
            shelf.save_sources([dict(id='R1:In', serial='R1', path='In', label='In', kind='film', review=True),
                                dict(id='L1:M', serial='L1', path='M', label='Movies', kind='film')])
            plan = shelf.plan_moves(['f'], live={})
            self.assertFalse(plan['ready'])
            self.assertIn('Connect the Review drive.', plan['notes'])
            with self.assertRaises(ValueError):
                shelf.App().run_moves(['f'])


class GapTests(unittest.TestCase):
    film = staticmethod(lambda i, tmdb, folder, review=False, **k: dict(id=i, tmdb_id=tmdb, folder=folder, review=review, title=i, year='2001', released='2001-01-01', **k))

    def look(self, known, films=(), videos=(), groups=()):
        with tempfile.TemporaryDirectory() as tmp, patch.object(shelf, 'P', Path(tmp)):
            shelf.save(shelf.GAPS, dict(dict(checked='2026-01-01T00:00:00', of_film={}, series={}, singles={}, shows={}), **known))
            return shelf.gaps(list(films), list(videos), list(groups))

    def test_series_you_started(self):
        known = dict(series={'5': dict(name='Harbor Collection', parts=[[1, 'Harbor', '2001-01-01'], [2, 'Harbor 2', '2004-01-01'], [3, 'Harbor 3', '2099-01-01'], [4, 'Harbor 4', '']]),
                             '6': dict(name='Unseen Collection', parts=[[9, 'Unseen', '2001-01-01']])})
        out = self.look(known, [self.film('a', 1, 'X/Harbor (2001)'), self.film('b', 1, 'In/Harbor', True)])['series']
        self.assertEqual([(s['name'], s['have'], [p['title'] for p in s['missing']], [p['title'] for p in s['soon']]) for s in out],
                         [('Harbor', ['a'], ['Harbor 2'], ['Harbor 3', 'Harbor 4'])])   # the Library copy counts first; a series you have nothing of is left out

    def test_part_waiting_in_review(self):
        known = dict(series={'5': dict(name='Harbor Collection', parts=[[1, 'Harbor', '2001-01-01'], [2, 'Harbor 2', '2004-01-01']])})
        one, two = self.film('a', 1, 'X/Harbor (2001)'), self.film('b', 2, 'In/Harbor 2', True)
        self.assertEqual([(s['have'], s['missing']) for s in self.look(known, [one, two])['series']], [(['a', 'b'], [])])   # nothing is missing, but one is still in Review
        self.assertEqual(self.look(known, [one, dict(two, review=False)])['series'], [])

    def test_saga_suggests_folders(self):
        known = dict(series={'558216': dict(name='Venom Collection', parts=[[1, 'Venom', '2018-01-01'], [2, 'Venom 2', '2021-01-01']]),
                             '556': dict(name='Spider-Man Collection', parts=[[3, 'Spider-Man', '2002-01-01']])})
        out = {s['key']: s for s in self.look(known, [dict(self.film('v', 1, 'ACTION/Marvel/Venom Trilogy (p)/Venom (2018)'), year='2018')])['series']}
        self.assertEqual((out['558216']['place'], out['558216']['new']), ('ACTION/Marvel/Venom Trilogy (p)', False))
        self.assertEqual((out['556']['place'], out['556']['new']), ('ACTION/Marvel/Spider-Man (Tobey Maguire)', True))
        self.assertEqual(self.look(known, [self.film('v', 1, 'ACTION/Venom (2018)')])['series'][0]['key'], '558216')   # no Marvel folder: only what was started

        for folder, want in (('ACTION/Marvel/Sony/Spidey old/Spider-Man (2002)', 'ACTION/Marvel/Sony/Spidey old'), ('ACTION/Marvel/Fox', 'ACTION/Marvel/Fox')):   # any name of your own is fine
            two = dict(series={'556': dict(name='Spider-Man Collection', parts=[[3, 'Spider-Man', '2002-01-01'], [4, 'Spider-Man 2', '2004-01-01']])})
            film = dict(self.film('s', 3, folder), year='2002', title='Spider-Man')
            self.assertEqual([(s['place'], s['new']) for s in self.look(two, [film])['series']], [(want, False)])

    def test_episodes(self):
        show = lambda **k: {'7': dict(dict(state='', last=[2, 3, '2020-01-01', ''], next=None, seasons={'1': [4, ''], '2': [8, ''], '3': [6, '']}), **k)}
        group = [dict(id='g', tmdb_id=7, review=False, kind='show')]
        eps = lambda *l: [dict(gid='g', season=s, ep=e, extra=False, file=f) for s, e, f in l]
        out = self.look(dict(shows=show()), (), eps((1, 1, 'S01E01-E02.mkv'), (1, 4, 'S01E04.mkv')), group)['shows']
        self.assertEqual(out[0]['missing'], [dict(season=1, eps=[3], count=1), dict(season=2, eps=None, count=3)])   # only what has aired
        odd = self.look(dict(shows=show()), (), eps((1, 30, 'Show 30.mkv')), group)
        self.assertEqual((odd['shows'], odd['odd']), ([], 1))   # numbered another way: say nothing rather than something wrong


if __name__ == '__main__':
    unittest.main()
