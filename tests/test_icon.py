"""The app icon (app/icon.swift), drawn for real and checked pixel by pixel. Needs swiftc, like ./build_app.sh."""
import colorsys
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("swiftc"), reason="needs swiftc")


def pixels(path: Path):
    """RGBA rows of an 8-bit RGBA PNG (what NSBitmapImageRep writes), top row first."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, w = 8, b"", 0
    while pos < len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert (depth, ctype, interlace) == (8, 6, 0)
        elif kind == b"IDAT":
            idat += body
        pos += n + 12
    raw, stride, rows, prev = zlib.decompress(idat), w * 4, [], bytearray(w * 4)
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a, b, c = line[i - 4] if i >= 4 else 0, prev[i], prev[i - 4] if i >= 4 else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append([tuple(line[x * 4:x * 4 + 4]) for x in range(w)])
        prev = line
    return rows


@pytest.fixture(scope="module")
def icon(tmp_path_factory):
    d = tmp_path_factory.mktemp("icon")
    subprocess.run(["swiftc", "-O", "-o", str(d / "mkicon"), str(ROOT / "app" / "icon.swift")], check=True, capture_output=True, timeout=300)

    def draw(px, *more):
        out = d / f"{px}-{'-'.join(more)}.png"
        subprocess.run([str(d / "mkicon"), str(out), str(px), *more], check=True, timeout=60)
        return pixels(out)
    return draw


def orange(p):
    return p[3] == 255 and p[0] > 230 and 80 < p[1] < 140 and p[2] < 60


def light(p):
    return p[3] == 255 and min(p[:3]) > 170 and max(p[:3]) - min(p[:3]) < 20


def dark(p):
    return p[3] == 255 and max(p[:3]) < 45


def test_full_size(icon):
    img = icon(1024)                       # image rows run top down; app/icon.swift draws bottom up
    at = lambda x, y: img[1024 - y][x]
    assert len(img) == 1024 and len(img[0]) == 1024 and img[0][0][3] == 0 and img[1023][1023][3] == 0    # outside the tile
    assert dark(at(150, 512))                                                # graphite tile
    assert orange(at(300, 724))                                              # the pin-1 corner
    assert dark(at(512, 440)) and light(at(700, 320))                        # chevron hole, steel body
    assert light(at(512, 780)) and dark(at(466, 780))                        # a pin, and the gap beside it
    assert light(at(244, 512)) and light(at(780, 512)) and light(at(512, 244))   # pins on the other sides too


def test_one_accent_colour(icon):
    coloured = 0
    for row in icon(256):
        for p in row:
            if p[3] > 200 and max(p[:3]) - min(p[:3]) > 40:              # anything with real colour must be the orange
                h = colorsys.rgb_to_hsv(*(v / 255 for v in p[:3]))[0] * 360
                assert 10 <= h <= 35, p
                coloured += 1
    assert 60 < coloured < 600                                              # and there is some, on one small detail


def test_small_sizes_sit_on_whole_pixels(icon):
    img = icon(16)
    assert orange(img[4][4])                                                 # pin-1 corner
    assert dark(img[6][5]) and dark(img[6][10]) and light(img[6][7])         # chevron, drawn in whole pixels
    assert dark(img[9][7]) and dark(img[9][8]) and light(img[9][6])
    assert light(img[3][6]) and light(img[3][9]) and dark(img[3][7])         # two pins on top
    img = icon(32)
    assert orange(img[9][9])
    assert light(img[7][13]) and light(img[7][14]) and dark(img[7][15]) and light(img[7][17])     # 2 px pins, sharp edges


def test_build_draws_every_size():
    script = (ROOT / "build_app.sh").read_text()
    for name in ["16x16", "16x16@2x", "32x32", "32x32@2x", "128x128", "128x128@2x", "256x256", "256x256@2x", "512x512", "512x512@2x"]:
        assert f":{name} " in script or f":{name};" in script
    assert "sips" not in script and "build/mkicon" in script and "iconutil -c icns" in script


def test_window_header_uses_the_icon():
    ui = (ROOT / "app" / "ui.html").read_text()
    header = ui[ui.index("<header>"):ui.index("</header>")]
    assert 'fill="#FF6B1A"' in header and 'url(#logoSteel)' in header and 'viewBox="100 100 824 824"' in header
    assert "#3fa9ff" not in header.lower() and "#d9a45a" not in header.lower()             # the old circuit logo is gone
    assert not (ROOT / "review" / "icon_new.swift").exists()


def test_iphone_icon_fills_its_square(icon):
    """Phase 8b: the iPhone icon. iOS rounds the corners itself, so the tile fills the square: no transparent margin, no shadow."""
    img = icon(180, "bleed")
    assert len(img) == 180 and len(img[0]) == 180
    assert all(dark(img[y][x]) for x, y in ((0, 0), (179, 0), (0, 179), (179, 179), (90, 2)))      # graphite to every edge
    assert light(img[90][150]) and light(img[150][90])                                              # the steel chip, bigger than on the Mac
    assert any(orange(p) for row in img[30:60] for p in row[30:60])                                 # and its pin-1 corner


def test_launch_screen(icon):
    """Phase 8b: a launch screen is the app's background with the icon in the middle."""
    img = icon(390, "844", "launch")
    assert len(img) == 844 and len(img[0]) == 390
    bg = (11, 12, 14, 255)
    assert img[0][0] == bg and img[843][389] == bg and img[100][195] == bg
    middle = [p for row in img[380:470] for p in row[150:240]]
    assert any(light(p) for p in middle) and any(orange(p) for row in img[350:430] for p in row[130:230])


def test_build_draws_the_iphone_icons_and_launch_screens():
    from dealhunter.server import LAUNCH
    script = (ROOT / "build_app.sh").read_text()
    assert 'for n in 180 192 512; do build/mkicon "build/mobile/icon-$n.png" "$n" bleed; done' in script
    sizes = script[script.index("for s in "):].split(";")[0].split()[3:]
    assert sizes == [f"{w}x{h}" for w, h, *_ in LAUNCH] and '"${s%x*}" "${s#*x}" launch' in script
    assert '--add-data "$PWD/app/mobile:app/mobile" --add-data "$PWD/build/mobile:app/mobile"' in script
