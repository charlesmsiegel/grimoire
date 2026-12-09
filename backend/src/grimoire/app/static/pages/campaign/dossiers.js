export function dossiersPanel(ctx, campaign) {
  const { el } = ctx.ui;
  const content = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Campaign dossiers"), content);
  const args = { campaign, audience: "director" };
  let request = 0;
  async function open(actor) {
    const turn = ++request;
    const selection = { ...args, actor };
    let view = await ctx.api("chronicle.campaign_dossier", selection);
    if (turn !== request || ctx.signal?.aborted) return;
    const text = el("textarea", { "aria-label": "Campaign dossier", rows: 5 });
    text.value = view.text;
    const status = el("span", { role: "status" });
    const save = ctx.ui.button("Save dossier", () => ctx.act(async () => {
      save.disabled = true;
      try {
        view = await ctx.api("chronicle.save_campaign_dossier", { ...selection, expected: view.etag, text: text.value });
        text.value = view.text;
        status.textContent = "Saved";
      } finally { save.disabled = false; }
    }));
    editor.replaceChildren(text, save, status);
    if (view.original !== null) editor.append(el("a", { download: "dossier.md",
      href: "data:application/octet-stream;base64," + view.original }, "Download original dossier"));
  }
  const editor = el("div", { class: "g-stack" });
  async function load() {
    const { characters } = await ctx.api("chronicle.campaign_dossiers", args);
    if (ctx.signal?.aborted) return;
    if (!characters.length) { content.replaceChildren(ctx.ui.empty("No imported characters in this campaign.")); return; }
    const choices = characters.map(row => ({ value: row.actor, label: row.name }));
    const field = ctx.ui.choice("Character dossier", choices, { onchange: value => ctx.act(() => open(value)) });
    content.replaceChildren(field.node, editor);
    await open(field.value);
  }
  panel.addEventListener("toggle", () => { if (panel.open) ctx.act(load); });
  return panel;
}
