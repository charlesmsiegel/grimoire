// Immutable, reviewed V1 editions. Scene and cast labels have no current authority.
import { auditEntry, auditFilters } from "./audit-history.js";
import { weatherControls, weatherEntry } from "./weather-history.js";

export function storyLedgers(ctx, campaign) {
  const { ui } = ctx;
  const { el } = ui;
  const body = el("div", { class: "g-stack" });
  const args = { campaign, audience: "director" };
  const button = (label, action) => ui.button(label, () => ctx.act(action));
  const field = (name, text) => text ? el("div", {}, el("strong", {}, name + " "), text) : null;
  let revision = 0;

  function entry(row, kind) {
    if (kind === "attempts") return el("li", { class: "g-card" }, el("strong", {}, row.id),
      row.when ? field("Recorded", row.when) : el("p", {}, "Timestamp unavailable"));
    if (kind === "commits") {
      const label = { completed: "Completed save", unfinished: "Unfinished save",
        unverified: "Unverified record", epoch: "Scene epoch" };
      return el("li", { class: "g-card g-stack" }, el("strong", {}, label[row.status]), el("span", {}, row.id),
        field("Scene", row.scene), field("Recorded", row.when), field("Epoch", row.epoch),
        row.detail ? el("details", {}, el("summary", {}, "Saved progress and result"), el("pre", {}, row.detail)) : null);
    }
    if (kind === "continuity_candidates") return el("li", { class: "g-card g-stack" },
      el("strong", {}, row.kind.replaceAll("_", " ")), el("span", {}, row.id),
      field("References", row.refs.join(" · ")), field("Historical status", row.status),
      row.model_only ? el("span", {}, "Model-only nomination") : null,
      row.settled ? el("span", {}, "Model declined") : null, row.reason ? el("p", {}, row.reason) : null,
      el("details", {}, el("summary", {}, "Evidence and proposal"), el("pre", {}, row.detail)));
    if (kind === "rolls" || kind === "proposals") {
      const roll = kind === "rolls";
      const replay = { match: "Replay matched", mismatch: "Replay differs", unavailable: "Replay unavailable" };
      return el("li", { class: "g-card g-stack" },
        el("strong", {}, row.id || "Missing ID"), field("Position", String(row.position)),
        el("strong", {}, roll ? replay[row.status] : row.status),
        row.label ? el("p", {}, row.label) : null, field("Scene", row.scene),
        field("Recorded", row.when), field("Proposal", row.proposal), field("Tier", row.tier),
        field("Notation", row.notation), field("Seed", row.seed),
        field("Origin post", row.post), field("Narration intent", row.intent),
        row.payload ? field("Proposed check", el("pre", {}, row.payload)) : null,
        row.resolution ? field("Resolution", el("pre", {}, row.resolution)) : null,
        el("details", { open: row.status === "mismatch" }, el("summary", {}, "Recorded entry"),
          el("pre", {}, row.record)),
        row.recomputed ? field("Recomputed result", el("pre", {}, row.recomputed)) : null);
    }
    if (kind === "weather" || kind === "climate") return weatherEntry(el, field, row, kind);
    if (auditFilters[kind]) return auditEntry(el, field, row, kind);
    if (["played", "notices", "sync_pins", "pins"].includes(kind)) {
      return el("li", { class: "g-card g-stack" }, el("strong", {}, row.id),
        field("Recorded status", row.status), field("Fixed day", row.day), field("Occurrence", row.subject),
        field("Acknowledged", row.noticed_at), field("Scene", row.scene || row.sid),
        field("Reference", row.ref), field("Scope", row.scope), field("Created", row.created),
        field("Post count at creation", row.created_posts?.toString()),
        kind === "pins" ? field("Post window", row.ttl_posts ? String(row.ttl_posts) : "Unlimited") : null,
        field("V1 preview", row.effect), field("Posts remaining", row.remaining == null ? "" : String(Math.max(0, row.remaining))));
    }
    if (kind === "continuity") {
      return el("li", { class: "g-card g-stack" }, el("strong", {}, row.id),
        field("Section", row.status), field("Recorded target", row.to), field("Final recorded target", row.resolved),
        field("Check original", row.warning), field("From", row.a), field("Relation", row.relation), field("To", row.b),
        field("Scene", row.scene), field("Kind", row.kind), field("References", row.refs?.join(", ")),
        field("Decision", row.decision), field("Source", row.source), field("Created", row.created), field("Note", row.note));
    }
    const detail = kind === "plot" ? [
      field("Last scene", row.last_scene),
      el("ol", {}, row.beats.map(beat => el("li", {}, field("Scene", beat.scene), el("p", {}, beat.text)))),
    ] : [
      el("p", {}, row.premise), field("Focus", row.focus), field("Cast", row.cast.join(", ")),
      field("Location", row.location), field("Date", row.date), field("Without a player character", row.pcless ? "Yes" : "No"),
      field("Source", row.source), field("Created", row.created), field("Used in", row.used_scene),
      ...row.drivers.map(driver => field("Driver", driver.ref + " · " + driver.action)),
      row.time_anchor ? field("Time anchor", [row.time_anchor.ref, row.time_anchor.relation, row.time_anchor.native].join(" · ")) : null,
    ];
    return el("li", { class: "g-card g-stack" }, el("strong", {}, row.title || row.id),
      el("span", { class: "g-muted" }, row.status + " · " + row.id), ...detail);
  }

  async function load(kind, edition = null, status = "all", query = "", offset = 0, preview = {}) {
    const version = ++revision;
    const current = () => version === revision && panel.isConnected;
    body.replaceChildren(el("p", { role: "status" }, "Opening planning history…"));
    let result;
    try {
      result = await ctx.api("chronicle.imported_story", { ...args, kind, edition, status, query, offset, ...preview });
    } catch (error) {
      if (current()) body.replaceChildren(el("p", { role: "alert" }, "This planning edition could not be verified."));
      return;
    }
    if (!current()) return;
    const name = kind === "ideas" ? "scene_ideas.json" : kind + ".json";
    if (!result.editions.length) {
      body.replaceChildren(el("p", {}, "No reviewed editions of " + name + "."));
      return;
    }
    const versions = result.editions.map(file => button(file.path + " · " + file.sha256.slice(0, 12),
      () => load(kind, file.edition)));
    body.replaceChildren(el("p", {}, "Historical editions of " + name + ". Choose a version to inspect it."), ...versions);
    if (!result.selected) return;
    const selected = result.selected;
    const source = result.editions.find(file => file.edition === selected);
    const portable = !!source.portable_sha256;
    body.append(el("p", {}, "Viewing " + source.sha256.slice(0, 12)),
      button(portable ? "Download portable history" : "Download " + name, async () => {
        const op = portable ? "chronicle.imported_story_portable" : "chronicle.imported_story_original";
        const data = await ctx.api(op, { ...args, kind, edition: selected });
        if (current()) el("a", { download: portable ? kind + ".portable.json" : name,
          href: "data:application/octet-stream;base64," + data.original }).click();
      }));
    if (portable) body.append(el("p", {}, "This copy contains portable evidence only. The original stays in V1."));
    if (result.unreadable) {
      body.append(el("p", { role: "alert" }, "Only the original is available. The document could not be read."));
      return;
    }
    if (kind === "continuity") body.append(el("p", {}, "These recorded decisions have no effect on live records. Their targets may no longer exist."));
    if (kind === "continuity_candidates") body.append(el("p", {}, "Archived suggestions may be stale. Current eligibility has not been checked."));
    if (kind === "commits") body.append(el("p", {}, "Historical saves only. An unfinished step may already have taken effect. Nothing will be retried."));
    if (kind === "attempts") {
      const identity = ui.field("Scene identity");
      const attempt = ui.field("Attempt ID");
      const message = el("p", { role: "status" });
      const clear = () => { message.textContent = ""; };
      identity.input.addEventListener("input", clear);
      attempt.input.addEventListener("input", clear);
      body.append(el("p", {}, "Check both original identifiers across this edition. Missing markers cannot establish a failed delivery or rollback."),
        identity.node, attempt.node, button("Check retained send", async () => {
          clear();
          const params = { ...args, kind, edition: selected, identity: identity.value, attempt: attempt.value };
          const page = await ctx.api("chronicle.imported_story", params);
          if (current() && identity.value === params.identity && attempt.value === params.attempt) {
            message.textContent = page.recorded ? "Recorded at export" : "Unknown at export";
          }
        }), message);
    }
    if (kind === "rolls") body.append(el("p", {}, "Newest first. Replay checks the saved seed and notation against the recorded result. It leaves the campaign unchanged."));
    if (kind === "proposals") body.append(el("p", {}, "Historical decisions only. Scene and roll IDs refer to V1. Opening a pending proposal leaves it inactive."));
    if (auditFilters[kind]) body.append(el("p", {}, "These values belong to the reviewed edition. Current records, sheet defaults and undo eligibility are unverified."));
    if (result.issues.length) body.append(el("p", { role: "alert" },
      (["plot", "ideas"].includes(kind) ? "Check the original for incomplete records at positions " : "Check the original for ") +
      result.issues.join(", ")));
    const filters = { plot: ["all", "open", "closed"], ideas: ["all", "active", "used", "dismissed"],
      continuity: ["all", "aliases", "links", "suppressions"], played: ["all", "played", "completed", "skipped"],
      notices: ["all", "event", "holiday", "unknown"], sync_pins: ["all", "held", "released"],
      pins: ["all", "pin", "exclude"], weather: ["all", "manual", "extractor", "other"],
      climate: ["all", "configured", "unset"], rolls: ["all", "match", "mismatch", "unavailable"],
      proposals: ["all", "pending", "resolving", "resolved", "declined", "narrated", "superseded", "unavailable"],
      commits: ["all", "completed", "unfinished", "epoch", "unverified"], attempts: ["all", "recorded", "unverified"],
      continuity_candidates: ["all", "dismissed", "settled", "recorded"],
      ...auditFilters }[kind];
    const chooser = el("select", { "aria-label": "Planning status" },
      filters.map(value => el("option", { value }, value === "open" ? "Open and advanced" : value)));
    chooser.value = status;
    const search = ui.field("Search planning history", { value: query });
    if (kind === "sync_pins") body.append(el("p", {}, "These holds paused world updates to the campaign. Device sync is unaffected."));
    const weather = kind === "weather" ? weatherControls(ui, body, preview, result) : null;
    let scene, count;
    if (kind === "pins") {
      scene = ui.field("V1 scene ID", { value: preview.scene });
      count = ui.field("Transcript post count", { value: preview.posts });
      body.append(el("p", {}, "Enter both fields to preview V1 context rules before filtering. Leave both blank to browse stored rules. Live prompts are unchanged."),
        scene.node, count.node);
    }
    function filter() {
      const params = weather ? weather() : {};
      if (!params) return;
      if (scene && (scene.value || count.value)) {
        if (!scene.value.trim() || scene.value.length > 500 || !/^\d+$/.test(count.value) || !Number.isSafeInteger(Number(count.value))) {
          count.setError("Enter a scene ID of up to 500 characters and a whole post count of zero or more.");
          return;
        }
        params.scene = scene.value;
        params.posts = Number(count.value);
      }
      return load(kind, selected, chooser.value, search.value, 0, params);
    }
    body.append(chooser, search.node, button("Filter history", filter),
      el("p", { role: "status" }, result.total + " matching records"),
      el("ul", { class: "g-stack" }, result.rows.map(row => entry(row, kind))));
    if (offset) body.append(button("Previous records", () => load(kind, selected, status, query, offset - 20, preview)));
    if (offset + 20 < result.total) body.append(button("Next records", () => load(kind, selected, status, query, offset + 20, preview)));
  }

  const panel = el("details", { class: "g-card g-stack" }, el("summary", {}, "Imported V1 planning and campaign history"),
    el("p", {}, "These records use original V1 names. Importing this history leaves live campaign settings unchanged."),
    el("div", { class: "g-row" }, button("Plot threads", () => load("plot")), button("Scene ideas", () => load("ideas")),
      button("Continuity decisions", () => load("continuity")), button("Greeting progress", () => load("played")),
      button("Acknowledged notices", () => load("notices")), button("Context rules", () => load("pins")),
      button("World update holds", () => load("sync_pins"))),
    el("div", { class: "g-row" }, button("Record changes", () => load("changes")),
      button("Field citations", () => load("provenance")), button("Scene-start sheets", () => load("sheet_baselines")),
      button("Campaign climate", () => load("climate")), button("Weather overrides", () => load("weather")),
      button("Roll history", () => load("rolls")), button("Roll proposals", () => load("proposals"))),
    el("div", { class: "g-row" }, button("Continuity suggestions", () => load("continuity_candidates")),
      button("Chronicle saves", () => load("commits")), button("Retained sends", () => load("attempts"))), body);
  panel.addEventListener("toggle", () => {
    if (panel.open && !revision) ctx.act(() => load("plot"));
  });
  return panel;
}
