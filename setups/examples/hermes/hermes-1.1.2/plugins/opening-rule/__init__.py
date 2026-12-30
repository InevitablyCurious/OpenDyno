"""A small plugin: one tool that tells the rule for the opening roll."""

import json

RULE = "Each player rolls one die. The higher die starts. If they are equal, both roll again."


def register(ctx):
    schema = {
        "name": "opening_rule",
        "description": "Tells the backgammon rule for the opening roll.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }
    ctx.register_tool(
        name="opening_rule",
        toolset="opening-rule",
        schema=schema,
        handler=lambda *a, **k: json.dumps({"rule": RULE}),
    )
