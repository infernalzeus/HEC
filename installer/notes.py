"""Print what is new in this version, from CHANGELOG.md, for the release on GitHub."""
import re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
version = re.search(r"^APP_VERSION = '([\d.]+)'", (ROOT / 'shelf.py').read_text('utf8'), re.M)[1]
part = re.search(rf"^## {re.escape(version)} \(.*?\)\n(.*?)(?=^## |\Z)", (ROOT / 'CHANGELOG.md').read_text('utf8'), re.M | re.S)
assert part, f'CHANGELOG.md says nothing about {version}'
sys.stdout.reconfigure(encoding='utf8')
print(part[1].strip() + '\n\nDownload it from https://infernalzeus.github.io/Home-Entertainment-Center/#download')
