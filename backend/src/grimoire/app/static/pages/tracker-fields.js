const SCOPES = { library: "Library tracker settings", world: "World tracker fields",
  campaign: "Campaign tracker settings", scene: "Scene tracker fields" };

export function trackerPanel(ctx, level, target) {
  const { ui } = ctx;
  const { el } = ui;
  const body = el("div", { class: "g-stack" });
  const content = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, SCOPES[level]), body);
  const scope = { level, target, audience: "director" };
  let request = 0;

  function showOriginals(originals, args, status) {
    for (const original of originals) {
      content.append(ui.button(`Download ${original.path}`, () => ctx.act(async () => {
        const parts = [];
        let page = 1;
        let pages = 1;
        while (page <= pages) {
          const found = await ctx.api("tracker.layer_original", { ...args, path: original.path, sha256: original.sha256, page });
          pages = found.pages;
          parts.push(Uint8Array.from(atob(found.data), byte => byte.charCodeAt(0)));
          page += 1;
        }
        const url = URL.createObjectURL(new Blob(parts, { type: "application/json" }));
        const download = el("a", { href: url, download: original.path.split("/").at(-1) });
        download.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        status.textContent = "Original downloaded";
      })));
    }
  }

  function showEditions(editions, args) {
    if (!editions.length) return;
    const versions = el("details", {}, el("summary", {}, "Reviewed field editions"));
    const labels = new Map();
    for (const edition of editions) {
      const number = (labels.get(edition.path) || 0) + 1;
      labels.set(edition.path, number);
      const result = el("div", { class: "g-stack", "aria-live": "polite" });
      const label = `${edition.path} (edition ${number})`;
      versions.append(el("div", { class: "g-stack" },
        ui.button(`Read ${label}`, () => ctx.act(async () => {
          try {
            const shown = await ctx.api("tracker.edition", { ...args, ref: edition.ref,
              inherited_world: edition.level === "world-dependency" });
            result.replaceChildren(keptVersion(label, shown));
          } catch (error) {
            result.replaceChildren(ui.notice(error.message));
          }
        })), result));
    }
    content.append(versions);
  }

  function keptVersion(label, version) {
    const preview = version.status === "deleted" ? "This version removes the settings."
      : version.status === "unavailable" ? "The kept settings cannot be read on this device."
        : JSON.stringify({ ...(version.setting == null ? {} : { setting: version.setting }), ...version.layer }, null, 2);
    return el("section", { class: "g-stack" }, el("strong", {}, label), el("pre", {}, preview));
  }

  async function open(archive) {
    const version = ++request;
    const args = { ...scope, archive_id: archive };
    const [{ originals }, { editions }] = await Promise.all([
      ctx.api("tracker.originals", args), ctx.api("tracker.editions", args),
    ]);
    const status = el("p", { role: "status" });
    let state;
    try {
      state = await ctx.api("tracker.fields", args);
    } catch (error) {
      if (version !== request || ctx.signal?.aborted) return;
      const { conflicts } = await ctx.api("tracker.conflicts", args);
      if (version !== request || ctx.signal?.aborted) return;
      content.replaceChildren(ui.notice(error.message));
      for (const conflict of conflicts) {
        const choose = keep => ctx.act(async () => {
          const result = await ctx.api("tracker.resolve", { ...args, ...conflict, keep });
          if (result.status !== "resolved") {
            content.append(ui.notice(result.reason || "The tracker conflict is still open."));
          } else await open(archive);
        });
        const readable = conflict.mine_preview.status !== "unavailable" && conflict.other_previews.length === 1
          && conflict.other_previews[0].status !== "unavailable";
        content.append(el("div", { class: "g-stack" }, el("p", {}, `${conflict.native_edit ? "Tracker edit" : "Imported tracker layer"} · ${conflict.peer}`),
          keptVersion("This device", conflict.mine_preview), ...conflict.other_previews.map(other => keptVersion(conflict.peer, other)),
          readable ? ui.actions(ui.button("Keep this device’s settings", () => choose("mine")),
            ui.button(`Keep ${conflict.peer}’s settings`, () => choose("theirs"))) : null));
      }
      showOriginals(originals, args, status);
      showEditions(editions, args);
      content.append(status);
      return;
    }
    if (version !== request || ctx.signal?.aborted) return;
    const reviewCard = el("div", { class: "g-stack" });
    const save = (op, values) => ctx.act(async () => {
      const reviewed = await ctx.api(op, { ...args, expected: state.expected, ...values });
      const { proposal, digest } = reviewed.proposal;
      const apply = ui.button("Apply reviewed tracker change", () => ctx.act(async () => {
        await ctx.api("imports.proposal_apply", { proposal, digest });
        await open(archive);
      }));
      const cancel = ui.button("Cancel review", () => ctx.act(async () => {
        await ctx.api("imports.proposal_reject", { proposal });
        reviewCard.replaceChildren();
      }));
      reviewCard.replaceChildren(ui.actions(apply, cancel));
    });
    content.replaceChildren();
    if (level === "library" || level === "campaign") {
      const settings = [{ value: "on", label: "On" }, { value: "off", label: "Off" }];
      if (level === "campaign") {
        settings.push({ value: "inherit", label: state.default_mode === "pinned" ? "Inherit the reviewed default" : "Inherit the archive default" });
        if (state.default_mode === "pinned") settings.push({ value: "live", label: "Use the live archive default" });
      }
      const enabled = state.enabled == null ? "Effective setting unavailable" : state.enabled ? "Enabled" : "Disabled";
      const choice = ui.choice("Tracker setting", settings, { value: state.setting });
      const apply = ui.button("Review setting change", () => save("tracker.setting_plan", choice.value === "live"
        ? { setting: "inherit", default_mode: "live" } : { setting: choice.value }));
      content.append(el("div", { class: "g-stack" }, choice.node, el("span", { class: "g-muted" }, enabled), apply));
    }
    if (level !== "library" && state.effective !== null) {
      content.append(fieldEditor(ctx, level, state, layer => save("tracker.layer_plan", { layer })));
    } else if (level !== "library" && state.layer) {
      content.append(el("details", {}, el("summary", {}, "Read local field directives"), el("pre", {}, JSON.stringify(state.layer, null, 2))));
    }
    for (const [path, reason] of Object.entries(state.findings)) {
      content.append(el("p", { class: "g-muted" }, `${path} · ${reason.replaceAll("_", " ")}`));
    }
    for (const pending of state.unassigned) {
      content.append(el("details", {}, el("summary", {}, `Scene assignment pending · ${pending.path}`),
        pending.layer ? el("pre", {}, JSON.stringify(pending.layer, null, 2)) : ui.empty("The field layer is unavailable.")));
    }
    showOriginals(originals, args, status);
    showEditions(editions, args);
    content.append(reviewCard, status);
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) return;
    ctx.act(async () => {
      const { archives } = await ctx.api("tracker.scopes", scope);
      if (ctx.signal?.aborted) return;
      if (!archives.length) {
        body.replaceChildren(ui.empty("No reviewed tracker data is available for this scope."));
        return;
      }
      const picker = ui.choice("V1 archive", archives.map(value => ({ value, label: value })), {
        onchange: archive => ctx.act(() => open(archive)),
      });
      body.replaceChildren(...(archives.length > 1 ? [picker.node] : []), content);
      await open(picker.value);
    });
  });
  return panel;
}

export function trackerSceneSetup(ctx, chat) {
  if (!ctx.has("tracker.scopes")) return null;
  const { ui } = ctx;
  const body = ui.el("section", { class: "g-stack", "aria-label": "Tracker settings" });
  const open = ui.button("Open Tracker settings in Director view", () => {
    const panel = trackerPanel(ctx, "scene", chat);
    body.replaceChildren(ui.button("Return to Table view", () => body.replaceChildren(open)), panel);
    panel.open = true;
  });
  body.append(open);
  return body;
}

function fieldEditor(ctx, level, state, save) {
  const { ui } = ctx;
  const { el } = ui;
  const layer = state.layer || { version: 1, fields: [], change: {}, off: [] };
  const controls = el("div", { class: "g-stack" });
  const local = new Map(layer.fields.map(field => [field.key, field]));
  const inherited = new Map(state.inherited.map(field => [field.key, field]));
  const available = new Map(state.effective.map(field => [field.key, field]));
  const dormant = [...local.values()].filter(field => inherited.has(field.key));
  const keys = [
    ...state.effective.map(field => ({ value: field.key, label: field.label + (field.off ? " (off)" : "") })),
    ...dormant.map(field => ({ value: `local:${field.key}`, label: field.label + " (local definition held by inheritance)" })),
    { value: "", label: "Add a field" },
  ];
  const list = ui.choice("Tracker field", keys, { value: keys[0].value, onchange: edit });
  const panel = el("section", { class: "g-stack", "aria-label": "Tracker field editor" }, list.node, controls);

  function edit(selected) {
    const dormantKey = selected.startsWith("local:") ? selected.slice(6) : null;
    const current = dormantKey ? local.get(dormantKey) : available.get(selected);
    const parent = inherited.get(selected);
    const editable = !parent || (!parent.computed && level !== "scene");
    const key = el("input", { "aria-label": "Field key", type: "text", value: dormantKey || selected });
    const label = el("input", { "aria-label": "Field label", type: "text", value: current?.label || "" });
    const hint = el("textarea", { "aria-label": "Field hint", rows: 2 });
    hint.value = current?.hint || "";
    const kind = ui.choice("Field type", [{ value: "text", label: "Text" }, { value: "list", label: "List" },
      { value: "enum", label: "Choice" }], { value: current?.type || "text", onchange: () => { optionsBox.hidden = kind.value !== "enum"; } });
    const visibility = ui.choice("Field awareness", [{ value: "present", label: "Present actors" }, { value: "self", label: "Only the actor" }],
      { value: current?.aware || "self" });
    const options = el("textarea", { "aria-label": "Choices, one per line", rows: 3 });
    options.value = current?.options?.join("\n") || "";
    const optionsBox = el("label", { class: "g-stack" }, "Choices, one per line", options);
    optionsBox.hidden = kind.value !== "enum";
    key.disabled = Boolean(current);

    function saveField() {
      const next = structuredClone(layer);
      const props = { label: label.value, type: kind.value, hint: hint.value, aware: visibility.value };
      if (kind.value === "enum") props.options = options.value.split("\n").map(value => value.trim()).filter(Boolean);
      if (parent) next.change[selected] = props;
      else {
        const edited = { key: key.value, ...props };
        next.fields = current ? next.fields.map(field => field.key === edited.key ? edited : field) : [...next.fields, edited];
      }
      save(next);
    }

    const buttons = [];
    if (editable && !dormantKey) buttons.push(ui.button("Review field change", saveField));
    if (parent && (!parent.off || layer.off.includes(selected))) {
      const isOff = layer.off.includes(selected);
      buttons.push(ui.button(isOff ? "Enable field" : "Switch field off", () => {
        const next = structuredClone(layer);
        next.off = isOff ? next.off.filter(key => key !== selected) : [...next.off, selected];
        save(next);
      }));
    }
    if (dormantKey || !parent && current || Object.hasOwn(layer.change, selected)) {
      buttons.push(ui.button("Remove local definition", () => {
        const next = structuredClone(layer);
        if (dormantKey || !parent) next.fields = next.fields.filter(field => field.key !== (dormantKey || selected));
        else delete next.change[selected];
        save(next);
      }));
    }
    controls.replaceChildren(...(editable && !dormantKey ? [el("label", { class: "g-stack" }, "Field key", key),
      el("label", { class: "g-stack" }, "Field label", label), kind.node, optionsBox, visibility.node,
      el("label", { class: "g-stack" }, "Field hint", hint)]
      : [el("p", { class: "g-muted" }, current?.hint || "Inherited field")]), ui.actions(...buttons));
  }

  edit(list.value);
  return panel;
}
