// The Import page's V1 library form (110) end to end in fakedom, against a real app server: scan a synthetic V1
// library, preview, approve, and see the run's report of what was not carried over after the write; then, from
// a fresh form, read the same report back from the receipt by the archive's name.
// Run by test_app_imports.py, which serves a synthetic library and passes GRIMOIRE_APP, GRIMOIRE_TOKEN,
// GRIMOIRE_V1 (the V1 library folder) and GRIMOIRE_ARCHIVE; "/static/..." imports map onto the package.
import assert from "node:assert/strict";
import { register } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

import { byText, install, until } from "./fakedom.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const STATIC = pathToFileURL(path.join(here, "..", "..", "src", "grimoire", "app", "static") + path.sep).href;
register("data:text/javascript," + encodeURIComponent(`
  export async function resolve(specifier, context, next) {
    if (specifier.startsWith("/static/")) return next(${JSON.stringify(STATIC)} + specifier.slice(8), context);
    return next(specifier, context);
  }`));

const base = process.env.GRIMOIRE_APP;
const archiveName = process.env.GRIMOIRE_ARCHIVE;

function type(input, text) {
  input.value = text;
  input.dispatchEvent({ type: "input" });
}

const labelled = (root, text) => {
  const label = byText(root, "label", text)[0];
  assert.ok(label, "a field labelled " + text);
  return root.querySelector('[id="' + label.getAttribute("for") + '"]');
};

test("a V1 import's report of what it left behind is shown after the write and read back later", { skip: !base }, async () => {
  const window = install(base);
  window.location.hash = "#token=" + encodeURIComponent(process.env.GRIMOIRE_TOKEN);
  await import("/static/shell/shell.js");
  const body = document.body;
  const main = await until(() => body.querySelector("main"), 15000, "the frame");
  await until(() => byText(main, "h2", "Your characters").length, 15000, "Home");
  window.location.hash = "#/import?tab=v1";
  await until(() => byText(main, "button", "Scan library").length, 15000, "the V1 form");

  // asking for a report without an archive name says so at the field, and asks nothing of the server
  byText(main, "button", "Show the last import report")[0].click();
  const archive = labelled(main, "Archive name");
  await until(() => archive.getAttribute("aria-invalid") === "true", 15000, "the missing name");
  assert.equal(document.activeElement, archive, "focus goes to the field that needs the name");

  // before any import, the archive's report says nothing was imported
  type(archive, archiveName);
  byText(main, "button", "Show the last import report")[0].click();
  await until(() => byText(main, "h2", "No import yet").length, 15000, "no import yet");
  assert.equal(archive.getAttribute("aria-invalid"), "false");

  type(labelled(main, "Grimoire 0.2.1 library folder"), process.env.GRIMOIRE_V1);
  byText(main, "button", "Scan library")[0].click();
  await until(() => byText(main, "button", "Preview import").length, 30000, "the scan");
  assert.equal(byText(main, "button", "Preview import")[0].disabled, true);
  const whole = byText(main, "label", "Whole library")[0].querySelector("input");
  whole.checked = true;
  whole.dispatchEvent({ type: "change" });
  byText(main, "button", "Preview import")[0].click();
  const review = await until(() => main.querySelector("section.import-review"), 30000, "the preview");
  assert.ok(byText(review, "summary", "Mapped authored records").length, "the preview lists native records");
  const unverifiedExpressions = process.env.GRIMOIRE_UNVERIFIED_EXPRESSIONS === "1";
  const unresolved = ["dangling_object"];
  if (unverifiedExpressions) unresolved.push("expression_layer_unavailable");
  const expectedGroups = [
    ["Unresolved (" + unresolved.length + ")", unresolved],
    ["Authored records with pending play behavior (2)", ["harbour-dawn.md", "the-salt-pact.md"]],
    ["Authored records with pending artwork (1)", ["harbour-dawn.md"]]
  ];
  if (unverifiedExpressions) {
    expectedGroups.push(["Not imported (1)", ["mara/assets/older/expressions/manifest.json"]]);
  }
  function checkReport(root, portrayalTitle) {
    const headings = root.querySelectorAll("summary");
    for (const [title, entries] of expectedGroups) {
      const group = headings.find(node => node.textContent === title);
      assert.ok(group, "the report includes " + title);
      const rows = group.parentNode.querySelectorAll("li");
      assert.equal(rows.length, entries.length);
      for (const entry of entries) assert.ok(rows.some(row => row.textContent.includes(entry)), entry);
    }
    if (!unverifiedExpressions) {
      assert.ok(!headings.some(node => node.textContent.startsWith("Not imported")), "no omitted files");
    }
    const guidance = headings.find(node => node.textContent === portrayalTitle);
    assert.ok(guidance, "the report includes " + portrayalTitle);
    const [anchor, extra] = guidance.parentNode.querySelectorAll("li");
    assert.ok(anchor?.textContent.includes("seraphine/voice_anchor.md · active · "), "the imported voice anchor is active");
    assert.equal(extra, undefined);
    assert.ok(byText(root, "summary", "Mapped authored records").length);
  }
  checkReport(review, "Portrayal guidance (1)");

  const firstPath = review.querySelector(".import-path").textContent;
  byText(review, "button", "Next files")[0].click();
  await until(() => review.querySelector(".import-path").textContent !== firstPath, 10000, "the next file page");
  byText(review, "button", "Previous files")[0].click();
  await until(() => review.querySelector(".import-path").textContent === firstPath, 10000, "the first file page");
  byText(main, "button", "Approve and write")[0].click();
  const dialog = await until(() => body.querySelector("dialog"), 15000, "the confirmation");
  const full = process.env.GRIMOIRE_DISK_FULL;
  if (full) {
    byText(dialog, "button", "Write ")[0].click();
    const outcome = full === "before" ? "Not written" : "Reopen the library";
    await until(() => byText(main, "strong.import-outcome", outcome).length, 30000, "publication outcome");
    assert.ok(body.textContent.includes("Free space on the library device"), "disk-full reason visible to reviewer");
    return;
  }
  // Let the real server apply the transaction, then drop the approval response in transport.
  const request = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const response = await request(url, options);
    if (url === "/api/imports.proposal_apply") {
      globalThis.fetch = request;
      assert.ok(response.ok);
      throw new Error("synthetic lost response");
    }
    return response;
  };
  byText(dialog, "button", "Write ")[0].click();
  await until(() => byText(main, "strong.import-outcome", "Written to your library").length, 30000, "the write");

  // after the write, the run's report stays on the page, with every warning the preview gave
  const report = await until(() => byText(main, "h2", "Import report: " + archiveName + ", run 1")[0], 15000, "the report");
  const card = report.parentNode;
  checkReport(card, "Portrayal guidance files (1)");
  assert.ok(!main.textContent.includes("[object"), "no value is shown as an object's name");

  // later, from a fresh form, the same report is read back from the receipt
  byText(main, "button", "Import another")[0].click();
  await until(() => byText(main, "button", "Scan library").length && !byText(main, "h2", "Import report:").length,
    15000, "a fresh form");
  await until(() => byText(main, "strong", "Last completed V1 import").length, 15000, "durable import status");
  type(labelled(main, "Archive name"), archiveName);
  byText(main, "button", "Show the last import report")[0].click();
  const again = await until(() => byText(main, "h2", "Import report: " + archiveName + ", run 1")[0], 15000, "the kept report");
  const kept = again.parentNode;
  checkReport(kept, "Portrayal guidance files (1)");

  byText(main, "button", "Open saved inventory")[0].click();
  await until(() => byText(main, "label", "Whole library").length, 15000, "saved inventory");
  const repeat = byText(main, "label", "Whole library")[0].querySelector("input");
  repeat.checked = true;
  repeat.dispatchEvent({ type: "change" });
  byText(main, "button", "Preview import")[0].click();
  await until(() => main.textContent.includes("No changes to write"), 30000, "zero-write result");
  assert.equal(main.querySelector(".import-diff").textContent, "", "no file contents are claimed for omitted records");
  assert.ok(byText(main, "summary", "Unresolved").length, "the zero-write review still shows omissions");
});
