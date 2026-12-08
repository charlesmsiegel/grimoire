import assert from "node:assert/strict";
import { test } from "node:test";
import { byText, install } from "./fakedom.mjs";
import * as ui from "../../src/grimoire/app/static/shell/ui.js";
import { mount } from "../../src/grimoire/app/static/pages/chat/page.js";

test("the normal chat page opens historical prose and lets the owner reveal and edit a direction", async () => {
  install("http://localhost/");
  const root = document.body;
  const chat = "campaigns/shore/chats/tide";
  const scene = { chat, label: "Late tide", recovered_history: { status: "cast_pending", playable: false,
    pages: 1, cast: [], path: "campaigns/shore/scenes/01--tide.md" } };
  let note = "Lower the sail.";
  let revision = "original";
  let action;
  const ctx = { ui, path: [chat], query: new URLSearchParams(), has: op => op === "history.edit_direction",
    styles() {}, layout() {}, setCrumb() {}, setTitle() {}, signal: new AbortController().signal,
    act(work) { action = work(); return action; },
    async api(op, args) {
      assert.equal(args.chat, chat);
      if (op === "open") return scene;
      if (op === "history.edit_direction") {
        assert.equal(args.ordinal, 1);
        assert.equal(args.expected, revision);
        note = args.text;
        revision = "r-2";
        return {};
      }
      assert.equal(op, "history.page");
      const posts = [{ ordinal: 0, label: "You", kind: "text", role: "user", text: "A bell." }];
      if (args.directions) posts.push({ ordinal: 1, label: "Note", kind: "note", role: "system", text: note, revision });
      return { posts, page: 1, pages: 1 };
    } };
  await mount(root, ctx);
  assert.match(root.textContent, /A bell/);
  assert.doesNotMatch(root.textContent, /Lower the sail/);
  assert.equal(byText(root, "button", "Save original Markdown").length, 1);
  const reveal = root.querySelector("input");
  reveal.checked = true;
  reveal.dispatchEvent({ type: "change" });
  await action;
  assert.match(root.textContent, /Lower the sail/);
  byText(root, "button", "Edit stage direction")[0].click();
  root.querySelector("textarea").value = "Watch the tide.";
  byText(root, "button", "Save direction")[0].click();
  await action;
  assert.match(root.textContent, /Watch the tide/);
  assert.doesNotMatch(root.textContent, /Lower the sail/);
});
