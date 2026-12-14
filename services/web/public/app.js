const el = (id) => document.getElementById(id);
const ui = Object.fromEntries([...document.querySelectorAll("[id]")].map(node => [node.id, node]));
let call = null;
let assistant = null;
let user = null;
const toolRows = new Map();
const browserMetrics = new Map();
const serverMetrics = new Map();
const micOptions = {
  audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true},
};
const microphoneUnavailable = !window.isSecureContext
  ? "Microphone blocked by your browser at this HTTP address."
  : !navigator.mediaDevices?.getUserMedia
    ? "Microphone access is unavailable in this browser."
    : "";
let requestingMicrophone = false;

function metric(container, map, label, value, unit = "") {
  if (value == null) return;
  if (!map.has(label)) {
    const row = document.createElement("div");
    const name = document.createElement("dt");
    const result = document.createElement("dd");
    name.textContent = label;
    row.append(name, result);
    ui[container].append(row);
    map.set(label, result);
  }
  map.get(label).textContent = typeof value === "number" ? value.toFixed(1) + unit : value;
}

const browserMetric = (label, value, unit) => metric("browser-metrics", browserMetrics, label, value, unit);
const serverMetric = (label, value, unit) => metric("server-metrics", serverMetrics, label, value, unit);

function status(text, active = false) {
  ui.connection.textContent = text;
  ui.connection.classList.toggle("active", active);
}

function indicator(who, active) {
  const node = el(who === "user" ? "user-indicator" : "assistant-indicator");
  const name = who === "user" ? "User" : "Bugsy";
  node.textContent = name + (active ? " speaking" : " quiet");
  node.classList.toggle("active", active);
}

function notice(message = "") {
  ui.notice.hidden = !message;
  ui.notice.textContent = message;
}

function microphoneStatus(text, blocked = false) {
  ui["mic-status"].textContent = text;
  ui["mic-status"].classList.toggle("blocked", blocked);
}

function syncMicrophoneControls() {
  const disabled = Boolean(microphoneUnavailable || requestingMicrophone || call);
  ui["enable-mic"].disabled = disabled;
  ui.start.disabled = disabled;
}

async function requestMicrophone() {
  requestingMicrophone = true;
  syncMicrophoneControls();
  microphoneStatus("Waiting for microphone permission…");
  try {
    const stream = await navigator.mediaDevices.getUserMedia(micOptions);
    microphoneStatus("Microphone access granted.");
    return stream;
  } catch (error) {
    const messages = {
      NotAllowedError: "Microphone access blocked. Allow it in your browser’s site settings, then try again.",
      NotFoundError: "No microphone found. Connect or select a microphone, then try again.",
      NotReadableError: "The microphone could not be opened. Check your system’s microphone permissions.",
    };
    microphoneStatus(messages[error.name] || error.message || "Could not open the microphone.", true);
    return null;
  } finally {
    requestingMicrophone = false;
    syncMicrophoneControls();
  }
}

function showModel(info) {
  ui.thinker.textContent = info.thinker + (info.dtype ? " · " + info.dtype : "");
  ui.talker.textContent = info.tts === "pocket-tts" ? "Pocket TTS · CPU" : "Dots · GPU";
  el("caption-state").textContent = info.captions ? "User captions enabled" : "User captions off";
}

function entry(role, previous) {
  if (previous) return previous;
  ui.transcript.querySelector(".empty")?.remove();
  const row = document.createElement("div");
  const label = document.createElement("strong");
  const text = document.createElement("span");
  label.textContent = role === "user" ? "You" : "Bugsy";
  row.className = "turn " + role;
  row.append(label, text);
  ui.transcript.append(row);
  if (ui.transcript.children.length > 200) ui.transcript.firstChild.remove();
  return {row, text};
}

function caption(event) {
  user = entry("user", user);
  user.text.textContent = event.final ? event.text : user.text.textContent + event.delta;
  if (event.final) {
    if (!event.text) user.row.remove();
    user = null;
  }
}

function interrupted() {
  if (!assistant) return;
  const note = document.createElement("small");
  note.textContent = "Interrupted";
  assistant.row.append(note);
  assistant = null;
}

function tool(event) {
  const list = ui.tools;
  if (event.type === "tool.call") {
    list.querySelector(".empty")?.remove();
    const row = document.createElement("div");
    const title = document.createElement("strong");
    const args = document.createElement("code");
    const state = document.createElement("span");
    const result = document.createElement("pre");
    row.className = "tool";
    title.textContent = event.name;
    args.textContent = JSON.stringify(event.arguments);
    state.textContent = "Running";
    row.append(title, args, state, result);
    list.prepend(row);
    toolRows.set(event.id, {row, state, result});
    if (toolRows.size > 50) {
      const oldest = toolRows.keys().next().value;
      toolRows.get(oldest).row.remove();
      toolRows.delete(oldest);
    }
    return;
  }
  const record = toolRows.get(event.id);
  if (!record) return;
  record.state.textContent = (event.type === "tool.result" ? "Completed" : "Failed") + " · " + event.duration_ms + " ms";
  record.result.textContent = event.result ? JSON.stringify(event.result, null, 2) : event.message;
  serverMetric("Last tool execution", event.duration_ms, " ms");
}

const labels = {
  input_lag_ms: ["Mic ingress to Thinker frame", " ms"],
  first_text_from_last_voice_ms: ["Last voice to first text", " ms"],
  backlog_frames: ["Thinker backlog", " frames"],
  frame_ms_p50: ["Thinker processing P50", " ms"],
  frame_ms_p99: ["Thinker processing P99", " ms"],
  encoder_ms_p50: ["Encoder processing P50", " ms"],
  encoder_ms_p99: ["Encoder processing P99", " ms"],
  first_audio_ms: ["Phrase submitted to first PCM", " ms"],
  compute_first_ms: ["Pocket start to first PCM", " ms"],
  generation_ms: ["Pocket phrase generation", " ms"],
  rtf: ["Pocket real-time factor", ""],
  queued_audio_ms: ["Pocket audio waiting to send", " ms"],
  gpu_used_mib: ["GPU memory used", " MiB"],
  gpu_total_mib: ["GPU memory capacity", " MiB"],
  gpu_util_percent: ["GPU utilisation", "%"],
  voice_cpu_percent: ["Voice process CPU", "%"],
  voice_rss_mib: ["Voice process RAM", " MiB"],
  active_sessions: ["Active sessions", ""],
};

function diagnostics(event) {
  for (const [key, [name, unit]] of Object.entries(labels)) serverMetric(name, event[key], unit);
  if (event.rtf > 0) serverMetric("Pocket generation speed", 1 / event.rtf, "×");
  if (Number.isFinite(event.context_used) && event.context_capacity > 0) {
    const slots = event.context_used + " / " + event.context_capacity + " slots";
    serverMetric("Thinker context", slots);
  }
}

function send(session, event) {
  if (session.ws?.readyState === WebSocket.OPEN) session.ws.send(JSON.stringify(event));
}

function outputTime(context, frame) {
  const time = frame / context.sampleRate;
  const stamp = context.getOutputTimestamp?.();
  if (stamp?.performanceTime > 0) return stamp.performanceTime + (time - stamp.contextTime) * 1000;
  return null;
}

function playbackEvent(session, event) {
  if (call !== session) return;
  if (event.type === "progress" || event.type === "drained") {
    send(session, {type: "audio.played", rid: event.rid, samples: event.samples});
  }
  if (event.type === "progress") {
    browserMetric("Playback queue", event.queueMs, " ms");
    browserMetric("Playback underruns", event.underruns);
  } else if (event.type === "started") {
    session.playing = event.rid;
    indicator("assistant", true);
    const audio = session.audio.get(event.rid);
    const predicted = outputTime(session.context, event.frame);
    if (predicted != null && session.offset != null && audio?.last_voice_ms != null) {
      const latency = predicted + session.offset - audio.last_voice_ms;
      if (latency >= 0) browserMetric("Last voice to output · estimated", latency, " ms");
    }
    if (predicted != null && audio?.received != null) {
      browserMetric("First PCM to output · estimated", Math.max(0, predicted - audio.received), " ms");
    }
  } else if (event.type === "drained") {
    session.audio.delete(event.rid);
    if (session.playing === event.rid) {
      session.playing = null;
      indicator("assistant", false);
    }
    browserMetric("Playback queue", 0, " ms");
  } else if (event.type === "cancelled") {
    if (event.interrupted) {
      const predicted = outputTime(session.context, event.frame);
      if (predicted != null && session.offset != null && event.detected != null) {
        browserMetric("Yield to playback stop · estimated",
          Math.max(0, predicted + session.offset - event.detected), " ms");
      }
    }
  } else if (event.type === "fault") {
    notice(event.message);
    finish(session);
  }
}

function control(session, event) {
  switch (event.type) {
    case "session.ready":
      showModel(event);
      session.playback = new AudioWorkletNode(session.context, "bugsy-playback", {
        outputChannelCount: [1], processorOptions: {rate: event.output_sample_rate},
      });
      session.playback.port.onmessage = ({data}) => playbackEvent(session, data);
      session.playback.connect(session.context.destination);
      session.source.connect(session.capture).connect(session.context.destination);
      status("Connected", true);
      for (let delay of [0, 80, 160, 500, 1200]) {
        session.timeouts.push(setTimeout(() => {
          const id = performance.now();
          send(session, {type: "clock.ping", id});
        }, delay));
      }
      break;
    case "clock.pong": {
      const end = performance.now();
      const rtt = end - event.id;
      if (session.bestRtt == null || rtt < session.bestRtt) {
        session.bestRtt = rtt;
        session.offset = event.server_ms - (event.id + end) / 2;
        browserMetric("Clock probe RTT", rtt, " ms");
      }
      break;
    }
    case "reply.started":
      assistant = null;
      break;
    case "reply.text":
      assistant = entry("assistant", assistant);
      assistant.text.textContent += event.delta;
      diagnostics(event);
      break;
    case "reply.done":
      assistant = null;
      break;
    case "yield":
      break;
    case "audio.start":
      session.audio.set(event.rid, {...event, received: performance.now()});
      break;
    case "audio.end":
      session.playback?.port.postMessage({type: "end", rid: event.rid});
      break;
    case "audio.cancel": {
      session.playback?.port.postMessage({
        type: "cancel", rid: event.rid, through: event.through, detected: event.detected_ms,
      });
      for (const rid of session.audio.keys()) {
        if (rid === event.rid || (event.through != null && BigInt(rid) <= BigInt(event.through))) {
          session.audio.delete(rid);
          if (session.playing === rid) {
            session.playing = null;
            indicator("assistant", false);
          }
        }
      }
      if (event.reason === "yield") interrupted();
      break;
    }
    case "user.text":
      caption(event);
      break;
    case "user.speech.started":
    case "user.speech.ended":
      indicator("user", event.type.endsWith("started"));
      break;
    case "tool.call":
    case "tool.result":
    case "tool.error":
      tool(event);
      break;
    case "tool_call.rejected":
      notice("The Thinker produced an invalid tool call. " + event.reason);
      break;
    case "metrics.updated":
      diagnostics(event.server);
      ui.summary.textContent = JSON.stringify({samples: event.samples, ...event.summary}, null, 2);
      break;
    case "stats":
    case "tts.stats":
      diagnostics(event);
      if (event.error) notice(event.error);
      break;
    case "session.continued":
      notice("Thinker context continued at frame " + event.frame + ".");
      break;
    case "error":
      notice(event.message);
      finish(session, false);
      break;
    case "session.ended":
      finish(session, false);
      break;
  }
}

function receive(session, data) {
  if (call !== session) return;
  if (typeof data === "string") {
    control(session, JSON.parse(data));
    return;
  }
  if (data.byteLength < 14 || (data.byteLength - 12) % 2 !== 0 || !session.playback) return;
  const view = new DataView(data);
  const rid = view.getBigUint64(0).toString();
  const offset = view.getUint32(8);
  const pcm = new Int16Array((data.byteLength - 12) / 2);
  for (let i = 0; i < pcm.length; i++) pcm[i] = view.getInt16(12 + i * 2, true);
  session.playback.port.postMessage({type: "audio", rid, offset, pcm}, [pcm.buffer]);
}

async function start() {
  if (call || requestingMicrophone || microphoneUnavailable) return;
  const session = {audio: new Map(), timeouts: [], muted: false};
  call = session;
  assistant = user = null;
  toolRows.clear();
  syncMicrophoneControls();
  ui.stop.disabled = false;
  notice();
  status("Connecting");
  try {
    session.context = new AudioContext({latencyHint: "interactive"});
    await session.context.resume();
    if (call !== session) return;
    session.stream = await requestMicrophone();
    if (call !== session) {
      session.stream?.getTracks().forEach(track => track.stop());
      return;
    }
    if (!session.stream) {
      finish(session, false);
      return;
    }
    microphoneStatus("Microphone on.");
    await session.context.audioWorklet.addModule("audio-worklets.js");
    if (call !== session) return;
    session.capture = new AudioWorkletNode(session.context, "bugsy-capture", {outputChannelCount: [1]});
    session.source = session.context.createMediaStreamSource(session.stream);
    session.capture.port.onmessage = ({data}) => {
      if (call !== session || session.ws?.readyState !== WebSocket.OPEN) return;
      if (session.ws.bufferedAmount > 20 * 640) {
        notice("The network could not keep up with microphone audio.");
        finish(session);
        return;
      }
      session.ws.send(data);
    };
    session.ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
    session.ws.binaryType = "arraybuffer";
    session.ws.onopen = () => {
      ui.mute.disabled = false;
      send(session, {type: "session.start"});
    };
    session.ws.onmessage = ({data}) => receive(session, data);
    session.ws.onerror = () => {
      if (call === session) notice("Could not connect to the voice server.");
    };
    session.ws.onclose = () => finish(session, false);
  } catch (error) {
    if (call === session) {
      notice(error.message);
      finish(session, false);
    }
  }
}

function finish(session, notify = true) {
  if (call !== session) return;
  call = null;
  if (notify) send(session, {type: "session.end"});
  if (session.ws && session.ws.readyState < WebSocket.CLOSING) session.ws.close();
  session.stream?.getTracks().forEach(track => track.stop());
  for (const node of [session.source, session.capture, session.playback]) node?.disconnect();
  if (session.context?.state !== "closed") session.context?.close().catch(() => {});
  session.timeouts.forEach(clearTimeout);
  syncMicrophoneControls();
  if (session.stream) microphoneStatus("Microphone access granted.");
  ui.stop.disabled = ui.mute.disabled = true;
  ui.mute.textContent = "Mute microphone";
  ui.mute.setAttribute("aria-pressed", "false");
  indicator("user", false);
  indicator("assistant", false);
  status("Disconnected");
}

syncMicrophoneControls();
microphoneStatus(microphoneUnavailable || "Choose Enable microphone to check access.", Boolean(microphoneUnavailable));
ui["enable-mic"].addEventListener("click", async () => {
  if (call || requestingMicrophone || microphoneUnavailable) return;
  const stream = await requestMicrophone();
  stream?.getTracks().forEach(track => track.stop());
});
ui.start.addEventListener("click", start);
ui.stop.addEventListener("click", () => { if (call) finish(call); });
ui.mute.addEventListener("click", () => {
  if (!call) return;
  call.muted = !call.muted;
  call.stream.getAudioTracks().forEach(track => { track.enabled = !call.muted; });
  call.capture.port.postMessage({muted: call.muted});
  ui.mute.textContent = call.muted ? "Unmute microphone" : "Mute microphone";
  ui.mute.setAttribute("aria-pressed", String(call.muted));
  microphoneStatus(call.muted ? "Microphone muted." : "Microphone on.");
});
ui.clear.addEventListener("click", () => {
  if (call) finish(call);
  ui.transcript.replaceChildren(Object.assign(document.createElement("p"), {
    className: "empty", textContent: "Start a conversation, then speak normally.",
  }));
  ui.tools.replaceChildren(Object.assign(document.createElement("p"), {
    className: "empty", textContent: "No tool calls yet.",
  }));
  toolRows.clear();
  assistant = user = null;
  notice();
});
window.addEventListener("pagehide", () => { if (call) finish(call); });
fetch("/status").then(response => response.ok && response.json()).then(info => {
  if (info) showModel(info);
}).catch(() => {});
