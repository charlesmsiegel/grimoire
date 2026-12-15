export function knowledgePanel(ctx, campaign) {
  const { el } = ctx.ui;
  const body = el("div", { class: "g-stack" });
  const panel = el("details", { class: "g-card" }, el("summary", {}, "Imported visibility statements"), body);
  const load = async () => {
    const { ledger } = await ctx.api("chronicle.v1_knowledge", { campaign, audience: "director" });
    if (ctx.signal?.aborted) return;
    if (!ledger) {
      body.replaceChildren(ctx.ui.empty("No reviewed V1 visibility file for this campaign."));
      return;
    }
    const download = (file, label) => file.original === null
      ? el("p", { class: "g-muted" }, file.path + " · Original unavailable")
      : el("a", { href: "data:application/octet-stream;base64," + file.original, download: file.path.split("/").pop() }, label);
    const original = download(ledger, "Download original knowledge.json");
    const reasons = {
      knowledge_actor_unverified: "The original actor could not be verified.",
      knowledge_audience_consumers_pending: "This audience or knowledge status needs its V2 reader.",
      knowledge_post_unverified: "The original post could not be uniquely verified.",
      knowledge_post_projection_unverified: "The actor, selected post, or current prompt evidence needs review.",
      knowledge_scene_unverified: "The original scene could not be verified.",
      source_unverified: "The source is incomplete or its filename needs review.",
    };
    const status = { pending: "Pending review", withholding: "Withholding carried", actor_context: "Available in actor context" };
    const rows = ledger.rows.map(row => el("li", {}, el("strong", {}, row.audience_name || "Everyone except the recorded author"),
      " · " + row.status + " · " + status[row.applicability],
      el("div", { class: "g-muted" }, row.subject.kind === "scene" ? row.subject.scene
        : row.subject.scene + " / " + row.subject.posts.map(post => post.key + (post.part ? "/" + post.part : "")).join(", ")),
      reasons[row.reason] ? el("div", { class: "g-muted" }, reasons[row.reason]) : null,
      row.note ? el("div", {}, row.note) : null));
    for (const [id, reason] of Object.entries(ledger.invalid)) {
      rows.push(el("li", {}, id + " · " + reason.replaceAll("_", " ") + " · Pending review"));
    }
    const alternatives = ledger.alternatives.map(file => download(file, "Download " + file.path));
    const projection = el("a", {
      href: "data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify({
        path: ledger.path, sha256: ledger.sha256, intact: ledger.intact, rows: ledger.rows, invalid: ledger.invalid,
      }, null, 2)),
      download: "visibility-statements.json",
    }, "Export reviewed statements");
    body.replaceChildren(original, ...alternatives, projection,
      !ledger.intact ? ctx.ui.notice("V1 visibility data is incomplete. Imported actor history is withheld.") : null,
      rows.length ? el("ul", { class: "g-stack" }, ...rows) : ctx.ui.empty("No readable statements."));
  };
  panel.addEventListener("toggle", () => { if (panel.open) ctx.act(load); });
  return panel;
}
