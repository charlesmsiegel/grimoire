const blocks = ["dawn", "morning", "afternoon", "evening", "night"];

export function weatherEntry(el, field, row, kind) {
  if (kind === "climate") {
    return el("li", { class: "g-card" }, el("strong", {}, row.id || "No climate selected"),
      el("p", {}, "The recorded selection may refer to an unavailable preset."));
  }
  const bound = pair => pair ? pair[0] + " · " + blocks[pair[1]] : "Open";
  return el("li", { class: "g-card g-stack" }, el("strong", {}, row.id),
    field("Location", row.location === "_default" ? "Campaign default" : row.location),
    field("First block", bound(row.from_fixed)), field("Ends before", bound(row.to_fixed)),
    field("Recorded start", row.from), field("Recorded end", row.to),
    field("Condition", row.condition), field("Wind", row.wind), field("Temperature", row.temperature),
    field("Suppress", row.suppress?.join(", ")), field("Note", row.note),
    field("Source", row.source), field("Sequence", String(row.seq)), field("Recorded", row.set_at),
    field("Tiebreak", row.tiebreak));
}

export function weatherControls(ui, body, preview, result) {
  const { el } = ui;
  const day = ui.field("V1 fixed day", { value: preview.day });
  const location = ui.field("V1 location ID", { value: preview.location, placeholder: "Campaign default" });
  const block = el("select", { "aria-label": "V1 weather block" },
    blocks.map(value => el("option", { value }, value)));
  block.value = preview.block ?? "afternoon";
  body.append(el("p", {}, "Enter a fixed day and choose Filter history to preview overrides before filtering. Clear the day and location to browse. Procedural values remain unknown."),
    day.node, block, location.node);
  if (result.weather) {
    body.append(el("strong", {}, result.issues.length ? "Preview of readable weather spans" : "V1 override preview"));
    for (const [axis, source] of Object.entries(result.weather)) {
      const choice = source?.mode === "suppress" ? "suppressed" : source?.value;
      body.append(el("p", {}, source ? [axis, choice, source.id].join(" · ") : axis + " · procedural"));
    }
  }
  return () => {
    if (!day.value && !location.value) return {};
    if (!/^-?\d+$/.test(day.value) || !Number.isSafeInteger(Number(day.value))) {
      day.setError("Enter a whole fixed day, including the minus sign for negative days.");
      return null;
    }
    if (location.value.length > 500) {
      location.setError("Enter a location ID of up to 500 characters.");
      return null;
    }
    return { day: Number(day.value), location: location.value, block: block.value };
  };
}
