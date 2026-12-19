import { sourcePathLabel } from "../../shell/ui.js";

export function referenceFiles(ctx, receipt) {
  const { el, field } = ctx.ui;
  const button = (label, fn) => ctx.ui.button(label, () => ctx.act(fn));
  const call = (args) => ctx.api("imports.v1_reference_files", {
    archive_id: receipt.archive_id, run: receipt.runs, audience: "director", ...args
  });
  const text = (...parts) => el("p", {}, ...parts);
  const files = el("div", {});
  const detail = el("section", {});
  const filter = field("Filter filenames");
  let request = 0;
  function pages(total, offset, load) {
    return el("div", {}, text(total ? (offset + 1) + "–" + Math.min(total, offset + 20) + " of " + total
      : "No matching entries."),
    offset ? button("Previous page", () => load(offset - 20)) : null,
    offset + 20 < total ? button("Next page", () => load(offset + 20)) : null);
  }
  function rates(row) {
    const cost = key => row.rates[key + "_usd_per_1k"] ?? "unspecified";
    return el("div", {}, el("strong", {}, row.id || "Default rate"),
      text("USD per 1,000 tokens · Prompt ", cost("prompt"), " · Completion ", cost("completion"),
        " · Cache read ", cost("cache_read"), " · Cache write ", cost("cache_write")));
  }
  function calendar(label, block) {
    if (!block) return text(label, " calendar not set");
    return el("div", {}, el("strong", {}, label, " · ", block.provider),
      text("Region · ", block.region || "None"),
      block.anchor ? text("Anchor · ", block.anchor.native, " = ", block.anchor.gregorian) : null,
      block.custom_holidays.map(day => text(day.name, " · Month ", day.month,
        day.day != null ? " · Day " + day.day : " · Weekday " + day.weekday + " · Occurrence " + day.nth)));
  }
  function render(family, row) {
    if (Object.hasOwn(row, "text")) return el("pre", {}, row.text);
    if (family === "model_rates") return rates(row);
    if (family === "world_tags") return text(el("strong", {}, row.id), " · ", row.label);
    if (family === "chore_dismissals") return text("Dismissed · ", row.id);
    if (family === "world_calendar") return el("div", {}, text("World defaults for new campaigns"),
      calendar("Primary", row.primary), calendar("Secondary", row.secondary),
      text(row.confirmed ? "Confirmed" : "Unconfirmed",
        row.warn_days ? " · Warn " + row.warn_days + " days ahead" : " · Warnings disabled",
        " · Stale after ", row.stale_after_days, " days"));
    const status = el("p", { role: "status" });
    const copy = button("Copy guide", async () => {
      try {
        await navigator.clipboard.writeText(row.body);
        status.textContent = "Guide copied.";
      } catch {
        status.textContent = "Select the guide text below to copy it manually.";
      }
    });
    return el("div", {}, el("strong", {}, row.meta.name), text(row.meta.description),
      text(row.meta.tags.join(", ")), copy, status, el("pre", {}, row.body));
  }
  async function openFile(item) {
    const { edition, path, family } = item;
    const search = field("Search this file");
    const model = field("V1 model name");
    const results = el("div", {});
    const lookup = el("div", { role: "status" });
    const download = button("Download original", async () => {
      const result = await call({ edition, original: true });
      const suffix = family === "calendar_source" ? ".txt" : "";
      if (download.isConnected) el("a", { download: path.split("/").pop() + suffix,
        href: "data:application/octet-stream;base64," + result.original }).click();
    });
    const portable = button("Download portable JSON", async () => {
      const result = await call({ edition, portable: true });
      if (portable.isConnected) el("a", { download: path.split("/").pop() + ".portable.json",
        href: "data:application/json;base64," + result.portable }).click();
    });
    portable.hidden = true;
    download.hidden = true;
    async function load(offset, query) {
      const current = ++request;
      results.replaceChildren();
      const result = await call({ edition, offset, query });
      if (current !== request || !results.isConnected) return;
      download.hidden = !result.has_original;
      portable.hidden = !result.has_portable;
      results.replaceChildren(result.partial ? text("Some data was withheld or needs review.") : "",
        ...result.rows.map(row => render(family, row)), pages(result.total, offset, n => load(n, query)));
    }
    let latest = 0;
    const check = button("Look up rates", async () => {
      const current = ++latest;
      lookup.replaceChildren();
      const { matched } = await call({ edition, model: model.value });
      if (current !== latest || !lookup.isConnected) return;
      lookup.replaceChildren(matched ? el("div", {}, text("Matched ", matched.id || "default"), rates(matched))
        : text("Unpriced in this table."));
    });
    model.input.addEventListener("input", () => { latest++; lookup.replaceChildren(); });
    const controls = el("div", {});
    detail.replaceChildren(el("h4", {}, sourcePathLabel(path)), text(item.scope), text(item.sha256),
      controls, results);
    await load(0, "");
    controls.append(download, portable, search.node, button("Search file", () => load(0, search.value)),
      ...(family === "model_rates" ? [model.node, check, lookup] : []));
  }
  async function list(offset, query) {
    const current = ++request;
    detail.replaceChildren();
    files.replaceChildren();
    const result = await call({ offset, query });
    if (current !== request || !files.isConnected) return;
    files.replaceChildren(el("ul", {}, result.editions.map(item =>
      el("li", {}, button(sourcePathLabel(item.path), () => openFile(item)),
        text(item.scope, " · ", item.sha256.slice(0, 12))))),
    pages(result.total, offset, n => list(n, query)));
  }
  const panel = el("details", {}, el("summary", {}, "Imported library and world files"),
    text("These editions are read-only. Opening a file leaves your current settings unchanged."),
    filter.node, button("Find files", () => list(0, filter.value)), files, detail);
  panel.addEventListener("toggle", () => {
    if (panel.open && !files.childElementCount) ctx.act(() => list(0, filter.value));
  });
  return panel;
}
