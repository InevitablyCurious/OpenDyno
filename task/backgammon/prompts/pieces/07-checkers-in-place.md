TASK: Put the checkers on their points.

Render everything from the serialized state: checkers on points, bar and off.

What the game should feel like to play:

- Each checker is a perfect circle, sized to about 80% of the width of the point it sits on (not counting the bar).
- White's checkers are `#F4EBD9` and black's are `#1C1C1E`. A thin edge or ring in another colour is fine.
- A point's checkers stack from the board's edge toward the middle, each piece right against the last and stepping evenly, and a full stack of six sits a little tighter together; a point draws at most six checkers — from seven up it draws six, and the piece at the top of the stack (the sixth, farthest from the edge) shows the total number on the point.

Required `data-testid` hooks (EXACT — the team's software selects on these; static elements keep their existing `id` and ALSO carry a `data-testid` with the same string):

**Dynamic:**

- Each checker: `data-testid="checker"`, `data-color="white|black"`, `data-loc="<1..24>|bar|off"` — the tag appears only on drawn pieces (at most six per point, plus bar and off), positioned at their board/bar/off location.
- At the opening position (max five per point) there are exactly 30 checkers (15 per colour); fewer tags exist only when a point is capped.

**Before you hand it over, look at it.** Load the page in a browser and look at the piece you just built, and at everything that was there before it.
