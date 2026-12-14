// Physical V1 commitments are Director history and have their own source review.
export function importedCommitments(slot, ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const content = el("div", { class: "g-stack" });
  const originals = el("div", { class: "g-stack" });
  const details = el("details", {}, el("summary", {}, "Imported V1 commitments"),
    el("p", {}, "Shows each entry saved in V1. Continuity aliases are kept separately."), content, originals);
  slot.replaceChildren(details);
  let edition;
  let include = false;
  let offset = 0;
  let opened = 0;
  let fileSequence = 0;

  async function refresh() {
    const sequence = ++opened;
    content.inert = true;
    try {
      const result = await ctx.api("time.imported_commitments", { ...args, include_resolved: include, offset, edition });
      if (sequence === opened && !ctx.signal.aborted) draw(result);
    } catch (error) {
      if (sequence === opened && !ctx.signal.aborted) content.replaceChildren(ui.errorBox(error));
    } finally {
      if (sequence === opened) content.inert = false;
    }
  }

  function chooseEdition(value) {
    edition = value;
    offset = 0;
    return refresh();
  }

  function draw(data) {
    const buttons = data.editions.length ? ui.actions(
      ui.button("Current commitments", () => ctx.act(() => chooseEdition(undefined))),
      ...data.editions.map((item, position) => ui.button("Open source edition " + (position + 1),
        () => ctx.act(() => chooseEdition(item.edition))))) : null;
    if (!data.available) {
      content.replaceChildren(...[ui.empty(data.conflicted ? "Resolve the held commitment versions to edit current entries."
        : "No approved commitment history is available."), buttons].filter(Boolean));
      return;
    }
    const showAll = ui.segments("Commitment status", [{ value: "open", label: "Open commitments" },
      { value: "all", label: "All commitments" }], { value: include ? "all" : "open", onchange: value => {
      include = value === "all"; offset = 0; ctx.act(refresh);
    } });
    content.replaceChildren(...[showAll.node, buttons,
      data.current_unavailable ? ui.notice("Some current commitments could not be verified. Open a source edition to see their originals.") : null,
      data.status === "available" ? null : ui.notice("Current V1 commitment source needs review."),
      data.missing_rows?.length ? ui.notice("Original commitment rows unavailable: " + data.missing_rows.join(", ")) : null,
      data.missing_members ? ui.notice(data.missing_members + " commitments are unavailable from missing or held pages.") : null,
      data.source_findings && ctx.has("time.imported_commitment_findings") ? findings(data.source_findings) : null,
      ...data.rows.map(row => item(row, data.conflicted)),
      !data.rows.length ? ui.empty("No commitments in this view.") : null,
      ui.actions(offset > 0 ? ui.button("Previous", () => ctx.act(async () => { offset -= 30; await refresh(); })) : null,
        offset + data.rows.length < data.total ? ui.button("Next", () => ctx.act(async () => { offset += 30; await refresh(); })) : null)
    ].filter(Boolean));
  }

  function findings(source) {
    const body = el("div", { class: "g-stack" });
    async function load(page) {
      const response = await ctx.api("time.imported_commitment_findings", { ...args, edition: source.edition, page });
      if (ctx.signal.aborted || !body.isConnected) return;
      body.replaceChildren(el("ul", {}, response.rows.map(row => el("li", {}, row.id + " · " + row.reason.replaceAll("_", " ")))),
        ui.actions(page > 1 ? ui.button("Previous findings", () => ctx.act(() => load(page - 1))) : null,
          page < response.pages ? ui.button("Next findings", () => ctx.act(() => load(page + 1))) : null));
    }
    return el("div", { class: "g-stack" },
      ui.button("Review source findings (" + source.count + ")", () => ctx.act(() => load(1))), body);
  }

  function item(row, conflicted) {
    const current = row.current || row.original;
    const detail = el("div", { class: "g-stack" });
    const editor = el("div", { class: "g-stack" });
    const controls = [];
    if (row.beat_pages) controls.push(ui.button("Show beats for " + row.id, () => ctx.act(() => loadBeats(1))));
    if (row.status !== "archived" && row.status !== "source_unverified" && !conflicted) controls.push(ui.button("Review commitment " + row.id,
      () => ctx.act(() => edit(row, editor))));
    async function loadBeats(page) {
      const response = await ctx.api("time.imported_commitment_beats", { ...args, id: row.id, page, edition: row.edition || edition });
      if (ctx.signal.aborted) return;
      detail.replaceChildren(el("ol", {}, response.rows.map(beat => el("li", { value: beat.position },
        beat.problem ? "Beat " + beat.position + " is available in the original file."
          : (beat.scene ? beat.scene + " · " : "") + beat.text))),
      ui.actions(page > 1 ? ui.button("Previous beats", () => ctx.act(() => loadBeats(page - 1))) : null,
        page < response.pages ? ui.button("Next beats", () => ctx.act(() => loadBeats(page + 1))) : null));
    }
    return ui.card({ tag: "section", label: row.id },
      current.title ? el("h3", {}, current.title) : el("p", {}, "The V1 title is blank."),
      el("p", {}, (current.title ? "" : row.id + " · ") + current.kind + " · " + current.status),
      current.due ? el("p", {}, "Due " + current.due) : null,
      row.status === "archived" && current.title !== row.original.title
        ? el("p", {}, row.original.title ? "Original V1 title " + row.original.title : "The original V1 title is blank.") : null,
      row.status === "archived" && current.due !== row.original.due
        ? el("p", {}, row.original.due ? "Original V1 due text " + row.original.due : "V1 recorded no due text.") : null,
      current.last_scene ? el("p", {}, "Recorded last scene " + current.last_scene
        + " · V1 saved a filename without a lasting scene identity here.") : null,
      current.due ? el("p", {}, "V1 saved the due date as text.") : null,
      current.latest_beat ? el("p", {}, current.latest_beat) : null,
      row.status.includes("review_required") ? el("p", {}, "Source revision needs review.") : null,
      row.status === "source_unverified" ? el("p", {}, "Showing the last approved commitment while its V1 source needs review.") : null,
      row.correction_unavailable ? ui.notice("The original is available. Its lifetime or corrections could not be verified.") : null,
      row.problems.length ? ui.notice("Some recorded fields need review.") : null, ui.actions(...controls), detail, editor);
  }

  async function edit(row, editor) {
    const selected = await ctx.api("time.imported_commitment_review", { ...args, id: row.id });
    if (ctx.signal.aborted) return;
    async function preview(operation, fields) {
      const input = { ...args, id: row.id, operation, fields, expected: selected.expected };
      const plan = await ctx.api("time.imported_commitment_plan", input);
      if (ctx.signal.aborted) return;
      editor.replaceChildren(...[el("p", {}, "Review this commitment change"),
        fields.title !== undefined ? el("p", {}, fields.title || "Empty title") : null,
        fields.due !== undefined ? el("p", {}, fields.due || "Clear due text") : null,
        operation === "continue_lifetime" ? el("p", {}, "Use the new source for this commitment and retain its corrections.") : null,
        operation === "start_new_lifetime" ? el("p", {}, "Record a new commitment lifetime for this reused ID.") : null,
        ui.actions(ui.button("Back", () => ctx.act(() => edit(row, editor))),
          ui.button("Make this change", () => ctx.act(async () => {
            await ctx.api("time.imported_commitment_apply", { ...args, id: row.id, proposal: plan.proposal, digest: plan.digest });
            await refresh();
          })))].filter(Boolean));
    }
    if (selected.pending) {
      const proposed = selected.pending.original;
      editor.replaceChildren(el("p", {}, "Proposed source revision"),
        el("p", {}, proposed.title), el("p", {}, proposed.status + (proposed.due ? " · due " + proposed.due : "")),
        el("p", {}, proposed.latest_beat),
        ...selected.allowed.map(operation => ui.button(operation === "continue_lifetime" ? "Review continuing this commitment"
          : "Review a new commitment with this ID", () => ctx.act(() => preview(operation, {})))));
      return;
    }
    const { current } = selected.current;
    const title = ui.field("Commitment title", { value: current.title });
    const due = ui.field("Due text", { value: current.due });
    editor.replaceChildren(title.node, due.node, ui.actions(ui.button("Review correction", () => ctx.act(() => {
      const fields = {};
      if (title.value.trim() !== current.title) fields.title = title.value;
      if (due.value.trim() !== current.due) fields.due = due.value;
      return Object.keys(fields).length ? preview("correct", fields) : Promise.resolve();
    }))));
  }

  async function fileList() {
    const sequence = ++fileSequence;
    try {
      const response = await ctx.api("time.imported_commitment_original", args);
      if (sequence === fileSequence && !ctx.signal.aborted) originals.replaceChildren(...response.files.map((file, position) =>
        ui.button(response.files.length === 1 ? "Download original commitments.json" : "Download source copy " + (position + 1),
          () => ctx.act(() => download(ctx, args, file)))));
    } catch (error) {
      if (sequence === fileSequence && !ctx.signal.aborted) originals.replaceChildren(ui.errorBox(error));
    }
  }
  details.addEventListener("toggle", () => {
    if (details.open) {
      refresh();
      fileList();
    }
  });
}

async function download(ctx, args, file) {
  const parts = [];
  let pages;
  for (let page = 1; pages === undefined || page <= pages; page++) {
    const chunk = await ctx.api("time.imported_commitment_original", { ...args, path: file.path, sha256: file.sha256, page });
    if (ctx.signal.aborted) return;
    if (chunk.page !== page || chunk.size !== file.size || chunk.sha256 !== file.sha256 || !Number.isInteger(chunk.pages)
        || chunk.pages < 1 || (pages !== undefined && chunk.pages !== pages)) throw new Error("The source changed during download.");
    pages = chunk.pages;
    parts.push(Uint8Array.from(atob(chunk.data), value => value.charCodeAt(0)));
  }
  const blob = new Blob(parts, { type: "application/json" });
  const digest = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer())),
    value => value.toString(16).padStart(2, "0")).join("");
  if (blob.size !== file.size || digest !== file.sha256) throw new Error("The file failed its original checksum.");
  const url = URL.createObjectURL(blob);
  ctx.ui.el("a", { href: url, download: file.path.split("/").at(-1) }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
