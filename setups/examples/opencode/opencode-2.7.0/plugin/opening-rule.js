// A small plugin: one tool that tells the rule for the opening roll.
const RULE = "Each player rolls one die. The higher die starts. If they are equal, both roll again.";

export default {
  id: "opening-rule",
  async setup(ctx) {
    await ctx.tool.transform((tools) => {
      tools.add({
        name: "opening_rule",
        description: "Tells the backgammon rule for the opening roll.",
        input: { type: "object", properties: {}, additionalProperties: false },
        execute: async () => ({ content: RULE }),
      });
    });
  },
};
