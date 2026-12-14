const status = {
  reached: "Reached", overdue: "Past date without a firing record", today: "Today", upcoming: "Upcoming",
  date_unverified: "Date unavailable", clock_unavailable: "Campaign clock unavailable",
  retired: "Returning ID needs review", source_unverified: "Source needs review",
  source_unavailable: "Source member unavailable", archived: "Earlier edition",
};
const reasons = {
  scheduled_event_malformed: "V1 stored this event as a value without event fields.",
  scheduled_event_repeated_field: "The original repeats an event ID or field.",
  scheduled_event_unrepresentable: "This event exceeds the space available for its typed fields.",
  scheduled_event_member_unavailable: "This device could not verify the approved event record.",
};

export function eventPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const files = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card g-stack" }, el("summary", {}, "Imported scheduled events"), body, files);
  let selected = "";
  const load = readPanel(body, () => ctx.api("time.imported_events", { ...args, edition: selected || undefined }),
    renderEvents, { holdControls: true });
  const originals = readPanel(files, () => ctx.api("time.imported_event_original", args), renderOriginals);

  function renderEvents(result) {
    const picker = result.editions.length ? ui.choice("Schedule edition", [{ value: "", label: "Current schedule" },
      ...result.editions.map(edition => ({ value: edition.edition, label: edition.source.sha256.slice(0, 12) }))],
    { value: selected, onchange: value => ctx.act(async () => { selected = value; await load(); }) }).node : null;
    const earlier = result.earlier_lifetimes || [];
    const history = !selected && earlier.length ? el("details", {}, el("summary", {}, "Earlier event lifetimes"),
      el("ul", { class: "g-stack", "aria-label": "Earlier scheduled events" }, ...earlier.map(row => eventRow(row, true)))) : null;
    body.replaceChildren(...[picker, result.conflicted ? ui.notice("Review held schedule revisions in Devices and sync.") : null,
      result.current_unavailable && !selected ? ui.notice("The current schedule approval is unavailable on this device.") : null,
      result.rows.length ? el("ul", { class: "g-stack", "aria-label": "Scheduled events" }, ...result.rows.map(row => eventRow(row)))
        : ui.empty("No scheduled events are available in this edition."), history].filter(Boolean));
  }

  function eventRow(row, historical = false) {
    const record = row.current;
    const label = historical && record ? "Earlier event lifetime" : status[row.status] || row.status;
    const item = el("li", { class: "g-card g-stack" }, el("strong", {}, record?.name || row.id || "Event unavailable"),
      record?.date ? el("div", {}, record.date) : null, el("div", {}, label),
      row.reason ? ui.notice(reasons[row.reason] || "This V1 event needs review.") : null,
      record?.note ? el("p", {}, record.note) : null,
      row.fired ? el("p", {}, "V1 firing record", row.fired.moment ? " · " + row.fired.moment : "",
        row.fired.at ? " · " + row.fired.at : "") : null,
      row.reset_pending ? ui.notice("V1 reset this firing record. Review of that reset is pending.") : null,
      row.crossing ? el("p", {}, row.crossing.moment ? "Reached " + row.crossing.moment + " · " : "",
        "Clock advance " + row.crossing.operation) : null);
    if (record && JSON.stringify(record) !== JSON.stringify(row.original)) {
      item.append(el("details", {}, el("summary", {}, "Original event fields"),
        el("p", {}, [row.original.name, row.original.date, row.original.note].filter(Boolean).join(" · "))));
    }
    const review = el("div", { class: "g-stack" });
    if (historical) return item;
    if (!selected && row.candidate) {
      item.append(ui.button("Review as a new event lifetime", () => ctx.act(() => edit(row, "new_lifetime", {}, review))), review);
    } else if (!selected && record && ["reached", "overdue", "today", "upcoming", "date_unverified", "clock_unavailable"].includes(row.status)) {
      const name = ui.field("Event name", { value: record.name });
      const date = ui.field("Event date", { value: record.date });
      const note = ui.field("Event note", { value: record.note });
      const form = el("details", {}, el("summary", {}, "Correct event"), name.node, date.node, note.node,
        ui.button("Preview correction", () => ctx.act(() => {
          const changed = Object.fromEntries(Object.entries({ name: name.value, date: date.value, note: note.value })
            .filter(([key, value]) => value !== record[key]));
          if (!Object.keys(changed).length) return;
          return edit(row, "correct", changed, review);
        })), review);
      item.append(form);
    }
    return item;
  }

  async function edit(row, action, corrections, target) {
    const intent = { ...args, event: row.id, lifetime: row.lifetime, action, corrections };
    const plan = await ctx.api("time.imported_event_plan", intent);
    const after = plan.after.correction;
    const summary = action === "new_lifetime" ? "Open a new event lifetime from this V1 edition."
      : [after.name, after.date, after.note].filter(Boolean).join(" · ") || "Clear the event note.";
    target.replaceChildren(el("p", {}, summary), ui.button("Apply reviewed event update", () => ctx.act(async () => {
      await ctx.api("time.imported_event_commit", { ...intent, review: plan.review });
      await load();
    })));
  }

  async function download(file) {
    const name = file.path.split("/").pop();
    const chunks = [];
    for (let page = 1, pages = 1; page <= pages; page += 1) {
      const answer = await ctx.api("time.imported_event_original", { ...args, path: file.path, sha256: file.sha256, page });
      pages = answer.pages;
      chunks.push(Uint8Array.from(atob(answer.data), char => char.charCodeAt(0)));
    }
    const url = URL.createObjectURL(new Blob(chunks, { type: "application/octet-stream" }));
    el("a", { download: name, href: url }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderOriginals(answer) {
    files.replaceChildren(...answer.files.map(file => ui.button("Download " + file.path.split("/").pop() + " · " +
      file.sha256.slice(0, 12), () => ctx.act(() => download(file)))));
  }

  function readPanel(target, read, render, { holdControls = false } = {}) {
    let latest = 0;
    return async () => {
      const ticket = ++latest;
      const isCurrent = () => ticket === latest && !ctx.signal?.aborted;
      if (holdControls) target.inert = true;
      try {
        const result = await read();
        if (isCurrent()) render(result);
      } catch (error) {
        if (isCurrent() && error?.reason !== "left") target.replaceChildren(ui.errorBox(error));
      } finally {
        if (holdControls && ticket === latest) target.inert = false;
      }
    };
  }

  panel.addEventListener("toggle", () => {
    if (panel.open) {
      load();
      originals();
    }
  });
  return panel;
}
