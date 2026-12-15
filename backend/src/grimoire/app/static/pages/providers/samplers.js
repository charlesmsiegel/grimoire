import { sourcePathLabel } from "../../shell/ui.js";

const dispositions = {
  known_empty: "V1 stored an empty preset.",
  source_ambiguous: "The source repeats a field. Review the original.",
  source_unreadable: "This preset could not be read.",
  source_unrepresentable: "This preset exceeds the size of a native record.",
  native_preset_unavailable: "This device could not verify the native preset.",
};

export function samplerPanel(ctx) {
  const { ui } = ctx;
  const { el } = ui;
  const body = el("div", { class: "g-stack" });
  const capabilities = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card g-stack" }, el("summary", {}, "Imported scene sampling presets"), capabilities, body);
  let archive = null, campaign = null, request = 0;

  async function load(selectedArchive = archive, selectedCampaign = campaign) {
    const ticket = ++request;
    const { archives } = await ctx.api("providers.sampler_archives", {});
    if (ctx.signal?.aborted || ticket !== request) return;
    if (!archives.length) {
      body.replaceChildren(ui.empty("No scene sampling presets have been imported."));
      return;
    }
    const current = archives.find(row => row.archive_id === selectedArchive) || archives[0];
    const scope = current.campaigns.includes(selectedCampaign) ? selectedCampaign : current.library ? null : current.campaigns[0];
    const args = { archive_id: current.archive_id, campaign: scope || null };
    const { presets, selection, native_choice: choice, effective_temperatures: effective } = await ctx.api("providers.sampler_presets", args);
    if (ctx.signal?.aborted || ticket !== request) return;
    archive = args.archive_id;
    campaign = args.campaign;
    const picker = ui.choice("Imported archive", archives.map(row => ({ value: row.archive_id, label: row.archive_id })),
      { value: archive, onchange: value => {
        // The rendered controls still belong to the visible archive while another action runs.
        picker.select.value = args.archive_id;
        ctx.act(() => load(value, null));
      } });
    const scopes = [...(current.library ? [{ value: "", label: "Library presets" }] : []),
      ...current.campaigns.map(id => ({ value: id, label: id }))];
    const scopePicker = ui.choice("Preset scope", scopes, { value: campaign || "", onchange: value => {
      scopePicker.select.value = args.campaign || "";
      ctx.act(() => load(args.archive_id, value || null));
    } });
    body.replaceChildren(picker.node, scopePicker.node, selectionNotice(selection), activeTemperatures(effective),
      sourceModelReview(args), choiceControls(args, choice), presets.length
      ? el("ul", { class: "g-stack", "aria-label": "Sampling presets" }, ...presets.map(row => presetRow(args, row, choice)))
      : ui.empty("No presets are available in this scope."));
  }

  function selectionNotice(selection) {
    if (!selection) return null;
    const { status, origin } = selection;
    const preset = sourcePathLabel(selection.preset);
    if (status === "cleared") return ui.notice("V1 cleared scene sampling at the " + origin + " scope.");
    if (status === "no_review") return null;
    if (status === "absent") return ui.notice("The V1 " + origin + " preset " + preset + " has no temperature.");
    if (status === "verification_pending") return ui.notice("V1 selected " + preset + ". Review its model before applying temperature.");
    if (status === "invalid_temperature") return ui.notice("V1 selected " + preset + " with an invalid temperature.");
    if (status === "invalid_scene_selection") return ui.notice("The V1 " + origin + " scope names an invalid scene preset.");
    if (status === "source_declined") return ui.notice("The V1 scene preset " + preset + " was declined during import.");
    if (status === "connection_selection_pending") return ui.notice("The V1 connection’s scene sampling selection needs review.");
    return ui.notice("The approved V1 scene sampling selection is unavailable on this device.");
  }

  function activeTemperatures(rows = []) {
    const details = {
      temperature_out_of_range: "The V1 temperature is outside the approved range.",
      temperature_model_unverified: "Approve the model’s range to use this temperature.",
      temperature_suppressed: "V1 omits temperature for this model and preset.",
      temperature_source_ineligible: "The V1 attempt is unavailable. The destination uses its configured sampling.",
      temperature_unverified: "The V1 model’s temperature behavior needs more evidence.",
    };
    const applicable = rows.filter(row => row.status === "verified" || details[row.status]);
    return applicable.length ? el("ul", { "aria-label": "Scene temperatures on this device" }, ...applicable.map(row =>
      el("li", {}, row.model + " — " + (row.status === "verified" ? "temperature " + row.value : details[row.status])))) : null;
  }

  function sourceModelReview(args) {
    if (args.campaign === null || !ctx.has?.("providers.sampler_source_preview")) return null;
    const result = el("div", { class: "g-stack" });
    const preview = saved_source => ctx.act(async () => {
      const plan = await ctx.api("providers.sampler_source_preview", { ...args, saved_source });
      if (ctx.signal?.aborted) return;
      const descriptions = {
        provider_mapping_pending: "The configured model or saved source connection does not match.",
        temperature_verified: "The V1 source can send temperature.",
        temperature_unverified: "The V1 model’s temperature behavior needs more evidence.",
        temperature_suppressed: "V1 omits temperature for this model and preset.",
        temperature_source_ineligible: "The V1 attempt is unavailable. The destination uses its configured sampling.",
      };
      const lines = plan.attempts.map(row => el("p", {}, row.role + " model " + row.model + ". "
        + (descriptions[row.status] || "Review this source sampling outcome.")));
      if (!lines.length) lines.push(ui.notice("V1 has no verified source attempt for this scene."));
      if (plan.approvable) lines.push(ui.button("Save reviewed V1 sampling", () => ctx.act(async () => {
        const saved = await ctx.api("providers.sampler_source_apply", { ...args, review: plan.review });
        result.replaceChildren(ui.notice(saved.mapped ? "Approved the matching scene models on this device."
          : "Saved the V1 source evidence. Configure matching models on this device."));
      })));
      result.replaceChildren(...lines);
    });
    return el("div", { class: "g-stack" },
      ui.button("Review V1 model mapping", () => preview(false)),
      ui.button("Review mapping from saved source evidence", () => preview(true)), result);
  }

  async function loadCapabilities() {
    if (!ctx.has?.("providers.sampler_capabilities")) return;
    const settings = await ctx.api("providers.sampler_capabilities", {});
    if (ctx.signal?.aborted) return;
    capabilities.replaceChildren(...(settings.writable ? settings.models.map(model => capability(settings, model)) : []));
  }

  function capability(settings, model) {
    const minimum = ui.field("Minimum temperature", { type: "number", value: model.limits?.[0] ?? "" });
    const maximum = ui.field("Maximum temperature", { type: "number", value: model.limits?.[1] ?? "" });
    for (const control of [minimum, maximum]) {
      control.input.min = "0";
      control.input.max = "5";
      control.input.step = "any";
    }
    const save = async limits => {
      await ctx.api("providers.sampler_capability_save", { model: model.model, limits, expected: settings.expected });
      await loadCapabilities();
    };
    return el("details", { class: "g-card g-stack" },
      el("summary", {}, "Temperature range for " + model.model + " on this device"),
      minimum.node, maximum.node,
      ui.button("Approve temperature range", () => ctx.act(() => {
        if (minimum.value !== "" && maximum.value !== "") return save([Number(minimum.value), Number(maximum.value)]);
      })),
      model.limits ? ui.button("Remove approval", () => ctx.act(() => save(null))) : null);
  }

  function choiceControls(args, choice) {
    if (!choice) return ui.notice("The native sampling choice is unavailable on this device.");
    const review = el("div", { class: "g-stack" });
    const current = choice.choice;
    return el("div", { class: "g-stack" },
      current?.mode === "preset" ? el("p", {}, "Selected scene preset: " + sourcePathLabel(current.preset))
        : current?.mode === "clear" ? el("p", {}, "Scene temperature follows the model default.") : null,
      ui.button("Review inheriting scene sampling", () => ctx.act(() => choose(args, choice, { mode: "inherit" }, review))),
      ui.button("Review using the model default", () => ctx.act(() => choose(args, choice, { mode: "clear" }, review))), review);
  }

  async function choose(args, choice, selection, review) {
    const plan = await ctx.api("providers.sampler_choice_plan", { ...args, expected: choice.revision, ...selection });
    if (ctx.signal?.aborted) return;
    const labels = { inherit: "Inherit scene sampling", clear: "Use the configured model default",
      preset: "Use " + sourcePathLabel(selection.preset) };
    review.replaceChildren(el("p", {}, labels[selection.mode]),
      ui.button("Apply reviewed scene sampling choice", () => ctx.act(() => apply(plan))));
  }

  async function apply(plan) {
    const { proposal, digest } = plan.proposal;
    await ctx.api("imports.proposal_apply", { proposal, digest });
    await load();
  }

  function presetRow(args, row, choice) {
    const preset = row.current || row.source;
    const label = !preset?.name || preset.name === row.id ? sourcePathLabel(row.id) : preset.name;
    const item = el("li", { class: "g-card g-stack" }, el("strong", {}, label),
      args.campaign ? el("p", {}, row.scope.startsWith("library:") ? "Library preset" : "Campaign preset") : null,
      preset?.notes ? el("p", {}, preset.notes) : null,
      dispositions[row.disposition] ? ui.notice(dispositions[row.disposition]) : null,
      row.edit_unavailable ? ui.notice("This device could not verify the current correction.") : null,
      row.temperature_status === "invalid_temperature" ? ui.notice("V1 saved an invalid temperature.") : null,
      row.invalid_controls?.some(key => key !== "temperature") ? ui.notice("Invalid V1 controls: "
        + row.invalid_controls.filter(key => key !== "temperature").map(key => key.replaceAll("_", " ")).join(", ")) : null,
      preset?.params && Object.keys(preset.params).length
        ? el("dl", {}, ...Object.entries(preset.params).flatMap(([key, value]) =>
          [el("dt", {}, key.replaceAll("_", " ")), el("dd", {}, JSON.stringify(value))])) : null,
      row.unrepresentable_controls?.length ? el("p", {}, "Fields retained only in the original: "
        + row.unrepresentable_controls.map(value => value.replaceAll("_", " ")).join(", ")) : null,
      row.unknown_controls?.length ? el("p", {}, "Additional controls in the original: " + row.unknown_controls.join(", ")) : null,
      row.unknown_members?.length ? el("p", {}, "Additional preset fields in the original: " + row.unknown_members.join(", ")) : null);

    item.append(el("details", {}, el("summary", {}, "Original preset editions"),
      ...row.editions.map(edition => ui.button("Download " + sourcePathLabel(edition.original.path.split("/").at(-1)) + " "
        + edition.original.sha256.slice(0, 12), () => ctx.act(() => download({ ...args, scope: edition.scope }, edition.original))))));
    if (!preset || row.edit_unavailable || row.disposition === "source_ambiguous") return item;

    if (choice) {
      const review = el("div", { class: "g-stack" });
      item.append(ui.button("Review using " + label + " for this scope", () => ctx.act(() => choose(args, choice,
        { mode: "preset", scope: row.scope, preset: row.id, edition: row.revision, edit: row.edit ?? null }, review))), review);
    }
    const name = ui.field("Preset name", { value: preset.name });
    const notes = ui.field("Preset notes", { value: preset.notes });
    const temperatureMode = ui.choice("Native temperature", [
      { value: "inherit", label: "Inherit the V1 preset" }, { value: "clear", label: "Use the model default" },
      { value: "value", label: "Set a temperature" },
    ], { value: row.native_temperature?.mode || "inherit" });
    const temperature = ui.field("Temperature", { type: "number", value: row.native_temperature?.value ?? "" });
    temperature.input.min = "0";
    temperature.input.max = "5";
    temperature.input.step = "any";
    const review = el("div", { class: "g-stack" });
    item.append(el("details", {}, el("summary", {}, "Correct sampling preset"), name.node, notes.node, temperatureMode.node, temperature.node,
      ui.button("Preview preset correction", () => ctx.act(async () => {
        const changes = Object.fromEntries(Object.entries({ name: name.value, notes: notes.value })
          .filter(([key, value]) => value !== preset[key]));
        const mode = temperatureMode.value;
        if (mode === "value" && temperature.value !== "") {
          const value = Number(temperature.value);
          if (value !== row.native_temperature?.value) changes.temperature = { mode, value };
        } else if (mode !== "value" && mode !== (row.native_temperature?.mode || "inherit")) {
          changes.temperature = { mode };
        }
        if (!Object.keys(changes).length) return;
        const input = { ...args, scope: row.scope, preset: row.id, edition: row.revision, edit: row.edit || null, changes };
        const plan = await ctx.api("providers.sampler_preset_plan", input);
        if (ctx.signal?.aborted) return;
        const reviewedName = plan.change.name === row.id ? sourcePathLabel(row.id) : plan.change.name;
        review.replaceChildren(el("p", {}, reviewedName), el("p", {}, plan.change.notes),
          plan.change.temperature_override?.mode === "value" ? el("p", {}, "Temperature " + plan.change.temperature_override.value)
            : plan.change.temperature_override?.mode === "clear" ? el("p", {}, "Use the existing model default") : null,
          ui.button("Apply reviewed preset correction", () => ctx.act(() => apply(plan))));
      })), review));
    return item;
  }

  async function download(args, source) {
    const chunks = [];
    let pages = 1;
    for (let page = 1; page <= pages; page++) {
      const chunk = await ctx.api("providers.sampler_preset_original",
        { ...args, path: source.path, sha256: source.sha256, page });
      if (ctx.signal?.aborted) return;
      if (chunk.page !== page || chunk.sha256 !== source.sha256 || chunk.size !== source.size
          || !Number.isInteger(chunk.pages) || chunk.pages < 1 || (page > 1 && chunk.pages !== pages)) {
        throw new Error("The approved original changed during download.");
      }
      pages = chunk.pages;
      chunks.push(Uint8Array.from(atob(chunk.data), char => char.charCodeAt(0)));
    }
    const file = new Blob(chunks, { type: "application/octet-stream" });
    const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
    const digest = Array.from(bytes, value => value.toString(16).padStart(2, "0")).join("");
    if (file.size !== source.size || digest !== source.sha256) throw new Error("The original failed its checksum.");
    const url = URL.createObjectURL(file);
    el("a", { download: source.path.split("/").at(-1), href: url }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  panel.addEventListener("toggle", () => {
    if (panel.open) ctx.act(() => Promise.all([load(), loadCapabilities()]));
  });
  return panel;
}
