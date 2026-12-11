// Render the validated V1 sheet tree. The same inputs remain attached when placed in a section.
export function arrangedSheet(ui, presentation, controls, derived) {
  const styleUrl = "/static/pages/rules/sheet-layout.css";
  if (!document.querySelector('link[href="' + styleUrl + '"]')) {
    document.head.append(ui.el("link", { rel: "stylesheet", href: styleUrl }));
  }
  const fields = new Map(controls.map(({ key, field }) => [key, field.node]));
  const results = new Map(Object.entries(derived));
  const groups = new Map(Object.entries(presentation.groups));
  function section(node) {
    const panel = ui.el(node.title ? "section" : "div", { class: "rules-sheet-section" });
    if (node.title) panel.append(ui.el("h4", {}, node.title));
    if (node.row || node.column) {
      const inner = ui.el("div", { class: node.row ? "rules-sheet-row" : "g-stack" });
      for (const child of node.row || node.column) inner.append(section(child));
      panel.append(inner);
    } else if (node.derived) {
      for (const key of node.derived) {
        panel.append(ui.el("output", {}, key + " = " + (results.get(key) ?? "\u2014")));
        results.delete(key);
      }
    } else {
      const inner = ui.el("div", { class: node.grid ? "rules-sheet-grid" : "g-stack" });
      for (const key of node.fields || groups.get(node.group) || []) {
        if (fields.has(key)) inner.append(fields.get(key));
        fields.delete(key);
      }
      panel.append(inner);
    }
    return panel;
  }
  const node = ui.el("div", { class: "rules-sheet-arranged g-stack" });
  const theme = presentation.theme;
  for (const [name, color] of Object.entries(theme.colors || {})) node.setAttribute("data-sheet-" + name, color);
  for (const [slot, font] of Object.entries(theme.fonts || {})) node.setAttribute("data-font-" + slot, font);
  if (theme.corners) node.dataset.corners = theme.corners;
  if (theme.dots) node.dataset.dots = theme.dots;
  node.append(section(presentation.layout));
  if (fields.size) node.append(section({ title: "Other", fields: [...fields.keys()] }));
  if (results.size) node.append(section({ title: "Derived", derived: [...results.keys()] }));
  return node;
}

export function addRatingButtons(ui, field, def, editable) {
  const max = def.max ?? 5;
  if (!Number.isInteger(max) || max <= 0 || max > 40) return;
  const group = ui.el("div", { class: "rules-sheet-rating" });
  const buttons = [];
  const refresh = () => buttons.forEach((button, index) =>
    button.setAttribute("aria-pressed", String(index < Number(field.value))));
  for (let value = 1; value <= max; value++) {
    const button = ui.el("button", { type: "button", class: "rules-sheet-mark " + def.type,
      "aria-label": (def.label || def.key) + " " + value, disabled: !editable,
      onclick: () => {
        field.value = String(Number(field.value) === value ? value - 1 : value);
        field.input.dispatchEvent(new Event("input", { bubbles: true }));
      } });
    buttons.push(button);
    group.append(button);
  }
  field.input.addEventListener("input", refresh);
  refresh();
  field.node.append(group);
}
