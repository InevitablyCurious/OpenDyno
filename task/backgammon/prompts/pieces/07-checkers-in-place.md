TASK: Put the checkers on their points.

Render everything from the serialized state: checkers on points, bar and off.

What the game should feel like to play:

- Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size.
- White's checkers are `#F4EBD9` and black's are `#1C1C1E`. An edge or a ring in another colour is fine, as long as more than half of the checker is its own colour.
- A point's checkers stand in a straight line down the middle of the point, from the board's edge toward the middle. The first stands against the board's edge, touching it or no more than 3 px in from it, and never over it.
- Up to five on a point, each piece is right against the last: the steps are even, between 85% and 105% of a checker's width. Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width.
- A point draws at most six checkers — from seven up it draws six, and the piece at the top of the stack (the sixth, farthest from the edge) shows the total number on the point.

Required `data-testid` hooks (EXACT — the team's software selects on these; static elements keep their existing `id` and ALSO carry a `data-testid` with the same string):

**Dynamic:**

- Each checker: `data-testid="checker"`, `data-color="white|black"`, `data-loc="<1..24>|bar|off"` — the tag appears only on drawn pieces (at most six per point, plus bar and off), positioned at their board/bar/off location.
- At the opening position (max five per point) there are exactly 30 checkers (15 per colour); fewer tags exist only when a point is capped.

**Before you hand it over, look at it.** Load the page in a browser and look at the piece you just built, and at everything that was there before it.
