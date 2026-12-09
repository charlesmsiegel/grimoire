// Owner's pinned rules sheets for one world or campaign. A saved revision survives closing the app.
import { arrangedSheet, addRatingButtons } from "./sheet-layout.js";
import { newRequestId } from "./logic.js";

export async function showSheets(root, ctx, scope) {
  if (!ctx.has("rules.scope_sheets")) return;
  const { ui } = ctx;
  const params = { scope, audience: "director" };
  let listing;
  try {
    listing = await ctx.api("rules.scope_sheets", params);
  } catch (error) {
    if (error.reason === "left") throw error;
    root.append(ui.notice(ui.errorText(error), { kind: "bad" }));
    return;
  }
  if (!listing.binding && !listing.sheets.length && !listing.can_bind) return;
  const title = "Rules sheets";
  const body = ui.el("div", { class: "g-stack" });
  const links = ui.el("div", { class: "g-row" });
  const card = ui.card({ tag: "section", label: title }, ui.el("h2", { class: "g-heading" }, title));
  const binding = listing.binding;
  if (binding?.pack) {
    card.append(ui.link("Open bound rules pack", "rules", [], { pack: binding.pack }));
  } else if (binding) {
    if (binding.requested_pack) card.append(ui.link("Inspect rules pack", "rules", [], { pack: binding.requested_pack }));
    if (binding.errors?.length) card.append(ui.notice(binding.errors.join("\n"), { kind: "bad" }));
    card.append(ui.el("p", {}, binding.requested && binding.requested !== "none"
      ? "Unavailable rules pack: " + binding.requested : "Mechanics disabled for this scope."));
  }
  if (listing.can_bind && ctx.has("rules.binding_plan") && ctx.has("rules.set_binding")) {
    const editor = ui.el("div", { class: "g-stack" });
    card.append(ui.button("Change rules pack", () => ctx.act(async () => {
      const { packs } = await ctx.api("rules.binding_options", params);
      const options = [{ value: "none", label: "Disable mechanics" }];
      if (scope.startsWith("campaign:")) options.unshift({ value: "inherit", label: "Use world default" });
      for (const pack of packs.filter(item => !item.problem)) {
        options.push({ value: pack.ref, label: pack.name + " (" + pack.ref.split("@").at(-1) + ")" });
      }
      const review = ui.el("div", { class: "g-stack", "aria-live": "polite" });
      const choice = ui.choice("Rules pack", options, { value: binding?.setting === "explicit" ? binding.pack : binding?.setting,
        onchange: () => review.replaceChildren() });
      editor.replaceChildren(choice.node, ui.button("Review rules change", () => ctx.act(async () => {
        const value = choice.value;
        const explicit = !["none", "inherit"].includes(value);
        const requested = { ...params, setting: explicit ? "explicit" : value, pack: explicit ? value : null };
        const plan = await ctx.api("rules.binding_plan", requested);
        review.replaceChildren(ui.el("p", {}, "Effective pack: " + (plan.pack || "none")),
          ui.el("ul", {}, plan.scopes.map(name => ui.el("li", {}, name))),
          ui.el("p", {}, plan.sheets.length + " sheets will use this selection."),
          ui.button("Apply rules change", () => ctx.act(async () => {
            await ctx.api("rules.set_binding", { ...requested, review: plan.review });
            const refreshed = ui.el("div", {});
            card.replaceWith(refreshed);
            await showSheets(refreshed, ctx, scope);
          })));
      })), review);
    })), editor);
  }
  let selected = 0;
  for (const row of listing.sheets) {
    const label = row.kind + " / " + row.holder + (row.module ? " (" + row.module + ")" : "");
    links.append(ui.button(label, () => ctx.act(async () => {
      const id = ++selected;
      const detail = await ctx.api("rules.open_sheet", { ...params, ref: row.ref });
      if (id === selected) drawSheet(body, ctx, params, row, detail);
    })));
  }
  card.append(links, body);
  root.append(card);
}

function drawSheet(node, ctx, params, row, detail) {
  const { ui } = ctx;
  const args = { ...params, ref: detail.ref };
  const sheet = detail.sheet;
  const controls = [];
  for (const def of detail.field_definitions) {
    if (!def.key) continue;
    const key = def.key;
    const value = sheet.fields[key] ?? detail.defaults[key];
    const complex = ["list", "resource", "ref"].includes(def.type);
    const numeric = ["number", "dots", "track"].includes(def.type);
    const text = value === undefined ? "" : complex ? JSON.stringify(value, null, 2) : String(value);
    const field = ui.field(def.label || key, { value: text, type: numeric ? "number" : "text", multiline: complex });
    field.input.readOnly = !detail.is_current;
    if (def.type === "dots" || def.type === "track") {
      addRatingButtons(ui, field, def, detail.is_current);
    }
    controls.push({ key, field, complex, numeric, text });
  }
  const save = async () => {
    const fields = { ...sheet.fields };
    for (const { key, field, text, numeric, complex } of controls) {
      if (field.value === text) continue;
      if (numeric && (!field.value.trim() || !Number.isSafeInteger(Number(field.value)))) {
        field.setError("Enter a whole number.");
        return;
      }
      try {
        fields[key] = complex ? JSON.parse(field.value) : numeric ? Number(field.value) : field.value;
      } catch {
        field.setError("Enter a JSON value for this field.");
        return;
      }
    }
    const updated = await ctx.api("rules.save_sheet", { ...args, type: sheet.sheet_type, fields });
    row.ref = updated.ref;
    drawSheet(node, ctx, params, row, updated);
  };
  const original = async () => {
    const file = await ctx.api("rules.sheet_original", args);
    const bytes = Uint8Array.from(atob(file.base64), char => char.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
    const link = ui.el("a", { href: url, download: file.path.split("/").pop() });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const parts = [ui.el("h3", {}, row.holder), ui.el("p", {}, detail.path)];
  if (sheet.errors.length) parts.push(ui.notice(sheet.errors.join("\n"), { kind: "bad" }));
  for (const message of detail.presentation.warnings) parts.push(ui.notice(message));
  parts.push(arrangedSheet(ui, detail.presentation, controls, sheet.derived));
  if (detail.is_current && controls.length) parts.push(ui.button("Save sheet revision", () => ctx.act(save)));
  if (detail.is_current && row.actor && !sheet.errors.length) {
    const review = ui.el("div", { class: "g-stack", "aria-live": "polite" });
    const plan = async (operation, values) => {
      const change = { ...args, actor: row.actor, request_id: newRequestId(), operation, ...values };
      const proposed = await ctx.api("rules.sheet_change_plan", change);
      const creation = operation === "creation";
      const label = creation ? "creation" : "advancement";
      review.replaceChildren(ui.el("p", {}, creation ? "Review creation fields" : "Cost: " + proposed.cost + " " + detail.advancement.pool),
        ui.el("pre", {}, JSON.stringify(proposed.after.fields, null, 2)),
        ui.button("Apply " + label, () => ctx.act(async () => {
          const done = await ctx.api("rules.sheet_change", { ...change, review: proposed.review });
          const current = await ctx.api("rules.open_sheet", { ...params, ref: done.ref });
          row.ref = done.ref;
          drawSheet(node, ctx, params, row, current);
        }), { kind: "primary" }));
    };
    if (detail.creation_rules.pools) {
      const spends = ui.field("Creation spends", { multiline: true, value: "{}", hint: "Enter field allocations by pool." });
      spends.input.oninput = () => review.replaceChildren();
      parts.push(ui.el("h3", {}, "Creation pools"), ui.el("pre", {}, JSON.stringify(detail.creation_rules.pools, null, 2)),
        spends.node, ui.button("Review creation", () => ctx.act(async () => {
          let values;
          try { values = JSON.parse(spends.value); }
          catch { spends.setError("Enter a JSON object of pool allocations."); return; }
          await plan("creation", { spends: values });
        })));
    }
    const costs = Object.keys(detail.advancement.costs || {});
    if (costs.length) {
      const field = ui.choice("Field to advance", costs.map(key => ({ value: key, label: key })),
        { onchange: () => review.replaceChildren() });
      parts.push(field.node, ui.button("Review advancement", () => ctx.act(() => plan("advance", { field: field.value }))));
    }
    parts.push(review);
  }
  parts.push(ui.button("Download original sheet", () => ctx.act(original)));
  node.replaceChildren(...parts);
}
