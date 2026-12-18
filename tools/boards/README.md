# Good boards, and a few broken ones

Pages are grouped by board piece, one folder per piece.

- `piece-1/`: the piece-1 pages — the eight numbered themes (`01-light` to
  `08-finished`, written from the spec alone, before the checks existed), the
  named pages (pages built in unusual ways: an SVG in a bigger box, scaled by a
  transform, fading in late), and the `broken-*` pages (whole pages with one
  fault a real page has).
- `piece-2/`: the piece-2 pages — the bar and the off tray, the same eight
  numbered themes plus the named ways (16 good pages, each measured PASS at all
  six windows) and seven `broken-*` whole pages (one mistake each).

All 53 pages are painted to the flat spec colours — board `#1E6B4A`, bar
`#4A2C17`, off tray `#2B1A0E`, page `#0F1720`, and (where a frame is drawn)
frame `#6B4423` — flat meaning one colour all over on each of those parts (no
shading/texture/transparency); frameless pages keep no frame, and the panel
stays free. Piece-1 pages carry only the board (no bar/tray); piece-2 pages
carry the board, the bar and the off tray. The spec pairs are the piece colour
checks P109 (board colour), P210 (bar+tray colour), and P110 (page + frame
colour), graded "within 2 steps" (a ±2-per-RGB-channel match).

A page folder is the `public/` overlay for that page; `tools/faults/grade.py`
`build_copy` copies it over the golden copy's `public/` directory. The rows in
`tools/faults/catalogue/piece-*.json` point at these folders via their `board`
field, prefixed by piece (`piece-1/<folder>`, `piece-2/<folder>`).

`measure.mjs` is the reusable hide-and-look measurement tool: it overlays a
board folder over a golden copy, serves it, hides each of board / playfield /
bar / off-tray and pixel-diffs to recover their DRAWN boxes, and prints the
derived metrics at six window sizes, saving screenshots to `dev/shots`. It also
reports each part's colour — `fraction_within_2steps`, `dominant`,
`distinct_colours` — against the flat spec (board `#1E6B4A`, bar `#4A2C17`,
tray `#2B1A0E`, plus the P110 page `#0F1720` and frame `#6B4423`); "2 steps"
is a ±2-per-RGB-channel match, and the scan hides
on-board parts by `data-testid` only.

`python3 -m tools.faults --phase piece` grades them all. No page here came from
a benchmarked model.
