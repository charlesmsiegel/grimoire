// The standing state V1 carried for each imported cast member. The director reads and edits it here;
// in play a speaking character receives only its own.
export function statesPanel(ctx, campaign) {
  const { el } = ctx.ui;
  const content = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Character state"), content);
  const args = { campaign, audience: "director" };
  const editor = el("div", { class: "g-stack" });
  let request = 0;
  function area(label, value) {
    const text = el("textarea", { "aria-label": label, rows: 3 });
    text.value = value;
    return { text, node: el("label", { class: "g-stack" }, label, text) };
  }
  async function open(actor) {
    const turn = ++request;
    const selection = { ...args, actor };
    editor.replaceChildren();  // the previous character's Save must not outlive the selection
    let view;
    try {
      view = await ctx.api("chronicle.campaign_state", selection);
    } catch (error) {
      if (turn === request) editor.replaceChildren(ctx.ui.empty("This character's state cannot be read on this device yet."));
      return;
    }
    if (turn !== request || ctx.signal?.aborted) return;
    const current = area("Current state", view.current_state);
    const knows = area("Knows", view.knows);
    const suspects = area("Suspects", view.suspects);
    const use = el("input", { type: "checkbox", "aria-label": "Use in play" });
    use.checked = view.use_in_play;
    const status = el("span", { role: "status" });
    const save = ctx.ui.button("Save state", () => ctx.act(async () => {
      const inputs = [current.text, knows.text, suspects.text, use, save];
      for (const input of inputs) input.disabled = true;
      try {
        view = await ctx.api("chronicle.save_campaign_state", { ...selection, expected: view.etag,
          current_state: current.text.value, knows: knows.text.value, suspects: suspects.text.value,
          use_in_play: use.checked });
        current.text.value = view.current_state;
        knows.text.value = view.knows;
        suspects.text.value = view.suspects;
        stamp.remove();  // V1's timestamp describes the original, not this edit
        status.textContent = "Saved";
      } finally { for (const input of inputs) input.disabled = false; }
    }));
    const note = view.kind === "pcs"
      ? "A player character's state is kept for you and is never sent to a model."
      : "In play this character is given its own state. The director is given current state and what it knows, and its suspicions only when no player is in the scene.";
    const stamp = el("p", { class: "g-muted" }, view.updated ? "Last updated in V1: " + view.updated : "");
    const origin = view.original === null ? "Written in V2. " : "Carried over from V1. ";
    editor.replaceChildren(el("p", { class: "g-muted" }, origin + note), current.node, knows.node,
      suspects.node, el("label", {}, use, " Use in play"), save, status);
    if (view.updated) editor.append(stamp);
    if (view.original !== null) editor.append(el("a", { download: "state.md",
      href: "data:application/octet-stream;base64," + view.original }, "Download original state"));
  }
  async function load() {
    const { characters } = await ctx.api("chronicle.campaign_states", args);
    if (ctx.signal?.aborted) return;
    if (!characters.length) { content.replaceChildren(ctx.ui.empty("No imported characters in this campaign.")); return; }
    const choices = characters.map(row => ({ value: row.actor,
      label: row.name + (row.kind === "pcs" ? " (player character)" : "") + (row.status === "ok" ? "" : " (unavailable)") }));
    const field = ctx.ui.choice("Character", choices, { onchange: value => ctx.act(() => open(value)) });
    content.replaceChildren(field.node, editor);
    await open(field.value);
  }
  panel.addEventListener("toggle", () => { if (panel.open) ctx.act(load); });
  return panel;
}
