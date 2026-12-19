// Immutable, reviewed V1 editions. Scene and cast labels have no current authority.
export function storyLedgers(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const body = el("div", { class: "g-stack" });
  const args = { campaign, audience: "director" };
  const button = (label, action) => ui.button(label, () => ctx.act(action));
  const field = (name, text) => text ? el("div", {}, el("strong", {}, name + " "), text) : null;
  let revision = 0;

  function entry(row, kind) {
    if (kind === "continuity") {
      return el("li", { class: "g-card g-stack" }, el("strong", {}, row.id),
        field("Section", row.status), field("Recorded target", row.to), field("Final recorded target", row.resolved),
        field("Check original", row.warning), field("From", row.a), field("Relation", row.relation), field("To", row.b),
        field("Scene", row.scene), field("Kind", row.kind), field("References", row.refs?.join(", ")),
        field("Decision", row.decision), field("Source", row.source), field("Created", row.created), field("Note", row.note));
    }
    const detail = kind === "plot" ? [
      field("Last scene", row.last_scene),
      el("ol", {}, row.beats.map(beat => el("li", {}, field("Scene", beat.scene), el("p", {}, beat.text)))),
    ] : [
      el("p", {}, row.premise), field("Focus", row.focus), field("Cast", row.cast.join(", ")),
      field("Location", row.location), field("Date", row.date), field("Without a player character", row.pcless ? "Yes" : "No"),
      field("Source", row.source), field("Created", row.created), field("Used in", row.used_scene),
      ...row.drivers.map(driver => field("Driver", driver.ref + " · " + driver.action)),
      row.time_anchor ? field("Time anchor", [row.time_anchor.ref, row.time_anchor.relation, row.time_anchor.native].join(" · ")) : null,
    ];
    return el("li", { class: "g-card g-stack" }, el("strong", {}, row.title || row.id),
      el("span", { class: "g-muted" }, row.status + " · " + row.id), ...detail);
  }

  async function load(kind, edition = null, status = "all", query = "", offset = 0) {
    const version = ++revision;
    const current = () => version === revision && panel.isConnected;
    body.replaceChildren(el("p", { role: "status" }, "Opening planning history…"));
    let result;
    try {
      result = await ctx.api("chronicle.imported_story", { ...args, kind, edition, status, query, offset });
    } catch (error) {
      if (current()) body.replaceChildren(el("p", { role: "alert" }, "This planning edition could not be verified."));
      return;
    }
    if (!current()) return;
    const name = { plot: "plot.json", ideas: "scene_ideas.json", continuity: "continuity.json" }[kind];
    if (!result.editions.length) {
      body.replaceChildren(el("p", {}, "No reviewed editions of " + name + "."));
      return;
    }
    const versions = result.editions.map(file => button(file.path + " · " + file.sha256.slice(0, 12),
      () => load(kind, file.edition)));
    body.replaceChildren(el("p", {}, "Historical editions of " + name + ". Choose a version to inspect it."), ...versions);
    if (!result.selected) return;
    const selected = result.selected;
    const source = result.editions.find(file => file.edition === selected);
    body.append(el("p", {}, "Viewing " + source.sha256.slice(0, 12)),
      button("Download " + name, async () => {
        const data = await ctx.api("chronicle.imported_story_original", { ...args, kind, edition: selected });
        if (current()) el("a", { download: name, href: "data:application/octet-stream;base64," + data.original }).click();
      }));
    if (result.unreadable) {
      body.append(el("p", { role: "alert" }, "Only the original is available. The document could not be read."));
      return;
    }
    if (kind === "continuity") body.append(el("p", {}, "These recorded decisions have no effect on live records. Their targets may no longer exist."));
    if (result.issues.length) body.append(el("p", { role: "alert" },
      (kind === "continuity" ? "Check the original for " : "Check the original for incomplete records at positions ") +
      result.issues.join(", ")));
    const filters = { plot: ["all", "open", "closed"], ideas: ["all", "active", "used", "dismissed"],
      continuity: ["all", "aliases", "links", "suppressions"] }[kind];
    const chooser = el("select", { "aria-label": "Planning status" },
      filters.map(value => el("option", { value }, value === "open" ? "Open and advanced" : value)));
    chooser.value = status;
    const search = ui.field("Search planning history", { value: query });
    body.append(chooser, search.node, button("Filter history", () => load(kind, selected, chooser.value, search.input.value)),
      el("p", { role: "status" }, result.total + " matching records"),
      el("ul", { class: "g-stack" }, result.rows.map(row => entry(row, kind))));
    if (offset) body.append(button("Previous records", () => load(kind, selected, status, query, offset - 20)));
    if (offset + 20 < result.total) body.append(button("Next records", () => load(kind, selected, status, query, offset + 20)));
  }

  const panel = el("details", { class: "g-card g-stack" }, el("summary", {}, "Imported plot threads, scene ideas and continuity"),
    el("p", {}, "These are historical records. References use the original V1 names."),
    el("div", { class: "g-row" }, button("Plot threads", () => load("plot")), button("Scene ideas", () => load("ideas")),
      button("Continuity decisions", () => load("continuity"))), body);
  panel.addEventListener("toggle", () => {
    if (panel.open && !revision) ctx.act(() => load("plot"));
  });
  return panel;
}
