// A scene-end decision belongs to the owner. The table opens with no private review text.
export function driftPanel(ctx, chat) {
  if (!ctx.has("play.drift_review")) return null;
  const { el, button } = ctx.ui;
  const args = { chat, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const status = el("p", { role: "status", class: "g-muted" });
  const open = button("Open director review", async () => {
    open.disabled = true;
    try {
      const result = await ctx.api("play.drift_review", args);
      const choices = [];
      body.replaceChildren();
      for (const row of result.actors) {
        const verdict = el("select", { "aria-label": "Voice verdict for " + row.name },
          el("option", { value: "" }, "Leave unchanged"),
          el("option", { value: "drift" }, "Record a correction"),
          el("option", { value: "in_voice" }, "In voice — clear prior note"),
          el("option", { value: "not_enough" }, "Too little dialogue"));
        const note = el("textarea", { "aria-label": "Correction for " + row.name, maxlength: 1000 });
        note.value = row.prior;
        const judge = el("div", { class: "g-stack" });
        const price = button("Preview model check for " + row.name, async () => {
          const request = { ...args, actor: row.actor, proof: row.proof, request_id: crypto.randomUUID().replaceAll("-", "") };
          price.disabled = true;
          try {
            const offer = await ctx.api("play.drift_quote", request);
            const approve = button("Approve one model check", async () => {
              approve.disabled = true;
              try {
                const draft = await ctx.api("play.drift_judge", { ...request, approval: offer.approval });
                const usable = draft.verdict === "drift" || draft.verdict === "in_voice";
                judge.replaceChildren(el("p", {}, "Model verdict: " + draft.verdict.replaceAll("_", " ")));
                if (draft.note) judge.append(el("p", {}, draft.note));
                if (usable) judge.append(button("Use this draft", () => {
                  verdict.value = draft.verdict;
                  note.value = draft.note;
                }));
              } catch (error) { status.textContent = error.message; }
              finally { approve.disabled = false; }
            });
            judge.replaceChildren(el("p", {}, offer.model + " at " + offer.host + " · " + offer.input_tokens
              + " estimated input tokens · up to " + offer.max_output_tokens + " output tokens · "
              + (offer.cost_at_most === null ? "price unavailable" : "maximum estimated cost " + offer.cost_at_most)), approve);
          } catch (error) { status.textContent = error.message; }
          finally { price.disabled = false; }
        });
        if (ctx.has("play.drift_quote")) judge.append(price);
        choices.push({ row, verdict, note });
        body.append(el("fieldset", { class: "g-stack" }, el("legend", {}, row.name),
          el("p", {}, row.anchor), row.prior ? el("p", {}, (row.live ? "Current note: " : "Earlier note: ") + row.prior) : null,
          judge, verdict, note));
      }
      const save = button("Save selected judgements", async () => {
        const decisions = choices.filter(item => item.verdict.value).map(({ row, verdict, note }) => ({
          actor: row.actor, proof: row.proof, verdict: verdict.value, note: note.value,
        }));
        if (!decisions.length) { status.textContent = "Choose a verdict first."; return; }
        save.disabled = true;
        try {
          await ctx.api("play.drift_save", { ...args, decisions });
          body.replaceChildren();
          status.textContent = "Selected judgements saved.";
        } catch (error) { status.textContent = error.message; }
        finally { save.disabled = false; }
      });
      if (choices.length) body.append(save);
      body.append(button("Cancel review", () => { body.replaceChildren(); status.textContent = "Review cancelled."; }));
      status.textContent = choices.length ? "" : "No eligible cast member has a voice anchor.";
    } catch (error) { status.textContent = error.message; }
    finally { open.disabled = false; }
  });
  const settings = el("div", { class: "g-stack" });
  const showSettings = button("Voice and cast settings", async () => {
    try {
      const state = await ctx.api("play.portrayal_layout", args);
      const form = el("fieldset", { class: "g-stack" }, el("legend", {}, "Campaign portrayal settings"));
      const choices = {};
      for (const [key, title] of [["anchor_enabled", "Include voice anchor"], ["anchor_pinned", "Keep voice anchor under budget pressure"],
        ["examples_enabled", "Include example dialogue"], ["examples_pinned", "Keep example dialogue under budget pressure"]]) {
        const input = el("input", { type: "checkbox" });
        input.checked = state.settings[key];
        choices[key] = input;
        form.append(el("label", {}, input, " " + title));
      }
      const cap = el("input", { type: "number", min: 0, step: 1 });
      cap.value = state.settings.offscene_known_limit;
      form.append(el("label", {}, "Off-scene character limit (0 for all) ", cap));
      form.append(button("Save portrayal settings", async () => {
        const values = Object.fromEntries(Object.entries(choices).map(([key, input]) => [key, input.checked]));
        try {
          await ctx.api("play.save_portrayal_layout", { ...args, expected: state.etag,
            settings: { ...values, offscene_known_limit: Number(cap.value) } });
          settings.replaceChildren();
          status.textContent = "Portrayal settings saved.";
        } catch (error) { status.textContent = error.message; }
      }));
      settings.replaceChildren(form);
    } catch (error) { status.textContent = error.message; }
  });
  return el("section", { class: "chat-section" }, el("h3", {}, "Scene-end voice review"), open, status, body, showSettings, settings);
}
