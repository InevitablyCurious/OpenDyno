// FIT — one screen: the runs strip, PROGRESS, and the agent beside its build sit
// inside the window with no scroll. Reads layout, writes only sizes (custom
// properties on the row), so it is safe to call after every patch; patch() drops
// the inline sizes each tick and this puts them straight back in the same task,
// before anything paints.
//
// The row's height is what the window has left under everything above it.
// The TUI card's width follows from that height (130 columns × 40 rows, so the
// terminal fills the card both ways); live build splits whatever width is left.

import { tuiHostWidthForHeight } from "./tui.js";
import { fitBuild } from "./build.js";

const NARROW = 1100; // matches the stylesheet's single-column step
const ROW_MIN = 320;
const ROW_MAX = 780;
const BOTTOM_PAD = 14; // the page's own padding

/** The row's height for a window: never so low that the terminal can't be read. */
export function rowHeight(windowHeight, rowTop) {
  return Math.round(Math.max(ROW_MIN, Math.min(ROW_MAX, windowHeight - rowTop - BOTTOM_PAD)));
}

export function fitTopRow() {
  const row = document.querySelector(".axes-row");
  if (!row) return;
  if (window.innerWidth < NARROW) {
    row.style.removeProperty("--rowh");
    row.style.removeProperty("--axes-cols");
    fitBuild();
    return;
  }

  const rowBox = row.getBoundingClientRect();
  row.style.setProperty("--rowh", `${rowHeight(window.innerHeight, rowBox.top + window.scrollY)}px`);

  // Width: on the TUI tab the card is as wide as its height needs.
  const curve = row.querySelector(".curve");
  const screen = curve?.querySelector(".tui-screen");
  if (screen) {
    const cs = getComputedStyle(screen);
    const padX = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
    const padY = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
    const hostH = screen.clientHeight - padY;
    const hostW = tuiHostWidthForHeight(hostH);
    if (hostW) {
      const chrome = curve.offsetWidth - (screen.clientWidth - padX);
      const cardW = Math.min(Math.round(rowBox.width * 0.6), hostW + chrome);
      row.style.setProperty("--axes-cols", `${cardW}px minmax(0,1fr)`);
    }
  } else {
    row.style.removeProperty("--axes-cols");
  }
  fitBuild();
}
