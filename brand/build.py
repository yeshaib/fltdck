"""Render the fltdck brand assets from brand/src into brand/out and fltdck/static/icons.

    python3 brand/build.py        (macOS: needs Google Chrome, sips and iconutil)

Outputs are committed, so app builds and CI never need to run this.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

BRAND = Path(__file__).resolve().parent
SRC, OUT = BRAND / "src", BRAND / "out"
WEB = BRAND.parent / "fltdck" / "static" / "icons"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
TMP = Path(tempfile.mkdtemp(prefix="fltdck-brand-"))


def render(src: Path, out: Path, w: int, h: int) -> Path:
    """Headless Chrome screenshot of an SVG/HTML file with a transparent background.

    Chrome writes the screenshot within seconds but often doesn't exit afterwards, so wait for the file
    to appear and stop growing, then shut it down."""
    import os
    import signal
    import time
    out.unlink(missing_ok=True)
    proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                             f"--user-data-dir={TMP}/profile", "--default-background-color=00000000",
                             f"--window-size={w},{h}", f"--screenshot={out}", src.as_uri()],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        last, deadline = -1, time.monotonic() + 60
        while time.monotonic() < deadline:
            if proc.poll() is not None and out.exists():
                break
            size = out.stat().st_size if out.exists() else -1
            if size > 0 and size == last:
                break
            last = size
            time.sleep(0.5)
        else:
            raise TimeoutError(f"Chrome didn't render {src.name}")
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    return out


def resize(src: Path, size: int, out: Path) -> Path:
    subprocess.run(["sips", "-z", str(size), str(size), str(src), "--out", str(out)], check=True, capture_output=True)
    return out


def variant(name: str, text: str) -> Path:
    p = TMP / name
    p.write_text(text, encoding="utf-8")
    return p


def write_ico(pngs: list[Path], out: Path) -> None:
    """ICO with PNG-compressed entries (supported since Windows Vista)."""
    datas = [p.read_bytes() for p in pngs]
    sizes = [struct.unpack(">II", d[16:24]) for d in datas]  # PNG IHDR width/height
    header = struct.pack("<HHH", 0, 1, len(datas))
    offset = 6 + 16 * len(datas)
    entries = b""
    for (w, h), d in zip(sizes, datas):
        entries += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32, len(d), offset)
        offset += len(d)
    out.write_bytes(header + entries + b"".join(datas))


def main() -> None:
    OUT.mkdir(exist_ok=True)
    WEB.mkdir(parents=True, exist_ok=True)
    big = render(SRC / "icon.svg", TMP / "icon-1024.png", 1024, 1024)
    small = render(SRC / "icon-small.svg", TMP / "icon-small-1024.png", 1024, 1024)
    mac_big = render(SRC / "icon-macos.svg", TMP / "mac-1024.png", 1024, 1024)
    mac_small = render(SRC / "icon-macos-small.svg", TMP / "mac-small-1024.png", 1024, 1024)

    # Square, opaque variants: iOS / Android apply their own corner masks.
    icon_src = (SRC / "icon.svg").read_text(encoding="utf-8")
    square = render(variant("square.svg", icon_src.replace('rx="225"', 'rx="0"')), TMP / "square.png", 1024, 1024)
    inner = icon_src[icon_src.index("<defs>"):icon_src.rindex("</svg>")].replace('rx="225"', 'rx="0"')
    maskable = render(variant("maskable.svg",  # artwork inside the 80% safe zone
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">'
        '<rect width="1024" height="1024" fill="#0B1220"/><g transform="translate(102 102) scale(0.8)">'
        + inner + '</g></svg>'), TMP / "maskable.png", 1024, 1024)

    # macOS .icns: simplified artwork for the 16/32 px slots
    iconset = TMP / "fltdck.iconset"
    iconset.mkdir()
    for base in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = base * scale
            resize(mac_small if px <= 32 else mac_big, px, iconset / f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png")
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(OUT / "fltdck.icns")], check=True)

    # general-purpose PNGs
    shutil.copy(big, OUT / "icon-1024.png")
    for px in (512, 256, 128):
        resize(big, px, OUT / f"icon-{px}.png")

    # Windows .ico (simplified artwork below 48 px)
    ico_pngs = [resize(small, px, TMP / f"ico-{px}.png") for px in (16, 24, 32, 48)] + [resize(big, 256, TMP / "ico-256.png")]
    write_ico(ico_pngs, OUT / "fltdck.ico")

    # web dashboard (served by fltdck)
    shutil.copy(SRC / "icon-small.svg", WEB / "favicon.svg")
    write_ico(ico_pngs[:3], WEB / "favicon.ico")
    resize(square, 180, WEB / "apple-touch-icon.png")
    resize(big, 192, WEB / "icon-192.png")
    resize(big, 512, WEB / "icon-512.png")
    resize(maskable, 512, WEB / "icon-maskable-512.png")

    # lockups and social preview
    for name in ("logo-light", "logo-dark"):
        shutil.copy(SRC / f"{name}.svg", OUT / f"{name}.svg")
        render(SRC / f"{name}.svg", OUT / f"{name}.png", 520, 128)  # SVG is 520x128; Chrome renders at 1x
    render(SRC / "social-preview.html", OUT / "social-preview.png", 1280, 640)
    shutil.copy(SRC / "mark-template.svg", OUT / "mark-template.svg")
    for p in sorted(OUT.iterdir()) + sorted(WEB.iterdir()):
        print(f"{p.stat().st_size:>8}  {p.relative_to(BRAND.parent)}")


if __name__ == "__main__":
    try:
        main()
    finally:  # Chrome helper processes can outlive the main one
        subprocess.run(["pkill", "-f", str(TMP)], capture_output=True)
        shutil.rmtree(TMP, ignore_errors=True)
