# CLASS : F52 took New Game as usable at the start of every game.
# The brief only has a button the player can't use greyed out; the run's page shut New Game on a fresh
# game and greyed it with Undo and End Turn, and was told twice its greyed buttons were no fainter than
# "the least clear usable one" — New Game itself (78 vs 78, then 52 vs 52). The model re-greyed its text.
# Fix: which buttons can be used is the page's own answer, and the spec now gives both colours, so P509 reads the
# colour (F52, which compared how faint the buttons looked, is gone).
OFF = '  $("endTurnBtn").disabled = ffRunning || busy || over || !(state.turn === "white" && state.turnOver);'
SHUT_NEW = (
    "public/app.js",
    OFF,
    '  $("newGameBtn").disabled = state.phase === "openingRoll";\n' + OFF,
)
NOT_GREYED = (
    "public/style.css",
    ".btn:disabled { background: var(--btn-off); color: var(--btn-off-words); cursor: not-allowed; }",
    ".btn:disabled { cursor: not-allowed; }",
)

ROWS = [
    {"name": "golden", "layer": 3, "expect": {"nothing": True}},
    {
        "name": "new-game-shut-at-start-greyed",
        "layer": 3,
        "replace": [SHUT_NEW],
        "expect": {
            "has": [("P", "F54.newgame")],
            "lacks": [("T", "P509.colour"), ("P", "F54")],
        },
    },
    {
        "name": "greyed-not-fainter",
        "layer": 3,
        "replace": [NOT_GREYED],
        "expect": {"has": [("T", "P509.colour")], "lacks": []},
    },
    {
        "name": "new-game-shut-not-greyed",
        "layer": 3,
        "replace": [SHUT_NEW, NOT_GREYED],
        "expect": {"has": [("T", "P509.colour")], "lacks": []},
    },
]
