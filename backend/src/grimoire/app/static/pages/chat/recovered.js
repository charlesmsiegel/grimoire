import { inlineDescription } from "../../shell/inline-art.js";
import { trackerSceneSetup } from "../tracker-fields.js";
import { trackerHistoryDirector } from "../tracker-history.js";
// Native V1 history. Its historical roster and original file belong to this scene.
import { savedResponses } from "./response-choices.js";
import { standingInstructions } from "./standing-instructions.js";
import { sceneSteering } from "./scene-steering.js";
import { stagePanel } from "./stage.js";
import { castReview } from "./recovered-cast.js";

export async function historicalChat(root, ctx, scene) {
  const { ui } = ctx;
  const { el } = ui;
  const history = scene.recovered_history;
  ctx.setTitle(scene.label || "Scene history");
  const controls = el("div", { class: "g-row" });
  const lines = el("ol", { class: "g-stack", "aria-label": "Historical posts" });
  const pages = el("div", { class: "g-row", "aria-live": "polite" });
  const filter = el("input", { type: "checkbox" });
  let page = 1;
  let request = 0;
  async function draw(number) {
    const current = ++request;
    const answer = await ctx.api("history.page", { chat: scene.chat, page: number, directions: filter.checked });
    if (current !== request || ctx.signal.aborted) return;
    page = answer.page;
    if (answer.replay_review_required) {
      lines.replaceChildren(el("li", {}, answer.replay_projection_reason
        ? "The response selection or rendering rules need a verified replay projection."
        : "The accepted replay history needs review."));
      pages.replaceChildren();
      return;
    }
    lines.replaceChildren(...answer.posts.map(post => {
      const eventLabel = { roll: "Dice roll", transition: "Scene transition", note: "Stage direction" }[post.kind];
      const heading = eventLabel ? ui.pill(eventLabel) : el("strong", {}, post.label || "Unattributed");
      const badges = [post.excluded ? "Excluded from context" : null,
        post.role === "unresolved" ? "Unresolved speaker role" : null];
      const content = el("p", { class: "g-prose chat-text" }, post.occurrences?.length
        ? inlineDescription(ctx, post.text, post.occurrences) : post.text);
      const row = el("li", { value: post.ordinal + 1 }, heading,
        ...badges.filter(Boolean).map(label => ui.pill(label)), content);
      if (post.stage) row.append(stagePanel(ctx, scene.chat, number, post, () => draw(number)));
      if (post.kind === "note" && ctx.has("history.edit_direction")) {
        const edit = ui.button("Edit stage direction", () => {
          const field = ui.field("Stage direction", { value: post.text, multiline: true });
          const save = ui.button("Save direction", () => ctx.act(async () => {
            await ctx.api("history.edit_direction", { chat: scene.chat, page: number, ordinal: post.original_ordinal ?? post.ordinal,
              expected: post.revision, text: field.value });
            await draw(number);
          }));
          edit.replaceWith(el("div", { class: "g-stack" }, field.node, ui.actions(save, ui.button("Cancel edit", () => ctx.act(() => draw(number))))));
          field.input.focus();
        });
        row.append(edit);
      }
      return row;
    }));
    pages.replaceChildren(ui.actions(page > 1 ? ui.button("Previous page", () => ctx.act(() => draw(page - 1))) : null,
      el("span", {}, "Page " + page + " of " + answer.pages),
      page < answer.pages ? ui.button("Next page", () => ctx.act(() => draw(page + 1))) : null));
  }
  filter.addEventListener("change", () => ctx.act(() => draw(page)));
  if (history.pages) controls.append(el("label", {}, filter, " Show stage directions"));
  const director = ctx.query?.get("audience") === "director";
  const showOriginal = !history.original_requires_director || director;
  if (!showOriginal) controls.append(ui.link("Director history", "chat", [scene.chat], { history: "1", audience: "director" }));
  if (showOriginal) controls.append(ui.button("Save original Markdown", () => ctx.act(async () => {
    const parts = [];
    let number = 1;
    let pages;
    do {
      const chunk = await ctx.api("history.original", { chat: scene.chat, page: number, ...(director ? { audience: "director" } : {}) });
      if (chunk.sha256 !== history.sha256 || chunk.size !== history.size || chunk.page !== number ||
          (pages !== undefined && pages !== chunk.pages)) throw new Error("The original file changed during the download.");
      pages = chunk.pages;
      parts.push(Uint8Array.from(atob(chunk.data), ch => ch.charCodeAt(0)));
      number++;
    } while (number <= pages);
    const file = new Blob(parts, { type: "text/markdown" });
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
    if (file.size !== history.size || Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("") !== history.sha256) {
      throw new Error("The downloaded file failed its original checksum.");
    }
    const url = URL.createObjectURL(file);
    const link = el("a", { href: url, download: history.path.split("/").at(-1) });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  })));
  if (history.playable) controls.prepend(ui.link("Return to play", "chat", [scene.chat]));
  const review = castReview(ctx, scene, async () => {
    if (ctx.query.get("history") !== "1") {
      ctx.navigate(ctx.href("chat", [scene.chat], { history: "1" }));
      return;
    }
    const current = await ctx.api("open", { chat: scene.chat });
    if (!ctx.signal.aborted) await historicalChat(root, ctx, current);
  });
  const explanation = (scene.problems || []).filter(item => item.detail).map(item => ui.notice(item.detail));
  const cast = history.cast.map(actor => el("li", {}, actor.ref + " / " + (actor.role || "Unresolved role") +
    (actor.version ? " / " + actor.version : "") + " / " + actor.availability));
  root.replaceChildren(el("section", { class: "g-stack g-loose", "aria-label": "V1 scene history" },
    ...explanation, controls, trackerSceneSetup(ctx, scene.chat), trackerHistoryDirector(ctx, scene.chat),
    review, standingInstructions(ctx, scene),
    sceneSteering(ctx, scene.chat), savedResponses(ctx, scene.chat, history.pages ? () => draw(page) : null, { director }),
    cast.length ? el("details", {}, el("summary", {}, "Historical cast"), el("ul", {}, cast)) : null,
    history.pages ? lines : ui.empty(history.status.startsWith("scene_") && history.playable
      ? "Your current chat retains its history."
      : "This scene has no historical posts."), pages));
  if (history.pages) await draw(1);
}
