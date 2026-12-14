const labels = {
  absent: "No stored snapshot", available: "Available", declined: "Declined at review", failed: "Failed",
  malformed: "Unreadable source", ok: "Succeeded", pending: "Pending in V1", readable: "Stored snapshot",
  recorded: "Recorded", reconstructed: "Reconstructed by V1", unavailable: "Unavailable",
  interrupted: "Interrupted", scene_replaced: "The scene was replaced", update_not_started: "The update did not start",
  source_diagnostic_omitted: "The legacy diagnostic was omitted",
};

function recordSummary(row) {
  const binding = row.binding;
  const status = row.index?.evidence === "reconstructed"
    ? "V1 fallback displayed OK · recorded result unknown"
    : row.index?.reason === "interrupted" ? labels.interrupted : labels[row.index?.display_status];
  const post = binding ? `Post ${binding.ordinal + 1}` : "Unassigned post";
  const variant = binding?.variant ? `Variant ${binding.variant}` : null;
  const selection = variant ? binding.active ? "Selected in V1" : "Inactive in V1" : null;
  const released = binding?.variant_status ? `Response ${binding.variant_status}` : null;
  return [post, variant, selection, released, binding?.hidden ? "Hidden from context" : null, status,
    binding ? null : row.key].filter(Boolean).join(" · ");
}

function recordBody(ui, row) {
  const { el } = ui;
  const box = el("div", { class: "g-stack" });
  const index = row.index;
  if (index?.reason) box.append(el("p", {}, labels[index.reason] || "Legacy Tracker status"));
  if (index?.flags?.text_changed) box.append(el("p", {}, "Post text changed"));
  if (index?.flags?.upstream_changed) box.append(el("p", {}, "Earlier Tracker state changed"));
  if (index?.omitted) box.append(el("p", {}, "Some change or awareness entries exceed the Tracker history display limit."));
  if (index?.changed?.length) box.append(el("section", { "aria-label": "Recorded changes" },
    el("strong", {}, "Recorded changes"), el("ul", {}, index.changed.map(([actor, field, value]) =>
      el("li", {}, `${actor} · ${field} · ${formatValue(value)}`)))));
  if (index?.touched?.length) box.append(el("section", { "aria-label": "User-edited fields" },
    el("strong", {}, "User-edited fields"), el("ul", {}, index.touched.map(([actor, field]) => el("li", {}, `${actor} · ${field}`)))));
  if (!row.body) {
    box.append(ui.empty(labels[row.status] || "The stored values are unavailable."));
    return box;
  }
  for (const [actor, entry] of Object.entries(row.body.snapshot)) {
    const facts = el("dl", {});
    for (const [field, info] of Object.entries(entry.fields)) {
      const aware = info.aware === "present" ? "Present actors"
        : info.aware.length ? `Actor and recorded witnesses: ${info.aware.join(", ")}` : "Only this actor";
      facts.append(el("dt", {}, field), el("dd", {}, el("span", {}, formatValue(info.value)),
        el("div", { class: "g-muted" }, aware, info.set_by === "user" ? " · User-edited" : "")));
    }
    box.append(el("section", { class: "g-stack" },
      el("h3", {}, actor), el("p", { class: "g-muted" }, entry.present ? "Present" : "Absent from this moment"), facts));
  }
  const { fields_digest, provenance, expressions } = row.body;
  if (fields_digest || provenance || expressions) {
    const evidence = el("dl", {});
    if (fields_digest) evidence.append(el("dt", {}, "Field definitions digest"), el("dd", {}, fields_digest));
    if (provenance) {
      evidence.append(el("dt", {}, "Recorded post"), el("dd", {}, provenance.post_id),
        el("dt", {}, "Transcript prefix digest"), el("dd", {}, provenance.prefix));
      if (provenance.predecessor) {
        evidence.append(el("dt", {}, "Prior snapshot"), el("dd", {},
          provenance.predecessor.key + " · " + provenance.predecessor.fingerprint));
      }
    }
    if (expressions) {
      for (const [actor, version] of Object.entries(expressions.versions || {})) {
        evidence.append(el("dt", {}, actor + " · Expression version"), el("dd", {}, version));
      }
    }
    box.append(el("details", {}, el("summary", {}, "Recorded Tracker evidence"), evidence));
  }
  return box;
}

function formatValue(value) {
  if (value == null) return "Cleared";
  return Array.isArray(value) ? value.join(", ") : value;
}

async function downloadOriginal(ctx, args, original) {
  const parts = [];
  let page = 1;
  let pages;
  do {
    const chunk = await ctx.api("tracker_history.original", { ...args, page, path: original.path, sha256: original.sha256 });
    if (chunk.page !== page || chunk.size !== original.size || pages !== undefined && pages !== chunk.pages) {
      throw new Error("The reviewed Tracker original changed during the download.");
    }
    pages = chunk.pages;
    parts.push(Uint8Array.from(atob(chunk.data), ch => ch.charCodeAt(0)));
    page++;
  } while (page <= pages);
  const file = new Blob(parts, { type: "application/json" });
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
  const checksum = Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
  if (file.size !== original.size || checksum !== original.sha256) throw new Error("The original failed its reviewed checksum.");
  const url = URL.createObjectURL(file);
  const link = ctx.ui.el("a", { href: url, download: original.path.split("/").at(-1) });
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function trackerHistoryPanel(ctx, scope, title) {
  if (!ctx.has("tracker_history.list")) return null;
  const { ui } = ctx;
  const { el } = ui;
  const content = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, title), content);
  let request = 0;
  let lifetime;
  let edition;
  let page = 1;

  async function show() {
    const id = ++request;
    const args = { ...scope, audience: "director", ...(lifetime ? { lifetime } : {}), ...(edition ? { edition } : {}) };
    const history = await ctx.api("tracker_history.list", { ...args, page });
    if (id !== request || ctx.signal?.aborted) return;
    const open = { ...args, lifetime: history.lifetime };
    content.replaceChildren();
    if (!scope.chat && history.lifetimes.length) {
      const choose = ui.choice("V1 scene identity", [{ value: "", label: "Choose a scene" },
        ...history.lifetimes.map(value => ({ value, label: value }))], { value: lifetime || "", onchange(value) {
          lifetime = value;
          edition = undefined;
          page = 1;
          ctx.act(show);
        } });
      content.append(choose.node);
    }
    if (history.editions.length) {
      const versions = [{ value: "", label: "Current approval" },
        ...history.editions.map((value, index) => ({ value, label: `Reviewed edition ${index + 1}` }))];
      content.append(ui.choice("Tracker approval", versions, { value: edition || "", onchange(value) {
        edition = value;
        page = 1;
        ctx.act(show);
      } }).node);
    }
    const state = { unavailable: "This Tracker edition is unavailable. Earlier reviewed editions and originals may still open.",
      removed: "V1 no longer has the files in the current review.", partial: "Some Tracker history pages are unavailable.",
      empty: history.lifetimes.length ? "Choose a reviewed scene to see its Tracker history." : "No reviewed Tracker history is available." };
    if (state[history.status]) content.append(ui.empty(state[history.status]));
    if (history.index?.state === "absent" || history.index?.state === "malformed") {
      content.append(el("p", { class: "g-muted" }, "V1 rebuilt its index from filenames. The stored status is unknown."));
    }
    for (const row of history.rows) {
      const body = el("div", { class: "g-stack", "aria-live": "polite" });
      const item = el("details", {}, el("summary", {}, recordSummary(row)), body);
      item.addEventListener("toggle", () => {
        if (!item.open || body.childNodes.length) return;
        ctx.act(async () => {
          const record = await ctx.api("tracker_history.detail", { ...open, key: row.key });
          if (id === request && !ctx.signal?.aborted) body.append(recordBody(ui, record));
        });
      });
      content.append(item);
    }
    if (history.pages > 1) content.append(ui.actions(
      page > 1 ? ui.button("Previous Tracker page", () => { page--; ctx.act(show); }) : null,
      el("span", {}, `Page ${page} of ${history.pages}`),
      page < history.pages ? ui.button("Next Tracker page", () => { page++; ctx.act(show); }) : null));
    if (history.originals.length) {
      const originals = el("details", {}, el("summary", {}, "Reviewed Tracker originals"));
      for (const original of history.originals) {
        originals.append(ui.button(`Download ${original.path}`, () => ctx.act(() => downloadOriginal(ctx, open, original))));
      }
      content.append(originals);
    }
  }

  panel.addEventListener("toggle", () => {
    if (panel.open) ctx.act(show);
    else request++;
  });
  return panel;
}

export function trackerHistoryDirector(ctx, chat) {
  if (!ctx.has("tracker_history.list")) return null;
  const { ui } = ctx;
  const area = ui.el("section", { class: "g-stack", "aria-label": "Tracker history" });
  const open = ui.button("Open Tracker history in Director view", () => {
    const panel = trackerHistoryPanel(ctx, { chat }, "Imported Tracker history");
    area.replaceChildren(ui.button("Close Director Tracker history", () => area.replaceChildren(open)), panel);
    panel.open = true;
  });
  area.append(open);
  return area;
}
