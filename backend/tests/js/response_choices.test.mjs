import assert from "node:assert/strict";
import { test } from "node:test";
import { byText, install } from "./fakedom.mjs";
import * as ui from "../../src/grimoire/app/static/shell/ui.js";
import { historicalChat } from "../../src/grimoire/app/static/pages/chat/recovered.js";

test("scene disclosure compares complete and unfinished saved responses", async () => {
  install("http://localhost/");
  const root = document.body;
  const chat = "campaigns/shore/chats/tide";
  const scene = { chat, label: "The signal", recovered_history: { pages: 0, cast: [], status: "complete" } };
  let action;
  const ctx = { ui, has: op => op.startsWith("responses."), setTitle() {}, signal: new AbortController().signal,
    act(fn) { action = fn(); return action; },
    async api(op) {
      if (op === "responses.list") return { groups: [{ id: "r1", kind: "response", count: 2, active: "one" }] };
      assert.equal(op, "responses.compare");
      return { active: "one", variants: [
        { id: "one", content: "The lamp burns.", status: "complete" },
        { id: "two", content: "The lamp", status: "pending" }] };
    } };
  await historicalChat(root, ctx, scene);
  byText(root, "button", "Saved responses")[0].click();
  await action;
  byText(root, "button", "Compare response 1")[0].click();
  await action;
  assert.match(root.textContent, /The lamp burns\./);
  assert.match(root.textContent, /pending/i);
});



test("selecting a completed response uses its stable id and confirmed revision", async () => {
  install("http://localhost/");
  const root = document.body;
  const chat = "campaigns/shore/chats/tide";
  let current = "one", action;
  const ctx = { ui, has: op => op.startsWith("responses."), setTitle() {}, signal: new AbortController().signal,
    act(fn) { action = fn(); return action; },
    async api(op, args) {
      if (op === "responses.list") return { groups: [{id:"r", kind:"response"}] };
      if (op === "responses.activate") {
        assert.equal(args.expected, "v1");
        assert.equal(args.variant, "two");
        current = args.variant;
      }
      return { expected: "v1", active: current, variants: [
        {id:"one", status:"complete", content:"Lit."}, {id:"two", status:"complete", content:"Dark."},
        {id:"unfinished", status:"pending", content:"Da"}] };
    } };
  await historicalChat(root, ctx, { chat, recovered_history: { pages:0, cast:[], status:"complete" } });
  byText(root, "button", "Saved responses")[0].click(); await action;
  byText(root, "button", "Compare response 1")[0].click(); await action;
  const choices = byText(root, "button", "Use this response");
  assert.equal(choices.length, 1);
  choices[0].click(); await action;
  assert.equal(current, "two");
});

test("Keep writing retries the exact request and edits a selected multipart reply", async () => {
  install("http://localhost/");
  const root = document.body;
  const chat = "campaigns/shore/chats/tide";
  const requests = [];
  let action;
  let edited;
  const ctx = { ui, has: op => op.startsWith("responses."), setTitle() {}, signal:new AbortController().signal,
    act(fn) { action = fn(); return action; },
    async api(op, args) {
      if (op === "responses.list") return {groups:[{id:"r",kind:"response"}]};
      if (op === "responses.extend") {
        requests.push(args);
        if (requests.length === 1) throw new Error("connection interrupted");
        return {status:"complete"};
      }
      if (op === "responses.revise") edited = args;
      return {id:"r", kind:"response", expected:"v0", active:"two", variants:[
        {id:"two", status:"complete", parts:[{index:0,content:"Light.",raw:"Raw light."}, {index:1,content:"Shadow.",raw:"Raw shadow."}]}]};
    } };
  await historicalChat(root, ctx, {chat, recovered_history:{pages:0,cast:[],status:"complete"}});
  byText(root,"button","Saved responses")[0].click(); await action;
  byText(root,"button","Compare response 1")[0].click(); await action;
  byText(root,"button","Revise part 2")[0].click();
  let edit = root.querySelector("textarea");
  assert.equal(edit.value,"Raw shadow.");
  edit.value = "Edited shadow.";
  byText(root,"button","Save revision")[0].click(); await action;
  assert.equal(edited.part,1);
  byText(root,"button","Keep writing")[0].click();
  root.querySelector("textarea").value = "Follow the sound.";
  byText(root,"button","Generate continuation")[0].click(); await assert.rejects(action);
  byText(root,"button","Generate continuation")[0].click(); await action;
  assert.equal(requests.length,2);
  assert.equal(requests[0].guidance,"Follow the sound.");
  assert.equal(requests[0].expected,"v0");
  assert.ok(requests[0].request_id);
  assert.deepEqual(requests[0],requests[1]);
});
