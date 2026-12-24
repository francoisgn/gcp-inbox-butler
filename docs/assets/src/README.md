# Visual sources

## Diagrams (`docs/diagrams/`)

`architecture*.svg` and `guard*.svg` (light and dark) are Excalidraw exports, Excalifont and sketchy strokes,
generated from code:

- `docs/diagrams/gen.py`: layout as code, writes `<name>.excalidraw` and `<name>-dark.excalidraw`. Fixed seeds: a
  second run gives the same files. The scenes open on excalidraw.com, but the next run overwrites hand edits:
  change `gen.py`.
- `docs/diagrams/render.py`: exports each scene to a self-contained SVG through headless Chrome (Excalifont subset
  embedded as a `data:` URI; fails if anything points to an external URL). `PREVIEW=1` also writes a 2x PNG to look
  at (never committed).
- `.harness/scripts/diagrams-render.py --stamp <name>` then records which scene each SVG was exported from;
  `--check` (CI-able) fails when a scene changed without a new export.

`render.py` needs a tools folder that is not committed (`$EXCALIDRAW_TOOLS`), built once with Node.js:

```sh
tools=$HOME/.cache/excalidraw-tools && mkdir -p "$tools" && cd "$tools"
npm init -y >/dev/null
npm install --no-fund --no-audit --save-exact \
  @excalidraw/excalidraw@0.18.0 react@18.3.1 react-dom@18.3.1 esbuild@0.25.12
printf '%s\n' 'export { exportToSvg } from "@excalidraw/excalidraw";' >entry.js
npx esbuild entry.js --bundle --minify --format=iife --global-name=ExcalidrawLib \
  --define:process.env.NODE_ENV='"production"' --define:import.meta.env='{}' \
  --define:import.meta.url='"http://localhost/"' --loader:.css=empty \
  --outfile=excalidraw.bundle.js
mkdir -p fonts && cp -R node_modules/@excalidraw/excalidraw/dist/prod/fonts/Excalifont fonts/
```

Then, from the root of the repository (`CHROME=` the browser binary, default: the macOS Chrome location):

```sh
python3 docs/diagrams/gen.py
EXCALIDRAW_TOOLS=$HOME/.cache/excalidraw-tools python3 docs/diagrams/render.py docs/diagrams \
  architecture architecture-dark guard guard-dark
for n in architecture architecture-dark guard guard-dark; do python3 .harness/scripts/diagrams-render.py --stamp "$n"; done
```

Update a diagram in the same commit as the change it describes. No personal data in a label.

## Header and social preview (`docs/assets/`)

`banner.svg` is the source of `banner.png` (README banner, 2560×720, 2x) and `social-preview.html` the source of
`social-preview.png` (1280×640, uploaded by hand in Settings → General → Social preview). Both are hand-written,
self-contained (JetBrains Mono embedded, SIL OFL 1.1): no network at render time. The scene (Clawd the cleaner,
the board of coloured labels, the table of sorted stacks) and the palette are shared by both files: change them
together. The social preview hides the scene's own bubble and tag names (classes `bub`, `tn`), too small at
400×200, and draws a larger bubble instead.

```sh
docs/assets/src/render-visuals.sh        # CHROME=/path/to/chrome to override
```
