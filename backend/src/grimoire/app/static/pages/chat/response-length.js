export function oneTurnLength({ el, field }, phase) {
  const prefix = "response_" + phase + "_";
  const words = field("Word limit", { placeholder: "Inherit" });
  const paragraphs = field("Paragraph limit", { placeholder: "Inherit" });
  const fields = [["words", words], ["paragraphs", paragraphs]];
  for (const [, input] of fields) input.input.setAttribute("inputmode", "numeric");

  function capture() {
    const values = fields.map(([unit, input]) => [unit, input, input.value]);
    const response = {};
    for (const [unit, input, entered] of values) {
      const value = entered.trim();
      if (!value) continue;
      if (!/^[0-9]+$/.test(value) || !/[1-9]/.test(value)) {
        input.input.focus();
        throw new Error("The " + unit.replace(/s$/, "") + " limit must be a positive whole number.");
      }
      response[prefix + unit] = value;
    }
    return {
      args: Object.keys(response).length ? { response } : {},
      used() {
        for (const [, input, entered] of values) {
          if (input.value === entered) input.clear();
        }
      },
    };
  }

  return { capture, node: el("details", {}, el("summary", {}, "Response length for this turn"),
    el("div", { class: "g-stack" }, words.node, paragraphs.node)) };
}
