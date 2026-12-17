"use strict";
const $ = (id) => document.getElementById(id);
let events = [],
  files = [],
  selected = null,
  config = null,
  loading = false;
let albumMode = "event";
const sectionInputs = [];
let loadNumber = 0;
let makingThumbnails = false;
let uploading = false,
  albumTicket = null;
let recoveryExpires = 0,
  matchingFiles = false,
  batchId = null,
  repeatedPhotos = 0;

function checkpoint() {
  saveRecovery(
    localStorage,
    config.user.sub,
    selected,
    albumTicket,
    files,
    Number($("event-year").value),
    recoveryExpires,
    batchId,
  );
}
function syncRecovery() {
  const saved = loadRecovery(localStorage, config.user.sub, batchId);
  if (!saved)
    throw new Error(
      "This saved upload was completed or discarded in another tab. Clear this selection to start another upload.",
    );
  if (
    saved.album !== albumTicket ||
    saved.files.length !== files.length ||
    files.some(
      (e, i) =>
        e.sha256 !== saved.files[i].sha256 ||
        e.file.name !== saved.files[i].name ||
        e.file.size !== saved.files[i].size,
    )
  )
    throw new Error("Saved upload details changed. Reload before resuming.");
  files.forEach((entry, i) => {
    if (saved.files[i].kept) {
      entry.kept = true;
      entry.done = true;
      entry.status = "Kept in original album";
    }
    if (entry.recovery !== saved.files[i].recovery) {
      entry.session = null;
      entry.recovery = saved.files[i].recovery;
    }
  });
}
function clearSelection() {
  if (uploading || matchingFiles) return;
  files.forEach((e) => e.url && URL.revokeObjectURL(e.url));
  files = [];
  repeatedPhotos = 0;
  albumTicket = null;
  recoveryExpires = 0;
  batchId = null;
  $("album-link").hidden = true;
  $("recovery-panel").hidden = true;
  selectionChanged();
}
function selectionChanged() {
  feedback();
  renderFiles();
  renderSavedBatches();
}
function renderSavedBatches() {
  $("saved-list").replaceChildren();
  $("saved-batches").hidden = true;
  if (!config?.user || files.length) return;
  try {
    for (const id of recoveryBatches(localStorage, config.user.sub)) {
      let saved;
      try {
        saved = loadRecovery(localStorage, config.user.sub, id);
      } catch {
        /* Keep damaged records available to discard explicitly. */
      }
      if (!saved && !localStorage.getItem(recoveryKey(config.user.sub, id))) continue;
      const row = document.createElement("div");
      row.className = "saved-row";
      const resume = document.createElement("button");
      resume.className = "text-button";
      resume.textContent = saved
        ? `Resume ${saved.selected.title || "upload"} (${saved.files.length} photos)`
        : "Damaged saved upload";
      resume.disabled = !saved;
      resume.onclick = () => restoreBatch(id);
      const discard = document.createElement("button");
      discard.className = "text-button";
      discard.textContent = "Discard";
      discard.setAttribute("aria-label", `Discard ${saved?.selected.title || "damaged upload"}`);
      discard.onclick = async () => {
        if (!confirm("Discard this saved progress? Check Drive first; uploaded photos will not be deleted."))
          return;
        try {
          await withBatchLock(navigator.locks, config.user.sub, id, () =>
            localStorage.removeItem(recoveryKey(config.user.sub, id)),
          );
          renderSavedBatches();
        } catch (error) {
          feedback(error.message, true);
        }
      };
      row.append(resume, discard);
      $("saved-list").append(row);
      $("saved-batches").hidden = false;
    }
  } catch {
    feedback("Saved uploads could not be read. Browser storage must be available to upload.", true);
  }
}
function restoreBatch(id) {
  if (uploading || matchingFiles || files.length) return;
  try {
    const saved = loadRecovery(localStorage, config.user.sub, id);
    if (!saved) throw new Error("This saved upload was completed or discarded in another tab.");
    setCompact(false);
    batchId = id;
    selected = saved.selected;
    albumTicket = saved.album;
    recoveryExpires = saved.expires;
    albumMode = selected.existing || selected.fromSuggestion ? "match" : selected.album ? "new" : "event";
    if (selected.album) fillAlbum(selected.album);
    $("event-year").value = saved.year;
    files = saved.files.map((e) => ({
      file: { name: e.name, size: e.size },
      sha256: e.sha256,
      recovery: e.recovery,
      needsFile: true,
      previewTried: true,
      kept: !!e.kept,
      done: !!e.kept,
      status: e.kept ? "Kept in original album" : "Choose original to resume",
    }));
    $("recovery-panel").hidden = false;
    $("recovery-status").textContent =
      Date.now() >= recoveryExpires
        ? "Recovery has expired. Check Drive before discarding this batch or uploading again."
        : "Choose the original photos again, then resume. Completed uploads will be skipped.";
    renderEvents();
    renderFiles();
    renderSavedBatches();
  } catch (error) {
    feedback(error.message, true);
    renderSavedBatches();
  }
}
const monthFormat = new Intl.DateTimeFormat("en-GB", { month: "2-digit", timeZone: "Europe/London" });
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  timeZone: "Europe/London",
});

function feedback(text = "", error = false) {
  $("feedback").textContent = text;
  $("feedback").classList.toggle("error", error);
}
function changed() {
  $("link-status").textContent = "";
  feedback();
  update();
}
function updateProgress() {
  $("overall-progress").hidden = !files.length || (!uploading && !albumTicket);
  const { percent, done } = batchProgress(files);
  $("progress-bar").value = percent;
  $("progress-label").textContent = `${percent}% · ${done} of ${files.length} complete`;
}
function setCompact(compact) {
  $("destination-summary").hidden = !compact;
  $("destination-chooser").hidden = compact;
  if (!compact) return;
  const { title, album, startsAt, endsAt, sections } = selected;
  const format = new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "Europe/London",
  });
  const section = album ? album.section : sections.map((s) => s.name).join(" · ") || "Whole Group";
  let when;
  if (album) when = album.date ? format.format(new Date(album.date)) : album.year;
  else
    when =
      endsAt && new Date(endsAt) > new Date(startsAt)
        ? format.formatRange(new Date(startsAt), new Date(endsAt))
        : format.format(new Date(startsAt));
  $("destination-title").textContent = title;
  $("destination-details").textContent = section + " · " + when;
}
$("change-destination").onclick = () => {
  setCompact(false);
  update();
  $(albumMode === "new" ? "album-name" : "search").focus();
};

function update() {
  updateProgress();
  const count = `${files.length} photo${files.length === 1 ? "" : "s"}`;
  $("file-heading").hidden = !files.length;
  $("file-count").textContent = count;
  $("existing-event-panel").hidden = albumMode !== "event";
  $("new-album-panel").hidden = albumMode !== "new";
  $("choose-existing").checked = albumMode === "event";
  $("choose-new").checked = albumMode !== "event";
  const busy = uploading || matchingFiles;
  const locked = busy || !!albumTicket;
  for (const id of [
    "event-year",
    "event-month",
    "search",
    "choose-existing",
    "choose-new",
    "album-name",
    "album-sections",
    "year-only",
    "files",
  ])
    $(id).disabled = locked;
  const yearOnly = $("year-only").checked;
  $("start-field").hidden = yearOnly;
  $("year-field").hidden = !yearOnly;
  $("album-date").disabled = locked || yearOnly;
  $("album-year").disabled = locked || !yearOnly;
  $("change-destination").hidden = locked;
  if (!$("destination-chooser").hidden) {
    if (albumMode === "new" && !locked) selected = readAlbum(yearOnly);
    showMatches(locked);
  }
  $("upload-links").hidden = !selected?.album && !selected?.id;
  const futureEvent = selected?.startsAt && new Date(selected.startsAt).getTime() > Date.now();
  $("event-warning").hidden = !futureEvent;
  $("upload").hidden = !config?.uploads_enabled || files.every((e) => e.done || e.conflict);
  $("upload").disabled =
    $("upload").hidden ||
    !config?.user ||
    !selected ||
    futureEvent ||
    busy ||
    loading ||
    (!!recoveryExpires && Date.now() >= recoveryExpires);
  $("upload").textContent = uploading ? "Uploading..." : albumTicket ? "Resume upload" : "Upload " + count;
  for (const id of ["sign-out", "clear", "forget"]) $(id).disabled = busy;
  $("clear").textContent = albumTicket ? "Start another upload" : "Clear selection";
  $("dropzone").hidden = !!albumTicket;
  $("file-list").classList.toggle("locked", !!albumTicket);
  if (files.length && files.every((e) => e.done)) $("recovery-panel").hidden = true;
  $("reselect").disabled = busy || !files.some((e) => e.needsFile && !e.done);
  document.querySelectorAll('input[name="event"], .remove').forEach((el) => {
    el.disabled = locked;
  });
  document.querySelectorAll(".resolve-photo").forEach((el) => {
    el.disabled = busy;
  });
}
async function api(path, body, access) {
  const options = { signal: AbortSignal.timeout(60000) };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json" };
    if (access) options.headers["X-Upload-Access"] = access;
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(
      response.status === 401
        ? "Sign-in expired. Sign in again in another tab, then retry here."
        : typeof data.detail === "string"
          ? data.detail
          : "Some batch details are invalid. Check your selection and try again.",
    );
    if (data.detail?.code === "different_album") {
      error.message = data.detail.message;
      error.conflict = data.detail;
    }
    error.status = response.status;
    throw error;
  }
  return data;
}
function renderEvents() {
  const query = $("search").value.trim().toLowerCase();
  const month = $("event-month").value;
  const visible = events.filter(
    (e) =>
      `${e.title} ${e.sections.map((s) => s.name).join(" ") || "Whole Group"}`
        .toLowerCase()
        .includes(query) &&
      (!month || monthFormat.format(new Date(e.startsAt)) === month),
  );
  if (
    albumMode === "event" &&
    selected &&
    !albumTicket &&
    !uploading &&
    !visible.some((e) => e.id === selected.id)
  ) {
    selected = null;
    changed();
  }
  $("events").replaceChildren();
  for (const event of visible) {
    const label = document.createElement("label");
    label.className = "event";
    const date = document.createElement("div");
    date.className = "event-date";
    const start = new Date(event.startsAt);
    const end = event.endsAt && new Date(event.endsAt);
    const parts = dateFormat.formatToParts(start);
    date.append(parts.find((p) => p.type === "day").value);
    const month = document.createElement("small");
    month.textContent = parts.find((p) => p.type === "month").value;
    date.append(month);
    const info = document.createElement("div");
    info.className = "event-info";
    const title = document.createElement("strong");
    title.textContent = event.title;
    const sectionText = document.createElement("small");
    sectionText.textContent = event.sections.map((s) => s.name).join(" · ") || "Whole Group";
    if (end && end > start && dateFormat.format(start) !== dateFormat.format(end)) {
      sectionText.textContent += " · " + dateFormat.formatRange(start, end);
    }
    info.append(title, sectionText);
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "event";
    radio.value = event.id;
    radio.checked = selected?.id === event.id;
    radio.disabled = uploading || !!albumTicket;
    radio.addEventListener("change", () => {
      selected = event;
      changed();
    });
    label.append(date, info, radio);
    $("events").append(label);
  }
  $("events-status").textContent = !visible.length
    ? "No events match. Try another month, year or search."
    : "";
}
function eventYear() {
  return selected.fromSuggestion ? selected.destination[1] : $("event-year").value;
}
$("share-upload").onclick = async () => {
  const url = new URL("/photos/", location.origin);
  const button = $("share-upload");
  button.disabled = true;
  $("link-status").textContent = "";
  try {
    if (selected.album) {
      const album = selected.album;
      const link = await api("/api/album-links", album);
      if (JSON.stringify(selected?.album) !== JSON.stringify(album)) return;
      url.searchParams.set("album", link.id);
    } else {
      url.searchParams.set("event", selected.id);
      url.searchParams.set("year", eventYear());
    }
    if (navigator.share) {
      try {
        await navigator.share({ title: "Upload photos", url: url.href });
        return;
      } catch (error) {
        if (error.name === "AbortError") return;
      }
    }
    try {
      await navigator.clipboard.writeText(url.href);
      $("link-status").textContent = "Link copied";
    } catch {
      window.prompt("Copy this upload link", url.href);
    }
  } catch (error) {
    $("link-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
async function loadEvents(linkedId) {
  const number = ++loadNumber;
  const year = $("event-year");
  const status = $("events-status");
  selected = null;
  events = [];
  loading = true;
  changed();
  $("events").replaceChildren();
  try {
    if (!config.live_events_enabled) {
      status.textContent = "Scoutworks events are unavailable. Contact a group admin.";
      return;
    }
    if (!year.value || !year.checkValidity()) {
      status.textContent = `Enter a year between ${config.founding_year} and ${year.max}.`;
      return;
    }
    status.textContent = "Loading events...";
    const data = await api(`/api/events?year=${year.value}`);
    if (number !== loadNumber) return;
    events = data.events;
    if (linkedId && albumMode === "event" && !albumTicket) {
      selected = events.find((event) => event.id === linkedId) || null;
      $("search").value = $("event-month").value = "";
      setCompact(!!selected);
    }
    renderEvents();
    if (linkedId && !selected)
      status.textContent = "This event isn't available. Choose another event or ask for a new link.";
  } catch (error) {
    if (number === loadNumber) status.textContent = error.message;
  } finally {
    if (number === loadNumber) {
      loading = false;
      update();
    }
  }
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

function thumbnail(entry) {
  const button = document.createElement("button");
  button.className = "preview";
  button.setAttribute("aria-label", "Enlarge " + entry.file.name);
  const img = document.createElement("img");
  img.className = "thumb";
  img.alt = "";
  img.loading = "lazy";
  img.src = entry.url;
  img.onerror = () => button.replaceWith(entry.fallback);
  button.append(img);
  button.onclick = () => {
    fullPhoto.alt = entry.file.name;
    fullPhoto.src = URL.createObjectURL(entry.file);
    viewer.showModal();
  };
  return button;
}
function renderFiles() {
  $("file-list").replaceChildren();
  for (const entry of files) {
    const row = document.createElement("div");
    row.className = "file-row" + (entry.failed && !entry.done ? " attention" : "");
    row.title = entry.session?.name || entry.file.name;
    const fallback = document.createElement("span");
    fallback.className = "thumb";
    fallback.textContent = entry.file.name.split(".").pop().toUpperCase();
    entry.fallback = fallback;
    row.append(entry.url ? thumbnail(entry) : fallback);
    const info = document.createElement("div"),
      name = document.createElement("strong"),
      detail = document.createElement("small");
    name.textContent = entry.file.name;
    detail.textContent = entry.status || "";
    info.append(name, detail);
    entry.detail = detail;
    if (entry.conflict && !entry.done) {
      const conflict = entry.conflict;
      const currentEvent = events.find((e) => `live:${e.id}` === conflict.current_key);
      const panel = document.createElement("div");
      panel.className = "photo-conflict";
      const albums = document.createElement("p");
      albums.textContent = `Currently: ${conflict.current_album}. Selected: ${conflict.target_album}.`;
      const hint = document.createElement("p");
      hint.textContent = captureDateHint(conflict.taken_at, currentEvent, selected);
      const link = document.createElement("a");
      link.href = conflict.current_url;
      link.textContent = "View current album";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const keep = document.createElement("button");
      keep.className = "text-button resolve-photo";
      keep.textContent = "Keep in current album";
      keep.onclick = () => resolvePhoto(entry, false);
      const move = document.createElement("button");
      move.className = "secondary resolve-photo";
      move.textContent = "Move to selected event";
      move.onclick = () => resolvePhoto(entry, true);
      panel.append(albums, hint, link, keep, move);
      info.append(panel);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "\u00d7";
    remove.setAttribute("aria-label", `Remove ${entry.file.name}`);
    remove.onclick = () => {
      if (entry.url) URL.revokeObjectURL(entry.url);
      files = files.filter((f) => f !== entry);
      selectionChanged();
    };
    row.append(info, remove);
    $("file-list").append(row);
  }
  update();
}
function addFiles(incoming) {
  if (uploading || matchingFiles || albumTicket) return;
  if (!config) {
    feedback("The app is still loading. Please try again.", true);
    return;
  }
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
    files.push({ file, url: null, previewTried: false });
  }
  selectionChanged();
  if (skipped)
    feedback(
      `Skipped ${skipped} file(s). Choose up to ${config.max_files} photos, each up to ${config.max_file_bytes / 1048576} MB.`,
      true,
    );
  makeThumbnails();
}

async function resolvePhoto(entry, move) {
  if (uploading || matchingFiles || !entry.conflict || entry.done) return;
  const conflict = entry.conflict;
  if (
    move &&
    !confirm(
      `Move "${entry.file.name}" from "${conflict.current_album}" to "${conflict.target_album}"? It will leave the current album for everyone.`,
    )
  )
    return;
  matchingFiles = true;
  update();
  try {
    await withBatchLock(navigator.locks, config.user.sub, batchId, async () => {
      syncRecovery();
      if (entry.done) throw new Error("This photo was already handled in another tab.");
      if (move) {
        const result = await api("/api/uploads/move", { receipt: conflict.move_ticket });
        if (!result.verified)
          throw new Error("Drive did not confirm the move. Check the album before trying again.");
        entry.moved = true;
        entry.status = "Moved to selected event";
        $("album-link").href = result.folder_url;
        $("album-link").hidden = false;
      } else {
        entry.kept = true;
        entry.status = `Kept in ${conflict.current_album}`;
      }
      entry.done = true;
      entry.conflict = null;
      if (!files.every((e) => e.done)) checkpoint();
      uploadSummary();
    });
  } catch (error) {
    feedback(error.message, true);
  } finally {
    matchingFiles = false;
    renderFiles();
  }
}
async function makeThumbnails() {
  if (makingThumbnails || !globalThis.createImageBitmap) return;
  makingThumbnails = true;
  try {
    // Keep only small previews and decode one original at a time.
    let entry;
    while (!uploading && (entry = files.find((e) => !e.previewTried))) {
      entry.previewTried = true;
      try {
        const blob = await photoPreview(entry.file);
        if (files.includes(entry)) {
          entry.preview = blob;
          entry.url = URL.createObjectURL(blob);
          entry.fallback.replaceWith(thumbnail(entry));
        }
      } catch {
        /* Unsupported formats keep the filename badge. */
      }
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
$("forget").onclick = clearSelection;
$("reselect").onchange = async (e) => {
  const incoming = Array.from(e.target.files);
  e.target.value = "";
  matchingFiles = true;
  update();
  let matched = 0;
  try {
    for (const file of incoming) if (await matchRecoveryFile(files, file)) matched++;
    makeThumbnails();
    feedback(
      `${matched} original photos matched. Other files were ignored; their contents did not match this batch.`,
    );
  } catch {
    feedback("Could not read a selected photo. Try selecting it again.", true);
  } finally {
    matchingFiles = false;
    renderFiles();
  }
};
$("event-year").addEventListener("change", () => loadEvents());
$("search").oninput = renderEvents;
$("event-month").onchange = renderEvents;
for (const [id, mode] of [
  ["choose-existing", "event"],
  ["choose-new", "new"],
]) {
  $(id).onchange = () => {
    albumMode = mode;
    selected = null;
    if (mode === "event" && !events.length && !loading) return loadEvents();
    renderEvents();
    changed();
  };
}
$("new-album-panel").oninput = () => {
  $("link-status").textContent = "";
};
function setupSections(names) {
  for (const name of names) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = name;
    input.oninput = () => {
      if (input.checked) {
        for (const other of sectionInputs) {
          if (other !== input && (name === "Whole Group" || other.value === "Whole Group"))
            other.checked = false;
        }
      }
      update();
    };
    sectionInputs.push(input);
    label.append(input, name);
    $("album-sections").append(label);
  }
}
let matchDay = null,
  matchResult = null;
function showMatches(locked) {
  const panel = $("album-matches");
  const date = $("album-date");
  const day =
    albumMode === "new" &&
    !$("year-only").checked &&
    !albumTicket &&
    sectionInputs.some((input) => input.checked) &&
    date.value &&
    date.checkValidity()
      ? date.value
      : null;
  if (day !== matchDay) {
    matchDay = day;
    matchResult = null;
    if (day)
      api(`/api/album-matches?day=${day}`, {})
        .catch(() => ({ matches: [], unavailable: ["Scoutworks", "Drive"] }))
        .then((result) => {
          if (matchDay !== day) return;
          matchResult = result;
          update();
        });
  }
  panel.replaceChildren();
  panel.hidden = true;
  function row(text, action, click) {
    panel.hidden = false;
    const line = document.createElement("p");
    line.textContent = text;
    if (action && !locked) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "text-button";
      button.textContent = action;
      button.onclick = click;
      line.append(button);
    }
    panel.append(line);
  }
  if (albumMode === "match") {
    row(selected.destination.slice(2).join(" / "), "Back to new album", () => {
      albumMode = "new";
      changed();
    });
    return;
  }
  if (!day || locked) return;
  if (!matchResult) return row("Checking for existing albums...");
  const names = sectionInputs.filter((input) => input.checked).map((input) => input.value);
  for (const match of matchResult.matches) {
    if (
      match.sections.length &&
      !names.includes("Whole Group") &&
      !match.sections.some((name) => name === "Whole Group" || names.includes(name))
    )
      continue;
    const label = match.id ? "Scoutworks event" : "Existing album";
    row(
      `${label} · ${match.title} · ${match.destination[2]} · ${dateFormat.format(new Date(day))}`,
      match.id ? "Use this event" : "Use existing album",
      () => {
        selected = { ...match, fromSuggestion: true };
        albumMode = "match";
        changed();
      },
    );
  }
  if (matchResult.unavailable.length)
    row(`Couldn't check ${matchResult.unavailable.join(" or ")}. You can still upload.`);
}
function fillAlbum(album) {
  $("album-name").value = album.name;
  const names = album.section.split(/, | and /);
  for (const input of sectionInputs) input.checked = names.includes(input.value);
  $("album-year").value = album.year;
  $("album-date").value = album.date || "";
  $("year-only").checked = !album.date;
}
function readAlbum(yearOnly) {
  const name = $("album-name").value.trim();
  const when = $(yearOnly ? "album-year" : "album-date");
  const names = sectionInputs.filter((input) => input.checked).map((input) => input.value);
  let error = "";
  if (/[\x00-\x1f/\\:*?"<>|]/.test(name) || name.endsWith("."))
    error = "Remove special characters or the final full stop from the album name.";
  else if (when.value && !when.checkValidity()) error = when.validationMessage;
  else if (files.length && !name) error = "Enter an album name.";
  else if (files.length && !names.length) error = "Choose at least one section.";
  else if (files.length && !when.value) error = yearOnly ? "Enter the year." : "Enter the start date.";
  $("album-error").textContent = error;
  if (error || !name || !names.length || !when.value) return null;
  const section = names.length === 1 ? names[0] : names.slice(0, -1).join(", ") + " and " + names.at(-1);
  const date = yearOnly ? null : when.value;
  const year = Number(yearOnly ? when.value : date.slice(0, 4));
  return { album: { name, section, year, date }, title: name };
}
for (const id of ["album-name", "album-year", "album-date", "year-only"]) $(id).oninput = update;
for (const event of ["dragenter", "dragover"])
  $("dropzone").addEventListener(event, (e) => {
    e.preventDefault();
    $("dropzone").classList.add("dragging");
  });
for (const event of ["dragleave", "drop"])
  $("dropzone").addEventListener(event, (e) => {
    e.preventDefault();
    $("dropzone").classList.remove("dragging");
  });
$("dropzone").addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
async function start() {
  try {
    config = await api("/api/config");
    document.title = "Upload photos · " + config.short_name;
    const params = new URL(location.href).searchParams;
    const albumId = params.get("album");
    const linked = params.has("event") || albumId !== null;
    if (!config.user) $("workspace").hidden = true;
    if (config.recheck || (!config.user && config.login_enabled)) {
      const login = new URL("/api/auth/login?photos=true", location.origin);
      if (config.recheck) login.searchParams.set("renew", "true");
      if (albumId !== null) login.searchParams.set("album", albumId);
      else if (linked) {
        login.searchParams.set("event", params.get("event"));
        login.searchParams.set("year", params.get("year") || "");
      }
      location.replace(login.href);
      return;
    }
    if (!config.user) {
      location.replace("/");
      return;
    }
    setupSections(config.album_sections);
    const today = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/London" }).format(new Date());
    const currentYear = Number(today.slice(0, 4));
    $("album-date").min = config.founding_year + "-01-01";
    $("album-date").max = today;
    for (let year = currentYear; year >= config.founding_year; year--) {
      $("album-year").add(new Option(year, year));
    }
    $("event-year").min = config.founding_year;
    $("event-year").max = currentYear;
    $("event-year").value = currentYear;
    if (albumId !== null) {
      try {
        if (!/^[a-f0-9]{32}$/.test(albumId))
          throw new Error("This album link isn't valid. Ask for a new link.");
        fillAlbum(await api("/api/album-links/" + albumId, {}));
        albumMode = "new";
        selected = readAlbum($("year-only").checked);
        setCompact(!!selected);
      } catch (error) {
        $("notice").textContent = error.message;
      }
    }
    if (!linked) $("workspace").hidden = false;
    $("notice").hidden = !$("notice").textContent;
    const year = params.get("year");
    const validLink =
      albumId === null &&
      linked &&
      config.live_events_enabled &&
      params.get("event") &&
      /^\d{4}$/.test(year) &&
      Number(year) >= config.founding_year &&
      Number(year) <= currentYear;
    if (validLink) $("event-year").value = year;
    if (albumMode === "new") update();
    else await loadEvents(validLink ? params.get("event") : null);
    $("workspace").hidden = false;
    if (linked && albumId === null && !validLink)
      $("events-status").textContent = "This upload link isn't available. Choose another event.";
    renderSavedBatches();
  } catch (error) {
    $("main").append($("feedback"));
    feedback("Could not start the app. Reload the page to try again.", true);
  }
}
$("sign-out").onclick = async () => {
  try {
    await api("/api/auth/logout", {});
    location.replace("/");
  } catch (error) {
    feedback(error.message, true);
  }
};
start();
window.addEventListener("storage", renderSavedBatches);

window.addEventListener("beforeunload", (e) => {
  if (uploading || files.some((f) => !f.done && !f.needsFile)) {
    e.preventDefault();
    e.returnValue = "";
  }
});
$("upload").onclick = async () => {
  if (uploading || matchingFiles || !selected || !files.length || !config?.user || !config.uploads_enabled)
    return;
  batchId ||= crypto.randomUUID();
  uploading = true;
  update();
  try {
    await withBatchLock(navigator.locks, config.user.sub, batchId, async () => {
      if (albumTicket) syncRecovery();
      if (recoveryExpires && Date.now() >= recoveryExpires)
        throw new Error("Recovery has expired. Check Drive before starting again.");
      await uploadBatch();
    });
  } catch (error) {
    feedback(error.message, true);
  } finally {
    uploading = false;
    update();
    makeThumbnails();
  }
};
async function uploadBatch() {
  let access;
  if (albumTicket) {
    feedback("Checking upload access...");
    const result = await api("/api/uploads/resume", { album: albumTicket });
    access = result.access;
  } else {
    feedback("Preparing photos...");
    await uploadQueue(files, async (entry) => {
      entry.sha256 ??= await photoHash(entry.file);
    });
    const seen = new Set();
    const before = files.length;
    files = files.filter((entry) => {
      if (seen.has(entry.sha256)) {
        if (entry.url) URL.revokeObjectURL(entry.url);
        return false;
      }
      seen.add(entry.sha256);
      return true;
    });
    if (files.length !== before) {
      repeatedPhotos += before - files.length;
      renderFiles();
    }
    const query = selected.id ? `?event_year=${eventYear()}` : "";
    const result = await api("/api/uploads/batch" + query, {
      event_id: selected.id,
      existing: selected.existing,
      album: selected.album,
      photos: files.map((e) => ({ name: e.file.name, size: e.file.size })),
    });
    albumTicket = result.album;
    access = result.access;
    recoveryExpires = Date.now() + 7 * 24 * 60 * 60 * 1000;
    try {
      checkpoint();
    } catch (error) {
      albumTicket = null;
      recoveryExpires = 0;
      throw error;
    }
    update();
  }
  await uploadQueue(files, async (entry, index) => {
    if (entry.done || entry.conflict) return;
    try {
      entry.detail.textContent = entry.status = "Preparing...";
      const result = await uploadPhoto(entry, index, access);
      if (!result.verified) throw new Error("Drive did not verify this file.");
      entry.done = true;
      entry.duplicate = result.duplicate;
      entry.status = result.duplicate ? "Already in this album" : "Uploaded and verified";
      $("album-link").href = result.folder_url;
      $("album-link").hidden = false;
    } catch (error) {
      entry.status = error.message;
      entry.conflict = error.conflict;
      entry.failed = true;
    }
    entry.detail.textContent = entry.status;
    updateProgress();
  });
  renderFiles();
  uploadSummary();
}

async function uploadPhoto(entry, index, access) {
  if (!entry.session && entry.recovery) {
    entry.session = await api("/api/uploads/recover", { recovery: entry.recovery }, access);
  }
  const complete = () => api("/api/uploads/complete", { receipt: entry.session.receipt });
  const resuming = !!entry.session;
  if (resuming) {
    // A lost response can leave a finished upload waiting for verification.
    try {
      return await complete();
    } catch (error) {
      if (error.status !== 409) throw error;
    }
  }
  if (entry.needsFile) throw new Error("Reselect this original photo to continue.");
  const copy = await preparePhoto(entry.file);
  const digest = await photoHash(copy);
  if (resuming) {
    if (digest !== (entry.session.sha256 || entry.sha256))
      throw new Error("This browser produced a different copy. Start a new upload with the original photo.");
  } else {
    let preview;
    if (config.captions_enabled) {
      try {
        preview = await captionPreview(entry.preview || (await photoPreview(copy)));
      } catch {
        /* Drive may still generate a thumbnail for this format. */
      }
    }
    const started = await api(
      "/api/uploads/start",
      {
        album: albumTicket,
        photo: { name: entry.file.name, size: copy.size },
        original_sha256: entry.sha256,
        sha256: digest,
        index,
        preview,
      },
      access,
    );
    if (started.duplicate) return started;
    entry.captionFailed = started.pending_caption;
    if (!started.recovery) throw new Error("Could not save a recovery reference. Please retry.");
    entry.recovery = started.recovery;
    // Don't send bytes unless the encrypted session reference is saved.
    checkpoint();
    entry.session = started;
  }
  await sendPhoto(
    entry.session,
    copy,
    (sent) => {
      entry.sent = (entry.file.size * sent) / copy.size;
      updateProgress();
      entry.detail.textContent = entry.status = `Uploading ${Math.round((100 * sent) / copy.size)}%`;
    },
    resuming,
  );
  entry.detail.textContent = entry.status = "Verifying...";
  return complete();
}

function uploadSummary() {
  if (files.every((e) => e.done)) localStorage.removeItem(recoveryKey(config.user.sub, batchId));
  const conflicts = files.filter((e) => e.conflict && !e.done).length;
  const failed = files.filter((e) => !e.done).length - conflicts;
  const skipped = files.filter((e) => e.duplicate).length + repeatedPhotos;
  const uploaded = files.filter((e) => e.done && !e.duplicate && !e.kept && !e.moved);
  const undescribed = uploaded.filter((e) => e.captionFailed).length;
  const moved = files.filter((e) => e.moved).length;
  const kept = files.filter((e) => e.kept).length;
  const messages = [`${uploaded.length} uploaded.`];
  if (moved) messages.push(`${moved} moved.`);
  if (kept) messages.push(`${kept} kept in the original album.`);
  if (skipped) messages.push(`${skipped} duplicate${skipped === 1 ? "" : "s"} skipped.`);
  if (undescribed) messages.push(`${undescribed} uploaded. Descriptions will be retried automatically.`);
  if (failed) messages.push(`${failed} failed. Resume to retry.`);
  if (conflicts)
    messages.push(`Choose whether to keep or move ${conflicts} photo${conflicts === 1 ? "" : "s"} above.`);
  feedback(messages.join(" "), !!(failed || conflicts));
}
