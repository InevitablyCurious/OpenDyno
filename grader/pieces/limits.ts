// One place for every piece limit, and the two allowances.
// Each LIMITS entry holds: the limit's number(s), the spec file, and the exact
// spec sentence it comes from, quoted. A check reads its numbers from here.
//
// The operator's allowances (12-21) — worked out from the page's OWN measured
// lengths, never from a golden's sizes:
//   EXACT_PX = 5: exact words ("the same size", "the same width", "against the
//            frame", "1.4 times", "in the middle of") — fail when MORE THAN
//            EXACT_PX px off (the spec's 4 px + up to 1 px reading a painted edge).
//   RANGE_PX = 2: ranges ("between 70% and 90%") — fail when outside the stated
//            end by MORE THAN RANGE_PX in that check's own unit.
//   FRAME_PX = 1: the frame is thin, so its thickness uses 1 px.

export const EXACT_PX = 5;
export const RANGE_PX = 2;
export const FRAME_PX = 1;

export type LimitNumber = number | number[] | string;

export interface Limit {
  /** The limit's number(s). A string where the spec states a colour. */
  n: LimitNumber;
  /** The spec file name, e.g. "01-board-and-side-panel.md". */
  spec: string;
  /** The exact spec sentence, quoted. */
  sentence: string;
}

export const LIMITS: Record<string, Limit> = {
  // ---- Piece 1: the board (01-board-and-side-panel.md) ----
  "P103.covered": { n: 0.05, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P104.leftedge": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "The board takes between 70% and 90% of the window's width. It starts within the first 10% of the window and ends before the last 10%, which belongs to the panel." },
  "P104.rightedge": { n: 0.90, spec: "01-board-and-side-panel.md", sentence: "The board takes between 70% and 90% of the window's width. It starts within the first 10% of the window and ends before the last 10%, which belongs to the panel." },
  "P105.narrow": { n: [0.70, 0.90], spec: "01-board-and-side-panel.md", sentence: "The board takes between 70% and 90% of the window's width." },
  "P106.shape": { n: 1.4, spec: "01-board-and-side-panel.md", sentence: "The board keeps one shape at any window size: the whole board — its frame, its points, the bar and the bear-off tray — is 1.4 times as wide as it is tall." },
  "P108.shape": { n: 1.4, spec: "01-board-and-side-panel.md", sentence: "The board keeps one shape at any window size: the whole board — its frame, its points, the bar and the bear-off tray — is 1.4 times as wide as it is tall." },
  "P108.fill": { n: 0.65, spec: "01-board-and-side-panel.md", sentence: "At any window from 1000×640 up to 2304×1440 the board fills at least 65% of the window's width or of its height, everything stays on screen and there's nothing to scroll." },
  "P108.changed": { n: 0.05, spec: "01-board-and-side-panel.md", sentence: "Put the window back and the board looks the same as before." },
  "P111.thickness": { n: [0.01, 0.025], spec: "01-board-and-side-panel.md", sentence: "The board has a frame all the way round, the same thickness on every side: between 1% and 2.5% of the board's width." },
  "P111.even": { n: EXACT_PX, spec: "01-board-and-side-panel.md", sentence: "The board has a frame all the way round, the same thickness on every side: between 1% and 2.5% of the board's width." },
  "P112.still": { n: 5, spec: "01-board-and-side-panel.md", sentence: "The page opens without an error in the browser's console. Within 5 seconds of opening, or of a window change, the board holds still, and nothing on it moves until somebody plays." },

  // ---- Piece 2: bar and off tray (02-bar-and-off-tray.md) ----
  "P202.covered": { n: 0.05, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P211.over": { n: EXACT_PX, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P203.covered": { n: 0.05, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P204.halves": { n: EXACT_PX, spec: "02-bar-and-off-tray.md", sentence: "The left half runs from the frame to the bar and the right half from the bar to the off tray, and the two are the same width." },
  "P205.side": { n: EXACT_PX, spec: "02-bar-and-off-tray.md", sentence: "The off tray sits at the right-hand end of the board, against the frame, beside points 1 and 24, where the checkers are borne off." },
  "P205.offboard": { n: EXACT_PX, spec: "02-bar-and-off-tray.md", sentence: "The off tray sits at the right-hand end of the board, against the frame, beside points 1 and 24, where the checkers are borne off." },
  "P206.bar": { n: EXACT_PX, spec: "02-bar-and-off-tray.md", sentence: "The bar runs from the frame at the top to the frame at the bottom." },
  "P206.tray": { n: EXACT_PX, spec: "02-bar-and-off-tray.md", sentence: "It runs from the frame at the top to the frame at the bottom and is at least as wide as a piece but no wider than one and a half points, so a borne-off piece fits in it lying on its side, its long edge parallel to the top and bottom of the board." },
  "P207.wide": { n: [0.80, 1.25], spec: "02-bar-and-off-tray.md", sentence: "The bar is at least as wide as a piece but no wider than one and a quarter points, so a piece that has been hit fits on it." },
  "P207.point": { n: 1 / 6, spec: "02-bar-and-off-tray.md", sentence: "A point is one sixth of a half's width, and a piece is 80% of a point." },
  "P208.wide": { n: [0.80, 1.50], spec: "02-bar-and-off-tray.md", sentence: "The off tray sits at the right-hand end of the board, against the frame, beside points 1 and 24, where the checkers are borne off. It runs from the frame at the top to the frame at the bottom and is at least as wide as a piece but no wider than one and a half points, so a borne-off piece fits in it lying on its side, its long edge parallel to the top and bottom of the board." },

  // ---- Piece 3: the 24 points (03-the-24-points.md) ----
  "P302.covered": { n: 0.05, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P304.float": { n: EXACT_PX, spec: "03-the-24-points.md", sentence: "Each point is a triangle with straight sides, standing in the middle of its column. Its wide end is on the board's edge, against the frame, and takes between 75% and 100% of the column's width. Its tip points to the middle of the board." },
  "P305.width": { n: EXACT_PX, spec: "03-the-24-points.md", sentence: "All 24 points are the same size." },
  "P305.length": { n: EXACT_PX, spec: "03-the-24-points.md", sentence: "All 24 points are the same size." },
  "P306.gap": { n: [0.18, 0.30], spec: "03-the-24-points.md", sentence: "The gap between a top point's tip and the tip of the point directly across the middle is between 18% and 30% of half the board's height." },
  "P307.wide": { n: [0.75, 1.00], spec: "03-the-24-points.md", sentence: "Each point is a triangle with straight sides, standing in the middle of its column. Its wide end is on the board's edge, against the frame, and takes between 75% and 100% of the column's width. Its tip points to the middle of the board." },
  "P307.middle": { n: EXACT_PX, spec: "03-the-24-points.md", sentence: "Each point is a triangle with straight sides, standing in the middle of its column." },
  "P307.column": { n: 1 / 6, spec: "03-the-24-points.md", sentence: "Each half is split into six columns of the same width, side by side, from one side of the half to the other. Each point has its own column." },
  "P310.column": { n: EXACT_PX, spec: "03-the-24-points.md", sentence: "Each board point: data-testid=\"point\" and data-point=\"<1..24>\" on the element that is the point's column — exactly 24 points, no two overlapping." },
  "P311.colour": { n: "#D9A066", spec: "03-the-24-points.md", sentence: "Draw all 24 in #D9A066 for now. The next piece gives them their two colours." },

  // ---- Piece 5/6: buttons and game info (05-the-buttons.md, 06-the-game-info.md) ----
  "P501.covered": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P502.onboard": { n: EXACT_PX, spec: "01-board-and-side-panel.md", sentence: "The board should be on the left and fill the screen, with all the roll, double and other buttons and game info on the right — about 80% of the width for the board and 20% for the buttons." },
  "P506.small": { n: [60, 24], spec: "05-the-buttons.md", sentence: "all five are on screen from the start, the same size as each other, each at least 60 px wide and 24 px tall." },
  "P507.size": { n: EXACT_PX, spec: "05-the-buttons.md", sentence: "all five are on screen from the start, the same size as each other" },
  "P508.overlap": { n: EXACT_PX, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another." },
  "P510.covered": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P601.covered": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P602.onboard": { n: EXACT_PX, spec: "01-board-and-side-panel.md", sentence: "The board should be on the left and fill the screen, with all the roll, double and other buttons and game info on the right — about 80% of the width for the board and 20% for the buttons." },
  "P609.covered": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },

  // ---- Piece 7/8: checkers on points and tall stacks (07-checkers-in-place.md) ----
  "P612.names": { n: 40, spec: "06-the-game-info.md", sentence: "Each score and pip count has its name beside it, no more than 40 px away, saying what it is and whose it is, like \"Your score\" or \"Computer's pips\"." },
  "P702.covered": { n: 0.10, spec: "01-board-and-side-panel.md", sentence: "Apart from a pop-up, no part of the page covers another. Checkers and dice may lie on the board, and a checker may lie on the next one in its stack." },
  "P703.side": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "A point's checkers stand in a straight line down the middle of the point, from the board's edge toward the middle." },
  "P703.past": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "The first stands against the board's edge, touching it or no more than 3 px in from it, and never over it." },
  "P703.rim": { n: 3, spec: "07-checkers-in-place.md", sentence: "The first stands against the board's edge, touching it or no more than 3 px in from it, and never over it." },
  "P704.round": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size." },
  "P705.big": { n: [0.70, 0.90], spec: "07-checkers-in-place.md", sentence: "Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size." },
  "P705.small": { n: [0.70, 0.90], spec: "07-checkers-in-place.md", sentence: "Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size." },
  "P705.mixed": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "Each checker is a perfect circle, between 70% and 90% of a point's width, and all of them are the same size." },
  "P706.cascade": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "A point's checkers stand in a straight line down the middle of the point, from the board's edge toward the middle." },
  "P706.uneven": { n: EXACT_PX, spec: "07-checkers-in-place.md", sentence: "Up to five on a point, each piece is right against the last: the steps are even, between 85% and 105% of a checker's width. Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width." },
  "P706.crowded": { n: [0.85, 1.05], spec: "07-checkers-in-place.md", sentence: "Up to five on a point, each piece is right against the last: the steps are even, between 85% and 105% of a checker's width. Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width." },
  "P706.spread": { n: [0.85, 1.05], spec: "07-checkers-in-place.md", sentence: "Up to five on a point, each piece is right against the last: the steps are even, between 85% and 105% of a checker's width. Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width." },
  "P707.colour": { n: 0.5, spec: "07-checkers-in-place.md", sentence: "White's checkers are #F4EBD9 and black's are #1C1C1E. An edge or a ring in another colour is fine, as long as more than half of the checker is its own colour." },
  "P803.six": { n: [0.985, 0.60], spec: "07-checkers-in-place.md", sentence: "Six on a point sit a little tighter: the steps are shorter than in a smaller stack, but at least 60% of a checker's width." },

  // ---- Piece 9: checkers on the bar and off (09-checkers-on-the-bar-and-off.md) ----
  "P901.line": { n: EXACT_PX, spec: "09-checkers-on-the-bar-and-off.md", sentence: "The checkers on the bar stand in a straight line down the middle of the bar, fully inside it." },
  "P901.end": { n: EXACT_PX, spec: "09-checkers-on-the-bar-and-off.md", sentence: "The checkers on the bar stand in a straight line down the middle of the bar, fully inside it." },
  "P902.size": { n: EXACT_PX, spec: "09-checkers-on-the-bar-and-off.md", sentence: "A checker that was hit shows on the bar, the same size as the ones on the points." },
  "P902.stacked": { n: 1 / 3, spec: "09-checkers-on-the-bar-and-off.md", sentence: "Each has its own spot, at least a third of a checker away from the next, so every one can be counted." },
  "P903.outside": { n: EXACT_PX, spec: "09-checkers-on-the-bar-and-off.md", sentence: "A checker that was borne off shows inside the off tray, lying on its side or flat as a circle, never standing on its edge. Each has its own spot, at least 3 px from the next." },
  "P904.lying": { n: EXACT_PX, spec: "09-checkers-on-the-bar-and-off.md", sentence: "A checker that was borne off shows inside the off tray, lying on its side or flat as a circle, never standing on its edge." },
  "P905.trayend": { n: 0, spec: "09-checkers-on-the-bar-and-off.md", sentence: "White's borne-off checkers start at the bottom end of the tray and stack toward the middle. Black's start at the top end and stack toward the middle." },
  "P906.stacked": { n: 3, spec: "09-checkers-on-the-bar-and-off.md", sentence: "Each has its own spot, at least 3 px from the next." },
};
