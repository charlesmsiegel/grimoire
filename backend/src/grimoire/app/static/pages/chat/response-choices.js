// Response actions operate on the exact candidate and scene revision the user reviewed.
import { sourceDownloads } from "./response-sources.js";

export function savedResponses(ctx, chat, refresh, { director } = {}) {
  if (!ctx.has("responses.list")) return null;
  const {el, button, field} = ctx.ui;
  const body = el("div", {class: "g-stack", "aria-live": "polite"});
  let ticket = 0;

  async function changed(id) {
    await compare(id);
    if (refresh) await refresh();
  }

  function generateForm(row, group, variant, op) {
    const prompt = field("Writing guidance", {multiline: true});
    const send = op === "extend" ? "Generate continuation" : "Generate new response";
    let args;
    const confirm = button(send, () => ctx.act(async () => {
      args ??= {chat, group: group.id, variant: variant.id, expected: group.expected,
        guidance: prompt.value, request_id: crypto.randomUUID()};
      prompt.input.readOnly = true;
      if (ctx.has("responses.cancel") && !box.querySelector("[data-cancel-response]")) {
        const cancel = button("Cancel generation", () => ctx.act(async () => {
          const state = await ctx.api("responses.cancel", {chat, request_id:args.request_id});
          ctx.notify("Generation " + state.status);
        }));
        cancel.setAttribute("data-cancel-response", "");
        box.append(cancel);
      }
      const answer = await ctx.api("responses." + op, args);
      if (answer.status === "complete") return changed(group.id);
      box.replaceChildren(el("p", {}, answer.reason || "Generation " + answer.status));
    }));
    const box = el("div", {class: "g-stack"}, prompt.node, confirm);
    row.append(box);
    prompt.input.focus();
  }

  function use(row, id, group, variant) {
    const args = {chat, group: id, variant: variant.id, expected: group.expected};
    async function apply() {
      try {
        await ctx.api("responses.activate", args);
      } catch (error) {
        const option = {response_hand_edited: ["Preserve edited reply and continue", "preserve_edit"],
          provisional_work: ["Supersede pending work and continue", "supersede"]}[error.reason];
        if (!option) throw error;
        const confirm = button(option[0], () => ctx.act(async () => {
          confirm.disabled = true;
          args[option[1]] = true;
          await apply();
        }));
        row.append(el("p", {}, error.message), confirm);
        return;
      }
      await changed(id);
    }
    row.append(button("Use this response", () => ctx.act(apply)));
  }

  function revise(row, id, expected, variant, part, count) {
    row.append(button(count > 1 ? "Revise part " + (part.index + 1) : "Revise response", () => {
      const edit = field("Revised response", {value: part.raw, multiline: true});
      row.append(edit.node, button("Save revision", () => ctx.act(async () => {
        await ctx.api("responses.revise", {chat, group: id, variant: variant.id, part: part.index,
          content: edit.value, expected});
        await compare(id);
      })));
      edit.input.focus();
    }));
  }

  async function compare(id) {
    const pending = ++ticket;
    const group = await ctx.api("responses.compare", {chat, group:id});
    if (ctx.signal.aborted || pending !== ticket) return;
    const items = group.variants.map(variant => {
      const current = variant.id === group.active;
      const parts = variant.parts || variant.segments || [{content:variant.content}];
      const row = el("li", {}, el("strong", {}, current ? "Current" : variant.status));
      for (const part of parts) {
        row.append(el("p", {class:"g-prose"}, part.speaker ? part.speaker + ": " : "", part.content));
        if (!group.blocked && part.raw !== undefined && ctx.has("responses.revise")) {
          revise(row, id, group.expected, variant, part, parts.length);
        }
      }
      if (variant.guidance) row.append(el("p", {}, "Reroll guidance: ", variant.guidance));
      if (variant.parent || variant.extends) row.append(el("p", {}, "Based on ", variant.extends || variant.parent));
      if (variant.can_retire && ctx.has("responses.retire")) {
        row.append(button("Retire alternate", () => ctx.act(async () => {
          await ctx.api("responses.retire", {chat, group: id, variant: variant.id, expected: group.expected});
          await changed(id);
        })));
      }
      if (!group.blocked && variant.status === "complete") {
        if (!current && ctx.has("responses.activate")) use(row, id, group, variant);
        if (current && group.kind === "response") {
          for (const [op,label] of [["reroll","Reroll"],["extend","Keep writing"]]) {
            if (ctx.has("responses."+op)) row.append(button(label, () => generateForm(row, group, variant, op)));
          }
          if (ctx.has("responses.restore")) for (const original of group.restores || []) {
            row.append(el("details", {}, el("summary", {}, "Original wording"), el("p", {}, original.original),
              button("Restore original wording", () => ctx.act(async () => {
                await ctx.api("responses.restore", {chat, group:id, expected:group.expected,
                  variant:variant.id, key:original.key, original:original.original});
                await changed(id);
              }))));
          }
        }
      }
      return row;
    });
    if (group.current_edit) {
      const trim = group.current_edit;
      const row = el("li", {}, el("strong", {}, "Edited current reply"), el("p", {}, trim.content));
      if (!group.blocked && ctx.has("responses.extend")) row.append(button("Keep writing", () => generateForm(row, group, trim, "extend")));
      items.unshift(row);
    }
    body.replaceChildren(button("Back to saved responses", () => ctx.act(list)),
      group.blocked ? el("p", {}, group.blocked.replaceAll("_", " ")) : null, el("ol", {}, ...items));
  }

  async function list() {
    const pending = ++ticket;
    const answer = await ctx.api("responses.list", {chat});
    if (ctx.signal.aborted || pending !== ticket) return;
    const rows = answer.groups.map((group, index) => button(
      group.kind === "legacy" ? "Compare alternate generation" : "Compare response " + (index + 1),
      () => ctx.act(() => compare(group.id))));
    const conflict = answer.conflict;
    const choices = conflict ? el("section", {}, el("h3", {}, "Competing response selections"),
      ...(conflict.versions || []).map(version => el("div", {}, el("p", {}, Object.values(version.choices).join(", ")),
        ...Object.entries(version.retired || {}).map(([group, variants]) => el("p", {},
          "Retired alternates for " + group + ": " + variants.join(", "))),
        ...(conflict.peers || []).map(peer => button("Keep this selection with " + peer, () => ctx.act(async () => {
          const result = await ctx.api("responses.resolve", {chat,peer,expected:conflict.expected,keep:version.etag});
          if (result.status !== "resolved") throw new Error(result.reason || result.status);
          await list();
          if (refresh) await refresh();
        }))))), conflict.reason ? el("p", {}, conflict.reason) : null) : null;
    body.replaceChildren(...(choices ? [choices] : []), ...(rows.length ? rows : [el("p", {}, "No saved responses.")]));
  }
  return el("section", {class:"g-stack"}, button("Saved responses", () => ctx.act(list)), body, sourceDownloads(ctx, chat, { director }));
}
