"use strict";

function captureDateHint(takenAt, currentEvent, targetEvent) {
  if (!takenAt) return "Date taken unavailable. Choose the album yourself.";
  const match = /^(\d{4})[-:](\d{2})[-:](\d{2})[T ]/.exec(takenAt);
  if (!match) return "Date taken could not be read. Choose the album yourself.";
  let day = `${match[1]}-${match[2]}-${match[3]}`;
  const parsed = new Date(day + "T12:00:00Z");
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== day)
    return "Date taken could not be read. Choose the album yourself.";
  const london = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Europe/London",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  if (/T.*(?:Z|[+-]\d{2}:?\d{2})$/.test(takenAt)) {
    const instant = new Date(takenAt);
    if (!Number.isFinite(instant.getTime()))
      return "Date taken could not be read. Choose the album yourself.";
    day = london.format(instant);
  }
  const matches = (event) => {
    if (!event?.startsAt) return false;
    const start = new Date(event.startsAt),
      end = new Date(event.endsAt || event.startsAt);
    return (
      Number.isFinite(start.getTime()) &&
      Number.isFinite(end.getTime()) &&
      day >= london.format(start) &&
      day <= london.format(end)
    );
  };
  const current = matches(currentEvent),
    target = matches(targetEvent);
  const hint =
    current && target
      ? "Both event dates match."
      : target
        ? "Matches the selected event's dates."
        : current
          ? "Matches the current event's dates."
          : "No matching event dates available.";
  return `Taken ${day}. ${hint} Camera dates can be wrong; this is only a suggestion.`;
}

function batchProgress(entries) {
  let total = 0,
    sent = 0,
    done = 0;
  for (const entry of entries) {
    const size = entry.file.size;
    total += size;
    if (entry.done) done++;
    sent += entry.done ? size : Math.min(size, Math.max(0, entry.sent || 0));
  }
  return { percent: total ? Math.floor((100 * sent) / total) : 0, done };
}
async function uploadQueue(entries, upload) {
  const pending = entries.entries();
  async function worker() {
    for (const [index, entry] of pending) await upload(entry, index);
  }
  // Two files overlap network waits without buffering a whole batch in memory.
  const results = await Promise.allSettled([worker(), worker()]);
  const failed = results.find((result) => result.status === "rejected");
  if (failed) throw failed.reason;
}

// Usable upload URLs stay in memory; recovery stores only server-encrypted references.
async function sendPhoto(session, file, progress, resuming = true) {
  const put = (body, range, offset) =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", session.url);
      xhr.timeout = 120000;
      xhr.setRequestHeader("Content-Type", session.mime);
      xhr.setRequestHeader("Content-Range", range);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) progress(Math.min(file.size, offset + e.loaded));
      };
      xhr.onload = () => resolve({ status: xhr.status, range: xhr.getResponseHeader("Range") });
      xhr.onerror = () => reject(new Error("Connection interrupted. Keep this page open and retry."));
      xhr.ontimeout = xhr.onerror;
      xhr.send(body);
    });
  const nextOffset = (response) => {
    if (response.status !== 308)
      throw new Error("Upload session unavailable. Check the Drive folder before starting a new batch.");
    if (!response.range) return 0;
    const match = /^bytes=0-(\d+)$/.exec(response.range);
    if (!match) throw new Error("Drive returned an invalid upload position.");
    const next = Number(match[1]) + 1;
    if (!Number.isSafeInteger(next) || next > file.size)
      throw new Error("Drive returned an invalid upload position.");
    return next;
  };
  let result,
    offset = 0;
  if (resuming) {
    result = await put(null, `bytes */${file.size}`, 0);
    if (result.status === 200 || result.status === 201) {
      progress(file.size);
      return;
    }
    offset = nextOffset(result);
    progress(offset);
  }
  while (offset < file.size) {
    const end = Math.min(offset + 4 * 1024 * 1024, file.size);
    result = await put(file.slice(offset, end), `bytes ${offset}-${end - 1}/${file.size}`, offset);
    if (result.status === 200 || result.status === 201) {
      progress(file.size);
      return;
    }
    const next = nextOffset(result);
    if (next <= offset || next > end)
      throw new Error("Upload did not advance. Keep this page open and retry.");
    offset = next;
  }
}

const recoveryKey = (user, batch = "legacy") =>
  batch === "legacy" ? `photo-hub-recovery-v1:${user}` : `photo-hub-recovery-v2:${user}:${batch}`;
function recoveryBatches(storage, user) {
  const prefix = `photo-hub-recovery-v2:${user}:`;
  const batches = [];
  if (storage.getItem(recoveryKey(user))) batches.push("legacy");
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (key?.startsWith(prefix)) batches.push(key.slice(prefix.length));
  }
  return batches;
}
async function withBatchLock(locks, user, batch, action) {
  if (!locks)
    throw new Error(
      "Uploading requires a current browser with Web Locks support. You can still browse events.",
    );
  // The old app holds this lock for its lifetime; preserve old checkpoints until that tab closes.
  const name = batch === "legacy" ? "photo-hub-active-tab" : recoveryKey(user, batch);
  return locks.request(name, { ifAvailable: true }, async (lock) => {
    if (!lock)
      throw new Error(
        "This upload is being handled in another tab. You can start a different upload here or retry when it finishes.",
      );
    return action();
  });
}
async function photoHash(file) {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, "0")).join("");
}
function saveRecovery(storage, user, selected, album, entries, year, expires, batch = "legacy") {
  const data = {
    version: 1,
    user,
    selected,
    album,
    year,
    expires,
    files: entries.map((e) => ({
      name: e.file.name,
      size: e.file.size,
      sha256: e.sha256,
      recovery: e.recovery || null,
      kept: !!e.kept,
    })),
  };
  try {
    storage.setItem(recoveryKey(user, batch), JSON.stringify(data));
  } catch {
    throw new Error(
      "Cannot save upload recovery in this browser. Free some browser storage before uploading.",
    );
  }
}
function loadRecovery(storage, user, batch = "legacy") {
  const raw = storage.getItem(recoveryKey(user, batch));
  if (!raw) return null;
  let data;
  try {
    data = JSON.parse(raw);
    if (
      data.version !== 1 ||
      data.user !== user ||
      typeof data.album !== "string" ||
      !Number.isFinite(data.expires) ||
      typeof data.selected?.title !== "string" ||
      ((data.selected.existing || data.selected.fromSuggestion) &&
        (!Array.isArray(data.selected.destination) ||
          data.selected.destination.length !== 4 ||
          !data.selected.destination.every((x) => typeof x === "string"))) ||
      !Number.isInteger(data.year) ||
      !Array.isArray(data.files) ||
      !data.files.length ||
      data.files.length > 500 ||
      !data.files.every(
        (f) =>
          typeof f.name === "string" &&
          f.name.length <= 255 &&
          Number.isInteger(f.size) &&
          (f.kept === undefined || typeof f.kept === "boolean") &&
          f.size > 0 &&
          f.size <= 50 * 1024 * 1024 &&
          /^[0-9a-f]{64}$/.test(f.sha256) &&
          (f.recovery === null || (typeof f.recovery === "string" && /^[A-Za-z0-9_-]+$/.test(f.recovery))),
      )
    )
      throw new Error();
  } catch {
    throw new Error("Saved upload details are damaged. Check Drive before forgetting this batch.");
  }
  return data;
}
async function matchRecoveryFile(entries, file) {
  const candidates = entries.filter(
    (e) => !e.done && e.needsFile && e.file.name === file.name && e.file.size === file.size,
  );
  if (!candidates.length) return false;
  const digest = await photoHash(file);
  const entry = candidates.find((e) => e.sha256 === digest);
  if (!entry) return false;
  entry.file = file;
  entry.needsFile = false;
  entry.previewTried = false;
  entry.status = "Original photo matched";
  return true;
}
