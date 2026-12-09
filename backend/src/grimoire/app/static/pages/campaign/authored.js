// Read the director's current campaign projection only when requested.
export function authoredPanel(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const query = ui.field("Search by name, kind or V1 ID", { type: "search" });
  const result = el("div", { class: "g-stack", "aria-live": "polite" });
  let sequence = 0;

  async function read(offset) {
    const version = ++sequence;
    const q = query.value.trim();
    const page = await ctx.api("campaign.authored_records", { campaign, audience: "director", offset, q });
    if (version !== sequence || ctx.signal?.aborted) return;
    const cards = page.records.map(row => el("li", {}, el("strong", {}, row.name), " · " + row.family,
      row.inherited ? " · Inherited from world" : " · Campaign copy",
      ctx.registered("source") ? el("div", {}, ui.link("Open authored source", "source", [row.ref])) : null,
      row.pending_refs?.length ? el("ul", {}, row.pending_refs.map(ref => el("li", {},
        "Pending actor identity: " + ref.field + " - " + ref.target + ". Refresh and review this campaign."))) : null,
      row.refs.length ? el("ul", {}, row.refs.map(ref => el("li", {},
        ref.field + " · " + ref.target + " · " + ref.status))) : null));
    const end = offset + cards.length;
    result.replaceChildren(el("p", {}, cards.length ? (offset + 1) + "–" + end + " of " + page.total : "No matching records."),
      el("ul", { class: "g-stack" }, cards),
      ui.actions(offset ? ui.button("Previous records", () => ctx.act(() => read(Math.max(0, offset - 50)))) : null,
        end < page.total ? ui.button("Next records", () => ctx.act(() => read(end))) : null));
  }

  const form = el("form", { class: "g-row", onsubmit: event => {
    event.preventDefault();
    ctx.act(() => read(0));
  } }, query.node, el("button", { type: "submit", class: "g-button" }, "Find records"));
  const details = el("details", { class: "g-card" }, el("summary", {}, "Authored campaign records"), form, result);
  details.addEventListener("toggle", () => {
    if (details.open && !sequence) ctx.act(() => read(0));
  });
  return details;
}
