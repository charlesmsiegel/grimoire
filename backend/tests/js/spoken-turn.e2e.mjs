// Sprint 091 through the real chat page, AppServer and synthetic audio devices.
import assert from "node:assert/strict";
import { register } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

import { byText, install, until } from "./fakedom.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const STATIC = pathToFileURL(path.join(here, "..", "..", "src", "grimoire", "app", "static") + path.sep).href;
register("data:text/javascript," + encodeURIComponent(
  'export async function resolve(specifier, context, next) { return next(specifier.startsWith("/static/") ? '
  + JSON.stringify(STATIC) + ' + specifier.slice(8) : specifier, context); }'));

const { GRIMOIRE_APP: base, GRIMOIRE_CHAT: chat, GRIMOIRE_TOKEN: token } = process.env;
const button = (root, text) => byText(root, "button", text).find((node) => node.textContent === text);
const enabled = (root, text) => {
  const control = button(root, text);
  return control && !control.disabled ? control : null;
};
const wait = (condition, label) => until(condition, 30000, label);
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
};

function devices() {
  const speakers = { playing: new Set(), starts: 0 };
  globalThis.Audio = class {
    constructor(src = "") { this.src = src; this.muted = false; }
    addEventListener() {}
    removeEventListener() {}
    get paused() { return !speakers.playing.has(this); }
    async play() { if (!this.muted) { speakers.playing.add(this); speakers.starts += 1; } }
    pause() { speakers.playing.delete(this); }
  };
  const mic = { opens: 0, closes: 0, permission: null, feed: null };
  if (!globalThis.navigator) Object.defineProperty(globalThis, "navigator", { value: {} });
  Object.defineProperty(globalThis.navigator, "mediaDevices", { configurable: true, value: {
    async getUserMedia() {
      mic.opens += 1;
      if (mic.permission) await mic.permission.promise;
      return { getTracks: () => [{ stop() { mic.closes += 1; } }] };
    },
  } });
  globalThis.AudioContext = class {
    constructor() { this.sampleRate = 48000; this.destination = {}; }
    async resume() {}
    async close() {}
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() {
      const processor = {
        connect() {
          mic.feed = (frames, level = 0.25) => processor.onaudioprocess({
            inputBuffer: { getChannelData: () => new Float32Array(frames).fill(level) },
          });
        },
        disconnect() { mic.feed = null; },
      };
      return processor;
    }
  };
  return { mic, speakers };
}

async function call(op, args) {
  const response = await fetch("/api/" + op, { method: "POST", body: JSON.stringify(args),
    headers: { "Content-Type": "application/json", "X-Grimoire-Token": token } });
  assert.ok(response.ok, op + " HTTP " + response.status);
  return response.json();
}

test("capture owns audio, pauses only end drafts, and only Post changes the native scene", { skip: !base }, async () => {
  const window = install(base);
  const { mic, speakers } = devices();
  const send = globalThis.fetch;
  const calls = [];
  const speak = deferred();
  const posted = deferred();
  let voiceReady = false;
  globalThis.fetch = async (url, args) => {
    const route = new URL(url, base).pathname;
    if (route.startsWith("/api/")) calls.push(route.slice(5));
    const response = await send(url, args);
    if (route === "/api/speech.speak") {
      const spoken = await response.clone().json();
      voiceReady = response.ok && spoken.status === "ok" && Boolean(spoken.audio);
      await speak.promise;
    }
    if (route === "/api/post" || route === "/api/play.post") await posted.promise;
    return response;
  };
  const count = (op) => calls.filter((name) => name === op).length;
  const keys = (args) => {
    const event = { type: "keydown", defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...args };
    for (const listener of document.listeners.get("keydown") || []) listener(event);
  };
  window.location.hash = "#/chat/" + encodeURIComponent(chat) + "?token=" + encodeURIComponent(token);
  await import("/static/shell/shell.js");
  const main = await wait(() => document.body.querySelector("main"), "the shell");
  const dictation = await wait(() => main.querySelector("section.chat-dictate"), "Dictate");
  const voice = main.querySelector("section.chat-voice");
  const listen = main.querySelector("details.chat-listen");
  const composer = main.querySelector("div.chat-composer");
  const input = composer.querySelector("textarea");
  const status = () => dictation.querySelector(".chat-dictate-status").textContent;
  const question = () => voice.querySelector("div.chat-voice-question").textContent;
  await wait(() => button(voice, "Answer by voice") && button(dictation, "Dictate"), "ready local capture and pending Voice question");
  await wait(() => main.querySelector("section.chat-log").textContent.includes("The ferry comes at dawn."), "the kept line");
  const before = (await call("open", { chat })).turns;
  const pending = question();
  assert.match(pending, /open inventory/);

  listen.open = true;
  button(listen, "Play").click();
  await wait(() => speakers.playing.size === 1, "kept NPC audio");
  button(voice, "Read aloud").click();
  await wait(() => voiceReady, "held Read aloud synthesis");
  mic.permission = deferred();
  button(dictation, "Dictate").click();
  assert.equal(speakers.playing.size, 0, "Dictate stops the existing sound before requesting microphone permission");
  await wait(() => mic.opens === 1, "opening the Dictate microphone");
  assert.ok(button(listen, "Play").disabled);
  assert.ok(button(voice, "Answer by voice").disabled);
  speak.resolve();
  keys({ key: "v", code: "KeyV", altKey: true });
  await tick();
  assert.equal(mic.opens, 1);
  assert.equal(speakers.starts, 1, "the late Read aloud response was discarded");
  mic.permission.resolve();
  mic.permission = null;
  await wait(() => button(dictation, "Stop dictating"), "active Dictate microphone");
  keys({ key: "Escape" });
  await wait(() => mic.closes === 1 && enabled(dictation, "Dictate"), "Escape closes Dictate");
  assert.equal(question(), pending);
  assert.equal(count("speech.recover"), 0);
  assert.equal(count("dictation.hear"), 0);

  mic.permission = deferred();
  button(voice, "Answer by voice").click();
  await wait(() => mic.opens === 2, "opening the alternate microphone");
  assert.ok(button(dictation, "Dictate").disabled);
  button(dictation, "Dictate").click();
  assert.equal(mic.opens, 2, "Dictate cannot acquire a second microphone");
  keys({ key: "Escape" });
  mic.permission.resolve();
  mic.permission = null;
  await wait(() => mic.closes === 2 && enabled(dictation, "Dictate"), "alternate microphone cleanup");
  assert.equal(count("speech.listen"), 0);

  button(dictation, "Dictate").click();
  await wait(() => button(dictation, "Stop dictating") && mic.feed, "manual recording");
  mic.feed(24000);
  mic.feed(96000, 0);
  mic.feed(24000);
  assert.match(status(), /Recording/);
  assert.equal(count("dictation.hear"), 0, "thinking is still part of this recording");
  assert.equal(input.value, "");
  button(dictation, "Stop dictating").click();
  await wait(() => input.value === "We wait here" && enabled(dictation, "Dictate"), "manual editable draft");
  const pauseChoice = dictation.querySelector('input[type="checkbox"]');
  pauseChoice.checked = true;
  pauseChoice.dispatchEvent({ type: "change" });
  button(dictation, "Dictate").click();
  await wait(() => button(dictation, "Stop dictating") && mic.feed, "pause-ended recording");
  mic.feed(96000, 0);
  assert.equal(mic.closes, 3, "initial quiet does not stop the new microphone");
  mic.feed(24000);
  mic.feed(72000, 0);
  await wait(() => input.value.includes("we leave now") || input.value.includes("We leave now"), "pause-ended editable draft");
  assert.equal(mic.closes, 4);
  assert.equal(count("dictation.hear"), 2);
  assert.equal(count("generate") + count("play.generate") + count("post") + count("play.post"), 0);
  assert.deepEqual((await call("open", { chat })).turns, before, "capture and interruption leave native scene unchanged");
  assert.equal(speakers.starts, 1, "no automatic playback after any release");

  input.value = "I wait for the ferry.";
  input.dispatchEvent({ type: "input" });
  const post = await wait(() => enabled(composer, "Post"), "Post");
  post.click();
  await wait(() => count("post") + count("play.post") === 1, "the native Post request");
  assert.ok(button(dictation, "Dictate").disabled);
  mic.permission = deferred();
  keys({ key: "v", code: "KeyV", altKey: true });
  await wait(() => mic.opens === 5, "the Voice window that opens while Post is pending");
  posted.resolve();
  await wait(() => input.value === "", "one explicit Post");
  await tick();
  assert.ok(button(dictation, "Dictate").disabled, "Dictate is still unavailable after Post restores the controls");
  keys({ key: "Escape" });
  mic.permission.resolve();
  mic.permission = null;
  await wait(() => mic.closes === 5 && enabled(dictation, "Dictate"), "the Voice window closes");
  assert.equal(count("speech.listen"), 0);
  const after = (await call("open", { chat })).turns;
  assert.deepEqual(after.slice(0, -1), before);
  assert.equal(after.at(-1).post.text, "I wait for the ferry.");
  assert.equal(count("post") + count("play.post"), 1);
});
