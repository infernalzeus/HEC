"""Install the finished file like a user, press Update against a pretend release that holds the same file, and see that the program comes back.
Usage: update_smoke.py path-to-installer-file. Needs nothing from GitHub and publishes nothing."""
import functools, hashlib, http.server, json, os, shutil, subprocess, sys, tempfile, threading, time, urllib.request
from pathlib import Path
file, home = Path(sys.argv[1]).resolve(), Path(tempfile.mkdtemp()).resolve()


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


web = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(home)))
threading.Thread(target=web.serve_forever, daemon=True).start()
site = f'http://127.0.0.1:{web.server_port}/'
shutil.copy(file, home / file.name)
asset = dict(name=file.name, size=file.stat().st_size, browser_download_url=site + file.name, digest='sha256:' + hashlib.sha256(file.read_bytes()).hexdigest())
(home / 'releases.json').write_text(json.dumps([dict(tag_name='v99.0.0', draft=False, prerelease=False, body='- a test', assets=[asset])]))
env = dict(os.environ, HEC_PRIVATE=str(home / 'private'), HEC_RELEASES=site + 'releases.json', HEC_RELEASE_FILES=site)
if not os.environ.get('CI'):   # on somebody's own computer: stand-in folders, never the real desktop
    env['HEC_SHORTCUTS'] = str(home / 'shortcuts')
if os.name == 'nt':
    subprocess.run([str(file), '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/DIR={home / "HEC"}'], check=True, env=env)
    exe = home / 'HEC/HEC.exe'
elif sys.platform == 'darwin':
    disk = home / 'disk'
    disk.mkdir()
    subprocess.run(['hdiutil', 'attach', '-nobrowse', '-readonly', '-mountpoint', str(disk), str(file)], check=True)
    subprocess.run(['ditto', str(next(disk.glob('*.app'))), str(home / 'Home Entertainment Center.app')], check=True)
    subprocess.run(['hdiutil', 'detach', str(disk)], check=True)
    exe = home / 'Home Entertainment Center.app/Contents/MacOS/HEC'
else:
    subprocess.run(['tar', '-xzf', str(file), '-C', str(home)], check=True)
    exe = home / 'HEC/HEC'


def call(path, body=None):
    for port in range(8790, 8801):
        try:
            r = urllib.request.Request(f'http://127.0.0.1:{port}/api/{path}', None if body is None else json.dumps(body).encode(), {'X-HEC': '1', 'Content-Type': 'application/json'})
            return json.load(urllib.request.urlopen(r, timeout=10))
        except urllib.error.HTTPError as e:
            raise SystemExit(f'{path}: {e.read()}')
        except OSError:
            pass


def wait(test, seconds):
    end = time.time() + seconds
    while time.time() < end:
        s = call('status')
        if s and test(s):
            return s
        time.sleep(.5)
    raise SystemExit(f'gave up waiting; last answer: {call("status")}')


subprocess.Popen([str(exe), '--no-browser'], env=env)
first = wait(lambda s: str(home) in s['folder'], 60)['started']
call('lists', dict(films={'0123456789abcdef0123': {'rating': '88'}}, wishes=[]))
cuts = lambda s: {x['key']: x['on'] for x in s}
if os.name == 'nt' and os.environ.get('CI'):
    assert cuts(call('shortcuts'))['desktop'], 'the installer made no desktop shortcut, or the app does not see it'
for k in cuts(call('shortcuts')):
    for on in (True, False):
        assert cuts(call('shortcuts', dict(key=k, on=on)))[k] is on, (k, on)
call('shortcuts', dict(key='startup', on=True))
print('shortcuts before the update:', cuts(call('shortcuts')))
print('offered:', call('update/check', {}))
call('update/run', {})
s = wait(lambda s: s['started'] != first or s['update'].get('error'), 120)
if s['started'] == first:
    raise SystemExit('the update stopped: ' + s['update']['error'])
assert call('state')['lists']['films']['0123456789abcdef0123']['rating'] == '88', 'the rating is gone'
after = cuts(call('shortcuts'))
print('shortcuts after the update:', after)
assert after == {k: k == 'startup' for k in after}, 'the update brought back or lost a shortcut'
call('shortcuts', dict(key='startup', on=False))
print('updated, open again, rating kept')
call('quit', {})
