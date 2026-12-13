const OFFERS = {
  audit_only: "Recorded for audit",
  archived: "Archived V1 undo offer",
  retired: "V1 withdrew this undo offer",
  relocating: "V1 suspended this undo offer during a move",
  unverified: "V1 undo disposition is unverified",
};

export function journalPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const sourceFiles = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card g-stack" },
    el("summary", {}, "Imported change journal"), body, sourceFiles);
  let selected = null;
  let latest = 0;

  function showFiles(result) {
    const entries = (result?.editions || []).map(file => {
      const name = file.path.split("/").pop();
      const status = el("span", { role: "status" });
      const download = ui.button("Download " + name + " · " + file.sha256.slice(0, 12), () => ctx.act(async () => {
        try {
          const { original } = await ctx.api("chronicle.imported_journal_original", {
            ...args, path: file.path, sha256: file.sha256,
          });
          el("a", { download: name, href: "data:application/octet-stream;base64," + original }).click();
          status.textContent = "";
        } catch (error) {
          status.textContent = "The original is unavailable on this device.";
        }
      }));
      return el("li", {}, download, status);
    });
    sourceFiles.replaceChildren(...(entries.length ? [el("h3", {}, "Reviewed originals"), el("ul", {}, ...entries)] : []));
  }

  function rowView(row, navigate) {
    const entry = el("li", { class: "g-card g-stack", "data-journal-slot": row.slot, tabindex: "-1" },
      el("strong", {}, [row.id, row.label || row.ref?.id].filter(Boolean).join(" · ") || "Journal entry " + row.slot),
      el("div", { class: "g-muted" }, [row.ts, row.source, row.kind, row.field].filter(Boolean).join(" · ")),
      row.scene ? el("div", { class: "g-muted" }, "V1 scene " + row.scene) : null,
      row.ref?.id ? el("div", {}, [row.ref.kind, row.ref.id].filter(Boolean).join("/")) : null,
      row.before !== undefined ? el("div", { class: "g-stack" }, el("strong", {}, "Before"), el("pre", {}, row.before),
        el("strong", {}, "After"), el("pre", {}, row.after)) : null,
      row.offer ? el("div", {}, OFFERS[row.offer]) : null,
      row.why ? el("div", {}, row.why) : null,
      row.undone ? el("div", {}, "Recorded reversed" + (row.undone.by ? " by " + row.undone.by : "") +
        (row.undone.ts ? " · " + row.undone.ts : "")) : null,
      !row.reversal_of && row.reverted ? el("div", {}, "Recorded reversal target " + row.reverted) : null,
      row.reversal_unverified ? ui.notice("The recorded reversal could not be verified.") : null,
      row.problems?.length ? ui.notice("Some original fields in this entry need review.") : null);
    if (row.reversal_of) entry.append(ui.button("Show original change", () => navigate(row.reversal_of)));
    if (row.reversed_by) entry.append(ui.button("Show recorded reversal", () => navigate(row.reversed_by)));
    return entry;
  }

  async function load(offset = 0, expected = undefined, focus = null) {
    const request = ++latest;
    const result = await ctx.api("chronicle.imported_journal", { ...args, offset, expected, edition: selected || undefined });
    if (request !== latest || ctx.signal?.aborted) return;
    if (!result.available) {
      body.replaceChildren(ui.empty("This campaign has no approved native journal."));
      return;
    }
    const navigation = [];
    if (result.editions.length) {
      const choose = ui.choice("Journal edition", [{ value: "", label: "Current edition" },
        ...result.editions.map(file => ({ value: file.revision, label: file.path + " · " + file.sha256.slice(0, 12) }))],
      { value: selected?.revision || "", onchange: value => ctx.act(async () => {
        selected = result.editions.find(file => file.revision === value) || null;
        await load();
      }) });
      navigation.push(choose.node);
    }
    if (result.removed && !selected) navigation.push(ui.notice("The latest V1 review found the journal had been removed."));
    if (result.conflicted) navigation.push(ui.notice("Review competing journal editions in Devices and sync."));
    if (!result.rows) {
      body.replaceChildren(...navigation);
      return;
    }
    const then = (page, focusSlot = null) => ctx.act(() => load(page, result.expected, focusSlot));
    const jump = (slot) => {
      const page = Math.floor((result.object_count - slot) / 100) * 100;
      return then(page, slot);
    };
    const gaps = result.gaps.map(([first, last]) =>
      ui.notice(first === last ? "Journal entry " + first + " is unavailable." : "Journal entries " + first + "–" + last + " are unavailable."));
    if (result.skipped_positions.length) gaps.push(ui.notice("Some positions in the original file do not contain journal entries."));
    if (offset > 0) navigation.push(ui.button("Newer changes", () => then(offset - 100)));
    if (result.next_offset !== null) navigation.push(ui.button("Older changes", () => then(result.next_offset)));
    const list = result.rows.length ? el("ol", { class: "g-stack", "aria-label": "Journal changes" },
      ...result.rows.map(row => rowView(row, jump))) : ui.empty("No readable changes on this page.");
    body.replaceChildren(...navigation, ...gaps, list);
    if (focus !== null) body.querySelector('[data-journal-slot="' + focus + '"]')?.focus();
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) return;
    ctx.act(async () => {
      const files = async () => {
        if (!ctx.has("chronicle.imported_journal_originals")) return;
        const result = await ctx.api("chronicle.imported_journal_originals", args);
        if (!ctx.signal?.aborted) showFiles(result);
      };
      await Promise.all([load(), files()]);
    });
  });
  return panel;
}
