export async function showImported(slot, ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const results = el("div", { class: "g-stack", "aria-live": "polite" });
  const originals = el("div", { class: "g-stack" });
  const query = ui.field("Find in imported history");
  const limit = 20;
  let offset = 0;
  let searchOffset = 0;
  let data;

  async function load() {
    data = await ctx.api("chronicle.imported_history", { ...args, offset, limit });
    if (ctx.signal?.aborted || !data.available) return;
    body.replaceChildren(...[
      data.admission_conflict ? ui.notice("This campaign has competing chronicle versions. Resolve them before editing.") : null,
      data.unavailable.length ? ui.notice("Unavailable imported history · " + data.unavailable.join(", ")) : null,
      ...data.recaps.map(row => recap(row)),
      offset ? ui.button("Newer recaps", () => ctx.act(async () => { offset -= limit; await load(); })) : null,
      offset + limit < data.recap_total
        ? ui.button("Older recaps", () => ctx.act(async () => { offset += limit; await load(); })) : null,
    ].filter(Boolean));
    const active = new Map([data.chronicle_source, data.timeline_source].filter(Boolean).map(file => [file.family, file.sha256]));
    originals.replaceChildren(...data.editions.map(file => original(file, active.get(file.family) === file.sha256)));
  }

  function original(file, active, title = null) {
    const result = el("div", { "aria-live": "polite" });
    const name = file.path.split("/").pop();
    const label = title || (active ? "Open original " + name : "Open reviewed " + name + " (" + file.sha256.slice(0, 8) + ")");
    const button = ui.button(label, () => ctx.act(async () => {
      try {
        const found = await ctx.api("chronicle.imported_original", {
          ...args, family: file.family, edition: file.sha256, path: file.path,
        });
        result.replaceChildren(el("a", { download: found.path.split("/").pop(),
          href: "data:application/octet-stream;base64," + found.original }, "Download " + found.path.split("/").pop()));
      } catch (error) {
        result.replaceChildren(ui.errorBox(error));
      }
    }));
    return el("div", {}, button, result);
  }

  function recap(row, afterSave = load) {
    const value = row.current;
    const title = value.one_line || row.id;
    const details = [
      ["Location", value.location],
      ["Fictional date", value.date],
      ["Cast", value.cast?.join(", ")],
      ["Keywords", value.keywords?.join(", ")],
      ["Absorbed", value.absorbed],
    ].filter(([, text]) => text);
    const children = [
      row.chat ? ui.link("Open scene", "chat", [row.chat]) : el("div", { class: "g-muted" }, "Original scene unavailable"),
      value.summary ? el("p", { class: "chronicle-imported-summary" }, value.summary) : null,
      details.length ? el("dl", {}, details.flatMap(([label, text]) => [el("dt", {}, label), el("dd", {}, text)])) : null,
    ];
    if (row.conflicted || data.admission_conflict) {
      children.push(ui.notice("Resolve the competing recap versions before editing."));
    } else {
      const line = ui.field("One-line recap", { multiline: true });
      const date = ui.field("Fictional date");
      line.input.value = value.one_line || "";
      date.input.value = value.date || "";
      children.push(el("details", {}, el("summary", {}, "Correct recap"), line.node, date.node,
        ui.button("Save recap", () => ctx.act(async () => {
          const updated = await ctx.api("chronicle.correct_imported_recap", { ...args, scene: row.id, expected: row.expected,
            one_line: line.value, date: date.value });
          await afterSave(updated);
        }))));
    }
    return el("details", { class: "g-card" }, el("summary", {}, title), ...children);
  }

  function openRecap(id) {
    const detail = el("div", { "aria-live": "polite" });
    function display(row) {
      const card = recap(row, async updated => {
        await load();
        display(updated);
      });
      card.open = true;
      detail.replaceChildren(card);
    }
    return el("div", {}, ui.button("Open recap", () => ctx.act(async () => {
      const found = await ctx.api("chronicle.imported_history", { ...args, recap: id });
      if (ctx.signal?.aborted) return;
      if (found.focused_recap) {
        display(found.focused_recap);
      } else {
        detail.replaceChildren(ui.notice("This recap is unavailable."));
      }
    })), detail);
  }

  async function search() {
    const found = await ctx.api("chronicle.imported_history", { ...args, query: query.value, offset: searchOffset, limit });
    if (ctx.signal?.aborted) return;
    const rows = found.matches.rows;
    results.replaceChildren(...[
      rows.length ? el("ul", {}, rows.map(row => el("li", {},
        el("strong", {}, row.kind === "chronicle" ? row.title : "Timeline, line " + row.line),
        el("p", {}, row.text), row.chat ? ui.link("Open scene", "chat", [row.chat]) : null,
        row.kind === "timeline" ? original(row.source, true,
          "Open " + row.source.path + " (" + row.source.sha256.slice(0, 8) + ")") : openRecap(row.id))))
        : ui.empty("No matching imported history."),
      searchOffset ? ui.button("Previous results", () => ctx.act(async () => { searchOffset -= limit; await search(); })) : null,
      found.matches.truncated ? ui.button("More results", () => ctx.act(async () => { searchOffset += limit; await search(); })) : null,
    ].filter(Boolean));
  }

  const heading = ui.el("h2", { class: "g-heading" }, "Imported chronicle");
  try {
    await load();
  } catch (error) {
    if (!ctx.signal?.aborted) slot.replaceWith(ui.card({ tag: "section", label: "Imported chronicle" }, heading, ui.errorBox(error)));
    return;
  }
  if (!data.available || ctx.signal?.aborted) return;
  slot.replaceWith(ui.card({ tag: "section", label: "Imported chronicle" }, heading,
    query.node, ui.button("Search imported history", () => ctx.act(async () => { searchOffset = 0; await search(); })),
    results, body, originals));
}
