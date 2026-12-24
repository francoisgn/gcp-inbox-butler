# Diagram sources

The SVGs of this folder (light and dark) are Excalidraw exports, Excalifont and sketchy strokes, generated from code.
Each diagram follows the code named here; update it in the same commit as the change it describes:

| Diagram | Shows | Follows |
|---|---|---|
| `functional` | Who asks, what the library can do, the checks along the way | `cli.py`, `mcp_server.py`, `filters.py` (`apply`), `guard.py`, `client.py` |
| `architecture` | Modules, local files, Google, CI, harness | the imports in `src/inbox_butler/`, `cli.py` (paths), `.github/workflows/`, `.pre-commit-config.yaml` |
| `guard` | The path of one request | `client.py` (`request`, `_send`), `guard.py`, `audit.py` |

The Python files above are in `src/inbox_butler/`.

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
  functional functional-dark architecture architecture-dark guard guard-dark
for n in functional functional-dark architecture architecture-dark guard guard-dark; do
  python3 .harness/scripts/diagrams-render.py --stamp "$n"
done
```

No personal data in a label.
