export function inlineDescription(ctx, text, occurrences) {
  const chars = Array.from(text);
  const nodes = [];
  let offset = 0;
  for (const use of occurrences) {
    nodes.push(chars.slice(offset, use.offset).join(""));
    const placeholder = ctx.ui.el("span", { title: use.status }, use.alt || "Image");
    nodes.push(placeholder);
    if (use.image) {
      ctx.picture(use.image).then((src) => {
        if (src) placeholder.replaceChildren(ctx.ui.el("img", { class: "source-inline-art", src, alt: use.alt }));
      }, () => {});
    }
    if (use.subjects) nodes.push(ctx.ui.el("span", {}, "Subjects: " + (use.subjects.join(", ") || "None")));
    for (const member of use.member_subjects || []) {
      nodes.push(ctx.ui.el("span", {}, "Member " + (member.index + 1) + " subjects: " + (member.subjects.join(", ") || "None")));
    }
    if (use.placement_metadata) nodes.push(ctx.ui.link("Edit placement captions and subjects", "source", [use.placement_metadata], { tab: "raw" }));
    offset = use.end;
  }
  return ctx.ui.el("span", {}, ...nodes, chars.slice(offset).join(""));
}
