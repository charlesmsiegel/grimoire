// Preserve the reviewed request across retries; merely reopening a draft never calls a provider.
export function makeDirection(ctx, chat, { canPost, post, reopen, run }) {
  const { ui } = ctx;
  if (!ctx.has("play.direct") || !ctx.has("play.direct_target")) return null;
  const { el } = ui;
  const draft = ctx.draft("director-request:" + chat);
  let request = null;
  try {
    const prior = JSON.parse(draft.get() || "null");
    if (prior && prior.chat === chat && ["turn", "expected", "text", "request_id"].every(k => typeof prior[k] === "string")) {
      request = prior;
    }
  } catch { /* an unreadable draft can be replaced with a new, explicit review */ }
  const field = ui.field("Direction for this turn", { multiline: true, value: request?.text || "" });
  const review = el("div", { class: "g-stack", "aria-live": "polite" });
  const frame = el("details", { open: request ? true : undefined }, el("summary", {}, "Direct one turn"), field.node);
  async function prepare(withPost) {
    const text = field.value;
    if (!text.trim()) { field.setError("Enter a direction for the director."); return; }
    if (withPost && (!canPost() || !(await post()))) {
      review.replaceChildren(ui.notice("Enter a player post and choose a turn that can be directed."));
      return;
    }
    const target = await ctx.api("play.direct_target", { chat });
    request = { chat, turn: target.turn, expected: target.expected, request_id: crypto.randomUUID(), text };
    draft.set(JSON.stringify(request));
    field.setError("");
    reviewed();
  }
  function reset() {
    request = null;
    draft.clear();
    field.input.disabled = false;
    actions.hidden = false;
    review.replaceChildren();
  }
  function reviewed() {
    actions.hidden = true;
    field.input.disabled = true;
    const status = el("p", {}, "Send this direction to the director for turn " + request.turn + ".");
    review.replaceChildren(status,
      ui.actions(ui.button("Ask director for this turn", () => run(async () => {
        const result = await ctx.api("play.direct", request);
        if (["proposed", "kept", "withdrawn", "stale", "failed"].includes(result.state)) {
          reset();
          field.clear();
          review.replaceChildren(ui.notice(result.state === "proposed" ? "The director's take is ready to review." :
            "The reviewed request is " + result.state + "."));
        } else {
          status.textContent = "The request is recorded with status " + result.state + ". You can check this same request again.";
        }
        await reopen();
      })), ui.button("Close request", reset)));
  }
  const actions = ui.actions(ui.button("Review direction", () => run(() => prepare(false))),
    ui.button("Post and review direction", () => run(() => prepare(true))));
  frame.append(actions, review);
  if (request) reviewed();
  return frame;
}
