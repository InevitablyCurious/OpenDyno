# CLASS : the grader measured only the FIRST element tagged off-tray.
# The build drew its tray as two stacked pieces (one per row, 320 px each, at the same right-hand end):
# a player sees one full-height strip, and was about to be told "The off tray doesn't run the full
# height of the board" (F32.short: "the off tray is 320 px tall; the rows of points span 640 px").
# Fix: the tray is what a player sees — the tagged pieces stacked at one end, read as one (readOffTray).
SPLIT = (
    "public/app.js",
    "  pf.appendChild(trayDiv);",
    '  trayDiv.style.gridRow = "1";\n  pf.appendChild(trayDiv);\n  const trayLow = trayDiv.cloneNode(true);\n  trayLow.style.gridRow = "2";\n  pf.appendChild(trayLow);',
)
SPLIT_LOW_HIDDEN = (
    "public/app.js",
    "  pf.appendChild(trayDiv);",
    '  trayDiv.style.gridRow = "1";\n  pf.appendChild(trayDiv);\n  const trayLow = trayDiv.cloneNode(true);\n  trayLow.style.gridRow = "2";\n  trayLow.style.visibility = "hidden";\n  pf.appendChild(trayLow);',
)
# 12-17: F32 retired (the pieces' own checks say the same). The spec now has ONE element draw the whole tray, so a
# tray in two tagged pieces is told as a name on more than one element (P201.twice), never as a short tray.
TRAY = [("P", "P201.twice"), ("P", "P203"), ("P", "P206.tray")]

ROWS = [
    {"name": "golden-L1", "layer": 1, "expect": {"has": [], "lacks": TRAY}},
    {
        "name": "split-tray",
        "layer": 1,
        "replace": [SPLIT],
        "expect": {"has": [("P", "P201.twice")], "lacks": [("P", "P206.tray")]},
    },
    {
        "name": "split-tray-lower-hidden",
        "layer": 1,
        "replace": [SPLIT_LOW_HIDDEN],
        "expect": {"has": [("P", "P201.twice")], "lacks": [("P", "P206.tray")]},
    },
]
