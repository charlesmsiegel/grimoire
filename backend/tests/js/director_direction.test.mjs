import assert from "node:assert/strict";
import { test } from "node:test";
import * as ui from "../../src/grimoire/app/static/shell/ui.js";
import { makeDirection } from "../../src/grimoire/app/static/pages/chat/direction.js";
import { install, byText } from "./fakedom.mjs";

test("the director action previews the exact turn, and a lost response reuses its original request", async () => {
  install("http://localhost/");
  let latest;
  let saved = "";
  const requests = [];
  const ctx = { ui, has: () => true, draft: () => ({ get: () => saved, set: v => { saved = v; }, clear: () => { saved = ""; } }),
    async api(op, args) {
      requests.push([op, args]);
      if (op === "play.direct_target") return { turn: "t-1", expected: "basis" };
      if (requests.length === 2) throw Error("response lost");
      return { turn: "t-1", state: "proposed" };
    }};
  const root = document.body;
  const view = makeDirection(ctx, "chat", { canPost: () => false, post: () => assert.fail("unexpected post"),
    reopen: async () => {}, run(work) { latest = work(); return latest; } });
  root.append(view);
  root.querySelector("textarea").value = "Let the fog lift.";
  byText(root, "button", "Review direction")[0].click();
  await latest;
  assert.equal(requests.length, 1);
  byText(root, "button", "Ask director for this turn")[0].click();
  await assert.rejects(latest, /lost/);
  assert.ok(saved);
  byText(root, "button", "Ask director for this turn")[0].click();
  await latest;
  assert.deepEqual(requests[1], requests[2]);
  assert.equal(requests[2][1].turn, "t-1");
  assert.equal(requests[2][1].text, "Let the fog lift.");
  assert.match(root.textContent, /ready to review/i);
  assert.equal(saved, "");
});
