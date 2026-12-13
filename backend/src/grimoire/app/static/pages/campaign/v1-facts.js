export function factsPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const query = el("input", { type: "search", "aria-label": "Filter imported facts", maxlength: 512 });
  const edition = el("select", { "aria-label": "Fact edition" });
  const results = el("div", { class: "g-stack", "aria-live": "polite" });
  const downloads = el("div", { class: "g-stack" });
  const filter = el("form", { class: "g-row" }, query, el("button", { type: "submit" }, "Filter"));
  const body = el("div", { class: "g-stack" }, filter, edition, results, downloads);
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Imported facts"), body);
  let approved = [], selected = null, focus = null;
  let request = 0;

  const showOriginals = async () => {
    const { originals } = await ctx.api("campaign.imported_fact_originals", args);
    if (ctx.signal?.aborted) return;
    downloads.replaceChildren(...originals.map(({ path, sha256 }) => {
      const link = el("span", {}, path + " · " + sha256.slice(0, 12));
      const load = el("button", { type: "button" }, "Get original");
      load.addEventListener("click", () => ctx.act(async () => {
        const file = await ctx.api("campaign.imported_fact_originals", { ...args, path, sha256 });
        if (ctx.signal?.aborted) return;
        load.replaceWith(el("a", { href: "data:application/octet-stream;base64," + file.original,
          download: path.split("/").pop() }, "Download original " + path.split("/").pop()));
      }));
      return el("div", { class: "g-row" }, link, load);
    }));
  };

  const card = (row, page, offset) => {
    const details = [row.date, row.scene && "Recorded in " + row.scene,
      row.status && !["active", "retired"].includes(row.status.toLowerCase()) && "Recorded status " + row.status,
      row.retired_scene && "Retired in " + row.retired_scene,
      row.superseded_by && (row.replacement ? "Replaced by " + row.replacement.id
        : "Replacement " + row.superseded_by + " is unverified")].filter(Boolean);
    const item = el("li", { class: "g-stack" },
      el("div", {}, el("strong", {}, row.id || "Unnamed fact"), row.text ? " · " + row.text : null),
      el("div", { class: "g-muted" }, ["Source row " + row.positions.join(", "), ...details].join(" · ")),
      row.problems.length ? el("div", { class: "g-muted" }, "Needs review · " + row.problems.join(", ").replaceAll("_", " ")) : null,
      row.local === "conflicted" ? ui.notice("Review the competing local versions in Devices.") : null,
      row.local === "unavailable" ? ui.notice("The saved correction could not be verified.") : null);
    if (row.replacement) {
      const next = el("button", { type: "button" }, "Show " + row.replacement.id);
      next.addEventListener("click", () => {
        focus = { key: row.replacement.incarnation, edition: page.selected };
        query.value = "";
        ctx.act(loadPage);
      });
      item.append(next);
    }
    if (!row.editable) return item;
    const text = el("textarea", { "aria-label": "Fact text" }, row.text ?? "");
    const date = el("input", { "aria-label": "Fictional date", type: "text", value: row.date ?? "" });
    const edit = el("form", { class: "g-stack" }, text, date, el("button", { type: "submit" }, "Save correction"));
    edit.addEventListener("submit", event => {
      event.preventDefault();
      const fields = {};
      if (text.value !== (row.text ?? "")) fields.text = text.value;
      if (date.value !== (row.date ?? "")) fields.date = date.value;
      if (!Object.keys(fields).length) return;
      ctx.act(async () => {
        await ctx.api("campaign.correct_imported_fact", { ...args, incarnation: row.incarnation,
          approval: page.expected, expected: row.expected, fields });
        await loadPage(offset);
      });
    });
    item.append(el("details", {}, el("summary", {}, "Correct " + row.id), edit));
    return item;
  };

  const loadPage = async (offset = 0) => {
    const serial = ++request;
    const shownEdition = focus?.edition ?? selected;
    const page = await ctx.api("campaign.imported_facts", { ...args, q: query.value,
      edition: shownEdition, focus: focus?.key ?? null, offset, limit: 50 });
    if (ctx.signal?.aborted || serial !== request) return;
    approved = page.editions ?? [];
    edition.replaceChildren(el("option", { value: "" }, "Current approved edition"),
      ...approved.map((item, index) => el("option", { value: String(index) }, item.path + " · " + item.sha256.slice(0, 12))));
    edition.value = shownEdition ? String(approved.findIndex(item => item.revision === shownEdition.revision)) : "";
    if (!page.available) {
      results.replaceChildren(ui.empty("No reviewed V1 facts for this campaign."));
      return;
    }
    const sections = [["standing", "Standing facts"], ["retired", "Retired facts"], ["pending", "Facts needing review"]];
    const pages = el("div", { class: "g-row" });
    const pageButton = (label, to) => {
      const button = el("button", { type: "button" }, label);
      button.addEventListener("click", () => ctx.act(() => loadPage(to)));
      return button;
    };
    if (offset) pages.append(pageButton("Previous", Math.max(0, offset - 50)));
    if (page.next_offset != null) pages.append(pageButton("Next", page.next_offset));
    if (focus) {
      const back = el("button", { type: "button" }, "Show all facts");
      back.addEventListener("click", () => { focus = null; ctx.act(loadPage); });
      pages.append(back);
    }
    results.replaceChildren(
      ...[page.conflicted && !page.selected ? ui.notice("Review the competing editions in Devices.") : null,
        page.removed && !page.selected ? ui.notice("The latest full review found no V1 facts file.") : null,
        page.gaps?.length ? ui.notice("Some approved fact pages are missing.") : null].filter(Boolean),
      ...sections.flatMap(([key, label]) => page[key]?.length
        ? [el("h3", {}, label), el("ul", { class: "g-stack" }, ...page[key].map(row => card(row, page, offset)))] : []),
      ...(page.tombstones?.length ? [el("h3", {}, "Removed facts"), el("ul", {}, ...page.tombstones.map(row =>
        el("li", {}, row.id + " · Source row " + row.positions.join(", ") + " · " + row.state,
          row.superseded_by ? " · Recorded replacement " + row.superseded_by : "")))] : []),
      ...(page.selected && !page.total ? [ui.empty("No facts match this filter.")] : []), pages);
  };

  filter.addEventListener("submit", event => { event.preventDefault(); focus = null; ctx.act(loadPage); });
  edition.addEventListener("change", () => {
    selected = edition.value === "" ? null : approved[Number(edition.value)];
    focus = null;
    ctx.act(loadPage);
  });
  panel.addEventListener("toggle", () => {
    if (panel.open) ctx.act(() => Promise.all([loadPage(), showOriginals()]));
  });
  return panel;
}
