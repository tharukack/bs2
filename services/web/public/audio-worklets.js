class BugsyCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.left = this.ratio;
    this.sum = 0;
    this.index = 0;
    this.frame = new Int16Array(320);
    this.muted = false;
    this.port.onmessage = ({data}) => { this.muted = data.muted; };
  }
  process(inputs) {
    const source = inputs[0]?.[0];
    if (!source) return true;
    for (const value of source) {
      const sample = this.muted ? 0 : value;
      const weight = Math.min(1, this.left);
      this.sum += weight * sample;
      this.left -= weight;
      if (this.left > 1e-8) continue;
      this.frame[this.index++] = Math.max(-32768, Math.min(32767, Math.round(this.sum * 32768 / this.ratio)));
      this.left = this.ratio - (1 - weight);
      this.sum = (1 - weight) * sample;
      if (this.index === 320) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(320);
        this.index = 0;
      }
    }
    return true;
  }
}

class BugsyPlayback extends AudioWorkletProcessor {
  constructor({processorOptions}) {
    super();
    this.rate = processorOptions.rate;
    this.ratio = this.rate / sampleRate;
    this.prime = Math.ceil(this.rate * .08);
    this.limit = this.rate * 2;
    this.clips = new Map();
    this.cut = new Set();
    this.floor = 0n;
    this.underruns = 0;
    this.blocks = 0;
    this.port.onmessage = ({data}) => this.receive(data);
  }
  receive(msg) {
    if (msg.type === "cancel") {
      if (msg.through != null) this.floor = BigInt(msg.through) > this.floor ? BigInt(msg.through) : this.floor;
      if (msg.rid != null) this.cut.add(msg.rid);
      let interrupted = false;
      for (const [rid, clip] of this.clips) {
        if (this.rejected(rid)) {
          interrupted ||= clip.rendering;
          this.clips.delete(rid);
        }
      }
      this.port.postMessage({type: "cancelled", interrupted, frame: currentFrame, detected: msg.detected});
      return;
    }
    if (this.rejected(msg.rid)) return;
    if (msg.type === "end") {
      const clip = this.clips.get(msg.rid);
      if (clip) clip.ended = true;
      return;
    }
    let clip = this.clips.get(msg.rid);
    if (!clip) {
      clip = {chunks: [], queued: 0, consumed: 0, received: 0, index: 0, phase: 0,
        rendering: false, started: false, ended: false};
      this.clips.set(msg.rid, clip);
    }
    if (msg.offset !== clip.received || this.depth() + msg.pcm.length > this.limit) {
      this.clips.delete(msg.rid);
      this.cut.add(msg.rid);
      this.port.postMessage({type: "fault", message: "Playback buffer rejected an out-of-order or oversized clip"});
      return;
    }
    clip.chunks.push(msg.pcm);
    clip.queued += msg.pcm.length;
    clip.received += msg.pcm.length;
  }
  rejected(rid) {
    return BigInt(rid) <= this.floor || this.cut.has(rid);
  }
  depth() {
    let total = 0;
    for (const clip of this.clips.values()) total += clip.queued;
    return total;
  }
  process(_inputs, outputs) {
    const output = outputs[0][0];
    const first = this.clips.entries().next();
    if (first.done) return true;
    const [rid, clip] = first.value;
    for (let i = 0; i < output.length; i++) {
      if (!clip.rendering && (clip.queued >= this.prime || (clip.ended && clip.queued))) {
        clip.rendering = true;
        if (!clip.started) {
          clip.started = true;
          this.port.postMessage({type: "started", rid, frame: currentFrame + i});
        }
      }
      if (clip.queued === 0) {
        if (clip.ended) {
          this.clips.delete(rid);
          this.port.postMessage({type: "drained", rid, samples: clip.consumed, frame: currentFrame + i});
        } else if (clip.rendering) {
          clip.rendering = false;
          this.underruns++;
        }
        break;
      }
      if (!clip.rendering) break;
      const chunk = clip.chunks[0];
      const a = chunk[clip.index];
      const b = chunk[clip.index + 1] ?? clip.chunks[1]?.[0] ?? a;
      output[i] = (a + (b - a) * clip.phase) / 32768;
      clip.phase += this.ratio;
      while (clip.phase >= 1 && clip.queued) {
        clip.phase -= 1;
        clip.consumed++;
        clip.queued--;
        if (++clip.index === clip.chunks[0].length) {
          clip.chunks.shift();
          clip.index = 0;
        }
      }
      if (!clip.queued) clip.phase = 0;
    }
    if (++this.blocks % Math.max(1, Math.round(sampleRate / output.length / 20)) === 0) {
      this.port.postMessage({type: "progress", rid, samples: clip.consumed,
        queueMs: 1000 * this.depth() / this.rate, underruns: this.underruns});
    }
    return true;
  }
}

registerProcessor("bugsy-capture", BugsyCapture);
registerProcessor("bugsy-playback", BugsyPlayback);
