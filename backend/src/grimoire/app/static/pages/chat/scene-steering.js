// The owner revises the durable scene log separately from individual response guidance.
export function sceneSteering(ctx, chat) {
  if (!ctx.has("steering.read")) return null;
  const { el, button, field } = ctx.ui;
  const body = el("div", {class: "g-stack", "aria-live": "polite"});
  async function edit() {
    const data = await ctx.api("steering.read", {chat});
    if (ctx.signal.aborted) return;
    const rows = data.entries.map(entry => ({entry, input: field("Steering", {value: entry.text, multiline: true})}));
    function draw() {
      const items = rows.map((row, index) => el("li", {}, row.input.node,
        index ? button("Move earlier", () => { rows.splice(index - 1, 0, rows.splice(index, 1)[0]); draw(); }) : null,
        button("Remove", () => { rows.splice(index, 1); draw(); })));
      body.replaceChildren(el("ol", {}, ...items), button("Add guidance", () => {
        rows.push({entry: {}, input: field("Steering", {multiline: true})}); draw();
      }), button("Save steering", () => ctx.act(async () => {
        await ctx.api("steering.save", {chat, expected: data.expected,
          entries: rows.map(row => ({...row.entry, text: row.input.value}))});
        await edit();
      })));
    }
    draw();
  }
  async function review() {
    const data = await ctx.api("scene.end_review", {chat});
    if (ctx.signal.aborted) return;
    const summary = field("Scene summary", {multiline: true, value: data.summary});
    body.replaceChildren(el("h3", {}, "Scene transcript"),
      el("ol", {}, ...data.story.map(row => el("li", {}, row.speaker + ": ", row.text))),
      el("h3", {}, "Steering for review"),
      el("ol", {}, ...data.steering.map(text => el("li", {}, text))),
      el("h3", {}, "Accepted event citations"), el("ul", {}, ...data.cites.map(id => el("li", {}, id))),
      summary.node, button("Save scene summary", () => ctx.act(async () => {
        await ctx.api("scene.end_save", {chat, expected: data.basis, cites: data.cites, summary: summary.value});
        await review();
      })));
  }
  return el("section", {class: "g-stack"}, button("Edit scene steering", () => ctx.act(edit)),
    button("Review scene ending", () => ctx.act(review)), body);
}
