// The same field editor opens from the portrayal sheet or from a director's campaign cast.
export async function guidancePanel(ctx, ref, campaign, field) {
  const { el } = ctx.ui;
  const label = { tagline: "Tagline", voice_anchor: "Voice anchor", voice_drift: "Voice drift note" }[field];
  const box = el("section", { class: "g-stack", "aria-label": label });
  const args = { ref, field, ...(campaign ? { campaign } : {}) };
  let current;
  try { current = await ctx.api("sources.guidance", args); }
  catch (error) {
    if (error.reason === "left") throw error;
    box.append(ctx.ui.errorBox(error));
    return box;
  }
  const text = el("textarea", { "aria-label": label, rows: field === "tagline" ? 2 : 5 });
  const state = el("p", { class: "g-muted", role: "status" });
  const original = el("details", {}, el("summary", {}, "Original " + label.toLowerCase()));
  if (current.original !== null) {
    const bytes = Uint8Array.from(atob(current.original), (c) => c.charCodeAt(0));
    original.append(el("p", {}, current.path), el("pre", {}, new TextDecoder().decode(bytes)),
      el("a", { download: field + ".md", href: "data:application/octet-stream;base64," + current.original }, "Download original"));
  }
  const draw = () => {
    text.value = current.effective;
    state.textContent = label + " · " + current.origin;
  };
  const save = el("button", { type: "button", class: "g-button" }, "Save " + label.toLowerCase());
  save.addEventListener("click", async () => {
    save.disabled = true;
    try {
      current = await ctx.api("sources.save_guidance", { ...args, expected: current.etag, text: text.value });
      draw();
    } catch (error) { if (error.reason !== "left") state.textContent = error.message; }
    finally { save.disabled = false; }
  });
  draw();
  box.append(el("h3", { class: "g-heading" }, (campaign ? "Campaign " : "Character ") + label.toLowerCase()));
  if (field === "voice_drift") {
    box.append(el("p", {}, current.local || "No outstanding note."));
    if (current.local) box.append(el("p", {}, current.live ? "Applies to the current voice anchor." : "The judged voice anchor has changed."));
    if (current.fingerprint) box.append(el("code", {}, current.fingerprint));
  } else {
    box.append(state, text, save);
  }
  if (current.original !== null) box.append(original);
  if (current.inherited_original !== null && current.inherited_original !== undefined) {
    box.append(el("details", {}, el("summary", {}, "Inherited original " + label.toLowerCase()),
      el("p", {}, current.inherited_path), el("a", { download: field + ".md",
        href: "data:application/octet-stream;base64," + current.inherited_original }, "Download inherited original")));
  }
  const revisions = el("div", { class: "g-stack" });
  const history = ctx.ui.button("Compare " + label.toLowerCase() + " revisions", async () => {
    try {
      const result = await ctx.api("sources.guidance", { ...args, history: true });
      if (!result.revisions.length) { revisions.replaceChildren(el("p", {}, "No local revisions.")); return; }
      revisions.replaceChildren(...result.revisions.map((r, i) => {
        const row = el("details", {}, el("summary", {}, (i ? "Earlier" : "Current") + " · " + r.ref.split("@").pop()),
          el("pre", {}, r.disabled ? "Disabled" : r.text || "Empty"));
        if (field !== "voice_drift" && i) row.append(ctx.ui.button("Use this text", () => { text.value = r.text; text.focus(); }));
        return row;
      }));
    } catch (error) { revisions.replaceChildren(ctx.ui.errorBox(error)); }
  });
  box.append(history, revisions);
  return box;
}
