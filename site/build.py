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
pill = '''<style>.demo-pill{position:fixed;left:12px;bottom:12px;z-index:40;display:flex;gap:10px;align-items:center;padding:8px 8px 8px 14px;border-radius:99px;background:#0b1016ee;border:1px solid #ffffff2b;color:#c6d0da;font-size:13px;line-height:1.2}
.demo-pill a{color:#06121f;background:#9fd0ff;border-radius:99px;padding:7px 13px;font-weight:700;text-decoration:none}body:has(#drawer) .demo-pill{display:none}@media print{.demo-pill{display:none}}</style>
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
front = once(once((ROOT / 'site/index.html').read_text('utf8'), '<!--logo-->', logo), '/*logo*/', css)
(DOCS / 'privacy').mkdir(exist_ok=True); shutil.copy(ROOT / 'site/privacy.html', DOCS / 'privacy/index.html')
(DOCS / 'index.html').write_text(front, 'utf8'); (DOCS / '.nojekyll').touch()
print('docs/ built:', len(page) // 1024, 'KB demo page')
