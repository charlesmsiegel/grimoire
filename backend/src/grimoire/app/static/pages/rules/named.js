import { newRequestId } from "./logic.js";

export function namedChecks(root, ctx, state) {
  const { ui } = ctx;
  const parts = [];
  if (state.campaign_mechanics) {
    const binding = state.campaign_mechanics;
    parts.push(ui.el("h2", { class: "g-heading" }, "Campaign mechanics"),
      ui.el("p", {}, binding.pack ? "Bound module " + binding.pack :
        binding.setting === "none" ? "Mechanics are off for this campaign." : "No active campaign module."));
  }
  const results = state.named_rolls || [];
  if (results.length) {
    parts.push(ui.el("h2", { class: "g-heading" }, "Imported check results"), ui.el("ul", {}, results.map(roll =>
      ui.el("li", {}, roll.check + " ? " + roll.notation + " ? " + (roll.outcome || "No outcome") +
        " (" + (roll.result.total ?? roll.result.successes) + ")"))));
  }
  if (state.audience === "director") for (const issue of state.rules_problems || []) parts.push(ui.notice(issue));
  const actors = state.named_checks || [];
  if (!actors.length) {
    root.replaceChildren(...parts);
    return;
  }
  const form = ui.el("div", { class: "g-stack" });
  const picker = ui.choice("Character for imported check", actors.map(actor => ({ value: actor.actor, label: actor.name })),
    { value: actors[0].actor, onchange: id => select(actors.find(actor => actor.actor === id)) });
  parts.push(ui.el("h2", { class: "g-heading" }, "Roll an imported check"), picker.node, form);
  root.replaceChildren(...parts);
  select(actors[0]);

  function select(actor) {
    const check = ui.choice("Imported check", actor.checks.map(([value, label]) => ({ value, label })));
    const modifier = ui.field("Check modifier", { type: "number", value: "0" });
    const difficulty = ui.field("Override check difficulty", { type: "number" });
    const action = actor.yours ? ui.field("Your character's action", { multiline: true }) : null;
    const review = ui.el("div", { class: "g-stack", "aria-live": "polite" });
    const onReview = async () => {
      const args = { campaign: state.campaign, chat: state.chat, actor: actor.actor, sheet: actor.sheet,
        check: check.value, audience: state.audience, modifier: Number(modifier.value), request_id: newRequestId() };
      if (difficulty.value.trim()) args.difficulty = Number(difficulty.value);
      if (action) args.text = action.value;
      const { plan } = await ctx.api("rules.roll_plan", args);
      const label = actor.checks.find(([key]) => key === check.value)[1];
      const button = ui.button("Roll " + label, () => ctx.act(async () => {
        await ctx.api("rules.roll", { ...args, review: plan.review });
        const next = await ctx.api("rules.rolls", { campaign: state.campaign, chat: state.chat, audience: state.audience });
        namedChecks(root, ctx, next);
      }), { kind: "primary" });
      review.replaceChildren(ui.el("code", {}, plan.notation), button);
    };
    form.replaceChildren(...[check.node, modifier.node, difficulty.node, action?.node,
      ui.button("Review imported check", () => ctx.act(onReview)), review].filter(Boolean));
    form.oninput = () => review.replaceChildren();
    form.onchange = () => review.replaceChildren();
  }
}
