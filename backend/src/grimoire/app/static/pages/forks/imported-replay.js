// Imported working state is deliberately inspected from the Director's continuity page.
export function showImportedReplay(slot, ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const args = { campaign, audience: "director" };
  const body = el("div", { class: "g-stack" });
  const files = el("div", { class: "g-stack" });
  const panel = el("details", {}, el("summary", {}, "V1 replay history"), body, files);
  slot.replaceChildren(panel);
  let selected;
  let editionFile;
  let otherEditions = false;
  let originalFiles = null;
  let originalsError;
  let visit = 0;
  let originalVisit = 0;

  async function load(page = 1, waitingPage = 1) {
    const current = ++visit;
    try {
      const answer = await ctx.api("forks.imported_replay", { ...args, edition: selected, page, waiting_page: waitingPage });
      if (current === visit && !ctx.signal.aborted) draw(answer);
    } catch (error) {
      if (current === visit && !ctx.signal.aborted) {
        editionFile = null;
        body.replaceChildren(ui.errorBox(error));
        drawOriginals();
      }
    }
  }

  function draw(answer) {
    const editions = (answer.editions || []).map((refs, index) => {
      const button = ui.button("Open replay edition " + (index + 1),
        () => ctx.act(async () => { selected = refs.edition; await load(); }));
      button.setAttribute("aria-pressed", String(Boolean(answer.available && refs.edition === answer.selected)));
      return button;
    });
    editionFile = answer.available ? answer.file : null;
    otherEditions = editions.length > 1;
    drawOriginals();
    if (!answer.available) {
      body.replaceChildren(ui.empty(answer.conflicted ? "Resolve the competing current replay editions." : answer.unavailable
        ? "This replay edition could not be verified." : "There is no approved replay history for this campaign."), ...editions);
      return;
    }
    selected = answer.selected;
    const { summary, counts } = answer;
    const state = summary.pending === null ? "Unaccepted posts unverified" : summary.pending ? "Scene has unaccepted posts" : "No unaccepted posts";
    const count = value => value ?? "unverified";
    const provenance = {
      completed_original: "Original from a completed replay step",
      staged_original: "Staged original",
      held_original: "Held original",
      unplaced_original: "Original awaiting placement review",
      unverified: "Provenance unverified",
    };
    const steps = new Map();
    for (const row of answer.rows) {
      if (!steps.has(row.step)) steps.set(row.step, { header: null, messages: [] });
      const step = steps.get(row.step);
      if (row.message) step.messages.push(row);
      else step.header = row;
    }
    const lines = Array.from(steps, ([number, { header, messages }]) => {
      const heading = ["Step " + number, header ? header.kind : "Continued",
        Number.isInteger(header?.gen) ? "V1 generation group " + header.gen : null,
        provenance[(header || messages[0])?.provenance]].filter(Boolean).join(" · ");
      return el("details", {}, el("summary", {}, heading),
        header?.problem ? el("p", {}, "This step needs review. Its exact bytes are in the original file.") : null,
        ...messages.map(message));
    });

    function message(row) {
      const label = "Step " + row.step + ", message " + row.message;
      const original = row.original;
      if (!original) return el("p", {}, label + " needs review. Its exact bytes are in the original file.");
      return el("div", { class: "g-stack" }, el("h4", {}, label + " · "
        + (original.speaker || original.role) + (original.excluded ? " · hidden in V1" : "") + " · " + provenance[row.provenance]),
      row.problem === "conflicting_post_id" ? el("p", {}, "V1 assigned this post ID to different messages.") : null,
      row.metadata_in_original ? el("p", {}, "Download the original file to see the full message metadata.") : null,
      el("p", {}, original.content),
      el("dl", {}, ...Object.entries(original).filter(([key]) => key !== "content").flatMap(([key, value]) =>
        [el("dt", {}, key), el("dd", {}, typeof value === "string" ? value : JSON.stringify(value))])));
    }
    const binding = answer.binding;
    const originalScene = answer.scene_original;
    const waiting = answer.waiting;
    body.replaceChildren(...editions, el("p", {}, summary.scene || "Scene ID unavailable"),
      binding ? ui.link("Open assigned scene", "chat", [binding.chat], { history: "1" })
        : el("p", {}, "This replay has no approved scene assignment."),
      el("p", {}, "Completed steps " + count(summary.done) + " of " + summary.steps + " · Turns to replay " + count(summary.turns_left)),
      el("p", {}, "Cut " + count(summary.cut) + (binding ? " · Accepted through " : " · Recorded mark ")
        + count(counts.mark) + " · Staged messages " + count(counts.staged)
        + " · Next " + (summary.next || "unverified") + " · " + state),
      ...(answer.problems.length ? [ui.notice("Some replay fields could only be retained in the original file.")] : []),
      ...(answer.page_unavailable ? [ui.notice("This replay page could not be verified.", { kind: "bad" })] : []),
      ...lines,
      ui.actions(answer.page > 1 ? ui.button("Previous replay page", () => ctx.act(() => load(answer.page - 1, waiting?.page))) : null,
        answer.page < answer.pages ? ui.button("Next replay page", () => ctx.act(() => load(answer.page + 1, waiting?.page))) : null),
      ...(waiting?.rows || []).map(row => el("details", {}, el("summary", {},
        "Unaccepted scene post " + (row.ordinal + 1) + (row.speaker ? " · " + row.speaker : "")
          + (row.excluded ? " · hidden in V1" : "")),
      el("p", {}, row.text))),
      waiting?.pages > 1 ? ui.actions(waiting.page > 1 ? ui.button("Previous unaccepted posts",
        () => ctx.act(() => load(answer.page, waiting.page - 1))) : null,
      waiting.page < waiting.pages ? ui.button("Next unaccepted posts",
        () => ctx.act(() => load(answer.page, waiting.page + 1))) : null) : el("span", {}),
      originalScene ? ui.button("Download original scene", () => ctx.act(() => download(ctx,
        "history.original", { chat: originalScene.chat, audience: "director" }, originalScene))) : el("span", {}),
      el("p", { class: "g-muted" }, "Restoring held messages and running replay from V2 still need transfer support."));
  }

  function drawOriginals() {
    if (originalsError) {
      files.replaceChildren(ui.errorBox(originalsError));
      return;
    }
    if (!originalFiles) return;
    const selectedCopy = editionFile && originalFiles.find(file => file.path === editionFile.path && file.sha256 === editionFile.sha256);
    const missingEditionOriginal = editionFile && !selectedCopy;
    const numbered = originalFiles.length > 1;
    const buttons = originalFiles.map((file, index) => {
      let label = numbered ? "Download replay.json copy " + (index + 1) : "Download original replay.json";
      if (file === selectedCopy && (otherEditions || numbered)) label = "Download original for this replay edition";
      else if (missingEditionOriginal && !numbered) label = "Download another replay original";
      return ui.button(label, () => ctx.act(() => download(ctx, "forks.imported_replay_original",
        { ...args, path: file.path, sha256: file.sha256 }, file)));
    });
    files.replaceChildren(...(missingEditionOriginal ? [ui.notice("The original for this replay edition is unavailable.")] : []),
      ...buttons);
  }

  async function loadOriginals() {
    const current = ++originalVisit;
    const isCurrent = () => current === originalVisit && !ctx.signal.aborted;
    try {
      const original = await ctx.api("forks.imported_replay_original", args);
      if (!isCurrent()) return;
      originalFiles = original.files;
      originalsError = null;
    } catch (error) {
      if (!isCurrent()) return;
      originalsError = error;
    }
    drawOriginals();
  }

  panel.addEventListener("toggle", () => {
    if (!panel.open) return;
    load();
    loadOriginals();
  });
}

async function download(ctx, operation, args, original) {
  const parts = [];
  let total;
  for (let page = 1; total === undefined || page <= total; page++) {
    const chunk = await ctx.api(operation, { ...args, page });
    if (ctx.signal.aborted) return;
    if (chunk.sha256 !== original.sha256 || chunk.size !== original.size || chunk.page !== page
        || !Number.isInteger(chunk.pages) || chunk.pages < 1 || total !== undefined && chunk.pages !== total) {
      throw new Error("The original changed during download.");
    }
    total = chunk.pages;
    parts.push(Uint8Array.from(atob(chunk.data), value => value.charCodeAt(0)));
  }
  const file = new Blob(parts, { type: "application/octet-stream" });
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer())),
    value => value.toString(16).padStart(2, "0")).join("");
  if (file.size !== original.size || hash !== original.sha256) throw new Error("The original failed its checksum.");
  const url = URL.createObjectURL(file);
  ctx.ui.el("a", { href: url, download: original.path.split("/").at(-1) }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
