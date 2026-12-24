# Visual sources

The README diagrams have their own page: [`docs/diagrams/README.md`](../../diagrams/README.md).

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
