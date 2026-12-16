TASK: Add the bar and the off tray to the board.

- The board is drawn as you'd see it sitting at a real board as white: point 24 at the top right, the top row running 13 to 24 left to right and the bottom row 12 down to 1 left to right, each row split into two halves of six by the bar, which runs down the middle the full height of the board, so the two halves are the same width. The bar is about as wide as a piece, with a few pixels of room on each side, so a piece that has been hit fits on it.
- The off tray sits at the right-hand end of the board, beside points 1 and 24, where the checkers are borne off. It runs the full height of the board and is at least as wide as a piece but no wider than one and a half points, so a borne-off piece fits in it lying on its side, its long edge parallel to the top and bottom of the board. It stands out from the board: a fill of its own, or a clear edge down the side that faces the points.
- Where a line sizes the bar or the off tray against a piece, a piece is a checker about 80% of a point's width (not counting the bar) — size the bar and the off tray to leave room for that.

**Dynamic:**

- The bar: `data-testid="bar"` on the one element that draws the whole bar, in its own visible colour, top to bottom.
- The off tray: `data-testid="off-tray"` on the one element that draws the whole tray, in its own visible colour, where borne-off checkers go.

**Before you hand it over, look at it.** Load the page in a browser and look at the piece you just built, and at everything that was there before it.
