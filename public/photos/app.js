import { api, photoRequest } from "./api.js";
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
  if (!uploading) return;
  const { percent, done } = batchProgress(files);
  $("progress-bar").value = percent;
  $("upload-percent").textContent = percent + "%";
  $("progress-label").textContent = `${done} of ${files.length} complete`;
}

function updateControls() {
  $("add-photos").hidden = !picker.selected || picker.future;
  const locked = uploading || !!albumTicket;
  const complete = files.every((entry) => entry.outcome);
  $("change-destination").disabled = uploading || (!!albumTicket && !complete);
  window.onbeforeunload = uploading || !complete ? warnBeforeLeaving : null;

  const count = `${files.length} photo${files.length === 1 ? "" : "s"}`;
  const heading = $("photos-heading");
  if (uploading) heading.textContent = "Uploading photos";
  else if (albumTicket) heading.textContent = complete ? "Upload complete" : "Upload incomplete";
  else heading.textContent = files.length ? "Selected photos" : "Add photos";

  $("overall-progress").hidden = !uploading;
  $("upload-percent").hidden = !uploading;
  $("clear").hidden = !files.length || uploading;
  $("choose-label").textContent = files.length ? "Add more" : "Choose photos";
  $("dropzone").className = files.length ? "text-button" : "dropzone";
  $("files").disabled = locked || !config.uploads_enabled;
  $("dropzone").hidden = locked || !config.uploads_enabled;
  for (const button of document.querySelectorAll(".remove")) button.hidden = locked;
  $("clear").textContent = albumTicket ? "Start another upload" : "Clear";
  $("upload").hidden = uploading || !config.uploads_enabled || complete;
  $("upload").disabled = $("upload").hidden || signingOut || $("add-photos").hidden;
  $("upload").textContent = albumTicket ? "Retry failed photos" : "Upload " + count;
  $("sign-out").disabled = uploading || signingOut;
  $("album-link").hidden = !picker.selected?.folder_url;
  if (picker.selected?.folder_url) $("album-link").href = picker.selected.folder_url;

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
  img.onerror = () => {
    button.replaceWith(fallback);
    entry.row.classList.add("no-preview");
  };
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
  entry.status = row.querySelector(".photo-status");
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
}

function selectionChanged() {
  if (!picker.selected && albumTicket) clearSelection();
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
    while (true) {
      const entry = files.find((file) => file.outcome !== "uploaded" && file.preview === undefined);
      if (!entry) break;
      try {
        const { photoPreview } = await import("./image.js");
        entry.preview = await photoPreview(entry.file);
      } catch {
        entry.preview = null;
        entry.row.classList.add("no-preview");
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
$("clear").onclick = () => {
  clearSelection();
  selectionChanged();
  $("files").focus();
};
const dropzone = $("add-photos");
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
  feedback();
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
  }
};

const statusIcons = {
  uploading: "M4 9h.1 M9 9h.1 M14 9h.1",
  uploaded: "M3 9l4 4 8-8",
  duplicate: "M7 7h8v8H7z M11 4V3H3v8h1",
  failed: "M9 3v7 M9 14h.1",
};

function showStatus(entry, state) {
  const { status } = entry;
  status.hidden = false;
  status.dataset.state = state;
  status.ariaLabel = entry.file.name + ": " + state;
  status.querySelector("path").setAttribute("d", statusIcons[state]);
}

async function prepareBatch() {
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
  selected.folder_url = result.folder_url;
  albumTicket = result.album;
  updateControls();
  return result.access;
}

async function uploadBatch() {
  async function renewAccess() {
    const result = await api("/api/uploads/resume", { album: albumTicket });
    return result.access;
  }

  let access = albumTicket ? renewAccess() : prepareBatch();
  await access;

  async function requestUpload(body) {
    const current = access;
    const token = await current;
    try {
      return await photoRequest("/api/uploads/start", body, token);
    } catch (error) {
      if (!error.accessExpired) throw error;
      // Both upload workers can receive the same expiry response.
      if (current === access) access = renewAccess();
      return photoRequest("/api/uploads/start", body, await access);
    }
  }

  await uploadQueue(files, async (entry, index) => {
    if (entry.outcome) return;
    try {
      entry.detail.replaceChildren();
      showStatus(entry, "uploading");
      const result = await uploadPhoto(entry, index, requestUpload);
      if (!result.verified) throw new Error("Drive did not verify this file.");
      entry.outcome = result.duplicate ? "duplicate" : "uploaded";
      showStatus(entry, entry.outcome);
      if (result.current_album) entry.duplicateAlbum = result;
    } catch (error) {
      showStatus(entry, "failed");
      entry.detail.textContent = error.message;
    }
    updateProgress();
  });
  uploadSummary();
}

async function uploadPhoto(entry, index, requestUpload) {
  const complete = () => photoRequest("/api/uploads/complete", { receipt: entry.receipt });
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
  });
  return complete();
}

function uploadSummary() {
  const albums = new Map();
  const counts = { uploaded: 0, duplicate: repeatedPhotos, failed: 0 };
  for (const entry of files) {
    counts[entry.outcome || "failed"]++;
    if (entry.duplicateAlbum) {
      const { current_url, current_album } = entry.duplicateAlbum;
      albums.set(current_url, current_album);
    }
    if (entry.outcome === "uploaded") removeRow(entry);
  }
  const { uploaded, duplicate, failed } = counts;
  const messages = [];
  if (uploaded) messages.push(`${uploaded} photo${uploaded === 1 ? "" : "s"} uploaded.`);
  if (duplicate) messages.push(`${duplicate} duplicate${duplicate === 1 ? "" : "s"} skipped.`);
  if (failed) messages.push(`${failed} failed.`);
  feedback(messages.join(" "), !!failed);
  let separator = " Already in ";
  for (const [url, name] of albums) {
    const link = document.createElement("a");
    link.textContent = name;
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    $("feedback").append(separator, link);
    separator = ", ";
  }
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
