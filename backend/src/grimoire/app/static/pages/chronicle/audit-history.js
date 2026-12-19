// Historical identifiers are labels only. Keep source values as text.
export const auditFilters = {
  changes: ["all", "record"],
  provenance: ["all", "cited", "unrated"],
  sheet_baselines: ["all", "sheet", "empty"],
};

export function auditEntry(el, field, row, kind) {
  const card = (...children) => el("li", { class: "g-card g-stack" }, el("strong", {}, row.id),
    field("Scene", row.scene), ...children);
  const block = text => text === "" ? el("em", {}, "Empty text") : el("pre", {}, text);
  if (kind === "changes") {
    return card(...row.fields.map(change => el("section", { class: "g-stack" },
      field("Field", change.field), field("Label", change.label),
      el("strong", {}, "Before"), block(change.before), el("strong", {}, "After"), block(change.after))));
  }
  if (kind === "provenance") {
    return card(block(row.quote), field("Speaker", row.speaker), field("Certainty", row.certainty?.toString() ?? "Unknown"),
      field("Authority", row.authority), field("Band", row.band), field("Recorded", row.recorded));
  }
  const stamp = [field("Module", row.module), field("Schema hash", row.hash), field("Schema time (ns)", row.mtime)];
  if (row.status === "empty") return card(...stamp, el("p", {}, "No sheets recorded at scene start."));
  return card(...stamp, field("Sheet type", row.sheet_type), field("Generation", row.gen ?? "Unrecorded"),
    row.fields.length ? el("dl", {}, row.fields.flatMap(item => [
      el("dt", {}, item.key), el("dd", {}, block(item.value)),
    ])) : el("p", {}, "No readable stored fields."));
}
