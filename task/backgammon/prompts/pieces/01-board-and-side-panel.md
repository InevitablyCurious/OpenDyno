TASK: Build the board and leave room for the panel on its right, in `public/index.html`, `public/style.css` and `public/app.js`.

What the game should feel like to play:

- The board should be on the left and fill the screen, with all the roll, double and other buttons and game info on the right — about 80% of the width for the board and 20% for the buttons. The board takes between 70% and 90% of the window's width. It starts within the first 10% of the window and ends before the last 10%, which belongs to the panel. That's on an ordinary laptop screen, 1280×800 or 1440×900, with nothing to scroll.
- The board keeps one shape at any window size: the whole board — its frame, its points, the bar and the bear-off tray — is 1.4 times as wide as it is tall. Size it in proportion to the window, never in fixed pixels, so a shorter, narrower or bigger window makes the board smaller or bigger without stretching it, and everything on it keeps its place and its share of the board. At any window from 1000×640 up to 2304×1440 the board fills at least 65% of the window's width or of its height, everything stays on screen and there's nothing to scroll. Put the window back and the board looks the same as before.
- The board has a frame all the way round, the same thickness on every side: between 1% and 2.5% of the board's width.
- The board is `#1E6B4A`. Every colour in this spec is flat: that one colour all over the part, with no shading, no texture and nothing see-through. The page is `#0F1720`, the board's frame `#6B4423` and the panel `#1B2735`, with its text in `#E8EEF5`.
- The board is drawn as separate elements — each point, the bar and the off tray draws itself — never as one picture, so that the team's software can find and measure each part.
- Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack.
- The page opens without an error in the browser's console. Within 5 seconds of opening, or of a window change, the board holds still, and nothing on it moves until somebody plays.
- Where this spec gives an exact size or place, 4 px off either way is fine.

Required `data-testid` hooks (EXACT — the team's software selects on these; static elements keep their existing `id` and ALSO carry a `data-testid` with the same string):

**Static:** `scoreWhite`, `scoreBlack`, `difficulty`, `newGameBtn`, `board`, `playfield`, `checkerLayer`, `pointHints`, `turnIndicator`, `pipWhite`, `pipBlack`, `cube`, `cubeVal`, `cubeOwner`, `dice`, `rollBtn`, `doubleBtn`, `undoBtn`, `endTurnBtn`, `message`, `modalOverlay`, `modalTitle`, `modalBody`, `modalBtns`.

**Drawn parts:** whenever the page draws a checker or a die, each carries its own tag: `checker` or `die`. Their other details come with the phase that builds them.

The notes in this folder show how to open the page in a browser.

**Before you hand it over, look at it.** Load the page in a browser and look at the piece you just built, and at everything that was there before it.
