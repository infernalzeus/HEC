"""HEC.icns for the Mac, from the pictures inside HEC.ico."""
import struct
from pathlib import Path
here = Path(__file__).parent; ico = (here / 'HEC.ico').read_bytes(); out = b''
for i in range(struct.unpack_from('<H', ico, 4)[0]):
    w, _, _, _, _, _, size, at = struct.unpack_from('<BBBBHHII', ico, 6 + 16 * i)
    kind = {16: b'icp4', 32: b'icp5', 64: b'icp6', 128: b'ic07', 0: b'ic08'}.get(w)
    if kind and ico[at:at + 8] == b'\x89PNG\r\n\x1a\n':
        out += kind + struct.pack('>I', size + 8) + ico[at:at + size]
(here / 'HEC.icns').write_bytes(b'icns' + struct.pack('>I', len(out) + 8) + out)
