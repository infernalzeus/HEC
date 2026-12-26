"""Start the built program like a new user would, add a folder, scan it, save a rating, and quit. Usage: smoke.py path-to-program"""
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
exe, home = str(Path(sys.argv[1]).resolve()), Path(tempfile.mkdtemp()).resolve()
films = home / 'Films'
for n in ('Neon Harbor (2021)/Neon Harbor (2021) 1080p.mkv', 'Orbit Nine (2024)/Orbit Nine (2024) 2160p.mkv', 'Orbit Nine (2024)/._Orbit Nine (2024) 2160p.mkv'):
    (films / n).parent.mkdir(parents=True, exist_ok=True); (films / n).write_bytes(b'x' * 64)
env = dict(os.environ, HOME=str(home), LOCALAPPDATA=str(home / 'AppData')); env.pop('XDG_DATA_HOME', None)
if os.name == 'nt':
    env['HEC_DRIVES'] = json.dumps({'HOME': str(home)})

def call(path, body=None, port=[0]):
    for p in port if port[0] else range(8790, 8801):
        try:
            r = urllib.request.Request(f'http://127.0.0.1:{p}/api/{path}', None if body is None else json.dumps(body).encode(), {'X-HEC': '1', 'Content-Type': 'application/json'})
            out = json.load(urllib.request.urlopen(r, timeout=20)); port[0] = p; return out
        except urllib.error.HTTPError as e:
            raise SystemExit(f'{path}: {e.read()}')
        except OSError as e:
            err = e
    raise err

subprocess.Popen([exe, '--no-browser'], env=env)
for _ in range(60):
    try:
        folder = call('status')['folder']; break
    except OSError:
        time.sleep(.5)
print('data folder:', folder); assert str(home) in folder
print('drives:', [(d['serial'], d['label'], d['root']) for d in call('drives')])
call('sources', dict(serial='HOME', path='Films', label='Films', kind='film')); time.sleep(4)
s = call('state'); titles = sorted(m['title'] for m in s['movies']); print(s['os'], titles, [x['error'] for x in s['sources']]); assert titles == ['Neon Harbor', 'Orbit Nine']
call('lists', dict(films={s['movies'][0]['id']: {'rating': '88'}}, wishes=[])); assert call('excel', {})['ok']
call('quit', {}); time.sleep(3)
try:
    call('status'); raise SystemExit('still running')
except OSError:
    print('ends cleanly')
