const $ = (id) => document.getElementById(id);

const state = {
  view: "library",
  projects: [],
  project: null,
  scenes: [],
  sceneId: null,
  cameras: [],
  camera: null,
  selectedFrameId: null,
  inspecting: false,
  playing: false,
  playTimer: null,
  playIndex: 0,
  onionOn: true,
  onionCount: 2,
  onionOpacity: 0.45,
  onionMode: "overlay",
  guide: "thirds",
  mirror: false,
  safe: false,
  loop: false,
  shortPlay: true,
  countdown: false,
  fps: 12,
  undo: [],
  liveReady: false,
  capturing: false,
  reviewScope: "film",
  reviewFrames: [],
  reviewIndex: 0,
  reviewPlaying: false,
  reviewTimer: null,
};

const onionCache = new Map();
const ONION_CACHE_LIMIT = 24;
let drawStarted = false;
let livePumping = false;
let liveBlobUrl = null;
let lastLivePump = 0;

function scene() {
  return state.scenes.find((item) => item.id === state.sceneId) || null;
}

function frames() {
  return scene()?.frames || [];
}

function selectedIndex() {
  return frames().findIndex((frame) => frame.id === state.selectedFrameId);
}

function toast(message) {
  const el = $("toast");
  el.hidden = false;
  el.textContent = message;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => {
    el.hidden = true;
  }, 2400);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const type = response.headers.get("content-type") || "";
  const payload = type.includes("application/json") ? await response.json() : null;
  if (!response.ok || (payload && payload.ok === false)) {
    throw new Error((payload && payload.error) || `Request failed (${response.status})`);
  }
  return payload;
}

function jsonBody(data) {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data || {}),
  };
}

function setView(view) {
  state.view = view;
  $("library-view").hidden = view !== "library";
  $("studio-view").hidden = view !== "studio";
  $("review-view").hidden = view !== "review";
  $("btn-review").hidden = view === "library";
  $("btn-export").hidden = view === "library";
  $("topbar-context").textContent =
    view === "library"
      ? "Library"
      : `${state.project?.title || "Film"} · ${scene()?.title || "Scene"}`;
}

function clickSound() {
  const ctx = clickSound.ctx || new AudioContext();
  clickSound.ctx = ctx;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.frequency.value = 880;
  gain.gain.value = 0.04;
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start();
  gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.08);
  osc.stop(ctx.currentTime + 0.09);
}

async function loadLibrary() {
  const data = await api("/api/projects");
  state.projects = data.projects;
  renderLibrary();
}

function renderLibrary() {
  const grid = $("project-grid");
  grid.innerHTML = "";
  if (!state.projects.length) {
    const empty = document.createElement("div");
    empty.className = "empty-card";
    empty.textContent = "No films yet. Start one and shoot the first frame.";
    grid.appendChild(empty);
    return;
  }
  for (const project of state.projects) {
    const card = document.createElement("article");
    card.className = "project-card";
    card.innerHTML = `
      <div class="project-cover" style="${project.cover ? `background-image:url('${project.cover}?t=${Date.now()}')` : ""}"></div>
      <div class="project-body">
        <h3></h3>
        <p></p>
        <div class="project-actions">
          <button class="ghost" data-act="rename" type="button">Rename</button>
          <button class="ghost danger" data-act="delete" type="button">Delete</button>
        </div>
      </div>`;
    card.querySelector("h3").textContent = project.title;
    card.querySelector("p").textContent = `${project.scenes.length} scenes · ${project.frame_count} frames · ${project.duration}s`;
    card.addEventListener("click", (event) => {
      const act = event.target.dataset.act;
      if (act === "rename") {
        event.stopPropagation();
        renameProject(project);
        return;
      }
      if (act === "delete") {
        event.stopPropagation();
        deleteProject(project);
        return;
      }
      openProject(project.id);
    });
    grid.appendChild(card);
  }
}

function openModal({ title, body, confirm = "Save" }) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = body;
  $("modal-confirm").textContent = confirm;
  $("modal").returnValue = "cancel";
  $("modal").showModal();
  const first = $("modal-body").querySelector("input, textarea");
  if (first) first.focus();
  return new Promise((resolve) => {
    $("modal").addEventListener(
      "close",
      () => resolve($("modal").returnValue === "ok"),
      { once: true }
    );
  });
}

async function createProject() {
  const ok = await openModal({
    title: "New film",
    confirm: "Create",
    body: `
      <label>Title <input id="modal-title-input" value="Untitled Film"></label>
      <label>Logline <textarea id="modal-logline" rows="3" placeholder="A small story in pictures."></textarea></label>`,
  });
  if (!ok) return;
  const title = $("modal-title-input")?.value || "Untitled Film";
  const logline = $("modal-logline")?.value || "";
  const data = await api("/api/projects", jsonBody({ title, logline }));
  await openProject(data.project.id);
}

async function renameProject(project) {
  const pending = openModal({
    title: "Rename film",
    body: `<label>Title <input id="modal-title-input"></label>`,
  });
  $("modal-title-input").value = project.title;
  const ok = await pending;
  if (!ok) return;
  const title = $("modal-title-input").value.trim();
  if (!title) return;
  await api(`/api/projects/${project.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
  await loadLibrary();
}

async function deleteProject(project) {
  const pending = openModal({
    title: "Delete film?",
    confirm: "Delete",
    body: `<p>This removes every scene and frame in <b id="modal-delete-name"></b>.</p>`,
  });
  $("modal-delete-name").textContent = project.title;
  const ok = await pending;
  if (!ok) return;
  await api(`/api/projects/${project.id}`, { method: "DELETE" });
  await loadLibrary();
}

async function openProject(projectId) {
  const data = await api(`/api/projects/${projectId}`);
  state.project = data.project;
  state.scenes = data.scenes;
  state.sceneId = data.project.scene_order[0];
  state.selectedFrameId = frames().at(-1)?.id || null;
  state.inspecting = false;
  state.fps = data.project.fps || 12;
  $("fps-select").value = String(state.fps);
  $("review-fps").value = String(state.fps);
  $("project-logline").value = data.project.logline || "";
  $("scene-notes").value = scene()?.notes || "";
  setView("studio");
  renderStudio();
  showLastFramePreview();
  await startCamera();
  if (!drawStarted) {
    drawStarted = true;
    requestAnimationFrame(drawLoop);
  }
}

async function refreshProject() {
  if (!state.project) return;
  const data = await api(`/api/projects/${state.project.id}`);
  state.project = data.project;
  state.scenes = data.scenes;
  if (!state.scenes.some((item) => item.id === state.sceneId)) {
    state.sceneId = state.project.scene_order[0];
  }
  $("scene-notes").value = scene()?.notes || "";
  renderStudio();
}

function renderStudio() {
  renderScenes();
  renderFilmstrip();
  renderLastFrames();
  renderStats();
  $("topbar-context").textContent = `${state.project.title} · ${scene()?.title || "Scene"}`;
}

function renderScenes() {
  const list = $("scene-list");
  list.innerHTML = "";
  for (const item of state.scenes) {
    const button = document.createElement("button");
    button.className = `scene-item${item.id === state.sceneId ? " active" : ""}`;
    button.type = "button";
    const last = item.frames.at(-1);
    button.innerHTML = `${last ? `<img alt="" src="${last.thumb}" loading="lazy" decoding="async">` : `<div class="scene-ph"></div>`}
      <div><strong></strong><span></span></div>`;
    button.querySelector("strong").textContent = item.title;
    button.querySelector("span").textContent = `${item.frames.length} frames`;
    button.addEventListener("click", () => switchScene(item.id));
    button.addEventListener("dblclick", () => renameScene(item));
    list.appendChild(button);
  }
}

async function switchScene(sceneId) {
  await saveNotes();
  state.sceneId = sceneId;
  state.selectedFrameId = frames().at(-1)?.id || null;
  state.inspecting = false;
  $("scene-notes").value = scene()?.notes || "";
  renderStudio();
}

async function renameScene(item) {
  const pending = openModal({
    title: "Rename scene",
    body: `<label>Title <input id="modal-title-input"></label>
           <p><button class="ghost danger" id="modal-delete-scene" type="button">Delete scene</button></p>`,
  });
  $("modal-title-input").value = item.title;
  $("modal-delete-scene").addEventListener("click", async () => {
    $("modal").close("cancel");
    if (state.scenes.length < 2) {
      toast("A film needs at least one scene");
      return;
    }
    await api(`/api/projects/${state.project.id}/scenes/${item.id}`, { method: "DELETE" });
    await refreshProject();
  });
  const ok = await pending;
  const title = $("modal-title-input")?.value.trim();
  if (ok && title) {
    await api(`/api/projects/${state.project.id}/scenes/${item.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    await refreshProject();
  }
}

async function addScene() {
  const data = await api(`/api/projects/${state.project.id}/scenes`, jsonBody({}));
  await refreshProject();
  await switchScene(data.scene.id);
}

function renderFilmstrip() {
  const strip = $("filmstrip");
  strip.innerHTML = "";
  frames().forEach((frame, index) => {
    const shot = document.createElement("article");
    shot.className = `shot${frame.id === state.selectedFrameId ? " active" : ""}`;
    shot.draggable = true;
    shot.dataset.id = frame.id;
    shot.innerHTML = `<img alt="" src="${frame.thumb}" decoding="async"><footer><span></span><span></span></footer>`;
    shot.querySelector("footer span").textContent = String(index + 1).padStart(2, "0");
    shot.querySelectorAll("footer span")[1].textContent = frame.kind === "title" ? "title" : "";
    if (frame.hold > 1) {
      const hold = document.createElement("div");
      hold.className = "hold";
      hold.textContent = `×${frame.hold}`;
      shot.appendChild(hold);
    }
    shot.addEventListener("click", () => inspectFrame(frame.id));
    shot.addEventListener("dragstart", (event) => {
      event.dataTransfer.setData("text/plain", frame.id);
    });
    shot.addEventListener("dragover", (event) => event.preventDefault());
    shot.addEventListener("drop", async (event) => {
      event.preventDefault();
      const fromId = event.dataTransfer.getData("text/plain");
      await reorderFrames(fromId, frame.id);
    });
    strip.appendChild(shot);
  });
  const active = strip.querySelector(".shot.active");
  if (active) active.scrollIntoView({ inline: "center", block: "nearest" });
}

async function reorderFrames(fromId, toId) {
  if (fromId === toId) return;
  const order = frames().map((frame) => frame.id);
  const from = order.indexOf(fromId);
  const to = order.indexOf(toId);
  if (from < 0 || to < 0) return;
  order.splice(to, 0, order.splice(from, 1)[0]);
  await api(`/api/projects/${state.project.id}/scenes/${state.sceneId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ frame_order: order }),
  });
  await refreshProject();
}

function renderLastFrames() {
  const box = $("last-frames");
  box.innerHTML = "";
  const recent = frames().slice(-3).reverse();
  if (!recent.length) {
    box.innerHTML = `<p class="lede" style="font-size:13px">Capture a frame and it will land here.</p>`;
    return;
  }
  recent.forEach((frame, offset) => {
    const figure = document.createElement("figure");
    figure.innerHTML = `<img alt="" src="${frame.thumb}" decoding="async"><figcaption></figcaption>`;
    figure.querySelector("figcaption").textContent = offset === 0 ? "Latest frame" : `${offset} frame${offset > 1 ? "s" : ""} ago`;
    figure.addEventListener("click", () => inspectFrame(frame.id));
    box.appendChild(figure);
  });
}

function renderStats() {
  const list = frames();
  const exposures = list.reduce((sum, frame) => sum + (frame.hold || 1), 0);
  $("scene-stats").innerHTML = `
    <div><span>Frames</span><b>${list.length}</b></div>
    <div><span>Exposures</span><b>${exposures}</b></div>
    <div><span>Duration</span><b>${(exposures / state.fps).toFixed(1)}s</b></div>
    <div><span>Film frames</span><b>${state.project.frame_count}</b></div>`;
  $("hud-frame").textContent = `Frame ${list.length}`;
  $("hud-time").textContent = `${(exposures / state.fps).toFixed(1)}s`;
  $("hud-onion").textContent = state.onionOn ? `Onion ${state.onionCount}` : "Onion off";
}

function inspectFrame(frameId) {
  stopPlayback();
  state.selectedFrameId = frameId;
  state.inspecting = true;
  $("stage-mode-label").textContent = "Inspecting frame";
  renderFilmstrip();
}

function goLive() {
  stopPlayback();
  state.inspecting = false;
  state.selectedFrameId = frames().at(-1)?.id || null;
  $("stage-mode-label").textContent = "Live camera";
  renderFilmstrip();
}

async function startCamera() {
  $("camera-error").hidden = true;
  const select = $("camera-select");
  const status = await api("/api/status");
  state.cameras = status.cameras.filter((cam) => cam.capture);
  select.innerHTML = "";
  for (const cam of state.cameras) {
    const option = document.createElement("option");
    option.value = cam.id;
    option.textContent = cam.name.split(":")[0].trim() || cam.name;
    select.appendChild(option);
  }
  const preferred = state.cameras.find((cam) => cam.preferred) || state.cameras[0];
  if (preferred) select.value = preferred.id;
  const [width, height] = $("camera-size").value.split("x").map(Number);
  try {
    const data = await api("/api/camera/start", jsonBody({ device: select.value, width, height }));
    state.camera = data.camera;
    state.liveReady = true;
    pumpLiveFrame();
  } catch (error) {
    $("camera-error").hidden = false;
    $("camera-error").textContent = error.message;
    state.liveReady = false;
  }
}

function loadOnion(url) {
  if (onionCache.has(url)) return onionCache.get(url);
  const image = new Image();
  image.decoding = "async";
  image.src = url;
  onionCache.set(url, image);
  if (onionCache.size > ONION_CACHE_LIMIT) {
    const oldest = onionCache.keys().next().value;
    onionCache.delete(oldest);
  }
  return image;
}

function showLastFramePreview() {
  const last = frames().at(-1);
  const feed = $("live-feed");
  if (!last || !feed) return;
  feed.hidden = false;
  feed.src = last.url;
}

function pumpLiveFrame() {
  const now = performance.now();
  if (livePumping || !state.liveReady || state.view !== "studio") return;
  if (state.playing || state.inspecting) return;
  if (now - lastLivePump < 50) return;
  lastLivePump = now;
  livePumping = true;
  const feed = $("live-feed");
  const next = new Image();
  next.onload = () => {
    if (!state.playing && !state.inspecting) feed.src = next.src;
    livePumping = false;
  };
  next.onerror = () => {
    livePumping = false;
  };
  next.src = `/live.jpg?ts=${Date.now()}`;
}

function drawGuides(ctx, width, height) {
  ctx.save();
  ctx.strokeStyle = "rgba(243, 230, 208, 0.35)";
  ctx.lineWidth = 1;
  if (state.guide === "thirds" || state.guide === "grid") {
    const steps = state.guide === "grid" ? 8 : 3;
    for (let i = 1; i < steps; i += 1) {
      const x = (width * i) / steps;
      const y = (height * i) / steps;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }
  }
  if (state.guide === "cross") {
    ctx.beginPath();
    ctx.moveTo(width / 2, 0);
    ctx.lineTo(width / 2, height);
    ctx.moveTo(0, height / 2);
    ctx.lineTo(width, height / 2);
    ctx.stroke();
  }
  if (state.safe) {
    ctx.strokeStyle = "rgba(224, 161, 74, 0.7)";
    ctx.strokeRect(width * 0.05, height * 0.05, width * 0.9, height * 0.9);
  }
  ctx.restore();
}

function drawImageCover(ctx, image, width, height) {
  if (!image || !image.complete || !image.naturalWidth) return false;
  ctx.drawImage(image, 0, 0, width, height);
  return true;
}

function onionSources() {
  const list = frames();
  if (!state.onionOn || state.onionCount <= 0 || !list.length) return [];
  if (state.inspecting) {
    const index = selectedIndex();
    return list.slice(Math.max(0, index - state.onionCount), index);
  }
  return list.slice(-state.onionCount);
}

function drawLoop() {
  if (state.view === "studio") {
    if (!state.playing && !state.inspecting) pumpLiveFrame();
    drawStage();
  }
  if (state.view === "review") drawReview();
  requestAnimationFrame(drawLoop);
}

function drawStage() {
  const canvas = $("stage");
  const ctx = canvas.getContext("2d");
  const feed = $("live-feed");
  const width = state.camera?.width || feed.naturalWidth || 1280;
  const height = state.camera?.height || feed.naturalHeight || 720;
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  feed.classList.toggle("mirrored", Boolean(state.mirror && !state.inspecting && !state.playing));
  feed.hidden = false;
  if (!feed.getAttribute("src")) showLastFramePreview();

  ctx.save();
  if (state.mirror && !state.inspecting && !state.playing) {
    ctx.translate(width, 0);
    ctx.scale(-1, 1);
  }
  ctx.clearRect(0, 0, width, height);
  if (state.playing || state.inspecting) {
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, width, height);
  }

  if (state.playing) {
    const frame = frames()[state.playIndex];
    if (frame) drawImageCover(ctx, loadOnion(frame.url), width, height);
  } else if (state.inspecting) {
    const frame = frames()[selectedIndex()];
    if (frame) drawImageCover(ctx, loadOnion(frame.url), width, height);
  }

  const skins = onionSources();
  skins.forEach((frame, index) => {
    const image = loadOnion(frame.url);
    if (!image.complete || !image.naturalWidth) return;
    const weight = (index + 1) / skins.length;
    ctx.save();
    if (state.onionMode === "difference") {
      ctx.globalCompositeOperation = "difference";
      ctx.globalAlpha = Math.min(1, state.onionOpacity + 0.2);
    } else {
      ctx.globalAlpha = state.onionOpacity * weight;
    }
    ctx.drawImage(image, 0, 0, width, height);
    ctx.restore();
  });
  ctx.restore();
  if (!state.playing) drawGuides(ctx, width, height);
}

async function captureFrame() {
  if (state.capturing || state.view !== "studio") return;
  state.capturing = true;
  try {
    if (state.countdown) {
      $("countdown").hidden = false;
      for (const n of [3, 2, 1]) {
        $("countdown").textContent = String(n);
        await new Promise((resolve) => setTimeout(resolve, 700));
      }
      $("countdown").hidden = true;
    }
    goLive();
    const data = await api(
      `/api/projects/${state.project.id}/scenes/${state.sceneId}/capture`,
      { method: "POST" }
    );
    state.undo.push(data.frame.id);
    $("flash").hidden = false;
    setTimeout(() => {
      $("flash").hidden = true;
    }, 180);
    clickSound();
    await refreshProject();
    state.selectedFrameId = data.frame.id;
    if (state.shortPlay && frames().length > 1) {
      await shortPlay();
    } else {
      goLive();
    }
  } catch (error) {
    toast(error.message);
  } finally {
    state.capturing = false;
    $("countdown").hidden = true;
  }
}

async function shortPlay() {
  const list = frames();
  const start = Math.max(0, list.length - 8);
  state.playing = true;
  $("stage-mode-label").textContent = "Short play";
  for (let i = start; i < list.length; i += 1) {
    state.playIndex = i;
    const hold = list[i].hold || 1;
    await new Promise((resolve) => setTimeout(resolve, (1000 / state.fps) * hold));
  }
  state.playing = false;
  goLive();
}

function playScene() {
  if (!frames().length) return;
  if (state.playing) {
    stopPlayback();
    return;
  }
  state.playing = true;
  state.inspecting = false;
  state.playIndex = Math.max(0, selectedIndex());
  $("btn-play").textContent = "Stop";
  $("stage-mode-label").textContent = "Playing scene";
  const tick = () => {
    if (!state.playing) return;
    const list = frames();
    state.playIndex += 1;
    if (state.playIndex >= list.length) {
      if (state.loop) state.playIndex = 0;
      else {
        stopPlayback();
        return;
      }
    }
    const hold = list[state.playIndex]?.hold || 1;
    state.playTimer = setTimeout(tick, (1000 / state.fps) * hold);
  };
  const hold = frames()[state.playIndex]?.hold || 1;
  state.playTimer = setTimeout(tick, (1000 / state.fps) * hold);
}

function stopPlayback() {
  state.playing = false;
  clearTimeout(state.playTimer);
  $("btn-play").textContent = "Play";
  if (state.view === "studio") {
    $("stage-mode-label").textContent = state.inspecting ? "Inspecting frame" : "Live camera";
  }
}

function stepFrame(delta) {
  const list = frames();
  if (!list.length) return;
  stopPlayback();
  let index = selectedIndex();
  if (index < 0) index = list.length - 1;
  index = Math.min(list.length - 1, Math.max(0, index + delta));
  inspectFrame(list[index].id);
}

async function undoCapture() {
  const frameId = state.undo.pop();
  if (!frameId) {
    toast("Nothing to undo");
    return;
  }
  await api(
    `/api/projects/${state.project.id}/scenes/${state.sceneId}/delete-frames`,
    jsonBody({ ids: [frameId] })
  );
  await refreshProject();
  goLive();
}

async function deleteSelected() {
  const frame = frames()[selectedIndex()];
  if (!frame) return;
  await api(
    `/api/projects/${state.project.id}/scenes/${state.sceneId}/delete-frames`,
    jsonBody({ ids: [frame.id] })
  );
  await refreshProject();
  goLive();
}

async function duplicateSelected() {
  const frame = frames()[selectedIndex()] || frames().at(-1);
  if (!frame) return;
  await api(
    `/api/projects/${state.project.id}/scenes/${state.sceneId}/frames/${frame.id}/duplicate`,
    { method: "POST" }
  );
  await refreshProject();
}

async function holdSelected() {
  const frame = frames()[selectedIndex()] || frames().at(-1);
  if (!frame) return;
  await api(`/api/projects/${state.project.id}/scenes/${state.sceneId}/frames/${frame.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ hold: (frame.hold || 1) * 2 }),
  });
  await refreshProject();
}

async function addTitleCard() {
  const ok = await openModal({
    title: "Title card",
    confirm: "Add card",
    body: `
      <label>Title <input id="modal-title-input" value="${state.project.title}"></label>
      <label>Subtitle <input id="modal-sub-input" placeholder="A Lantern film"></label>
      <label>Hold frames <input id="modal-hold-input" type="number" min="1" max="120" value="24"></label>`,
  });
  if (!ok) return;
  await api(
    `/api/projects/${state.project.id}/scenes/${state.sceneId}/title`,
    jsonBody({
      title: $("modal-title-input").value,
      subtitle: $("modal-sub-input").value,
      hold: Number($("modal-hold-input").value || 24),
    })
  );
  await refreshProject();
}

async function importStills(files) {
  for (const file of files) {
    const buffer = await file.arrayBuffer();
    await api(`/api/projects/${state.project.id}/scenes/${state.sceneId}/import`, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: buffer,
    });
  }
  await refreshProject();
  toast(`Imported ${files.length} still${files.length === 1 ? "" : "s"}`);
}

async function saveNotes() {
  if (!state.project || !state.sceneId) return;
  await api(`/api/projects/${state.project.id}/scenes/${state.sceneId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notes: $("scene-notes").value }),
  });
  await api(`/api/projects/${state.project.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ logline: $("project-logline").value, fps: state.fps }),
  });
}

async function exportFilm() {
  try {
    toast("Exporting…");
    const data = await api(
      `/api/projects/${state.project.id}/export`,
      jsonBody({ fps: state.fps, scene_id: state.view === "review" && state.reviewScope === "scene" ? state.sceneId : null })
    );
    toast(`Saved ${data.path}`);
    window.open(data.url, "_blank");
  } catch (error) {
    toast(error.message);
  }
}

function collectReviewFrames(scope) {
  const scenes = scope === "scene" ? [scene()] : state.scenes;
  const list = [];
  for (const item of scenes) {
    for (const frame of item.frames) {
      const hold = frame.hold || 1;
      for (let i = 0; i < hold; i += 1) list.push(frame);
    }
  }
  return list;
}

async function openReview() {
  await saveNotes();
  stopPlayback();
  state.reviewScope = "film";
  state.reviewFrames = collectReviewFrames("film");
  state.reviewIndex = 0;
  $("review-scrub").max = String(Math.max(0, state.reviewFrames.length - 1));
  $("review-scrub").value = "0";
  setView("review");
  renderReviewScenes();
  drawReview();
}

function renderReviewScenes() {
  const box = $("review-scenes");
  box.innerHTML = "";
  for (const item of state.scenes) {
    const card = document.createElement("button");
    card.className = "scene-item";
    card.type = "button";
    const last = item.frames[0];
    card.innerHTML = `${last ? `<img alt="" src="${last.thumb}">` : `<div class="scene-ph"></div>`}
      <div><strong></strong><span></span></div>`;
    card.querySelector("strong").textContent = item.title;
    card.querySelector("span").textContent = item.notes || `${item.frames.length} frames`;
    card.addEventListener("click", () => switchScene(item.id).then(openReview));
    box.appendChild(card);
  }
}

function drawReview() {
  const canvas = $("review-canvas");
  const ctx = canvas.getContext("2d");
  const frame = state.reviewFrames[state.reviewIndex];
  const width = state.project?.width || 1280;
  const height = state.project?.height || 720;
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  canvas.style.width = "";
  canvas.style.height = "";
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, width, height);
  if (frame) drawImageCover(ctx, loadOnion(frame.url), width, height);
  $("review-readout").textContent = `${state.reviewFrames.length ? state.reviewIndex + 1 : 0} / ${state.reviewFrames.length}`;
}

function playReview() {
  if (state.reviewPlaying) {
    state.reviewPlaying = false;
    clearTimeout(state.reviewTimer);
    $("btn-review-play").textContent = "Play film";
    return;
  }
  if (!state.reviewFrames.length) return;
  state.reviewPlaying = true;
  $("btn-review-play").textContent = "Stop";
  const tick = () => {
    if (!state.reviewPlaying) return;
    state.reviewIndex += 1;
    if (state.reviewIndex >= state.reviewFrames.length) {
      state.reviewIndex = 0;
      state.reviewPlaying = false;
      $("btn-review-play").textContent = "Play film";
      drawReview();
      return;
    }
    $("review-scrub").value = String(state.reviewIndex);
    drawReview();
    state.reviewTimer = setTimeout(tick, 1000 / state.fps);
  };
  state.reviewTimer = setTimeout(tick, 1000 / state.fps);
}

function showShortcuts() {
  openModal({
    title: "Shortcuts",
    confirm: "Close",
    body: `
      <p><b>Space</b> capture &nbsp; <b>P</b> play &nbsp; <b>L</b> live</p>
      <p><b>← →</b> step frames &nbsp; <b>O</b> onion &nbsp; <b>G</b> guides</p>
      <p><b>M</b> mirror &nbsp; <b>Delete</b> remove frame &nbsp; <b>Ctrl+Z</b> undo</p>
      <p>Double-click a scene to rename it. Drag frames to reorder.</p>`,
  });
}

function bind() {
  $("brand-home").addEventListener("click", async () => {
    stopPlayback();
    await saveNotes().catch(() => {});
    await api("/api/camera/stop", { method: "POST" }).catch(() => {});
    setView("library");
    await loadLibrary();
  });
  $("btn-new-project").addEventListener("click", () => createProject().catch((err) => toast(err.message)));
  $("btn-add-scene").addEventListener("click", () => addScene().catch((err) => toast(err.message)));
  $("btn-capture").addEventListener("click", captureFrame);
  $("btn-live").addEventListener("click", goLive);
  $("btn-play").addEventListener("click", playScene);
  $("btn-prev").addEventListener("click", () => stepFrame(-1));
  $("btn-next").addEventListener("click", () => stepFrame(1));
  $("btn-undo").addEventListener("click", () => undoCapture().catch((err) => toast(err.message)));
  $("btn-duplicate").addEventListener("click", () => duplicateSelected().catch((err) => toast(err.message)));
  $("btn-hold").addEventListener("click", () => holdSelected().catch((err) => toast(err.message)));
  $("btn-delete-frame").addEventListener("click", () => deleteSelected().catch((err) => toast(err.message)));
  $("btn-title").addEventListener("click", () => addTitleCard().catch((err) => toast(err.message)));
  $("btn-import").addEventListener("click", () => $("import-input").click());
  $("import-input").addEventListener("change", (event) => {
    importStills([...event.target.files]).catch((err) => toast(err.message));
    event.target.value = "";
  });
  $("btn-restart-camera").addEventListener("click", () => startCamera());
  $("camera-select").addEventListener("change", () => startCamera());
  $("camera-size").addEventListener("change", () => startCamera());
  $("btn-review").addEventListener("click", () => openReview().catch((err) => toast(err.message)));
  $("btn-review-back").addEventListener("click", () => {
    state.reviewPlaying = false;
    setView("studio");
    goLive();
  });
  $("btn-review-play").addEventListener("click", playReview);
  $("btn-review-scene").addEventListener("click", () => {
    state.reviewScope = state.reviewScope === "film" ? "scene" : "film";
    state.reviewFrames = collectReviewFrames(state.reviewScope);
    state.reviewIndex = 0;
    $("review-scrub").max = String(Math.max(0, state.reviewFrames.length - 1));
    $("btn-review-scene").textContent = state.reviewScope === "film" ? "This scene only" : "Whole film";
    drawReview();
  });
  $("review-scrub").addEventListener("input", () => {
    state.reviewIndex = Number($("review-scrub").value);
    drawReview();
  });
  $("btn-export").addEventListener("click", exportFilm);
  $("btn-shortcuts").addEventListener("click", showShortcuts);
  $("fps-select").addEventListener("change", async () => {
    state.fps = Number($("fps-select").value);
    $("review-fps").value = String(state.fps);
    renderStats();
    await saveNotes();
  });
  $("review-fps").addEventListener("change", () => {
    state.fps = Number($("review-fps").value);
    $("fps-select").value = String(state.fps);
  });
  $("onion-count").addEventListener("input", () => {
    state.onionCount = Number($("onion-count").value);
    $("onion-count-label").textContent = String(state.onionCount);
    renderStats();
  });
  $("onion-opacity").addEventListener("input", () => {
    state.onionOpacity = Number($("onion-opacity").value) / 100;
    $("onion-opacity-label").textContent = `${$("onion-opacity").value}%`;
  });
  $("chk-onion").addEventListener("change", () => {
    state.onionOn = $("chk-onion").checked;
    renderStats();
  });
  $("chk-mirror").addEventListener("change", () => {
    state.mirror = $("chk-mirror").checked;
  });
  $("chk-safe").addEventListener("change", () => {
    state.safe = $("chk-safe").checked;
  });
  $("chk-loop").addEventListener("change", () => {
    state.loop = $("chk-loop").checked;
  });
  $("chk-shortplay").addEventListener("change", () => {
    state.shortPlay = $("chk-shortplay").checked;
  });
  $("chk-countdown").addEventListener("change", () => {
    state.countdown = $("chk-countdown").checked;
  });
  $("onion-mode").addEventListener("click", (event) => {
    const mode = event.target.dataset.mode;
    if (!mode) return;
    state.onionMode = mode;
    [...$("onion-mode").children].forEach((btn) => btn.classList.toggle("active", btn.dataset.mode === mode));
  });
  $("guide-mode").addEventListener("click", (event) => {
    const guide = event.target.dataset.guide;
    if (!guide) return;
    state.guide = guide;
    [...$("guide-mode").children].forEach((btn) => btn.classList.toggle("active", btn.dataset.guide === guide));
  });
  $("scene-notes").addEventListener("change", () => saveNotes().catch((err) => toast(err.message)));
  $("project-logline").addEventListener("change", () => saveNotes().catch((err) => toast(err.message)));

  window.addEventListener("keydown", (event) => {
    if (event.target.matches("input, textarea, select")) return;
    if (state.view === "library") return;
    if (event.code === "Space") {
      event.preventDefault();
      if (state.view === "studio") captureFrame();
    } else if (event.key === "p" || event.key === "P") {
      if (state.view === "review") playReview();
      else playScene();
    } else if (event.key === "l" || event.key === "L") {
      goLive();
    } else if (event.key === "o" || event.key === "O") {
      state.onionOn = !state.onionOn;
      $("chk-onion").checked = state.onionOn;
    } else if (event.key === "g" || event.key === "G") {
      const order = ["off", "thirds", "grid", "cross"];
      state.guide = order[(order.indexOf(state.guide) + 1) % order.length];
    } else if (event.key === "m" || event.key === "M") {
      state.mirror = !state.mirror;
      $("chk-mirror").checked = state.mirror;
    } else if (event.key === "ArrowLeft") {
      stepFrame(-1);
    } else if (event.key === "ArrowRight") {
      stepFrame(1);
    } else if (event.key === "Delete" || event.key === "Backspace") {
      deleteSelected().catch((err) => toast(err.message));
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      undoCapture().catch((err) => toast(err.message));
    }
  });
}

bind();
drawStarted = true;
requestAnimationFrame(drawLoop);
loadLibrary()
  .then(() => {
    const projectId = new URLSearchParams(location.search).get("project");
    if (projectId) return openProject(projectId);
  })
  .catch((error) => toast(error.message));
