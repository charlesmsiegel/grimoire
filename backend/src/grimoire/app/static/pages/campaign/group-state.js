const FIELDS = {
  goals: "Goals", resources: "Resources", focus: "Focus", public_perception: "Public perception", secrets: "Secrets",
};

export function groupStatePanel(ctx, campaign) {
  const { el } = ctx.ui;
  const body = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Group state"), body);
  const args = { campaign, audience: "director" };
  const editor = el("div", { class: "g-stack" });
  let sequence = 0;

  async function open(group) {
    const current = ++sequence;
    const selection = { ...args, group };
    editor.replaceChildren();
    let state;
    try {
      state = await ctx.api("chronicle.group_state", selection);
    } catch (error) {
      if (current === sequence) editor.replaceChildren(ctx.ui.empty("This group's state is unavailable on this device."));
      return;
    }
    if (current !== sequence || ctx.signal?.aborted) return;
    const inputs = Object.entries(FIELDS).map(([key, label]) => {
      const text = el("textarea", { rows: 3, "aria-label": label });
      text.value = state[key];
      return { key, text, node: el("label", { class: "g-stack" }, label, text) };
    });
    const status = el("span", { role: "status" });
    const stamp = el("p", { class: "g-muted" }, state.updated ? "Last updated in V1: " + state.updated : "");
    const save = ctx.ui.button("Save group state", () => ctx.act(async () => {
      const controls = [...inputs.map(input => input.text), save];
      for (const control of controls) control.disabled = true;
      try {
        const fields = Object.fromEntries(inputs.map(({ key, text }) => [key, text.value]));
        state = await ctx.api("chronicle.save_group_state", { ...selection, ...fields, expected: state.etag });
        for (const { key, text } of inputs) text.value = state[key];
        stamp.remove();
        status.textContent = "Saved";
      } finally {
        for (const control of controls) control.disabled = false;
      }
    }));
    editor.replaceChildren(...inputs.map(input => input.node), save, status,
      el("a", { download: "state.md", href: "data:application/octet-stream;base64," + state.original },
        "Download original group state"));
    if (state.updated) editor.prepend(stamp);
  }

  async function load() {
    const { groups } = await ctx.api("chronicle.group_states", args);
    if (ctx.signal?.aborted) return;
    if (!groups.length) {
      body.replaceChildren(ctx.ui.empty("No imported group state is available for this campaign."));
      return;
    }
    const choices = groups.map(row => ({ value: row.ref, label: row.name + (row.status === "ok" ? "" : " (unavailable)") }));
    const picker = ctx.ui.choice("Group", choices, { onchange: open });
    body.replaceChildren(picker.node, editor);
    await open(picker.value);
  }

  panel.addEventListener("toggle", () => { if (panel.open) ctx.act(load); });
  return panel;
}
