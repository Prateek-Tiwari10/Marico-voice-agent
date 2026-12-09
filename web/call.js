// Call screen: the browser plays the retailer's phone. It listens, detects the end of
// speech, sends the clip to the server and plays the agent's reply.

// Turn detection. Levels are the RMS of the mic signal (0 to 1).
const SPEECH_THRESHOLD = 0.02;    // above this the retailer is speaking
const BARGE_IN_THRESHOLD = 0.05;  // higher while the agent talks, so leftover echo does not interrupt it
const BARGE_IN_MS = 250;          // speech must last this long to interrupt the agent
const SILENCE_MS = 700;           // this much silence after speech ends the turn
const MIN_SPEECH_MS = 300;        // shorter bursts are treated as noise
const MAX_TURN_MS = 24000;        // one turn stays under the 30 s speech-to-text limit
const IDLE_RESTART_MS = 5000;     // restarts the recorder while waiting, so clips carry little silence
const TICK_MS = 50;

const UNCLEAR_SPEECH = "[unclear audio]";

const el = (id) => document.getElementById(id);

const call = {
  active: false,
  phase: "idle",
  retailerId: null,
  history: [],
  stream: null,
  audioContext: null,
  analyser: null,
  samples: null,
  timer: null,
  recorder: null,
  recordStart: 0,
  speechStart: null,
  lastVoice: 0,
  holding: false,
  player: null,
  bargeStart: null,
  turnCount: 0,
  timings: [],
};

function setPhase(phase) {
  call.phase = phase;
  const badge = el("phase");
  badge.textContent = phase;
  badge.className = `phase ${phase}`;
}

function showError(message) {
  const box = el("error");
  box.textContent = message;
  box.hidden = !message;
}

function addLine(role, text, language) {
  const item = document.createElement("li");
  item.className = `line ${role}`;
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = role === "agent" ? "Agent" : "Retailer";
  if (language) {
    const tag = document.createElement("span");
    tag.className = "lang";
    tag.textContent = language;
    meta.append(tag);
  }
  const body = document.createElement("div");
  body.className = "text";
  body.textContent = text;
  item.append(meta, body);
  el("transcript").append(item);
  item.scrollIntoView({ behavior: "smooth", block: "end" });
  return item;
}

function setLanguage(item, language) {
  const meta = item.querySelector(".meta");
  const tag = document.createElement("span");
  tag.className = "lang";
  tag.textContent = language;
  meta.append(tag);
}

function addUnderstood(item, understood) {
  for (const entry of understood) {
    const line = document.createElement("div");
    line.className = `understood ${entry.status}`;
    let text = entry.status === "resolved" ? `Understood: ${entry.summary}` : entry.summary;
    if (entry.options.length && entry.status !== "resolved") {
      const options = entry.options.map((o) => (o.packs ? `${o.packs} × ${o.product}` : o.product));
      text += ` — options: ${options.join(" / ")}`;
    }
    if (entry.alternatives.length) {
      text += ` — alternatives: ${entry.alternatives.join(", ")}`;
    }
    line.textContent = text;
    item.append(line);
  }
}

function addClipLink(item, blob) {
  call.turnCount += 1;
  const link = document.createElement("a");
  link.className = "clip";
  link.href = URL.createObjectURL(blob);
  link.download = `turn-${String(call.turnCount).padStart(2, "0")}.webm`;
  link.textContent = "save clip";
  item.querySelector(".meta").append(link);
}

function addTimings(item, timings, roundTripMs) {
  const line = document.createElement("div");
  line.className = "timings";
  const parts = [`LLM ${timings.llm_ms} ms`, `TTS ${timings.tts_ms} ms`, `server ${timings.total_ms} ms`];
  if (timings.stt_ms) parts.unshift(`STT ${timings.stt_ms} ms`);
  parts.push(`round trip ${Math.round(roundTripMs)} ms`);
  line.textContent = parts.join(" · ");
  item.append(line);
}

function recordTimings(timings, roundTripMs) {
  if (!timings.stt_ms) return;
  call.timings.push({ ...timings, round_trip_ms: roundTripMs });
  const average = (key) => Math.round(call.timings.reduce((sum, t) => sum + t[key], 0) / call.timings.length);
  el("averages").textContent =
    `Average over ${call.timings.length} turns: STT ${average("stt_ms")} · LLM ${average("llm_ms")} · ` +
    `TTS ${average("tts_ms")} · round trip ${average("round_trip_ms")} ms`;
}

function micLevel() {
  call.analyser.getFloatTimeDomainData(call.samples);
  let sum = 0;
  for (const sample of call.samples) sum += sample * sample;
  return Math.sqrt(sum / call.samples.length);
}

function startRecorder() {
  // Each recorder keeps its own chunks, so a discarded clip never leaks into the next one.
  const chunks = [];
  const recorder = new MediaRecorder(call.stream, { mimeType: "audio/webm;codecs=opus" });
  recorder.ondataavailable = (event) => event.data.size && chunks.push(event.data);
  recorder.onstop = () => recorder.resolveClip?.(new Blob(chunks, { type: "audio/webm" }));
  recorder.start();
  call.recorder = recorder;
  call.recordStart = performance.now();
  call.speechStart = null;
}

function stopRecorder() {
  const recorder = call.recorder;
  call.recorder = null;
  if (!recorder) return Promise.resolve(null);
  return new Promise((resolve) => {
    recorder.resolveClip = resolve;
    recorder.stop();
  });
}

function stopPlayback() {
  if (call.player) {
    call.player.onended = null;
    call.player.pause();
    call.player = null;
  }
}

function bargeIn() {
  // The retailer started talking over the agent: stop the agent and listen.
  stopPlayback();
  setPhase("listening");
  startRecorder();
  call.speechStart = performance.now();
  call.lastVoice = call.speechStart;
}

async function finishTurn() {
  // Leaves "listening" first so the next tick does not start another recorder.
  setPhase("thinking");
  const durationMs = performance.now() - call.recordStart;
  const blob = await stopRecorder();
  if (blob) await sendTurn(blob, durationMs);
}

function tick() {
  const level = micLevel();
  const now = performance.now();

  if (call.phase === "speaking") {
    if (call.handsFree && level > BARGE_IN_THRESHOLD) {
      call.bargeStart ??= now;
      if (now - call.bargeStart > BARGE_IN_MS) bargeIn();
    } else {
      call.bargeStart = null;
    }
    return;
  }
  if (call.phase !== "listening" || !call.handsFree || call.holding) return;
  if (!call.recorder) startRecorder();

  if (level > SPEECH_THRESHOLD) {
    call.lastVoice = now;
    call.speechStart ??= now;
  }
  if (call.speechStart !== null) {
    if (now - call.lastVoice > SILENCE_MS) {
      if (call.lastVoice - call.speechStart >= MIN_SPEECH_MS) finishTurn();
      else stopRecorder();
    } else if (now - call.recordStart > MAX_TURN_MS) {
      finishTurn();
    }
  } else if (now - call.recordStart > IDLE_RESTART_MS) {
    stopRecorder();
  }
}

function play(audioB64) {
  stopPlayback();
  call.bargeStart = null;
  call.player = new Audio(`data:audio/wav;base64,${audioB64}`);
  call.player.onended = () => {
    call.player = null;
    if (call.active) setPhase("listening");
  };
  setPhase("speaking");
  call.player.play().catch((error) => {
    showError(`Could not play audio: ${error.message}`);
    setPhase("listening");
  });
}

function agentSays(data, roundTripMs) {
  const item = addLine("agent", data.reply, data.reply_language);
  addTimings(item, data.timings, roundTripMs);
  recordTimings(data.timings, roundTripMs);
  call.history.push({ role: "agent", text: data.reply });
  play(data.audio_b64);
}

async function sendTurn(blob, durationMs) {
  setPhase("thinking");
  showError("");
  const item = addLine("retailer", "…");
  const form = new FormData();
  form.append("audio", blob, "turn.webm");
  form.append("retailer_id", call.retailerId);
  form.append("history", JSON.stringify(call.history));
  form.append("duration_ms", Math.round(durationMs));

  const sentAt = performance.now();
  try {
    const response = await fetch("/api/voice/turn", { method: "POST", body: form });
    const data = await response.json();
    if (!call.active) return;
    if (!response.ok) throw new Error(data.error || data.detail || response.statusText);

    item.querySelector(".text").textContent = data.transcript || "(not clear)";
    if (data.stt_language) setLanguage(item, data.stt_language);
    addClipLink(item, blob);
    addUnderstood(item, data.understood);
    call.history.push({ role: "retailer", text: data.transcript || UNCLEAR_SPEECH });
    agentSays(data, performance.now() - sentAt);
  } catch (error) {
    item.remove();
    showError(`Turn failed: ${error.message}`);
    if (call.active) setPhase("listening");
  }
}

async function openMic() {
  call.stream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  call.audioContext = new AudioContext();
  call.analyser = call.audioContext.createAnalyser();
  call.analyser.fftSize = 2048;
  call.samples = new Float32Array(call.analyser.fftSize);
  call.audioContext.createMediaStreamSource(call.stream).connect(call.analyser);
  call.timer = setInterval(tick, TICK_MS);
}

function closeMic() {
  clearInterval(call.timer);
  stopRecorder();
  call.stream?.getTracks().forEach((track) => track.stop());
  call.audioContext?.close();
  call.stream = call.audioContext = call.analyser = null;
}

async function startCall() {
  showError("");
  el("transcript").replaceChildren();
  call.retailerId = el("retailer").value;
  call.history = [];
  call.turnCount = 0;
  call.timings = [];
  el("averages").textContent = "";
  call.handsFree = el("handsfree").checked;
  try {
    await openMic();
  } catch (error) {
    showError(`Microphone not available: ${error.message}`);
    return;
  }
  call.active = true;
  el("start").disabled = el("retailer").disabled = true;
  el("end").disabled = el("hold").disabled = false;
  setPhase("thinking");

  const sentAt = performance.now();
  try {
    const response = await fetch("/api/voice/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ retailer_id: call.retailerId }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || data.detail || response.statusText);
    if (call.active) agentSays(data, performance.now() - sentAt);
  } catch (error) {
    showError(`Could not start the call: ${error.message}`);
    endCall();
  }
}

function endCall() {
  call.active = false;
  call.holding = false;
  stopPlayback();
  closeMic();
  setPhase("idle");
  el("start").disabled = el("retailer").disabled = false;
  el("end").disabled = el("hold").disabled = true;
}

async function holdStart(event) {
  event.preventDefault();
  if (!call.active || call.phase === "thinking") return;
  call.holding = true;
  stopPlayback();
  await stopRecorder();
  if (!call.holding) return;
  setPhase("listening");
  startRecorder();
  el("hold").classList.add("pressed");
}

async function holdEnd() {
  if (!call.holding) return;
  call.holding = false;
  el("hold").classList.remove("pressed");
  const durationMs = performance.now() - call.recordStart;
  setPhase("thinking");
  const blob = await stopRecorder();
  if (blob && durationMs >= MIN_SPEECH_MS) await sendTurn(blob, durationMs);
  else if (call.active) setPhase("listening");
}

async function loadRetailers() {
  const response = await fetch("/api/retailers");
  const retailers = await response.json();
  const select = el("retailer");
  for (const retailer of retailers) {
    const option = document.createElement("option");
    option.value = retailer.retailer_id;
    option.textContent = `${retailer.retailer_id} · ${retailer.name} · ${retailer.city} · ${retailer.language}`;
    if (retailer.do_not_call) {
      option.textContent += " · do not call";
      option.disabled = true;
    }
    select.append(option);
  }
  select.value = "R002";
  showRetailer();
}

function showRetailer() {
  const option = el("retailer").selectedOptions[0];
  el("retailer-info").textContent = option ? option.textContent : "";
}

el("start").addEventListener("click", startCall);
el("end").addEventListener("click", endCall);
el("retailer").addEventListener("change", showRetailer);
el("handsfree").addEventListener("change", (event) => {
  call.handsFree = event.target.checked;
  if (!call.handsFree && !call.holding) stopRecorder();
});
el("hold").addEventListener("pointerdown", holdStart);
el("hold").addEventListener("pointerup", holdEnd);
el("hold").addEventListener("pointerleave", holdEnd);

loadRetailers().catch((error) => showError(`Could not load retailers: ${error.message}`));
