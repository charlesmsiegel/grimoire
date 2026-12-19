// Browse the last full scan offline. Each preview and refresh explicitly names its inventory generation.
import { trackerPanel } from "../tracker-fields.js";
import { referenceFiles } from "./reference-files.js";
import { sourcePathLabel } from "../../shell/ui.js";

export function sourceDiagnostic(row) {
  return sourcePathLabel(typeof row === "object" ? JSON.stringify(row) : row);
}

export function transferNotice(el, rows, report) {
  const t = report.transfer;
  const counts = t?.preservation;
  const audit = counts ? el("div", {},
    el("strong", {}, "Source preservation"),
    el("p", {}, "Import plan covers " + counts.original + " originals and " + counts.projected +
      " portable versions. " + counts.excluded + " excluded. " + counts.unverified +
      " unverified. Open File coverage after import to check saved files."),
    rows("Files without preservation evidence", t.unverified_files, sourceDiagnostic)) : null;
  if (!t?.partial) return audit;
  return el("section", { class: "g-notice", role: "status" },
    audit,
    el("strong", {}, "Partial transfer"),
    el("p", {}, "Some information or actions still need review. Keep the V1 library until you have verified the transfer."),
    t.omissions ? el("p", {}, "Omissions or unresolved items in this review: " + t.omissions) : null,
    t.pending_files ? el("p", {}, "Files with pending actions across this archive, including earlier selections: " +
      t.pending_files + ". Open File coverage for details.") : null,
    rows("Preserved local changes or conflicts", t.exceptions, sourceDiagnostic),
    rows("Pending uses of source files", t.pending_sources, sourceDiagnostic),
    rows("Findings requiring review", t.findings, sourceDiagnostic),
    rows("Flags requiring review", t.flags, sourceDiagnostic));
}

export function pendingPlay(row) {
  const details = [row.audience === "owner" ? "owner-only text" : null,
    row.activation === "pending" ? "activation rules" : null, ...(row.gates || [])].filter(Boolean);
  return row.legacy_id + (details.length ? " (" + details.join(", ") + ")" : "");
}

export function portrayalFile(row) {
  return [row.legacy_id, row.applicability || row.status, row.reason || "Applicability was not recorded", row.ref].join(" · ");
}

export function knowledgeFile(row) {
  return [row.path, row.state.replaceAll("_", " "), ...(row.alternates || []),
    ...Object.entries(row.entries).map(([id, reason]) => id + " (" + reason.replaceAll("_", " ") + ")")].join(" · ");
}

export function catalogForm({ ctx, ui, el, check, show, review, facts, rows, present, step, out, receiptReport, lastImport, providerImport }) {
  const archive = ui.field("Archive name", { placeholder: "my-v1-library" });
  const source = ui.field("Grimoire 0.2.1 library folder", { placeholder: "/path/to/frozen-v1-copy",
    hint: "Choose a frozen copy for a new scan or refresh." });
  let sequence = 0;
  let current = null;
  const button = (label, action) => ui.button(label, () => ctx.act(action));
  const scan = button("Scan library", refresh);
  const invalidate = () => { sequence++; current = null; scan.textContent = "Scan library"; show(); };
  archive.input.addEventListener("input", invalidate);
  source.input.addEventListener("input", invalidate);
  function archiveName() {
    const value = archive.value.trim();
    archive.setError(value ? "" : "Enter the archive name.");
    if (!value) archive.input.focus();
    return value;
  }
  function fileEvidence(args) {
    const entries = el("ul", {});
    const progress = el("p", { role: "status" });
    let offset = 0;
    const next = button("Load file coverage", async () => {
      if (offset === null) return;
      const page = await ctx.api("imports.v1_file_coverage", { ...args, offset });
      for (const row of page.rows) {
        entries.append(el("li", {}, el("strong", {}, sourcePathLabel(row.path)),
          row.preservation ? el("p", {}, "Source preservation · " + row.preservation) : null,
          el("p", { class: "g-muted" }, row.sha256 || "Digest unavailable"),
          el("ul", {}, row.uses.map(use => el("li", {},
            use.operation.replaceAll("_", " ") + " (" + use.status +
            (use.reason ? ", " + use.reason.replaceAll("_", " ") : "") +
            (use.withheld_fields?.includes("secrets") ? ", Secrets remain in the Director's library view" : "") + ")")))));
      }
      offset = page.next_offset;
      progress.textContent = page.total ? entries.children.length + " of " + page.total + " files"
        : "No file coverage recorded for this import.";
      next.textContent = "Load more file coverage";
      next.hidden = offset === null;
    });
    return el("details", {}, el("summary", {}, "File coverage"), progress, entries, next);
  }
  function reportView(receipt) {
    const report = receiptReport(receipt);
    if (report && ctx.has?.("imports.v1_reference_files")) report.append(referenceFiles(ctx, receipt));
    if (report) report.append(fileEvidence({ archive_id: receipt.archive_id, run: receipt.runs }));
    if (report && ctx.has?.("tracker.scopes")) report.append(trackerPanel(ctx, "library", receipt.archive_id));
    return report;
  }
  function providerPanel(found) {
    const policy = check("Include saved keys on this device");
    policy.input.checked = true;
    const detail = el("div", { class: "g-stack", "aria-live": "polite" });
    let revision = 0;
    function clear() { revision++; detail.replaceChildren(); }
    policy.input.addEventListener("change", clear);
    async function preview() {
      clear();
      const version = revision;
      const valid = () => version === revision && current === found;
      const proposal = await ctx.api("imports.v1_providers_preview", { archive_id: found.archive_id,
        generation: found.generation, include_keys: policy.input.checked });
      if (!valid()) return;
      const connections = proposal.connections.map(profile => el("li", {}, el("strong", {}, profile.name),
        profile.primary ? " · V1 primary" : null, facts([["Endpoint", profile.base_url],
          ["Models", profile.models.join(", ") || "Choose a model when activating"],
          ["Post pictures", profile.picture_wire === "text_only" ? "Text descriptions only" : (profile.vision || "auto")], ["V1 key", profile.has_key ? "Saved" : "None"]])));
      const approve = button("Import reviewed connections", async () => {
        if (!valid()) return;
        clear();
        const applying = revision;
        policy.input.disabled = true;
        try {
          const done = await ctx.api("imports.v1_providers_apply", { review_id: proposal.review_id });
          if (revision === applying && current === found) detail.replaceChildren(
            el("p", {}, "Connections added: " + done.added + " · Already saved: " + done.existing + " · Keys saved: " + done.keys_saved),
            ui.link("Choose a provider and model", "providers"));
        } finally { policy.input.disabled = false; }
      });
      detail.replaceChildren(...present(el("p", {}, proposal.include_keys
        ? "Key destination: Device credential store on this device."
        : "Connections only. Saved keys stay in the V1 archive."),
        connections.length ? el("ul", {}, connections) : el("p", {}, "No compatible connections found."),
        proposal.skipped.length ? el("div", {}, el("strong", {}, "Skipped connections"),
          el("ul", {}, proposal.skipped.map(row => el("li", {}, row.name + " · " + row.reason)))) : null,
        connections.length ? approve : null));
    }
    return step("Provider connections",
      el("p", {}, "Import connections from " + found.archive_id + " for use on this device. Choose the active connection later in Models and costs."),
      policy.node, button("Review provider connections", preview), detail);
  }
  function inventory(found) {
    current = found;
    scan.textContent = "Refresh full inventory";
    source.input.value = found.source;
    const choices = { worlds: [], campaigns: [], standalone: [], packs: [] };
    const replayBindings = new Map();
    const whole = check("Whole library");
    const parent = check("Include the whole parent world");
    const full = check("Verify the entire source for this selection");
    const preview = button("Preview import", previewIt);
    function syncChoices() {
      sequence++;
      const active = choices.campaigns.some(c => c.box.checked);
      for (const choice of Object.values(choices).flat()) choice.box.disabled = whole.input.checked;
      parent.input.disabled = !active || whole.input.checked;
      preview.disabled = found.status !== "ready_for_review" || !(whole.input.checked || Object.values(choices).flat().some(c => c.box.checked));
    }
    const picks = family => found[family].map(row => {
      const parentName = family === "campaigns" ? " · " + (row.world || "Missing parent") + " (" + row.world_status + ")" : "";
      const label = (row.name || row.id) + " (" + row.id + ")" + parentName;
      const box = check(label);
      const override = ui.field("Destination ID for " + row.id, { placeholder: "Use the existing or suggested ID" });
      choices[family].push({ id: row.id, parent: row.world, box: box.input, override });
      box.input.addEventListener("change", syncChoices);
      override.input.addEventListener("input", syncChoices);
      const status = row.last_import ? row.last_import.status.replaceAll("_", " ") + ", run " + row.last_import.run
        : row.previous_mapping ? "Previously mapped to " + row.previous_mapping : "No recorded scope review";
      return el("div", {}, box.node, el("small", {}, row.actors + " actors" + (family === "campaigns" ? ", " + row.scenes + " scenes" : "") + " · " + status),
        el("details", {}, el("summary", {}, "Destination ID"), override.node));
    });
    const standalone = (found.standalone || []).map(row => {
      const box = check(row.id);
      choices.standalone.push({ id: row.id, box: box.input });
      box.input.addEventListener("change", syncChoices);
      return box.node;
    });
    const packChoices = (found.packs || []).map(pack => {
      const box = check(pack.name + " (" + pack.id + ")");
      box.input.addEventListener("change", syncChoices);
      choices.packs.push({ id: pack.id, box: box.input });
      return el("div", {}, box.node, el("small", {}, pack.members + " files"));
    });
    async function previewIt() {
      const version = ++sequence;
      const selection = { whole_library: whole.input.checked, parent_policy: parent.input.checked && !parent.input.disabled ? "whole" : "required",
        worlds: [], campaigns: [], overrides: { worlds: {}, campaigns: {} } };
      if (selection.whole_library) selection.preserve_sources = true;
      else selection.standalone = choices.standalone.filter(c => c.box.checked).map(c => c.id);
      if (!selection.whole_library && choices.packs.some(item => item.box.checked)) {
        selection.packs = choices.packs.filter(item => item.box.checked).map(item => item.id);
      }
      const parents = new Set(choices.campaigns.filter(c => c.box.checked).map(c => c.parent));
      for (const family of ["worlds", "campaigns"]) {
        for (const choice of choices[family]) {
          if (!selection.whole_library && choice.box.checked) selection[family].push(choice.id);
          const included = selection.whole_library || choice.box.checked || (family === "worlds" && parents.has(choice.id));
          const override = choice.override.value.trim();
          if (included && override) selection.overrides[family][choice.id] = override;
        }
      }
      const selectedBindings = [...replayBindings.values()].filter(row =>
        selection.whole_library || selection.campaigns.includes(row.campaign));
      if (selectedBindings.length) selection.replay_bindings = selectedBindings;
      const proposal = await ctx.api("imports.v1_catalog_preview", { archive_id: found.archive_id, generation: found.generation,
        selection, verification: full.input.checked ? "full" : "scoped" });
      if (version !== sequence) return;
      const r = proposal.report;
      const dependencies = Object.entries(r.reviewed_scope.dependencies).map(([campaign, paths]) =>
        el("details", {}, el("summary", {}, "Parent dependencies for " + campaign + " (" + paths.length + ")"),
          el("ul", {}, paths.map(path => el("li", {}, path)))));
      const replay = r.replay_candidates?.rows?.length ? el("details", { open: true },
        el("summary", {}, "Review replay scene assignments"),
        el("p", {}, "Choose the exact scene to associate with this V1 replay. Unassigned replay history stays private."),
        el("ul", {}, r.replay_candidates.rows.map(row => el("li", {},
          button("Use " + row.scene_path + " for this replay", async () => {
            replayBindings.set(row.campaign, row);
            await previewIt();
          }))))) : null;
      const assigned = selectedBindings.length ? el("ul", {}, selectedBindings.map(row =>
        el("li", {}, row.scene_path + " is assigned in this preview."))) : null;
      show(review(proposal, {
        title: "V1 library " + found.archive_id,
        summary: facts([["Archive", found.archive_id], ["Outcomes", r.outcome_counts], ["Model calls", r.provider_calls]]),
        notes: present(transferNotice(el, rows, r), replay, assigned, ...dependencies,
          rows("Portrayal guidance", r.mapping?.portrayal_sidecars, portrayalFile),
          rows("Imported visibility files", r.knowledge_sources, knowledgeFile),
          r.file_coverage_total && (proposal.proposal || r.coverage_run)
            ? fileEvidence({ archive_id: found.archive_id, ...(proposal.proposal
              ? { proposal: proposal.proposal } : { run: r.coverage_run }) }) : null,
          rows("Mapped authored records", r.authored_records, row => row.legacy_id + " → " + row.ref),
          rows("Authored records with pending play behavior", r.authored_play_pending, pendingPlay),
          rows("Authored records with pending artwork", r.authored_art_pending, row => row.legacy_id),
          rows("Unresolved", r.unresolved, sourceDiagnostic), rows("Not imported", r.not_imported, sourceDiagnostic),
          rows("Skipped", r.skipped, sourceDiagnostic), rows("Unresolved in the V1 manifest", r.manifest_unresolved, sourceDiagnostic),
          rows("Flagged", r.flags, sourceDiagnostic), rows("Not carried over", r.losses, sourceDiagnostic), rows("Findings for this selection", r.findings, sourceDiagnostic)),
      }, async () => {
        const receipt = await ctx.api("imports.v1_receipts", { archive_id: found.archive_id });
        const report = reportView(receipt);
        if (version === sequence && report) out.append(report);
      }));
    }
    whole.input.addEventListener("change", syncChoices);
    parent.input.addEventListener("change", syncChoices);
    full.input.addEventListener("change", syncChoices);
    show(providerImport ? providerPanel(found) : null,
      step("Saved V1 inventory", facts([["Archive", found.archive_id], ["Scanned", found.scanned_at], ["Status", found.status]]),
      whole.node, el("p", {}, "Whole library includes standalone characters, PCs and their versions. " +
        "Source editions, private prompt history, portable preferences and inactive calendar source also sync to paired devices. " +
        "Review private text and source for sensitive information before approval."),
      el("h3", {}, "Worlds"), ...picks("worlds"), el("h3", {}, "Campaigns"), ...picks("campaigns"),
      ...(standalone.length ? [el("h3", {}, "Standalone characters and PCs"), ...standalone] : []),
      ...present(packChoices.length ? el("h3", {}, "Rules packs") : null, ...packChoices),
      parent.node, full.node, preview, rows("Full scan findings", found.findings, sourceDiagnostic), rows("Full scan unresolved", found.unresolved, sourceDiagnostic),
      rows("Full scan losses", found.losses, sourceDiagnostic)));
    syncChoices();
  }
  async function open() {
    const id = archiveName();
    if (!id) return;
    const version = ++sequence;
    const found = await ctx.api("imports.v1_catalog_open", { archive_id: id });
    if (version === sequence) inventory(found);
  }
  async function refresh() {
    const id = archiveName();
    if (!id) return;
    const folder = source.value.trim();
    source.setError(folder ? "" : "Choose the frozen V1 folder to scan.");
    if (!folder) { source.input.focus(); return; }
    const version = ++sequence;
    const args = { archive_id: id, source: folder };
    if (current && current.archive_id === id) args.expected_generation = current.generation;
    const found = await ctx.api("imports.v1_catalog_refresh", args);
    if (version !== sequence) return;
    if (found.status === "reconciliation_required") {
      const previous = found.reconciliation;
      show(step("Reconcile existing import history", facts([["Previous run", previous.run], ["Previous fingerprint", previous.previous],
        ["New fingerprint", previous.scanned]]), el("p", {}, "Confirm only if this source belongs to the same archive. Previous mappings, local edits and deletions will be kept."),
        button("Confirm archive history", async () => {
          const accepted = await ctx.api("imports.v1_catalog_reconcile", { ...args, confirmation: previous.confirmation });
          if (version === sequence) inventory(accepted);
        })));
      return;
    }
    inventory(found);
  }
  async function report() {
    const id = archiveName();
    if (!id) return;
    const version = ++sequence;
    const receipt = await ctx.api("imports.v1_receipts", { archive_id: id });
    if (version === sequence) show(reportView(receipt) ||
      step("No import yet", el("p", {}, "No completed import for " + id + ".")));
  }
  return [ui.card({ tag: "section", label: "V1 library" }, lastImport, archive.node, button("Open saved inventory", open),
    source.node, scan, button("Show the last import report", report))];
}
