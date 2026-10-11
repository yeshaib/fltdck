# fltdck brand

The mark is an **artificial horizon**, the cockpit instrument that tells a pilot their attitude at a glance:
fltdck tells you the state of your code at a glance. The amber aircraft symbol is "you"; amber is also the
product's *needs attention* color.

## Colors

| Role | Hex | Use |
|---|---|---|
| Deck navy | `#0B1220` | Icon tile, dark backgrounds, theme color |
| Sky | `#3B82F6` | Instrument sky, primary accent |
| Ground | `#1E293B` | Instrument ground, dark surfaces |
| Horizon | `#E2E8F0` | Horizon line, light text on dark |
| Bezel | `#334155` | Instrument ring, borders |
| Signal amber | `#F59E0B` | Aircraft symbol; attention, warnings |

Wordmark: always lowercase **fltdck**, bold (Inter / SF Pro / Segoe UI), tight tracking. Tagline: *a flight deck
for your code*.

## Files

| File | Use |
|---|---|
| `src/icon.svg` | Master icon (full-bleed tile). Edit this, then rebuild. |
| `src/icon-small.svg` | Simplified artwork for 16–48 px (bigger dial, thicker strokes, no ladder) |
| `src/icon-macos*.svg` | The same on Apple's icon grid (824 px body, 100 px margin) |
| `src/mark-template.svg` | Monochrome mark; the menu bar version is drawn in code (`mac/Sources/Fltdck/BrandMark.swift`) |
| `src/logo-light.svg`, `src/logo-dark.svg` | Icon + wordmark lockups for light and dark backgrounds |
| `src/social-preview.html` | 1280×640 card for link previews |
| `out/fltdck.icns` | macOS app icon (all sizes; simplified art in the 16/32 slots) |
| `out/fltdck.ico` | Windows icon (16–256) |
| `out/icon-*.png` | General-purpose PNGs |
| `out/social-preview.png` | Upload in GitHub → Settings → Social preview |
| `../fltdck/static/icons/` | Web: favicon (SVG + ICO), iOS home-screen icon, PWA icons (incl. maskable) |

## Rebuild

```bash
python3 brand/build.py      # macOS with Google Chrome; renders src/ into out/ and the web icons
```

Outputs are committed, so building the app or running CI never needs this.

## Usage

- Keep the tile's dark navy; on dark backgrounds use `logo-dark.svg` (it has a faint tile outline).
- Don't recolor the instrument, rotate the tile, or separate the aircraft symbol from the dial.
- Below 48 px use the small artwork (the build does this automatically).
