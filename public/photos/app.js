import { api } from "./api.js";
import { createPicker } from "./picker.js";
import { batchProgress, photoHash, sendPhoto, uploadQueue } from "./upload.js";

const $ = (id) => document.getElementById(id);

let config;
let picker;
let files = [];
let albumTicket = null;
let uploading = false;
let signingOut = false;
let repeatedPhotos = 0;

function feedback(text = "", error = false) {
  $("feedback").role = error ? "alert" : "status";
  $("feedback").textContent = text;
}

async function start() {
  try {
    config = await api("/api/config");
    document.title = "Upload photos · " + config.name;
    const current = new URL(location.href);
    if (!config.user) {
      const login = new URL("/api/auth/login", current);
      login.searchParams.set("return_to", current.pathname + current.search);
      if (config.requires_reauthentication) login.searchParams.set("renew", "true");
      location.replace(login.href);
      return;
    }
    $("uploads-disabled").hidden = config.uploads_enabled;
    picker = createPicker(config, selectionChanged);
    await picker.open(current.searchParams);
    updateControls();
    $("workspace").hidden = false;
  } catch {
    $("startup-error").hidden = false;
  } finally {
    $("loading").hidden = true;
  }
}

function updateProgress() {
  $("upload-guidance").hidden = !uploading;
  $("overall-progress").hidden = !files.length || (!uploading && !albumTicket);
  if ($("overall-progress").hidden) return;
  const { percent, done } = batchProgress(files);
  $("progress-bar").value = percent;
  $("progress-label").textContent = `${percent}% · ${done} of ${files.length} complete`;
}

function updateControls() {
  $("add-photos").hidden = !picker.selected;
  const locked = uploading || !!albumTicket;
  document.querySelector(".destination-actions").hidden = locked;
  const complete = files.every((entry) => entry.outcome);
  window.onbeforeunload = uploading || !complete ? warnBeforeLeaving : null;

  const count = `${files.length} photo${files.length === 1 ? "" : "s"}`;
  $("file-heading").hidden = !files.length;
  $("file-count").textContent = count;
  $("files").disabled = locked || !config.uploads_enabled;
  $("dropzone").hidden = !!albumTicket || !config.uploads_enabled;
  $("file-list").classList.toggle("locked", !!albumTicket);
  $("clear").textContent = albumTicket ? "Start another upload" : "Clear selection";
  $("upload").hidden = !config.uploads_enabled || complete;
  $("upload").disabled = $("upload").hidden || uploading || signingOut || !picker.selected || picker.future;
  const action = albumTicket ? "Retry failed photos" : "Upload " + count;
  $("upload").textContent = uploading ? "Uploading..." : action;
  $("sign-out").disabled = uploading || signingOut;
  $("clear").disabled = uploading;
  for (const button of document.querySelectorAll(".remove")) button.disabled = locked;

  updateProgress();
}

const viewer = $("photo-viewer");
const fullPhoto = $("full-photo");
viewer.onclose = () => {
  URL.revokeObjectURL(fullPhoto.src);
  fullPhoto.removeAttribute("src");
};
viewer.onclick = (event) => {
  if (event.target === viewer) viewer.close();
};

function showThumbnail(entry) {
  const button = $("photo-preview").content.firstElementChild.cloneNode(true);
  button.setAttribute("aria-label", "Enlarge " + entry.file.name);
  const img = button.querySelector("img");
  const fallback = entry.row.querySelector(".thumb");
  img.onerror = () => button.replaceWith(fallback);
  entry.url = URL.createObjectURL(entry.preview);
  img.src = entry.url;
  button.onclick = () => {
    fullPhoto.alt = entry.file.name;
    fullPhoto.src = URL.createObjectURL(entry.file);
    viewer.showModal();
  };
  fallback.replaceWith(button);
}

function addRow(entry) {
  const row = $("photo-row").content.firstElementChild.cloneNode(true);
  entry.row = row;
  entry.detail = row.querySelector("small");
  row.querySelector(".thumb").textContent = entry.file.name.split(".").pop().toUpperCase();
  row.title = entry.file.name;
  row.querySelector("strong").textContent = entry.file.name;
  const remove = row.querySelector(".remove");
  remove.setAttribute("aria-label", "Remove " + entry.file.name);
  remove.onclick = () => {
    const neighbour = row.nextElementSibling ?? row.previousElementSibling;
    removeRow(entry);
    files = files.filter((f) => f !== entry);
    selectionChanged();
    (neighbour?.querySelector(".remove") ?? $("files")).focus();
  };
  $("file-list").append(row);
  return entry;
}

function removeRow(entry) {
  if (entry.url) URL.revokeObjectURL(entry.url);
  entry.row.remove();
}

function clearSelection() {
  if (uploading) return;
  files.forEach(removeRow);
  files = [];
  repeatedPhotos = 0;
  albumTicket = null;
  $("album-link").hidden = true;
  selectionChanged();
}

function selectionChanged() {
  feedback();
  updateControls();
}

function addFiles(incoming) {
  if (uploading || albumTicket || !config.uploads_enabled) return;
  let skipped = 0;
  for (const file of incoming) {
    const ext = "." + file.name.split(".").pop().toLowerCase();
    if (
      !config.extensions.includes(ext) ||
      !file.size ||
      file.size > config.max_file_bytes ||
      file.name.length > 255 ||
      /[\x00-\x1f/\\]/.test(file.name) ||
      files.length >= config.max_files
    ) {
      skipped++;
      continue;
    }
    files.push(addRow({ file }));
  }
  selectionChanged();
  if (skipped)
    feedback(
      `Skipped ${skipped} file(s). Choose up to ${config.max_files} JPEG, PNG, HEIC or HEIF photos, ` +
        `each up to ${config.max_file_bytes / 1048576} MiB.`,
      true,
    );
  makeThumbnails();
}

let makingThumbnails = false;
async function makeThumbnails() {
  if (makingThumbnails) return;
  makingThumbnails = true;
  try {
    // Keep only small previews and decode one original at a time.
    while (!uploading) {
      const entry = files.find((file) => file.preview === undefined);
      if (!entry) break;
      try {
        const { photoPreview } = await import("./image.js");
        entry.preview = await photoPreview(entry.file);
      } catch {
        entry.preview = null;
        continue;
      }
      if (entry.row.isConnected) showThumbnail(entry);
    }
  } finally {
    makingThumbnails = false;
  }
}
$("files").onchange = (e) => {
  addFiles(e.target.files);
  e.target.value = "";
};
$("clear").onclick = clearSelection;
const dropzone = $("dropzone");
dropzone.ondragover = (event) => {
  event.preventDefault();
  dropzone.classList.add("dragging");
};
dropzone.ondragleave = () => dropzone.classList.remove("dragging");
dropzone.ondrop = (event) => {
  event.preventDefault();
  dropzone.classList.remove("dragging");
  addFiles(event.dataTransfer.files);
};

$("upload").onclick = async () => {
  if (uploading || signingOut) return;
  uploading = true;
  updateControls();

  let lock;
  function keepAwake() {
    if (document.hidden || !navigator.wakeLock || lock) return;
    lock = navigator.wakeLock.request("screen").then((sentinel) => {
      sentinel.addEventListener("release", () => { lock = null; }, { once: true });
      return sentinel;
    }).catch(() => { lock = null; });
  }
  document.addEventListener("visibilitychange", keepAwake);
  keepAwake();
  try {
    await uploadBatch();
  } catch (error) {
    feedback(error.message, true);
  } finally {
    uploading = false;
    document.removeEventListener("visibilitychange", keepAwake);
    lock?.then((sentinel) => sentinel?.release());
    updateControls();
    makeThumbnails();
  }
};

function duplicateStatus(result) {
  if (!result.current_album) return "Already in this album";
  const status = document.createElement("span");
  const link = document.createElement("a");
  link.textContent = result.current_album;
  link.href = result.current_url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  status.append("Already in ", link);
  return status;
}

async function prepareBatch() {
  feedback("Preparing photos...");
  await uploadQueue(files, async (entry) => {
    entry.sha256 ??= await photoHash(entry.file);
  });
  const seen = new Set();
  files = files.filter((entry) => {
    if (seen.has(entry.sha256)) {
      removeRow(entry);
      repeatedPhotos++;
      return false;
    }
    seen.add(entry.sha256);
    return true;
  });

  const selected = picker.selected;
  const query = selected.id ? `?event_year=${selected.year}` : "";
  const result = await api("/api/uploads/batch" + query, {
    event_id: selected.id,
    existing: selected.existing,
    album: selected.album,
    photos: files.map((e) => ({ name: e.file.name, size: e.file.size })),
  });
  albumTicket = result.album;
  updateControls();
  return result.access;
}

async function uploadBatch() {
  async function renewAccess() {
    const result = await api("/api/uploads/resume", { album: albumTicket });
    return result.access;
  }

  if (albumTicket) feedback("Checking upload access...");
  let access = albumTicket ? renewAccess() : prepareBatch();
  await access;

  async function requestUpload(body) {
    const current = access;
    const token = await current;
    try {
      return await api("/api/uploads/start", body, token);
    } catch (error) {
      if (!error.accessExpired) throw error;
      // Both upload workers can receive the same expiry response.
      if (current === access) access = renewAccess();
      return api("/api/uploads/start", body, await access);
    }
  }

  await uploadQueue(files, async (entry, index) => {
    if (entry.outcome) return;
    try {
      entry.detail.textContent = "Preparing...";
      const result = await uploadPhoto(entry, index, requestUpload);
      if (!result.verified) throw new Error("Drive did not verify this file.");
      entry.outcome = result.duplicate ? "duplicate" : "uploaded";
      entry.detail.replaceChildren(result.duplicate ? duplicateStatus(result) : "Uploaded and verified");
      $("album-link").href = result.folder_url;
      $("album-link").hidden = false;
    } catch (error) {
      entry.detail.textContent = error.message;
    }
    entry.row.classList.toggle("attention", !entry.outcome);
    updateProgress();
  });
  uploadSummary();
}

async function uploadPhoto(entry, index, requestUpload) {
  const complete = () => api("/api/uploads/complete", { receipt: entry.receipt });
  if (entry.receipt) {
    // A lost response can leave a finished upload waiting for verification.
    try {
      return await complete();
    } catch (error) {
      if (error.status !== 409) throw error;
    }
  }
  const { preparePhoto } = await import("./image.js");
  const copy = await preparePhoto(entry.file);
  const session = await requestUpload({
    album: albumTicket,
    photo: { name: entry.file.name.replace(/\.[^.]+$/, ".jpg"), size: copy.size },
    original_sha256: entry.sha256,
    sha256: await photoHash(copy),
    index,
  });
  if (session.duplicate) return session;
  if (!session.receipt) throw new Error("Drive upload receipt missing. Please retry.");
  entry.row.title = session.name || entry.file.name;
  entry.receipt = session.receipt;
  entry.progress = 0;
  await sendPhoto(session.url, copy, (fraction) => {
    entry.progress = fraction;
    updateProgress();
    entry.detail.textContent = `Uploading ${Math.round(100 * fraction)}%`;
  });
  entry.detail.textContent = "Verifying...";
  return complete();
}

function uploadSummary() {
  const counts = { uploaded: 0, duplicate: repeatedPhotos, failed: 0 };
  for (const { outcome } of files) counts[outcome || "failed"]++;
  const { uploaded, duplicate, failed } = counts;
  const messages = [`${uploaded} uploaded.`];
  if (duplicate) messages.push(`${duplicate} duplicate${duplicate === 1 ? "" : "s"} skipped.`);
  if (failed) messages.push(`${failed} failed.`);
  feedback(messages.join(" "), !!failed);
}

$("sign-out").onclick = async () => {
  $("sign-out-error").textContent = "";
  signingOut = true;
  updateControls();
  try {
    await api("/api/auth/logout", {});
    location.replace("/");
  } catch {
    $("sign-out-error").textContent = "Sign-out failed. Please try again.";
    signingOut = false;
    updateControls();
  }
};

function warnBeforeLeaving(event) {
  event.preventDefault();
  event.returnValue = "";
}

start();
