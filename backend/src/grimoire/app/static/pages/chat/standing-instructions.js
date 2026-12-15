import { oneTurnLength } from "./response-length.js";
import { responsePreferences } from "./response-preferences.js";

// The owner can revise one hierarchy level without resaving another level.
export function standingInstructions(ctx, scene) {
  if (!ctx.has("instructions.read")) return null;
  const { el, field, button } = ctx.ui;
  const chat = scene.chat;
  const names = {world_default:"World default prompt", campaign_default:"Campaign default prompt",
    focus:"Scene focus", campaign_note:"Campaign author’s note", scene_note:"Scene author’s note",
    character_note:"Character author’s note"};
  const content = el("div", {class:"g-stack", "aria-live":"polite"});
  async function show(actor) {
    const args = actor ? {chat, actor} : {chat};
    const data = await ctx.api("instructions.read", args);
    if (ctx.signal.aborted) return;
    const controls = Object.entries(data.fields).map(([level, row]) => {
      if (row.conflict) {
        const alternatives = row.conflict.versions.map(version => {
          const text = typeof version.value === "string" ? version.value : version.value?.text || "Cleared";
          return el("li", {}, el("p", {}, text), ...row.peers.map(peer => button("Keep this version with " + peer, () => ctx.act(async () => {
            const result = await ctx.api("instructions.resolve", {...args, level, keep:version.etag, peer, expected:row.conflict.expected});
            if (result.status !== "resolved") throw new Error(result.reason || result.status);
            await show(actor);
          }))));
        });
        return el("div", {}, el("h3", {}, names[level] + " has competing edits"), el("ul", {}, ...alternatives));
      }
      const isNote = level.endsWith("_note");
      const section = data.layout?.sections?.find(item => item.level === level);
      const caption = section ? section.label + (section.enabled ? "" : " (disabled in prompt layout)") : names[level];
      const input = field(caption, {multiline:true, value:isNote ? row.value?.text || "" : row.value});
      const depth = isNote && field("Posts from the end", {type:"number", value:String(row.value?.depth ?? 4)});
      const every = isNote && field("Every N turns", {type:"number", value:String(row.value?.every ?? 1)});
      return el("div", {class:"g-stack"}, input.node, depth?.node, every?.node,
        data.omissions?.[level] ? el("p", {}, "Omitted from current calls because the historical turn count is unresolved.") : null,
        button("Save " + names[level], () => ctx.act(async () => {
          const value = isNote ? {text:input.value, depth:Number(depth.value), every:Number(every.value)} : input.value;
          await ctx.api("instructions.save", {...args, level, expected:row.expected, value});
          await show(actor);
        })));
    });
    content.replaceChildren(...controls);
  }
  const actors = scene.recovered_history.cast.filter(a => a.ref.startsWith("characters/") && a.availability === "available");
  const switches = actors.map(a => button("Instructions for " + a.ref, () => ctx.act(() => show(a.ref))));
  const seed = field("Opening cue or text to adapt", {multiline:true});
  const openingLength = oneTurnLength(ctx.ui, "opening");
  const generate = mode => ctx.act(async () => {
    const length = openingLength.capture();
    await ctx.api("scene.generate_opener", {chat, mode, seed:seed.value, ...length.args});
    length.used();
    ctx.navigate(ctx.href("chat", [chat]));
  });
  const offscreen = async speaker => {
    await ctx.api("scene.generate_offscreen", {chat, speaker});
    ctx.navigate(ctx.href("chat", [chat]));
  };
  return el("section", {class:"g-stack"}, button("Standing instructions", () => ctx.act(() => show())),
    ...switches, content, responsePreferences(ctx, chat),
    scene.recovered_history.playable ? el("details", {}, el("summary", {}, "Generate scene text"),
      seed.node, openingLength.node, button("Generate opener", () => generate("generate")),
      button("Adapt opener", () => generate("adapt")),
      button("Generate offscreen director turn", () => ctx.act(() => offscreen("director"))),
      ...(scene.cast || []).filter(a => a.actor).map(a => button("Generate offscreen turn for " + (a.name || a.actor),
        () => ctx.act(() => offscreen(a.actor))))) : null);
}
