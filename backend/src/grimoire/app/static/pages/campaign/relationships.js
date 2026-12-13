const METERS = { trust: "Trust", affection: "Affection", tension: "Tension" };

export function relationshipsPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Imported relationships"), body);
  let pair = {};
  let latest = 0;

  function item(row) {
    const feeling = row.kind === "feeling";
    const title = row.a_name + (feeling ? " toward " : " and ") + row.b_name;
    const fields = feeling ? { ...METERS, note: "Note" } : { type: "Bond type" };
    const state = el("ul", {}, ...Object.entries(fields).map(([key, label]) =>
      el("li", {}, label + " · " + (row[key] === "" ? "Empty" : row[key]))));
    const record = el("article", { class: "g-stack g-card" }, el("h4", {}, title),
      el("div", { class: "g-muted" }, feeling ? "Directed feeling" : "Shared bond"), state,
      row.since_scene ? el("div", { class: "g-muted" }, "Recorded from V1 scene " + row.since_scene) : null,
      !row.a_ref || !row.b_ref ? ui.notice("An original actor is unavailable.") : null,
      row.removed_upstream ? ui.notice("This standing was removed from the reviewed V1 source.") : null,
      row.conflicted ? ui.notice("Review competing revisions in Devices and sync.") : null);
    if (!row.editable || !ctx.has("campaign.save_imported_relationship")) return record;
    const editor = el("details", { class: "g-stack" }, el("summary", {}, "Edit standing"));
    const inputs = Object.entries(fields).map(([key, label]) => {
      const numeric = key in METERS;
      const input = el(key === "note" ? "textarea" : "input",
        numeric ? { type: "number", min: "0", max: "5", step: "1", required: "" } : { maxlength: "4096" });
      input.value = row[key];
      return { key, input, initial: input.value, numeric, node: el("label", { class: "g-stack" }, label, input) };
    });
    const button = ui.button("Save standing", () => ctx.act(async () => {
      const changes = inputs.filter(({ input, initial }) => input.value !== initial);
      if (!changes.length) return;
      if (!inputs.every(({ input }) => input.reportValidity())) return;
      const fields = Object.fromEntries(changes.map(({ key, input, numeric }) => [key, numeric ? input.valueAsNumber : input.value]));
      button.disabled = true;
      try {
        await ctx.api("campaign.save_imported_relationship", {
          ...args, key: row.key, expected: row.expected, a_ref: row.a_ref, b_ref: row.b_ref, fields,
        });
        ctx.notify("Relationship saved.");
        await load();
      } finally {
        button.disabled = false;
      }
    }));
    editor.append(...inputs.map(({ node }) => node), button);
    record.append(editor);
    return record;
  }

  function notices(family) {
    if (!family) return [];
    const gaps = family.unavailable.length + Object.keys(family.unresolved).length;
    return [
      family.conflicted ? ui.notice("Review competing revisions in Devices and sync.") : null,
      family.upstream_removed ? ui.notice("The latest V1 review found this source file had been removed.") : null,
      gaps ? el("details", {}, el("summary", {}, "Some imported records need review"),
        el("ul", {}, ...family.unavailable.map(position => el("li", {}, "Unavailable · " + position)),
          ...Object.entries(family.unresolved).map(([position, reason]) =>
            el("li", {}, position + " · " + reason.replaceAll("_", " "))))) : null,
    ];
  }

  function change(row) {
    const scene = row.chat && ctx.registered("chat")
      ? ui.link(row.scene_title || row.scene, "chat", [row.chat])
      : el("span", {}, row.scene + (row.scene_gone ? " · Deleted V1 scene" : " · Scene unavailable"));
    return el("li", { class: "g-stack", value: row.position },
      el("strong", {}, row.label || row.a_name + " and " + row.b_name),
      !row.a_ref || !row.b_ref ? ui.notice("An original actor is unavailable.") : null,
      el("div", { class: "g-muted" }, "V1 row " + row.position + " · " + row.kind + " · " + row.source +
        " · recorded " + (row.ts || "at an unknown time")),
      el("div", {}, scene, row.scene_date ? " · " + row.scene_date : null),
      el("div", {}, "Before · " + row.before), el("div", {}, "After · " + row.after));
  }

  function download(edition, active) {
    const filename = edition.path.split("/").pop();
    const status = el("span", { role: "status" });
    const label = "Download " + filename + (active ? " · Current" : " · " + edition.sha256.slice(0, 12));
    const button = ui.button(label, () => ctx.act(async () => {
      try {
        const { original } = await ctx.api("campaign.imported_relationship_original", {
          ...args, path: edition.path, sha256: edition.sha256,
        });
        el("a", { download: filename, href: "data:application/octet-stream;base64," + original }).click();
        status.textContent = "";
      } catch (error) {
        status.textContent = "The original is unavailable on this device.";
      }
    }), { size: "small" });
    return el("div", { class: "g-row" }, button, status);
  }

  async function load() {
    const now = ++latest;
    const { available, standing, history, editions } = await ctx.api("campaign.imported_relationships", { ...args, ...pair });
    if (now !== latest || ctx.signal?.aborted) return;
    if (!available) {
      body.replaceChildren(ui.empty("This campaign has no reviewed V1 relationships."));
      return;
    }
    const options = [{ value: "", label: "Choose actor" }, ...(history?.choices || []).map(({ value, name }) =>
      ({ value, label: name + " · " + value }))];
    const first = ui.choice("First history actor", options, { value: pair.a || "" });
    const second = ui.choice("Second history actor", options, { value: pair.b || "" });
    const filter = ui.button("Filter history", () => ctx.act(async () => {
      if (!first.value || !second.value || first.value === second.value) {
        ctx.notify("Choose two distinct original actors.", { bad: true });
        return;
      }
      pair = { a: first.value, b: second.value };
      await load();
    }));
    const clear = ui.button("Show all history", () => ctx.act(async () => { pair = {}; await load(); }));
    const active = [standing?.source, history?.source].filter(Boolean);
    const content = [
      el("h3", {}, "Current standing"), ...notices(standing),
      ...(standing?.rows.map(item) || []),
      el("h3", {}, "Change history"), ...notices(history),
      options.length > 1 ? el("div", { class: "g-row" }, first.node, second.node, filter, pair.a ? clear : null) : null,
      history?.rows.length ? el("ol", {}, ...history.rows.map(change)) : ui.empty("No readable history for this selection."),
      el("h3", {}, "Reviewed originals"),
      ...(editions || []).map(edition => download(edition, active.some(source => source.sha256 === edition.sha256 && source.path === edition.path))),
    ];
    body.replaceChildren(...content.filter(Boolean));
  }

  panel.addEventListener("toggle", () => { if (panel.open) ctx.act(load); });
  return panel;
}
