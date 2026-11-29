// The Voice page's own logic (pages/voice): the WAV the local recognizer takes, made from microphone samples,
// and the disclosure lines shown for a route. Synthetic samples only.
import assert from "node:assert/strict";
import { test } from "node:test";

import { RATE, base64, canRecord, downsample, join, pcm16, record, wav } from "../../src/grimoire/app/static/pages/voice/audio.js";
import { facts, resultText, statusText } from "../../src/grimoire/app/static/pages/voice/page.js";

test("downsampling averages each output frame and keeps the length in time", () => {
  const input = Float32Array.from({ length: 48000 }, (_, i) => (i % 3 === 0 ? 0.3 : 0.3));
  const out = downsample(input, 48000, RATE);
  assert.equal(out.length, 16000);
  assert.ok(Math.abs(out[100] - 0.3) < 1e-6);
  assert.deepEqual([...downsample(Float32Array.from([1, 0, 1, 0]), 32000, 16000)], [0.5, 0.5]);
  assert.equal(downsample(Float32Array.from([0.1, 0.2]), RATE, RATE).length, 2);
  // a microphone below 16 kHz is interpolated up, keeping the length in time
  assert.deepEqual([...downsample(Float32Array.from([0, 1, 0, 1]), 8000, 16000)], [0, 0.5, 1, 0.5, 0, 0.5, 1, 1]);
  assert.throws(() => downsample(new Float32Array(4), 0, RATE), RangeError);
});

test("samples become clipped 16-bit integers", () => {
  assert.deepEqual([...pcm16(Float32Array.from([0, 1, -1, 2, -2, 0.5]))], [0, 32767, -32768, 32767, -32768, 16384]);
});

test("a WAV is 16-bit mono at 16 kHz with the samples after a 44-byte header", () => {
  const bytes = wav(Int16Array.from([0, 1000, -1000]));
  const view = new DataView(bytes.buffer);
  const text = (at, length) => String.fromCharCode(...bytes.subarray(at, at + length));
  assert.equal(bytes.length, 50);
  assert.equal(text(0, 4), "RIFF");
  assert.equal(text(8, 4), "WAVE");
  assert.equal(view.getUint16(20, true), 1);  // PCM
  assert.equal(view.getUint16(22, true), 1);  // mono
  assert.equal(view.getUint32(24, true), RATE);
  assert.equal(view.getUint16(34, true), 16);
  assert.equal(view.getUint32(40, true), 6);
  assert.equal(view.getInt16(46, true), 1000);
  assert.equal(view.getInt16(48, true), -1000);
});

test("base64 round-trips long recordings", () => {
  const bytes = Uint8Array.from({ length: 100000 }, (_, i) => i % 251);
  assert.deepEqual(new Uint8Array(Buffer.from(base64(bytes), "base64")), bytes);
});

test("chunks join in order", () => {
  assert.deepEqual([...join([Float32Array.from([1, 2]), Float32Array.from([3])])], [1, 2, 3]);
});

test("recording needs a microphone API and Web Audio", () => {
  assert.equal(canRecord({}), false);
  assert.equal(canRecord({ navigator: { mediaDevices: { getUserMedia() {} } } }), false);
  assert.equal(canRecord({ navigator: { mediaDevices: { getUserMedia() {} } }, AudioContext: class {} }), true);
});

test("a local route is disclosed as this device, no network, no audio kept, free", () => {
  assert.deepEqual(facts({ locality: "local", network: false, retains_inputs: false, billing: "free" }),
    [["Runs on", "this device"], ["Network", "none"], ["Keeps your audio", "no"], ["Cost", "free"]]);
  assert.deepEqual(facts({ locality: "unknown", network: null, retains_inputs: null, billing: "unknown" }).map((row) => row[1]),
    ["unknown", "unknown", "unknown", "unknown"]);
});

test("every refusal reads as plain words", () => {
  assert.match(statusText("recording_off"), /microphone is off/);
  assert.match(statusText("unavailable"), /not installed/);
  assert.match(resultText("stale_capture"), /dropped/);
  assert.match(resultText("backend_failed"), /type instead/);
  assert.match(statusText("something_new"), /something_new/);
});

// A stand-in microphone scope: `feed(n)` delivers n samples at 48 kHz; it counts opened and closed parts.
function scope({ failProcessor = false, refuse = false } = {}) {
  const counts = { stopped: 0, closed: 0, contexts: 0, resumed: 0, contextBeforeAsk: null };
  let node = null;
  const track = { stop() { counts.stopped += 1; } };
  return {
    counts,
    feed(n, sample = 0.25) { this.feedSamples(new Float32Array(n).fill(sample)); },
    feedSamples(samples) { node.onaudioprocess({ inputBuffer: { getChannelData: () => samples } }); },
    navigator: { mediaDevices: { async getUserMedia() {
      counts.contextBeforeAsk = counts.contexts > 0 && counts.resumed > 0;
      if (refuse) throw new Error("permission refused");
      return { getTracks: () => [track] };
    } } },
    AudioContext: class {
      constructor() { this.sampleRate = 48000; this.destination = {}; counts.contexts += 1; }
      async resume() { counts.resumed += 1; }
      createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
      createScriptProcessor() {
        if (failProcessor) throw new Error("no processor");
        node = { connect() {}, disconnect() {} };
        return node;
      }
      async close() { counts.closed += 1; }
    },
  };
}

test("the limit closes the microphone by itself, and Stop still gives what was recorded", async () => {
  const place = scope();
  let told = 0;
  const recorder = await record({ maxSeconds: 1, onlimit: () => { told += 1; }, scope: place });
  place.feed(30000);
  place.feed(30000);  // past the 48 000-sample limit
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(told, 1);
  assert.equal(place.counts.contextBeforeAsk, true, "the audio context was made and resumed before the permission prompt");
  assert.deepEqual([place.counts.stopped, place.counts.closed], [1, 1], "closed at the limit, before anyone pressed Stop");
  const audio = await recorder.stop();
  assert.equal(audio.length, 44 + RATE * 2, "exactly the limit, at 16 kHz");
  assert.deepEqual([place.counts.stopped, place.counts.closed], [1, 1], "closed once");
});

test("Stop before any sound gives nothing to send, and a failed setup closes the microphone", async () => {
  const place = scope();
  const recorder = await record({ maxSeconds: 5, scope: place });
  assert.equal(await recorder.stop(), null);
  assert.deepEqual([place.counts.stopped, place.counts.closed], [1, 1]);
  const broken = scope({ failProcessor: true });
  await assert.rejects(record({ maxSeconds: 5, scope: broken }), /no processor/);
  assert.deepEqual([broken.counts.stopped, broken.counts.closed], [1, 1]);
  const refused = scope({ refuse: true });
  await assert.rejects(record({ maxSeconds: 5, scope: refused }), /permission refused/);
  assert.deepEqual([refused.counts.stopped, refused.counts.closed], [0, 1], "a refused prompt closes the audio context");
});

test("abandoned permission closes the Dictate microphone before creating its processor", async () => {
  const place = scope({ failProcessor: true });
  const recorder = await record({ maxSeconds: 5, cancelled: () => true, scope: place });
  assert.equal(await recorder.stop(), null);
  assert.deepEqual([place.counts.stopped, place.counts.closed], [1, 1]);
});

test("an opted-in pause closes once after audible input and 1500 ms of uninterrupted quiet", async () => {
  const place = scope();
  let quiet = 0;
  const recorder = await record({ maxSeconds: 12, onquiet: () => { quiet += 1; }, scope: place });
  try {
    place.feed(80000, 0);
    assert.equal(place.counts.stopped, 0, "initial silence is allowed");
    place.feed(100, 0.019);
    place.feed(72000, 0);
    assert.equal(place.counts.stopped, 0, "a signal below the threshold does not start the pause policy");
    place.feed(12000);
    place.feed(71999, 0);
    assert.equal(place.counts.stopped, 0, "one sample before the boundary");
    const threshold = new Float32Array(625);
    threshold[0] = 0.5;
    place.feedSamples(threshold);  // RMS exactly 0.02 counts as audible and resets the quiet run
    place.feed(71999, 0);
    assert.equal(place.counts.stopped, 0);
    place.feed(1, 0);
    place.feed(48000, 0);
    assert.deepEqual([quiet, place.counts.stopped, place.counts.closed], [1, 1, 1]);
    assert.ok((await recorder.stop()).length > 44, "closing on quiet still yields an editable recording");
  } finally {
    await recorder.cancel();
  }
});

test("manual capture ignores a quiet gap and the maximum duration wins a tied deadline", async () => {
  const manual = scope();
  const recording = await record({ maxSeconds: 5, scope: manual });
  try {
    manual.feed(24000);
    manual.feed(96000, 0);
    assert.equal(manual.counts.stopped, 0);
  } finally {
    await recording.cancel();
  }
  const bounded = scope();
  const ended = [];
  const capped = await record({ maxSeconds: 2, scope: bounded,
    onlimit: () => ended.push("limit"), onquiet: () => ended.push("quiet") });
  try {
    bounded.feed(24000);
    bounded.feed(72001, 0);
    assert.deepEqual(ended, ["limit"]);
    assert.equal((await capped.stop()).length, 44 + RATE * 2 * 2);
  } finally {
    await capped.cancel();
  }
});
