import assert from "node:assert/strict";
import { test } from "node:test";
import { install, until } from "./fakedom.mjs";
import * as ui from "../../src/grimoire/app/static/shell/ui.js";
import { mount } from "../../src/grimoire/app/static/pages/import/page.js";

test("changing key consent discards a late review and approval posts only the current review ID", async () => {
  install("http://127.0.0.1:9");
  const root = document.createElement("main");
  const button = label => root.querySelectorAll("button").find(node => node.textContent === label);
  const posts = [];
  let pending;
  const preview = key => ({ review_id: key ? "with-key" : "metadata", include_keys: key, skipped: [],
    connections: [{ name: "<b>Fixture</b>", kind: "openrouter", base_url: "https://fixture.invalid/v1",
      models: ["story"], primary: true, has_key: true }] });
  const ctx = { ui, styles() {}, layout() {}, setTitle() {}, href: () => "#/import", has: () => true,
    query: new URLSearchParams("tab=v1"), draft: () => ({ get() {} }), act: work => work(),
    async api(op, args) {
      posts.push([op, args]);
      if (op === "imports.capabilities" || op === "imports.v1_status") return {};
      if (op === "imports.v1_catalog_open") return { archive_id: "test", generation: "snap", status: "ready_for_review",
        source: "/frozen", worlds: [], campaigns: [] };
      if (op === "imports.v1_providers_preview") return args.include_keys
        ? new Promise(resolve => { pending = () => resolve(preview(true)); }) : preview(false);
      if (op === "imports.v1_providers_apply") return { added: 1, existing: 0, keys_saved: 0 };
      throw new Error(op);
    } };
  await mount(root, ctx);
  root.querySelector("input").value = "test";
  button("Open saved inventory").click();
  await until(() => root.textContent.includes("Saved V1 inventory"));
  assert.ok(button("Review provider connections"), "a saved inventory offers provider-only review");
  button("Review provider connections").click();
  const policy = root.querySelectorAll("label").find(node => node.textContent === "Include saved keys on this device").querySelector("input");
  assert.ok(policy.checked);
  policy.checked = false; policy.dispatchEvent({ type: "change" });
  pending(); await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(button("Import reviewed connections"), undefined);
  button("Review provider connections").click();
  await until(() => button("Import reviewed connections"));
  assert.deepEqual(posts.filter(([op]) => op.endsWith("_providers_preview")).map(([, args]) => args),
    [true, false].map(include_keys => ({ archive_id: "test", generation: "snap", include_keys })));
  assert.ok(root.textContent.includes("<b>Fixture</b>"));
  assert.equal(root.querySelector("b"), null);
  button("Import reviewed connections").click();
  await until(() => root.textContent.includes("Keys saved: 0"));
  assert.deepEqual(posts.filter(([op]) => op.endsWith("_providers_apply")), [["imports.v1_providers_apply", { review_id: "metadata" }]]);
});
