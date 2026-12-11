// Historical controls affect only the saved presentation of this exact post.
export function stagePanel(ctx, chat, page, post, refresh) {
  const { ui } = ctx, { el } = ui;
  const stage = post.stage;
  const panel = el("details", {}, el("summary", {}, "Stage"));
  if (stage.status === "checkpoint_unavailable") {
    panel.append(el("p", {}, "Historical stage information is unavailable for this post."));
    return panel;
  }
  if (stage.status === "legacy_cast") panel.append(el("p", {}, "Per-post cast was not recorded. Showing scene cast."));
  if (stage.location_id) {
    const label = stage.status === "legacy_cast" ? "Approximate backdrop — " : "Location — ";
    panel.append(el("p", {}, label + stage.location_id));
  }
  const loaders = [];
  const picture = (ref) => ctx.picture(ref).catch(() => null);
  panel.addEventListener("toggle", () => {
    if (panel.open) for (const load of loaders.splice(0)) load();
  });
  if (stage.background_image) {
    const image = el("img", { alt: stage.location_id || "Background", hidden: true,
      class: "chat-stage-background" });
    loaders.push(async () => {
      const url = await picture(stage.background_image);
      if (url) { image.src = url; image.hidden = false; }
    });
    panel.append(image);
  }
  const actors = structuredClone(stage.override.actors);
  const selector = (label, entries, value) => el("select", { "aria-label": label },
    el("option", { value: "", selected: !value }, "Automatic"),
    entries.map(key => el("option", { value: key, selected: key === value }, key)));
  for (const actor of stage.actors) {
    const target = actors[actor.ref] || {};
    const box = el("fieldset", {}, el("legend", {}, actor.ref + " (" + actor.version_id + ")"));
    const photo = el("img", { alt: actor.ref, class: "chat-stage-portrait", hidden: true });
    const choices = actor.candidates || [];
    const frame = el("div", { class: "chat-stage-frame", hidden: true }, photo);
    let pose;
    let index = 0;
    const load = async () => {
      while (index < choices.length) {
        const candidate = choices[index++];
        const url = await picture(candidate.image);
        if (url) {
          pose?.cancel();
          const { scale = 1, offset_x = 0, offset_y = 0 } = candidate.presentation || {};
          const geometry = { left: (50 + 100 * offset_x) + "%", bottom: (100 * offset_y) + "%",
            transform: "translateX(-50%) scale(" + scale + ")" };
          pose = photo.animate([geometry, geometry], { duration: 0, fill: "both" });
          frame.hidden = false; photo.hidden = false; photo.src = url; return;
        }
      }
      frame.hidden = true; photo.hidden = true;
    };
    photo.addEventListener("error", load);
    if (choices.length) loaders.push(load);
    box.append(frame);
    const hidden = el("input", { type: "checkbox" });
    hidden.checked = target.hidden === true;
    const outfits = actor.outfits || {};
    const outfit = selector("Outfit for " + actor.ref, Object.keys(outfits), target.outfit);
    let expression = selector("Expression for " + actor.ref, outfits[target.outfit || actor.automatic_outfit] || [], target.expression);
    function changed() {
      const next = {};
      if (hidden.checked) next.hidden = true;
      if (outfit.value) next.outfit = outfit.value;
      if (expression.value) next.expression = expression.value;
      if (Object.keys(next).length) actors[actor.ref] = next; else delete actors[actor.ref];
    }
    outfit.addEventListener("change", () => {
      const next = selector("Expression for " + actor.ref, outfits[outfit.value || actor.automatic_outfit] || [], null);
      expression.replaceWith(next); expression = next;
      expression.addEventListener("change", changed); changed();
    });
    expression.addEventListener("change", changed); hidden.addEventListener("change", changed);
    box.append(el("label", {}, hidden, " Hide actor"), outfit, expression);
    panel.append(box);
  }
  const background = selector("Background", ["none", ...(stage.backgrounds || []).map(row => row.name)], stage.override.background);
  panel.append(background);
  const save = (actors, background) => ctx.act(async () => {
    await ctx.api("history.edit_stage", { chat, page, ordinal: post.ordinal, post_id: post.original_id, source: stage.source,
      expected: stage.revision, selection: stage.selection, actors, background });
    await refresh();
  });
  if (ctx.has("history.edit_stage")) panel.append(ui.actions(
    ui.button("Save presentation", () => save(actors, background.value || null)),
    ui.button("Reset presentation", () => save({}, null))));
  return panel;
}
