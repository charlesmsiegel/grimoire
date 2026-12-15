import { sourcePathLabel } from "../../shell/ui.js";

const phases = [
  ["opening", "Opening"], ["continuation", "Continuation"],
];
const units = [["words", "words"], ["paragraphs", "paragraphs"]];
const legacy = [["reply_words", "Reply words"], ["paragraphs", "Paragraphs"], ["blocks", "Blocks"],
  ["speakers", "Speakers"], ["blocks_per_speaker", "Blocks per speaker"]];
const labels = new Map(phases.flatMap(([phase, title]) => units.map(([unit, name]) =>
  ["response_" + phase + "_" + unit, title + " " + name])));

function option(el, value, text) {
  return el("option", {value}, text);
}

function choose(ctx, label, choices, selected) {
  const {el} = ctx.ui;
  const select = el("select", {"aria-label": label}, ...choices.map(([value, text]) => option(el, value, text)));
  select.value = selected;
  return {select, node: el("label", {class: "g-stack"}, label, select)};
}

function locator(row) {
  return {archive: row.archive, key: row.key};
}

function presetLabel(row) {
  const label = row.name || sourcePathLabel(row.key);
  return row.retained ? label + " · Earlier reviewed preset" : label;
}

function changeSummary(before, after) {
  const names = {name: "Name", description: "Description", named_length: "Named length",
    explicit: "Individual lengths", budget_enabled: "Budget guidance", adopt_archive: "Archive",
    preset_choice: "Preset"};
  return Object.keys(after).filter(key => JSON.stringify(before?.[key]) !== JSON.stringify(after[key]))
    .map(key => labels.get(key) || names[key] || key).join(", ");
}

export function responsePreferences(ctx, scope) {
  if (!ctx.has("response_lengths.read")) return null;
  const {el, field, button, confirm} = ctx.ui;
  const body = el("div", {class: "g-stack", "aria-live": "polite"});
  const args = {scope};
  const api = (action, data = {}) => ctx.api("response_lengths." + action, {...args, ...data});
  const shelf = el("details", {class: "g-card g-stack"}, el("summary", {}, "Response preferences"), body,
    ctx.has("response_lengths.originals") ? approvedOriginals() : null);
  let opened = false;
  let inspected = "";
  const scopeIsCurrent = () => shelf.isConnected && !ctx.signal.aborted;

  async function approve(subject, edits, expected, refresh, isCurrent = scopeIsCurrent) {
    const review = await api("preview", {...subject, edits, expected});
    if (!isCurrent()) return;
    const updated = changeSummary(review.before, review.after);
    const preset = subject.preset ?? review.after.preset_choice;
    const label = preset ? " (" + sourcePathLabel(preset.key) + ")" : "";
    if (!updated || !await confirm("Save these changes to " + updated + label + "?", {confirmLabel: "Save reviewed changes"})) return;
    if (!isCurrent()) return;
    await api("apply", {...subject, edits, expected, digest: review.digest});
    if (scopeIsCurrent()) await refresh();
  }

  function alternatives(data, subject, refresh) {
    const versions = data.conflict.versions.map(version => {
      const choices = data.peers.map(peer => button("Keep this version with " + peer, () => ctx.act(async () => {
        const result = await api("resolve", {...subject, keep: version.etag, expected: data.conflict.expected, peer});
        if (result.status !== "resolved") throw new Error(result.reason || result.status);
        await refresh();
      })));
      const {preset_choice: preset, ...fields} = version.value ?? {};
      const text = version.value == null ? "Inherited" : Object.keys(fields).length ? JSON.stringify(fields, null, 2) : "";
      const label = preset ? el("p", {}, "Preset " + sourcePathLabel(preset.key),
        preset.archive ? " (" + preset.archive + ")" : "")
        : Object.hasOwn(version.value ?? {}, "preset_choice") ? el("p", {}, "Preset inherits from source") : null;
      return el("li", {}, label, text ? el("pre", {}, text) : null, ...choices);
    });
    return el("div", {class: "g-stack"}, el("h3", {}, "Competing response preference edits"), el("ul", {}, ...versions));
  }

  async function download(preset, data, isCurrent = scopeIsCurrent) {
    const raw = await api("original", {preset, run: data.run});
    if (!isCurrent()) return;
    if (raw.sha256 !== data.source_sha256) throw new Error("The original changed before download.");
    const bytes = Uint8Array.from(atob(raw.data), char => char.charCodeAt(0));
    const checksum = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    if (Array.from(checksum, byte => byte.toString(16).padStart(2, "0")).join("") !== raw.sha256) {
      throw new Error("The downloaded preset failed its checksum.");
    }
    if (!isCurrent()) return;
    const url = URL.createObjectURL(new Blob([bytes], {type: "application/octet-stream"}));
    el("a", {href: url, download: raw.path.split("/").at(-1)}).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function approvedOriginals() {
    const edition = field("Import run", {placeholder: "Most recent earlier run"});
    edition.input.setAttribute("inputmode", "numeric");
    const files = el("div", {class: "g-stack", "aria-live": "polite"});
    const preview = button("Show approved presets", () => ctx.act(async () => {
      const entered = edition.value.trim();
      const run = entered ? Number(entered) : undefined;
      if (entered && (!/^[0-9]+$/.test(entered) || !Number.isSafeInteger(run) || run < 1)) {
        edition.input.focus();
        throw new Error("Enter a positive import run number.");
      }
      const data = await api("originals", {run});
      if (!scopeIsCurrent()) return;
      if (!data.presets.length) {
        files.replaceChildren(ctx.ui.empty("No approved preset originals are available for this run."));
        return;
      }
      const choices = data.presets.map((row, index) => [String(index), sourcePathLabel(row.key)]);
      const picker = choose(ctx, "Approved preset original", choices, "0");
      files.replaceChildren(el("p", {}, "Reviewed run " + data.run + " · Latest run " + data.latest_run), picker.node,
        button("Download approved preset original", () => ctx.act(() => {
          const selected = data.presets[Number(picker.select.value)];
          return download(locator(selected), {run: data.run, source_sha256: selected.sha256});
        })));
    }));
    return el("details", {}, el("summary", {}, "Reviewed response preset originals"), edition.node, preview, files);
  }

  async function openPreset(preset, box) {
    const isCurrent = () => box.isConnected && scopeIsCurrent();
    if (!isCurrent()) return;
    const data = await api("read", {preset});
    if (!isCurrent()) return;
    if (data.conflict) {
      box.replaceChildren(alternatives(data, {preset}, () => openPreset(preset, box)));
      return;
    }
    if (data.status === "built_in") {
      box.replaceChildren(el("p", {}, data.current.name + " · " + data.current.named_length),
        el("p", {}, data.current.description), el("p", {}, "Shipped preset"));
      return;
    }
    const current = data.current || {};
    const name = field("Preset name", {value: current.name ?? preset.key.split("/").at(-1)});
    const description = field("Description", {value: current.description || "", multiline: true});
    const shapes = [["", "Individual lengths"], ...["terse", "brisk", "standard", "cinematic"].map(key => [key, key])];
    if (current.named_length && !shapes.some(([key]) => key === current.named_length)) {
      shapes.push([current.named_length, "Unrecognized source value · " + current.named_length]);
    }
    const named = choose(ctx, "Length shape", shapes, current.named_length || "");
    const counts = legacy.map(([key, label]) => [key, field(label, {value: String(current.explicit?.[key] ?? "")})]);
    const individual = el("div", {class: "g-row"}, ...counts.map(([, control]) => control.node));
    box.replaceChildren(...[name.node, description.node, named.node, individual,
      data.style ? el("p", {class: "g-muted"}, "Original style · " + data.style) : null,
      el("p", {class: "g-muted"}, "Blocks and speaker counts are kept for review. Each call still writes one contribution."),
      button("Download original preset", () => ctx.act(() => download(preset, data, isCurrent))),
      button("Review preset edits", () => ctx.act(() => approve({preset}, {
        name: name.value, description: description.value, named_length: named.select.value,
        explicit: Object.fromEntries(counts.filter(([key, control]) => control.value.trim() || current.explicit?.[key] === "")
          .map(([key, control]) => [key, control.value])),
      }, data.expected, load, isCurrent)))].filter(Boolean));
  }

  async function load() {
    const data = await api("read");
    if (!scopeIsCurrent()) return;
    if (data.conflict) {
      body.replaceChildren(alternatives(data, {}, load));
      return;
    }
    const edits = {};
    const settings = data.edits;
    const entries = Array.from(labels, ([key, label]) => {
      const control = field(label, {value: String(settings[key] ?? "")});
      control.input.placeholder = "Inherit";
      control.input.addEventListener("input", () => { edits[key] = control.value.trim() || null; });
      const selected = key.split("_");
      const value = data.targets?.[selected[1]]?.[selected[2]];
      return el("div", {class: "g-stack"}, control.node,
        value ? el("span", {class: "g-muted"}, "Current " + value.count + " · " + value.scope + " · " + value.source) : null,
        button("Inherit " + label.toLowerCase(), () => {
          control.value = "";
          edits[key] = null;
          control.input.focus();
        }, {size: "small"}));
    });
    const visibility = choose(ctx, "Response budget guidance", [["", "Inherit"], ["show", "Show"], ["hide", "Hide"]],
      settings.budget_enabled == null ? "" : settings.budget_enabled ? "show" : "hide");
    visibility.select.addEventListener("change", () => {
      edits.budget_enabled = visibility.select.value ? visibility.select.value === "show" : null;
    });
    const archive = data.can_adopt ? await api("archives") : null;
    if (!scopeIsCurrent()) return;
    const adoption = archive?.archives.length ? choose(ctx, "Use a reviewed V1 archive",
      [["", "Inherit"], ...archive.archives.map(key => [key, key])], settings.adopt_archive || "") : null;
    adoption?.select.addEventListener("change", () => { edits.adopt_archive = adoption.select.value || null; });
    const presets = (data.catalog?.presets || []).filter(row => row.status !== "pending" &&
      row.status !== "unrepresentable_path");
    const byValue = new Map(presets.map(row => [JSON.stringify(locator(row)), row]));
    const names = Array.from(byValue, ([key, row]) => [key, presetLabel(row)]);
    const selected = settings.preset_choice ? JSON.stringify(locator(settings.preset_choice)) : "";
    const choice = choose(ctx, "Response preset", [["", "Use source or inherited preset"], ...names], selected);
    choice.select.addEventListener("change", () => {
      const chosen = byValue.get(choice.select.value);
      edits.preset_choice = chosen ? locator(chosen) : null;
    });
    const legacyEntries = legacy.map(([unit, label]) => {
      const key = "length_" + unit;
      const control = field("Legacy " + label.toLowerCase(), {value: String(settings[key] ?? "")});
      control.input.placeholder = "Inherit";
      control.input.addEventListener("input", () => { edits[key] = control.value.trim() || null; });
      const saved = data.source[key];
      return el("div", {class: "g-stack"}, control.node,
        saved == null ? null : el("span", {class: "g-muted"}, "V1 value " + saved));
    });
    const picker = choose(ctx, "Inspect a response preset", [["", "Choose a preset"], ...names],
      byValue.has(inspected) ? inspected : "");
    const editor = el("div", {class: "g-stack"});
    function showInspection() {
      inspected = picker.select.value;
      const found = byValue.get(inspected);
      const box = el("div", {class: "g-stack"});
      editor.replaceChildren(box);
      if (found) openPreset(locator(found), box).catch(error => {
        if (box.isConnected && scopeIsCurrent() && error?.reason !== "left") box.replaceChildren(ctx.ui.errorBox(error));
      });
    }
    picker.select.addEventListener("change", showInspection);
    if (data.issue === "response_lengths_conflict") {
      body.replaceChildren(...[
        ctx.ui.notice("The active response preferences have a sync conflict."),
        ctx.registered("sync") ? ctx.ui.link("View conflicts in Devices and sync", "sync") : null,
        names.length ? picker.node : null,
        editor,
      ].filter(Boolean));
      showInspection();
      return;
    }
    body.replaceChildren(...[data.issue ? ctx.ui.notice("The active response preferences need review.") : null,
      el("div", {class: "g-row"}, ...entries), visibility.node,
      data.show_budget == null ? null : el("span", {class: "g-muted"}, "Current guidance " + (data.show_budget ? "shown" : "hidden")),
      adoption?.node, names.length ? choice.node : null,
      data.source.response_preset ? el("p", {class: "g-muted"}, "V1 preset · " + sourcePathLabel(data.source.response_preset)) : null,
      el("details", {}, el("summary", {}, "Legacy lengths"), el("div", {class: "g-row"}, ...legacyEntries)),
      button("Review response preferences", () => ctx.act(async () => {
        if (Object.keys(edits).length) await approve({}, edits, data.expected, load);
      })), names.length ? picker.node : null, editor].filter(Boolean));
    showInspection();
  }

  shelf.addEventListener("toggle", () => {
    if (!shelf.open || opened) return;
    opened = true;
    load().catch(error => {
      if (scopeIsCurrent() && error?.reason !== "left") {
        opened = false;
        body.replaceChildren(ctx.ui.errorBox(error));
      }
    });
  });
  return shelf;
}

export function archiveResponsePreferences(ctx) {
  if (!ctx.has("response_lengths.archives")) return null;
  const {el, button} = ctx.ui;
  const slot = el("div", {class: "g-stack"});
  return el("section", {class: "g-card g-stack"}, el("h2", {}, "Imported response preferences"),
    button("Choose a V1 archive", () => ctx.act(async () => {
      const {archives} = await ctx.api("response_lengths.archives", {include_earlier: true});
      const choices = choose(ctx, "V1 archive", [["", "Choose an archive"], ...archives.map(key => [key, key])], "");
      const panel = el("div", {class: "g-stack"});
      choices.select.addEventListener("change", () => {
        const scope = choices.select.value;
        if (scope) panel.replaceChildren(responsePreferences(ctx, "library:" + scope));
        else panel.replaceChildren();
      });
      slot.replaceChildren(archives.length ? choices.node : el("p", {}, "No reviewed V1 archives are available."), panel);
    })), slot);
}
