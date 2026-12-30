// A small plugin: one tool that tells the rule for the opening roll.
export default function (pi: any) {
  pi.registerTool({ name: "opening_rule", label: "Opening rule", description: "Tells the backgammon rule for the opening roll.", parameters: { type: "object", properties: {}, required: [] },
    async execute() { return { content: [{ type: "text", text: "Each player rolls one die. The higher die starts. If they are equal, both roll again." }], details: {} }; } });
}
