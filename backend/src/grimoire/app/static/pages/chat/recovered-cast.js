// Reviewing a cast affects future play of this exact recovered scene.
export function castReview(ctx, scene, reopen) {
  const { ui } = ctx;
  const { el } = ui;
  const box = el("div", { class: "g-stack" });
  const history = scene.recovered_history;
  const reconciled = history.status === "scene_identity_reconciled";
  if (!ctx.has("history.cast_options") || (!reconciled &&
      (!history.cast.length || !["cast_review_required", "scene_authorship_unresolved"].includes(history.status)))) return box;
  const chat = scene.chat;
  const describe = row => row.actor ? row.actor + " / " + row.role + " / " + row.pin : "Leave absent";
  function start() {
    box.replaceChildren(ui.button(history.future_reviewed ? "View future cast" : "Choose future cast",
      () => ctx.act(async () => {
        const options = await ctx.api("history.cast_options", { chat });
        const chosen = new Map();
        const original = new Map((options.reviewed || []).map(row => [row.slot, row]));
        const fields = [];
        let preview;
        const decision = el("div", { class: "g-stack" });
        const choices = options.actors.flatMap(actor => actor.roles.map(role => ({
          actor: actor.actor, pin: actor.pin, role, name: actor.name, controller: actor.controller })));
        for (const slot of options.slots) {
          const prior = original.get(slot.slot);
          const rows = [{ value: "", label: "Choose an actor or leave absent" }, { value: "absent", label: "Leave absent" },
            ...choices.map((item, i) => ({ value: String(i), label: item.name + " / " + item.role + " / " + item.actor +
              " / " + item.pin + " / " + item.controller }))];
          const index = prior && choices.findIndex(item => item.actor === prior.actor && item.pin === prior.pin && item.role === prior.role);
          const initial = !prior ? "" : !prior.actor ? "absent" : index >= 0 ? String(index) : "";
          function choose(value) {
            preview = null;
            decision.replaceChildren();
            if (!value) chosen.delete(slot.slot);
            else {
              const item = value === "absent" ? { actor: null, role: null, pin: null } : choices[Number(value)];
              chosen.set(slot.slot, { slot: slot.slot, actor: item.actor, role: item.role, pin: item.pin });
            }
          }
          choose(initial);
          const select = ui.choice(slot.slot + (slot.version ? " / " + slot.version : ""), rows, { value: initial, onchange: choose });
          fields.push(select.node);
          if (prior) fields.push(el("p", {}, "Reviewed for future play: " + describe(prior)));
        }
        const inspect = ui.button("Preview future cast", () => ctx.act(async () => {
          if (chosen.size !== options.slots.length) {
            decision.replaceChildren(ui.notice("Choose an actor or leave each historical slot absent."));
            return;
          }
          preview = await ctx.api("history.cast_preview", { chat, bindings: [...chosen.values()] });
          decision.replaceChildren(el("ul", {}, ...preview.bindings.map(row => el("li", {}, row.slot + " / " + describe(row)))),
            ui.button("Approve future cast", () => ctx.act(async () => {
              if (!preview) return;
              await ctx.api("history.cast_apply", { chat, bindings: preview.bindings, expected: preview.expected });
              await reopen();
            })));
        }));
        box.replaceChildren(el("h2", {}, "Future cast"), ...fields, ui.actions(inspect, ui.button("Close review", start)), decision);
      })));
  }
  start();
  return box;
}
