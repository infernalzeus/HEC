"""Make docs/ (the web page and its demo) from the app itself. Run after changing index.html: python site/build.py"""
import json, re, shutil
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent; DOCS = ROOT / 'docs'; DEMO = DOCS / 'demo'
app, data = (ROOT / 'index.html').read_text('utf8'), (ROOT / 'site/demo.json').read_text('utf8')
data = json.dumps({**json.loads(data), 'release': re.search(r"^APP_VERSION = '([\d.]+)'", (ROOT / 'shelf.py').read_text('utf8'), re.M)[1]}, ensure_ascii=False)
js = (ROOT / 'site/demo.js').read_text('utf8').replace('/*DEMO*/null', data.replace('<', r'\u003c'), 1)
def once(text, a, b):
    assert a in text, a
    return text.replace(a, b, 1)
pill = '''<style>.demo-pill{position:fixed;left:12px;bottom:12px;z-index:40;display:flex;gap:10px;align-items:center;padding:8px 8px 8px 14px;background:linear-gradient(180deg,#1b2026f5,#0a0d11f5);box-shadow:inset 0 1px 0 #ffffff4d,inset 0 0 0 1px #ffffff2b,0 6px 20px #000;color:#c6d0da;font-size:13px;line-height:1.2}
.demo-pill a{color:#fff;background:linear-gradient(180deg,#8fc3f799,#6fb1f52b 50%,#6fb1f561);box-shadow:inset 0 1px 0 #ffffffa6,inset 0 0 0 1px #a9d2fb99;padding:7px 13px;font-weight:700;text-decoration:none}body:has(#drawer) .demo-pill{display:none}@media print{.demo-pill{display:none}}</style>
<div class="demo-pill"><span>Demo with invented films</span><a href="../">Get the app</a></div>
'''
page = once(app, 'const BOOT = /*DATA*/null', 'const BOOT = window.HEC_DEMO')
page = once(page, '</head>', '<script>' + js + '</script>\n</head>').replace('url(/fonts/', 'url(fonts/')
page = once(page, '<title>Home Entertainment Center</title>', '<title>Home Entertainment Center demo</title>')
page = re.sub(r'<script src="/lab.js".*?</script>', '', page)
page = page.replace('</body>', pill + '</body>', 1) if '</body>' in page else page + pill
DEMO.mkdir(parents=True, exist_ok=True); (DEMO / 'index.html').write_text(page, 'utf8')
shutil.copytree(ROOT / 'fonts', DEMO / 'fonts', dirs_exist_ok=True)
for d in (DEMO, DOCS):
    shutil.copy(ROOT / 'icon.svg', d)
logo = re.search(r'<!--brand-->(<div class="logo".*?</div>)', app, re.S)[1]
css = '\n'.join(l for l in app.splitlines() if re.match(r'\.brand \.logo( \.(b|t1|t2|t3))?\{', l) and 'data-' not in l)
def changes():
    """CHANGELOG.md as the page shows it: the newest version in full, the earlier ones folded."""
    html = lambda t: re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', t.replace('&', '&amp;').replace('<', '&lt;'))
    out = []
    for v, date, body in re.findall(r'^## ([\d.]+) \((.*?)\)\n(.*?)(?=^## |\Z)', (ROOT / 'CHANGELOG.md').read_text('utf8'), re.M | re.S):
        lead = ' '.join(l for l in body.split('\n') if l and not l.startswith('- '))
        out.append((v, date, (f'<p>{html(lead)}</p>' if lead else '') + '<ul>' + ''.join(f'<li>{html(l[2:])}</li>' for l in body.split('\n') if l.startswith('- ')) + '</ul>'))
    assert out[0][0] == json.loads(data)['release'], 'CHANGELOG.md and APP_VERSION in shelf.py differ'
    (v, date, body), rest = out[0], out[1:]
    return f'<div class="news"><div class="plate"><h3>Version {v}<small>{date}</small></h3>{body}</div><div>' + ''.join(f'<details><summary>Version {v}<small>{date}</small></summary>{body}</details>' for v, date, body in rest) + '</div></div>'


front = once(once((ROOT / 'site/index.html').read_text('utf8').replace('<!--logo-->', logo), '/*logo*/', css), '<!--changes-->', changes())
(DOCS / 'privacy').mkdir(exist_ok=True); shutil.copy(ROOT / 'site/privacy.html', DOCS / 'privacy/index.html')
(DOCS / 'index.html').write_text(front, 'utf8'); (DOCS / '.nojekyll').touch()
print('docs/ built:', len(page) // 1024, 'KB demo page')
