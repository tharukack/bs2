const {readFileSync} = require("node:fs");
const {runInNewContext} = require("node:vm");
const {test} = require("node:test");
const assert = require("node:assert/strict");
const processors = {};
const context = {
  sampleRate: 48000,
  currentFrame: 0,
  AudioWorkletProcessor: class {
    constructor() {
      this.events = [];
      this.port = {postMessage: (event) => this.events.push(event)};
    }
  },
  registerProcessor: (name, implementation) => { processors[name] = implementation; },
};
runInNewContext(readFileSync("services/web/public/audio-worklets.js", "utf8"), context);

test("capture emits 20 ms microphone frames and mute sends silence", () => {
  const capture = new processors["bugsy-capture"]();
  capture.process([[new Float32Array(960).fill(.5)]]);
  const frame = new Int16Array(capture.events[0]);
  assert.equal(frame.length, 320);
  assert.ok(frame.every(value => value === 16384));
  capture.port.onmessage({data: {muted: true}});
  capture.process([[new Float32Array(960).fill(.5)]]);
  assert.ok(new Int16Array(capture.events[1]).every(value => value === 0));
});

test("playback cancels a buffered reply and rejects its late chunks", () => {
  const player = new processors["bugsy-playback"]({processorOptions: {rate: 24000}});
  const pcm = new Int16Array(1920).fill(16384);
  const output = new Float32Array(128);
  const packet = (rid, offset) => player.receive({type: "audio", rid, offset, pcm});
  const render = () => {
    output.fill(0);
    player.process([], [[output]]);
    context.currentFrame += output.length;
  };
  packet("1", 0);
  render();
  assert.equal(output[0], .5);
  player.receive({type: "cancel", rid: "1", through: "1"});
  packet("1", 1920);
  render();
  assert.equal(output[0], 0);
  assert.ok(player.events.some(event => event.type === "cancelled" && event.interrupted));
  packet("2", 0);
  player.receive({type: "end", rid: "2"});
  for (let i = 0; i < 32; i++) render();
  assert.ok(player.events.some(event => event.type === "drained" && event.samples === 1920));
  assert.equal(player.underruns, 0);
});
