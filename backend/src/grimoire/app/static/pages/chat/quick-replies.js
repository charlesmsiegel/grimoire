export function makeQuickReplies(ctx, chat, {
  composer, mode, draftRevision, chooseSpeech, run, onPosted, canGenerate, captureLength,
}) {
  if (!ctx.has("play.quick_replies")) return { node: null, load: async () => {}, draw() {} };
  const { ui } = ctx;
  const { el } = ui;
  const buttons = el("div", { role: "toolbar", "aria-label": "Quick replies", class: "g-row" });
  const availability = el("div", { role: "status", class: "g-muted" });
  const notice = el("div", { role: "status", class: "g-muted" });
  const node = el("div", { class: "g-stack", hidden: true }, buttons, availability, notice);
  let menu, scene, state;
  let submitted = null;

  async function load() {
    try {
      const found = await ctx.api("play.quick_replies", { chat });
      if (ctx.signal.aborted) return;
      menu = found;
      if (scene) draw(scene, state);
    } catch (error) {
      if (!ctx.signal.aborted) {
        notice.replaceChildren(ui.errorBox(error));
        node.hidden = false;
      }
    }
  }

  function draw(current, composerState) {
    scene = current;
    state = composerState;
    if (!menu) return;
    const pending = menu.campaign_status === "unreviewed"
      ? menu.world_status && menu.world_status !== "unreviewed"
      : menu.campaign_status || menu.world_status;
    node.hidden = !menu.replies.length && !pending;
    availability.textContent = pending ? "Part of the reviewed quick-reply set is unavailable." : "";
    availability.hidden = !pending;
    buttons.replaceChildren(...menu.replies.map(row => {
      const button = ui.button(row.label, () => row.mode === "insert" ? insert(row) : send(row), { size: "small" });
      button.disabled = row.mode === "insert" ? !scene?.persona : !state.canPost;
      return button;
    }));
  }

  async function insert(row) {
    const expected = menu.revision;
    const value = composer.value;
    const priorMode = mode();
    const draft = draftRevision();
    if (value && priorMode !== "speech") {
      notice.textContent = "Finish the current draft before inserting a speech shortcut.";
      return;
    }
    try {
      const found = await ctx.api("play.quick_reply_insert", { chat, shortcut: row.id, expected });
      if (ctx.signal.aborted) return;
      if (draftRevision() !== draft || composer.value !== value || mode() !== priorMode) {
        notice.textContent = "The draft changed while the shortcut was checked.";
        return;
      }
      composer.value = value ? value + "\n\n" + found.text : found.text;
      chooseSpeech();
      composer.input.dispatchEvent(new Event("input"));
      composer.input.focus();
      notice.textContent = "";
    } catch (error) {
      if (ctx.signal.aborted) return;
      notice.replaceChildren(ui.errorBox(error));
      await load();
    }
  }

  function send(row) {
    const expected = menu.revision;
    if (!submitted || submitted.shortcut !== row.id || submitted.expected !== expected) {
      submitted = { shortcut: row.id, expected, activation: globalThis.crypto.randomUUID() };
    }
    const claim = submitted;
    return run(async () => {
      const length = canGenerate() ? captureLength() : null;
      let landed;
      try {
        landed = await ctx.api("play.quick_reply_send", { chat, ...claim, ...length?.args });
      } catch (error) {
        if (!ctx.signal.aborted) notice.replaceChildren(ui.errorBox(error));
        await load();
        return;
      }
      submitted = null;
      if (ctx.signal.aborted) return;
      notice.textContent = "";
      onPosted(landed.scene);
      if (landed.posted && length && canGenerate() && !landed.scene.state.waiting.length) {
        const next = await ctx.api("play.quick_reply_answer", {
          chat, turn: landed.turn, revision: landed.revision, activation: claim.activation, ...length.args,
        });
        length.used();
        if (!ctx.signal.aborted) onPosted(next);
      }
    });
  }

  return { node, load, draw };
}
