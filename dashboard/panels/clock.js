// A local wall-clock time (HH:MM:SS, 24-hour) for a timestamp (epoch ms), an
// ISO string, or a Date. Shared by the DATA FEED rows and the TUI text view so
// both show the same local time (never UTC).
export function fmtClock(ts) {
  if (ts == null) return "";
  const d = ts instanceof Date ? ts : new Date(ts);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString("en-GB", { hour12: false });
}
