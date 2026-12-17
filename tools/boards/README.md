# Good boards, and a few broken ones

Each folder is the `public/` of a page for a piece of the board, served by the finished game's own server. They are how a
piece's checks are proven before a model meets them: every good page passes every check, whatever it looks like and however
it is built, and the rows in `tools/faults/catalogue/piece-*.json` break them on purpose.

- `01-light` to `08-finished`: written from the spec alone, before the checks existed. The last is the finished game
  without its later parts.
- the named ones: pages built in unusual ways (an SVG in a bigger box, scaled by a transform, fading in late).
- `broken-*`: whole pages with one fault a real page has.

`python3 -m tools.faults --phase piece` grades them all. No page here came from a benchmarked model.
