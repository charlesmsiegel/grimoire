const kinds = {
  send: "Player speech", direct: "Director note", roll: "Roll", task: "Scene task", opener: "Scene opener",
};
const modes = [{ value: "insert", label: "Insert" }, { value: "send", label: "Send" }];
const tasks = [
  { value: "rolling_summary", label: "Rolling summary" },
  { value: "scene_break", label: "Scene break" },
  { value: "next_scene", label: "Next scene" },
];

export function quickReplyEditor(ctx, scope) {
  const { el, button, field, choice, notice } = ctx.ui;
  const args = { scope, audience: "director" };
  const content = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Quick replies"), content);
  let state;
  let rows = [];

  async function load() {
    state = await ctx.api("quick_replies.read", args);
    if (ctx.signal?.aborted) return;
    rows = state.replies || [];
    draw();
  }

  function controls(row, index) {
    const title = row.hidden ? "Hidden · " + row.id : (row.label || row.id);
    if (!row.hidden && !Object.hasOwn(kinds, row.kind)) {
      return el("div", { class: "g-card" }, title, notice("This saved action needs a compatible reader."));
    }
    if (!state.editable) return el("div", {}, title);
    function move(offset) {
      const next = index + offset;
      [rows[next], rows[index]] = [rows[index], rows[next]];
      draw();
    }
    const remove = button(row.hidden ? "Restore inherited reply" : "Remove", () => {
      rows.splice(index, 1);
      draw();
    });
    if (row.hidden) return el("div", {}, title, remove);
    const label = field("Shortcut label", { value: row.label });
    label.input.addEventListener("input", () => { row.label = label.value; });
    const inputs = [label.node];
    if (row.kind === "send" || row.kind === "direct") {
      const text = field("Shortcut text", { value: row.text, multiline: true });
      text.input.addEventListener("input", () => { row.text = text.value; });
      inputs.push(text.node, choice("Shortcut mode", modes, {
        value: row.mode, onchange: value => { row.mode = value; },
      }).node);
    }
    if (row.kind === "roll") {
      const notation = field("Dice notation", { value: row.notation });
      const rollLabel = field("Roll label", { value: row.roll_label || "" });
      notation.input.addEventListener("input", () => { row.notation = notation.value; });
      rollLabel.input.addEventListener("input", () => { row.roll_label = rollLabel.value; });
      inputs.push(notation.node, rollLabel.node);
    }
    if (row.kind === "task") {
      inputs.push(choice("Scene task", tasks, { value: row.task, onchange: value => { row.task = value; } }).node);
    }
    return el("details", { class: "g-card" }, el("summary", {}, title), kinds[row.kind],
      row.kind === "send" ? null : notice("This action is saved. Running it in V2 is pending."),
      ...inputs, el("div", { class: "g-row" },
        index > 0 ? button("Move up", () => move(-1)) : null,
        index + 1 < rows.length ? button("Move down", () => move(1)) : null, remove));
  }

  function original(file) {
    const result = el("div", {});
    const name = file.path.split("/").pop();
    return el("div", {}, button("Open " + name + " (" + file.sha256.slice(0, 8) + ")", () => ctx.act(async () => {
      const shown = await ctx.api("quick_replies.original", { ...args, path: file.path, sha256: file.sha256 });
      if (!ctx.signal?.aborted) result.replaceChildren(el("a", {
        download: name, href: "data:application/octet-stream;base64," + shown.original,
      }, "Download " + name));
    })), result);
  }

  function draw() {
    if (!state.available) {
      content.replaceChildren(notice("This scope has no reviewed quick replies."));
      return;
    }
    const overrides = new Set(rows.filter(row => row.hidden || Object.hasOwn(kinds, row.kind)).map(row => row.id));
    const reserved = new Set([...rows.map(row => row.id), ...(state.reserved || [])]);
    for (const id of state.masks || []) overrides.add(id);
    const inherited = state.inherited.filter(row => !overrides.has(row.id));
    const issues = Object.keys(state.pending);
    content.replaceChildren(...[
      state.world_status ? notice("World quick replies are unavailable.") : null,
      state.editable ? null : notice("The reviewed set cannot be edited while it is unavailable or conflicted."),
      issues.length ? notice("Unresolved source entries · " + issues.join(", ")) : null,
      ...rows.map(controls),
      ...inherited.map(row => el("div", { class: "g-row" }, row.label + " · inherited",
        state.editable && !reserved.has(row.id) ? button("Hide " + row.label, () => {
          rows.push({ id: row.id, hidden: true });
          draw();
        }) : null)),
      state.editable ? button("Add player reply", () => {
        let index = 1;
        while (reserved.has("reply-" + index)) index++;
        rows.push({ id: "reply-" + index, kind: "send", label: "New reply", text: "", mode: "insert" });
        draw();
        Array.from(content.querySelectorAll("details")).at(-1)?.setAttribute("open", "");
      }) : null,
      state.editable ? button("Save quick replies", event => ctx.act(async () => {
        const save = event.currentTarget;
        save.disabled = true;
        try {
          state = await ctx.api("quick_replies.save", { ...args, expected: state.expected,
            replies: rows.filter(row => row.hidden || Object.hasOwn(kinds, row.kind)) });
        } finally {
          save.disabled = false;
        }
        if (ctx.signal?.aborted) return;
        rows = state.replies;
        draw();
        content.append(notice("Quick replies saved."));
      })) : null,
      ...state.editions.map(original),
    ].filter(Boolean));
  }

  panel.addEventListener("toggle", () => {
    if (panel.open && !state) ctx.act(load);
  });
  return panel;
}
