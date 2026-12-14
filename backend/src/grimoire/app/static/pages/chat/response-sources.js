// Downloads use only checked native owners and their immutable page descriptors.
export function sourceDownloads(ctx, chat, { director } = {}) {
  const {el, button, link} = ctx.ui;
  const original = director ? {chat, audience: "director"} : {chat};
  const box = el("div", {class: "g-stack"});
  const rows = el("div", {class: "g-stack"});
  function save(file, name) {
    const url = URL.createObjectURL(file);
    el("a", {href: url, download: name}).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  async function download(source) {
    const parts = [];
    let pages;
    for (let page = 1; pages === undefined || page <= pages; page++) {
      const chunk = await ctx.api("responses.original", {...original, ref:source.ref, page});
      if (ctx.signal.aborted) return;
      if (chunk.sha256 !== source.sha256 || chunk.size !== source.size || chunk.page !== page ||
          !Number.isInteger(chunk.pages) || chunk.pages < 1 || (pages !== undefined && chunk.pages !== pages)) {
        throw new Error("The original changed during download.");
      }
      pages = chunk.pages;
      parts.push(Uint8Array.from(atob(chunk.data), ch => ch.charCodeAt(0)));
    }
    const file = new Blob(parts, {type:"application/octet-stream"});
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
    if (file.size !== source.size || Array.from(digest, n => n.toString(16).padStart(2,"0")).join("") !== source.sha256) {
      throw new Error("The downloaded original failed its checksum.");
    }
    save(file, source.path.split("/").at(-1));
  }
  if (ctx.has("responses.sources") && ctx.has("responses.original")) box.append(button("Source files", () => ctx.act(async () => {
    const answer = await ctx.api("responses.sources", original);
    if (ctx.signal.aborted) return;
    if (answer.director_required) {
      rows.replaceChildren(link("Open Director source files", "chat", [chat], { history: "1", audience: "director" }));
      return;
    }
    rows.replaceChildren(...answer.files.map(source =>
      button(source.path + (source.parent_sha256 ? " (selected members)" : ""), () => ctx.act(() => download(source)))));
  })), rows);
  if (ctx.has("responses.export")) {
    for (const [format, name] of [["markdown","Markdown"], ["text","text"], ["json","JSON"]]) {
      box.append(button("Export " + name, () => ctx.act(async () => {
        const answer = await ctx.api("responses.export", {chat, format});
        if (!ctx.signal.aborted) save(new Blob([answer.content], {type: format === "json" ? "application/json" : "text/plain"}),
          "scene." + ({text:"txt",markdown:"md",json:"json"}[format]));
      })));
    }
  }
  return box;
}
