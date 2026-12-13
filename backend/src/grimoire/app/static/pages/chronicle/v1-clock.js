const DISPOSITIONS = {
  calendar_document: "Review the original campaign calendar before adopting its clock.",
  calendar_primary_unverified: "The primary calendar needs review.",
  calendar_plugin_lookup_unverified: "The original calendar plugin lookup could not be verified.",
  calendar_plugin_override_possible: "A V1 calendar plugin could change the meaning of this moment.",
  calendar_provider_unavailable: "Map the recorded calendar provider before using this moment.",
  calendar_source_unverified: "The original campaign calendar could not be verified.",
  chronicle_fallback_pending: "Review the Chronicle fallback date before starting the clock.",
  clock_source_unverified: "The original stored moment could not be verified.",
  stored_moment_unverified: "The stored moment could not be interpreted in its recorded calendar.",
};

export function importedClockPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const history = el("div", { class: "g-stack", "aria-live": "polite" });
  const downloads = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Imported clock history"), history, downloads);
  let selection = null, serial = 0;

  const load = async (offset = 0, expected = null) => {
    const request = ++serial;
    const page = await ctx.api("chronicle.imported_clock", { ...args, edition: selection, expected, offset, limit: 50 });
    if (ctx.signal?.aborted || request !== serial) return;
    if (!page.available) {
      history.replaceChildren(ui.empty("No reviewed V1 clock history for this campaign."));
      return;
    }
    const edition = el("select", { "aria-label": "Clock edition" },
      el("option", { value: "" }, "Current approved edition"),
      ...page.editions.map(item => el("option", { value: item.ref },
        (item.stored_now || "No stored moment") + " · " + item.ref.split("@").pop().slice(2, 10))));
    edition.value = selection ?? "";
    edition.addEventListener("change", () => { selection = edition.value || null; ctx.act(load); });
    const nav = el("div", { class: "g-row" });
    if (offset) nav.append(ui.button("Previous movements", () => ctx.act(() => load(Math.max(0, offset - 50), page.expected))));
    if (page.next_offset != null) nav.append(ui.button("Next movements", () => ctx.act(() => load(page.next_offset, page.expected))));
    const rows = (page.log ?? []).map(row => el("li", {},
      el("strong", {}, [row.from, row.to].filter(Boolean).join(" → ") || "Movement " + row.position),
      row.reason ? el("div", {}, row.reason) : null,
      el("small", { class: "g-muted" }, ["Source row " + row.position, row.at,
        row.problems.length ? "Needs review" : ""].filter(Boolean).join(" · "))));
    history.replaceChildren(edition,
      ...[page.conflicted ? ui.notice("Review the competing clock editions in Devices.") : null,
        page.stored_now ? el("p", {}, el("strong", {}, "Stored V1 moment "), page.stored_now,
          page.has_time ? "" : " · Date only", page.provider ? " · " + page.provider : "") : null,
        page.clock_reason ? ui.notice(DISPOSITIONS[page.clock_reason] ?? "This stored moment needs review.") : null,
        page.gaps?.length ? ui.notice("Some approved movement rows are unavailable.") : null,
        page.problems?.includes("movement_log") ? ui.notice("The recorded movement log needs review.") : null,
        page.problems?.includes("stored_moment_label_shortened") ? ui.notice("The exact date text is in the original file.") : null,
        page.selected && !rows.length && !page.gaps?.length && !page.problems?.includes("movement_log")
          ? ui.empty("This edition has no saved movements.") : null,
        rows.length ? el("ol", { class: "g-stack" }, ...rows) : null].filter(Boolean), nav);
  };

  const loadFiles = async () => {
    const { originals } = await ctx.api("chronicle.imported_clock_originals", args);
    if (ctx.signal?.aborted) return;
    downloads.replaceChildren(...originals.map(({ path, sha256 }) => {
      const name = path.split("/").pop();
      const button = el("button", { type: "button" }, "Get original " + name);
      button.addEventListener("click", () => ctx.act(async () => {
        const file = await ctx.api("chronicle.imported_clock_originals", { ...args, path, sha256 });
        if (ctx.signal?.aborted) return;
        button.replaceWith(el("a", { download: name, href: "data:application/octet-stream;base64," + file.original },
          "Download " + name));
      }));
      return el("div", { class: "g-row" }, el("span", { class: "g-muted" }, sha256.slice(0, 12)), button);
    }));
  };

  panel.addEventListener("toggle", () => {
    if (panel.open) ctx.act(() => Promise.all([load(), loadFiles()]));
  });
  return panel;
}
