export function scopeEditor(ctx, target, label) {
  const {el, field, button} = ctx.ui;
  const content = el("div", {class:"g-stack"});
  async function open() {
    const row = await ctx.api("instructions.scope_read", target);
    if (ctx.signal.aborted) return;
    const input = field(label, {multiline:true, value:row.value});
    content.replaceChildren(input.node, button("Save " + label, () => ctx.act(async () => {
      await ctx.api("instructions.scope_save", {...target, value:input.value, expected:row.expected});
      await open();
    })));
  }
  return el("section", {}, button(label, () => ctx.act(open)), content);
}
