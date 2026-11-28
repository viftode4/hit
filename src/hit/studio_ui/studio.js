"use strict";

const el = (id) => document.getElementById(id);
const ui = {
  picker: el("media-picker"), media: el("media-list"), moments: el("moments-list"),
  scan: el("scan"), marker: el("shot-mode"), source: el("shot-source"), bounds: el("shot-controls"),
  mediaControls: el("video-controls"), stillControls: el("still-controls"), effectControls: el("effect-controls"),
  start: el("in-time"), end: el("out-time"), stillTime: el("still-time"), fit: el("fit"), title: el("title"),
  effect: el("effect"), lightOption: el("light-option"), strength: el("strength"),
  strengthControls: el("strength-controls"), strengthValue: el("strength-value"),
  add: el("add-shot"), shotError: el("shot-error"), sequence: el("sequence-list"),
  sequenceDuration: el("sequence-duration"), export: el("export"), exports: el("export-list"), dialog: el("exports-dialog"),
  playSequence: el("play-sequence"),
  screen: el("screen"), previewLabel: el("preview-label"), previewNote: el("monitor-note"),
  video: el("video"), still: el("still"), backdrop: el("backdrop"), empty: el("empty-preview"),
  shader: el("shader-preview"), back: el("back-to-source"), bypass: el("bypass-fx"),
  previewTitle: el("preview-title"), sweep: el("preview-sweep"), seek: el("scrub"), play: el("play"),
  current: el("play-position"), duration: el("play-duration"), status: el("status"),
};
const state = {
  assets: [], shots: [], exports: [], scans: new Map(), scanning: new Set(),
  active: null, shotIndex: null, draft: null, peak: null, playing: null, output: null, statusTimer: null,
  storage: null, loaded: false, importing: false, exporting: false, shaderFrame: null, shaderEpoch: 0,
  playlist: null, bypass: false,
};

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function button(text, className, action, label) {
  const node = element("button", className, text);
  node.type = "button";
  if (label) node.setAttribute("aria-label", label);
  node.addEventListener("click", action);
  return node;
}

function link(text, url) {
  const node = element("a", "button small", text);
  node.href = url;
  node.setAttribute("download", "");
  return node;
}

function thumb(url) {
  const node = element("img");
  node.alt = "";
  if (url) node.src = url;
  return node;
}

function itemText(name, detail) {
  const body = element("span", "item-text");
  const title = element("strong", null, name);
  title.title = name;
  body.append(title, element("span", "time", detail));
  return body;
}

async function api(path, body, name) {
  const headers = { Accept: "application/json" };
  if (body === undefined) {
    const response = await fetch(path, { headers });
    if (!response.ok) throw new Error("The editor could not open the session.");
    return response.json();
  }
  headers["X-Hit-Studio"] = "1";
  if (name !== undefined) {
    headers["X-Hit-Name"] = encodeURIComponent(name);
  } else {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(path, { method: "POST", headers, body });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The editor could not finish this action.");
  return result;
}

function status(text, error = false, persistent = false) {
  clearTimeout(state.statusTimer);
  ui.status.hidden = false;
  ui.status.textContent = text;
  ui.status.classList.toggle("error", error);
  if (!persistent) {
    state.statusTimer = setTimeout(() => { ui.status.hidden = true; }, error ? 8500 : 3500);
  }
}

const clock = (seconds) => Number(seconds || 0).toFixed(2);
const findAsset = (id) => state.assets.find((asset) => asset.id === id);
const activeAsset = () => findAsset(state.active);
const totalDuration = () => state.shots.reduce((total, shot) => total + shot.end - shot.start, 0);
const atEnd = () => state.output ? state.output.duration : activeAsset()?.duration || 0;
const round = (time) => Math.round(time * 1000) / 1000;
const shown = (time) => Math.floor(time * 1000 + 0.000001) / 1000;
const strengthOf = (shot) => Number.isFinite(shot?.strength) ? shot.strength : 0.55;
const shaderActive = () => !state.output && !state.bypass && ["prism", "glass", "impact"].includes(state.draft?.effect);

ui.bypass.addEventListener("click", () => {
  state.bypass = !state.bypass;
  updateLook();
});

function saveDraft() {
  if (!state.storage) return;
  try {
    localStorage.setItem(state.storage, JSON.stringify({
      shots: state.shots, shotIndex: state.shotIndex, active: state.active, draft: state.draft,
    }));
  } catch {
    // A private browser window may disable persistent storage.
  }
}

function defaultShot(asset) {
  return { asset: asset.id, start: 0, end: asset.kind === "image" ? 4 : asset.duration,
    fit: "pad", title: "", effect: "none", strength: 0.55 };
}

function validShot(shot) {
  if (!shot) return false;
  const asset = findAsset(shot.asset);
  if (!asset) return false;
  if (!Number.isFinite(shot.start) || !Number.isFinite(shot.end) || shot.start < 0 || shot.end <= shot.start) return false;
  return asset.kind === "image"
    ? shot.start === 0 && Number.isInteger(shot.end) && shot.end >= 3 && shot.end <= 12
    : shot.end <= asset.duration && shot.end - shot.start >= 0.10;
}

function chooseAsset(asset, index = null, seek = 0) {
  state.output = null;
  state.active = asset.id;
  state.shotIndex = index;
  state.peak = null;
  state.shaderEpoch = performance.now();
  state.draft = index === null ? defaultShot(asset) : { ...state.shots[index] };
  loadMonitor(seek);
  updatePanels();
  saveDraft();
}

function selectShot(index) {
  const shot = state.shots[index];
  chooseAsset(findAsset(shot.asset), index, shot.start);
}

function makeLibrary() {
  const nodes = state.assets.map((asset) => {
    const row = button("", "library-item", () => {
      stopSequence();
      chooseAsset(asset);
    });
    row.setAttribute("aria-pressed", String(state.active === asset.id && !state.output));
    const detail = asset.kind === "image" ? "PHOTO" : clock(asset.duration) + " s";
    row.append(thumb(asset.thumbnail), itemText(asset.name, detail));
    return row;
  });
  if (!nodes.length) nodes.push(element("p", "field-note", state.loaded ? "Add a video or photo." : "Loading media…"));
  ui.media.replaceChildren(...nodes);
}

function makeMoments() {
  const asset = activeAsset();
  const busy = state.scanning.has(state.active);
  ui.scan.disabled = busy || asset?.kind !== "video";
  ui.scan.textContent = busy ? "Finding…" : "Find";
  const results = state.scans.get(state.active);
  let empty = "Select a video to find motion.";
  if (asset?.kind === "video") {
    empty = busy ? "Reading the source frames…" : "Find action in the selected video.";
    if (results && !results.length) empty = "No motion peaks found.";
  }
  if (!results?.length) {
    ui.moments.replaceChildren(element("p", "field-note", empty));
    return;
  }
  ui.moments.replaceChildren(...results.map((candidate) => {
    const selected = candidate.peak === state.peak;
    const row = button("", "moment-item", () => useCandidate(candidate));
    row.setAttribute("aria-pressed", String(selected));
    const frame = (candidate.frames || []).reduce((closest, current) =>
      !closest || Math.abs(current.pts - candidate.peak) < Math.abs(closest.pts - candidate.peak) ? current : closest, null);
    row.append(thumb(frame?.url || asset.thumbnail), itemText(clock(candidate.peak) + " s",
      clock(candidate.start) + "–" + clock(candidate.end) + " s"));
    if (!selected || !candidate.frames?.length) return row;
    const choice = element("div", "moment-choice");
    const frames = element("div", "peak-frames");
    for (const item of candidate.frames) {
      const time = clock(item.pts) + " s";
      const jump = button("", "peak-frame", () => seekTo(item.pts), "Preview frame at " + time);
      jump.title = time;
      jump.append(thumb(item.url));
      frames.append(jump);
    }
    choice.append(row, frames);
    return choice;
  }));
}

function useCandidate(candidate) {
  stopSequence();
  if (state.output) chooseAsset(activeAsset());
  state.shotIndex = null;
  state.peak = candidate.peak;
  state.draft = { ...state.draft, start: candidate.start, end: Math.min(candidate.end, activeAsset().duration) };
  seekTo(candidate.start);
  updatePanels();
  saveDraft();
  status("Range set from the motion peak. Add it to the sequence when ready.");
}

async function scanMotion() {
  const asset = activeAsset();
  if (state.scanning.has(asset?.id) || asset?.kind !== "video") return;
  state.scanning.add(asset.id);
  makeMoments();
  try {
    const results = await api("/api/scan", { asset: asset.id });
    state.scans.set(asset.id, results.candidates || []);
  } catch (error) {
    status(error.message, true);
  } finally {
    state.scanning.delete(asset.id);
    makeMoments();
  }
}

function syncInspector() {
  const asset = activeAsset(), draft = state.draft;
  ui.bounds.disabled = !draft;
  ui.marker.textContent = state.shotIndex === null ? "SOURCE" : "SHOT " + (state.shotIndex + 1);
  ui.source.textContent = asset?.name || "Choose a source to set its range.";
  ui.mediaControls.hidden = asset?.kind !== "video";
  ui.stillControls.hidden = asset?.kind !== "image";
  ui.effectControls.hidden = !asset;
  ui.lightOption.disabled = asset?.kind !== "image";
  ui.shotError.hidden = true;
  ui.add.replaceChildren(document.createTextNode(state.shotIndex === null ? "Add to sequence" : "Duplicate shot "),
    element("span", null, "+"));
  ui.add.disabled = state.shots.length >= 12 || !validShot(draft);
  if (!draft) return;
  ui.start.value = shown(draft.start);
  ui.end.value = shown(draft.end);
  ui.start.max = asset.duration;
  ui.end.max = asset.duration;
  ui.stillTime.value = draft.end;
  ui.fit.value = draft.fit;
  ui.title.value = draft.title;
  ui.effect.value = draft.effect;
  ui.strength.value = strengthOf(draft);
}

function makeSequence() {
  ui.sequenceDuration.textContent = clock(totalDuration()) + " s";
  ui.export.disabled = state.exporting || !state.shots.length;
  ui.export.textContent = state.exporting ? "Rendering…" : "Export MP4 ↗";
  updateSequenceButton();
  const nodes = state.shots.map((shot, index) => {
    const asset = findAsset(shot.asset);
    const row = element("article", "shot-card");
    row.classList.toggle("selected", state.shotIndex === index && !state.output);
    const select = button("", null, () => {
      stopSequence();
      selectShot(index);
    }, "Edit shot " + (index + 1));
    select.setAttribute("aria-pressed", String(state.shotIndex === index && !state.output));
    const detail = asset.kind === "image" ? clock(shot.end) + " s" : clock(shot.start) + "–" + clock(shot.end) + " s";
    select.append(thumb(asset.thumbnail), itemText(shot.title || asset.name, detail));
    const reorder = element("div", "shot-actions");
    const earlier = button("←", null, () => moveShot(index, -1), "Move shot " + (index + 1) + " earlier");
    const later = button("→", null, () => moveShot(index, 1), "Move shot " + (index + 1) + " later");
    earlier.disabled = index === 0;
    later.disabled = index === state.shots.length - 1;
    reorder.append(earlier, later, button("×", null, () => removeShot(index), "Remove shot " + (index + 1)));
    row.append(select, reorder);
    return row;
  });
  if (!nodes.length) nodes.push(element("p", "field-note", "Add a shot from the inspector to build your reel."));
  ui.sequence.replaceChildren(...nodes);
}

function updatePanels() {
  makeLibrary();
  makeMoments();
  syncInspector();
  makeSequence();
  updateLook();
}

function changeDraft(fields) {
  const draft = { ...state.draft, ...fields };
  const previousDuration = state.shotIndex === null ? 0
    : state.shots[state.shotIndex].end - state.shots[state.shotIndex].start;
  const revisedDuration = totalDuration() + draft.end - draft.start - previousDuration;
  const exceedsTotal = state.shotIndex !== null && revisedDuration > 180;
  if (!validShot(draft) || exceedsTotal) {
    ui.shotError.hidden = false;
    ui.shotError.textContent = exceedsTotal ? "Keep the sequence under 180 seconds."
      : activeAsset()?.kind === "image" ? "Use 3 to 12 whole seconds."
      : "Choose a range of at least 0.10 s within this source.";
    return false;
  }
  state.draft = draft;
  if (state.shotIndex !== null) {
    state.shots[state.shotIndex] = { ...draft };
    makeSequence();
  }
  ui.shotError.hidden = true;
  updateLook();
  saveDraft();
  return true;
}

function applyTimes() {
  const asset = activeAsset();
  if (!asset || !state.draft) return false;
  if (asset.kind === "image") return changeDraft({ end: ui.stillTime.valueAsNumber });
  const end = ui.end.valueAsNumber === shown(state.draft.end) ? state.draft.end : ui.end.valueAsNumber;
  return changeDraft({ start: ui.start.valueAsNumber, end });
}

function addShot() {
  stopSequence();
  if (!applyTimes()) return;
  if (state.shots.length === 12) {
    status("This sequence already has 12 shots.", true);
    return;
  }
  if (totalDuration() + state.draft.end - state.draft.start > 180) {
    status("Keep the sequence under 180 seconds.", true);
    return;
  }
  state.shots.push({ ...state.draft });
  selectShot(state.shots.length - 1);
}

function moveShot(index, step) {
  stopSequence();
  const destination = index + step;
  if (destination < 0 || destination >= state.shots.length) return;
  [state.shots[index], state.shots[destination]] = [state.shots[destination], state.shots[index]];
  if (state.shotIndex === index) state.shotIndex = destination;
  else if (state.shotIndex === destination) state.shotIndex = index;
  makeSequence();
  syncInspector();
  saveDraft();
}

function removeShot(index) {
  stopSequence();
  state.shots.splice(index, 1);
  if (state.shotIndex === index) state.shotIndex = null;
  else if (state.shotIndex !== null && state.shotIndex > index) state.shotIndex -= 1;
  makeSequence();
  syncInspector();
  saveDraft();
}

function updateLook() {
  const asset = activeAsset(), draft = state.draft, output = state.output;
  const still = asset?.kind === "image";
  ui.screen.dataset.fit = output ? "pad" : draft?.fit || "pad";
  ui.backdrop.hidden = !asset?.thumbnail || still || output || draft?.fit !== "pad";
  if (!ui.backdrop.hidden && ui.backdrop.getAttribute("src") !== asset.thumbnail) {
    ui.backdrop.src = asset.thumbnail;
  }
  ui.previewTitle.hidden = !!output || !draft?.title;
  ui.previewTitle.textContent = draft?.title || "";
  const hasEffect = !output && asset && draft?.effect && draft.effect !== "none";
  ui.bypass.hidden = !hasEffect;
  ui.bypass.setAttribute("aria-pressed", String(state.bypass));
  const sweep = !output && !state.bypass && still && draft?.effect === "light-sweep";
  ui.sweep.hidden = !sweep;
  if (sweep) {
    const photoRatio = ui.still.naturalWidth / ui.still.naturalHeight || 9 / 16;
    const pad = draft.fit === "pad", frameRatio = 9 / 16;
    ui.screen.style.setProperty("--sweep-y", (pad ? Math.max(0, 1 - frameRatio / photoRatio) * 50 : 0) + "%");
    ui.screen.style.setProperty("--sweep-x", (pad ? Math.max(0, 1 - photoRatio / frameRatio) * 50 : 0) + "%");
    ui.screen.style.setProperty("--sweep-time", draft.end + "s");
    ui.sweep.style.opacity = Math.min(1, strengthOf(draft) * 1.8);
  }
  ui.strengthControls.hidden = !draft?.effect || draft.effect === "none";
  ui.strengthValue.value = Math.round(strengthOf(draft) * 100) + "%";
  ui.back.hidden = !output;
  updateShader();
  ui.previewLabel.textContent = output ? "EXPORT" : state.shotIndex === null ? "SOURCE" : "SHOT " + (state.shotIndex + 1);
  ui.previewNote.textContent = output ? "Rendered MP4" : hasEffect && state.bypass
    ? "Preview bypass. Export still uses the effect." : shaderActive()
    ? (window.HitFX ? "Lens preview. Export to see the rendered effect." : "Lens effect appears in the export.")
    : asset ? still
      ? (sweep ? "Light sweep preview. Export to see the final lighting." : "Photo preview")
      : "Source preview. Export to see final framing." : "Source preview";
}

function updateShader() {
  if (!shaderActive()) {
    ui.shader.hidden = true;
    if (state.shaderFrame !== null) cancelAnimationFrame(state.shaderFrame);
    state.shaderFrame = null;
    return;
  }
  if (!window.HitFX || state.shaderFrame !== null) return;
  state.shaderFrame = requestAnimationFrame(drawShader);
}

function drawShader(now) {
  state.shaderFrame = null;
  if (!shaderActive()) return;
  const photo = activeAsset()?.kind === "image";
  const source = photo ? ui.still : ui.video;
  if (!(photo ? source.naturalWidth : source.readyState >= 2)) {
    ui.shader.hidden = true;
    return;
  }
  const shot = state.draft, duration = shot.end - shot.start;
  const relative = photo ? ((now - state.shaderEpoch) / 1000) % duration : source.currentTime - shot.start;
  const time = Math.max(0, Math.min(1, relative / duration));
  const success = window.HitFX.render(ui.shader, source, {
    effect: shot.effect, strength: strengthOf(shot), fit: shot.fit, time,
  });
  ui.shader.hidden = !success;
  if (success && (photo || !source.paused)) updateShader();
  if (!success) ui.previewNote.textContent = "Lens effect appears in the export.";
}

function updateTransport() {
  const duration = atEnd();
  const canSeek = !ui.video.hidden && duration > 0;
  ui.play.disabled = !canSeek;
  ui.seek.disabled = !canSeek;
  ui.seek.max = duration || 1;
  ui.seek.value = canSeek ? ui.video.currentTime : 0;
  ui.current.textContent = clock(canSeek ? ui.video.currentTime : 0);
  ui.duration.textContent = clock(duration || state.draft?.end || 0) + " s";
  ui.play.textContent = ui.video.paused ? "▶" : "Ⅱ";
  ui.play.setAttribute("aria-label", ui.video.paused ? "Play selection" : "Pause selection");
}

function loadMonitor(time = 0) {
  const output = state.output, asset = activeAsset();
  state.playing = null;
  ui.video.pause();
  ui.empty.hidden = !!output || !!asset;
  const video = !!output || asset?.kind === "video";
  ui.video.hidden = !video;
  ui.still.hidden = !!output || asset?.kind !== "image";
  if (!ui.still.hidden) ui.still.src = asset.url;
  if (video) {
    const url = output?.url || asset.url;
    const poster = output ? "" : asset.thumbnail;
    if (poster) ui.video.poster = poster;
    else ui.video.removeAttribute("poster");
    if (ui.video.getAttribute("src") !== url) {
      ui.video.src = url;
      ui.video.load();
    }
    seekTo(time);
  } else {
    ui.video.removeAttribute("src");
    ui.video.load();
  }
  updateTransport();
  updateLook();
}

function seekTo(time) {
  if (!ui.video.hidden) {
    state.playing = null;
    ui.video.currentTime = Math.max(0, Math.min(time, atEnd()));
    updateTransport();
  }
}

function playPause() {
  if (state.playlist) {
    stopSequence();
    return;
  }
  if (ui.play.disabled) return;
  if (!ui.video.paused) {
    ui.video.pause();
    return;
  }
  if (state.output) {
    if (ui.video.ended) seekTo(0);
  } else if (state.draft) {
    const shot = state.draft;
    if (ui.video.currentTime < shot.start || ui.video.currentTime >= shot.end - 0.03) seekTo(shot.start);
    state.playing = shot.end;
  }
  playVideo();
}

function playVideo() {
  ui.video.play().catch((error) => {
    if (error.name === "AbortError") return;
    stopSequence();
    status("This browser could not play the source. You can still scan and export it.", true);
  });
}

function updateSequenceButton() {
  ui.playSequence.disabled = !state.shots.length;
  ui.playSequence.textContent = state.playlist ? "Stop sequence" : "Play sequence";
}

function stopSequence() {
  if (!state.playlist) return;
  clearTimeout(state.playlist.timer);
  state.playlist = null;
  state.playing = null;
  ui.video.pause();
  updateSequenceButton();
}

function playSequenceShot(index) {
  const playlist = state.playlist, shot = state.shots[index];
  if (!playlist) return;
  if (!shot) {
    stopSequence();
    return;
  }
  playlist.index = index;
  selectShot(index);
  ui.previewNote.textContent = "Playing shot " + (index + 1) + " of " + state.shots.length;
  if (activeAsset().kind === "image") {
    playlist.timer = setTimeout(() => playSequenceShot(index + 1), (shot.end - shot.start) * 1000);
  } else {
    state.playing = shot.end;
    playVideo();
  }
}

function mark(bound) {
  if (state.output || activeAsset()?.kind !== "video") return;
  const time = Math.min(activeAsset().duration, round(ui.video.currentTime));
  if (changeDraft({ [bound]: time })) ui[bound].value = shown(time);
}

function showOutput(output) {
  stopSequence();
  state.output = output;
  ui.dialog.close();
  loadMonitor(0);
  updatePanels();
}

function makeExports() {
  if (!state.exports.length) {
    ui.exports.replaceChildren(element("p", "field-note", "Rendered reels will appear here."));
    return;
  }
  ui.exports.replaceChildren(...[...state.exports].reverse().map((output) => {
    const row = element("article", "export-item");
    row.append(element("strong", null, output.name || "Reel export"),
      element("p", "time", clock(output.duration) + " s · 1080 × 1920"));
    if (output.checks && Object.values(output.checks).some((pass) => !pass)) {
      row.append(element("p", "field-note error", "One or more Reel export checks failed."));
    }
    const actions = element("div", "export-actions");
    actions.append(button("Preview", "button small", () => showOutput(output)), link("Download MP4", output.download || output.url));
    if (output.timeline) actions.append(link("Shotcut timeline", output.timeline));
    if (output.vedit) actions.append(link("vedit project", output.vedit));
    if (output.edit) actions.append(link("Edit recipe", output.edit));
    row.append(actions);
    return row;
  }));
}

async function renderExport() {
  if (state.exporting || !state.shots.length) return;
  state.exporting = true;
  makeSequence();
  status("Rendering the sequence on this Mac…", false, true);
  try {
    const output = await api("/api/export", { shots: state.shots });
    state.exports.push(output);
    makeExports();
    showOutput(output);
    ui.dialog.showModal();
    status("Export ready to preview or download.");
  } catch (error) {
    status(error.message, true);
  } finally {
    state.exporting = false;
    makeSequence();
  }
}

async function importFiles(files) {
  if (!files.length || state.importing) return;
  state.importing = true;
  ui.picker.disabled = true;
  let latest;
  const failures = [];
  for (const [index, file] of files.entries()) {
    status("Importing " + (index + 1) + " of " + files.length + " · " + file.name, false, true);
    try {
      latest = await api("/api/import", file, file.name);
      state.assets.push(latest);
    } catch (error) {
      failures.push(file.name + " · " + error.message);
    }
  }
  if (latest) {
    stopSequence();
    chooseAsset(latest);
  }
  ui.picker.value = "";
  ui.picker.disabled = false;
  state.importing = false;
  if (failures.length) status(failures.join(" / "), true);
  else status(files.length === 1 ? "Media imported." : "Imported " + files.length + " files.");
}

async function initialize() {
  try {
    const session = await api("/api/session");
    state.storage = session.id ? "hit-studio/" + session.id + "/" + (session.draftRevision || "session") : null;
    state.assets = session.assets || [];
    state.exports = session.exports || [];
    let saved = null;
    try {
      if (state.storage) saved = JSON.parse(localStorage.getItem(state.storage));
    } catch {
      // A draft can be absent or unreadable after a storage reset.
    }
    const incoming = saved?.shots ?? session.draft;
    if (Array.isArray(incoming)) state.shots = incoming.filter(validShot);
    const firstShot = saved ? saved.shotIndex : state.shots.length ? 0 : null;
    const asset = findAsset(saved?.active || state.shots[firstShot]?.asset) || state.assets[0];
    if (asset) {
      const previous = state.shots[firstShot];
      state.active = asset.id;
      state.shotIndex = previous?.asset === asset.id ? firstShot : null;
      state.draft = previous?.asset === asset.id ? { ...previous }
        : saved?.draft?.asset === asset.id && validShot(saved.draft) ? saved.draft : defaultShot(asset);
      loadMonitor(state.draft.start);
    }
  } catch (error) {
    status(error.message, true, true);
  } finally {
    state.loaded = true;
    updatePanels();
    makeExports();
  }
}

ui.picker.addEventListener("change", () => importFiles([...ui.picker.files]));
ui.scan.addEventListener("click", scanMotion);
ui.add.addEventListener("click", addShot);
ui.export.addEventListener("click", renderExport);
el("show-exports").addEventListener("click", () => ui.dialog.showModal());
el("mark-in").addEventListener("click", () => mark("start"));
el("mark-out").addEventListener("click", () => mark("end"));
for (const input of [ui.start, ui.end, ui.stillTime]) input.addEventListener("change", applyTimes);
ui.fit.addEventListener("change", () => changeDraft({ fit: ui.fit.value }));
ui.title.addEventListener("input", () => changeDraft({ title: ui.title.value }));
ui.effect.addEventListener("change", () => {
  state.shaderEpoch = performance.now();
  changeDraft({ effect: ui.effect.value });
});
ui.strength.addEventListener("input", () => changeDraft({ strength: ui.strength.valueAsNumber }));
ui.back.addEventListener("click", () => {
  state.output = null;
  loadMonitor(state.draft?.start);
  updatePanels();
});
ui.still.addEventListener("load", updateLook);
ui.play.addEventListener("click", playPause);
ui.playSequence.addEventListener("click", () => {
  if (state.playlist) stopSequence();
  else {
    state.playlist = { index: 0, timer: null };
    playSequenceShot(0);
  }
});
ui.seek.addEventListener("input", () => {
  stopSequence();
  seekTo(ui.seek.valueAsNumber);
});
for (const event of ["loadedmetadata", "loadeddata", "timeupdate", "seeked", "play", "pause", "ended"]) {
  ui.video.addEventListener(event, () => {
    if (state.playing !== null && (ui.video.currentTime >= state.playing || ui.video.ended)) {
      state.playing = null;
      ui.video.pause();
      const playlist = state.playlist;
      if (playlist) playlist.timer = setTimeout(() => playSequenceShot(playlist.index + 1), 0);
    }
    updateTransport();
    updateShader();
  });
}
ui.video.addEventListener("error", () => {
  if (!ui.video.hidden) ui.previewNote.textContent = "This format can be scanned or exported even if this browser cannot preview it.";
});
document.addEventListener("keydown", (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey || ui.dialog.open ||
    event.target.closest("input, select, textarea, button, a")) return;
  if (event.code === "Space" && !ui.play.disabled) {
    event.preventDefault();
    playPause();
  } else if (event.key.toLowerCase() === "i") {
    mark("start");
  } else if (event.key.toLowerCase() === "o") {
    mark("end");
  }
});

initialize();
