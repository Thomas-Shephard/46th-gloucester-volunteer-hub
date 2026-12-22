export function batchProgress(entries) {
  let total = 0;
  let sent = 0;
  let done = 0;
  for (const entry of entries) {
    const size = entry.file.size;
    total += size;
    if (entry.outcome) done++;
    sent += entry.outcome ? size : size * (entry.progress ?? 0);
  }
  return { percent: total ? Math.floor((100 * sent) / total) : 0, done };
}

export async function uploadQueue(entries, upload) {
  const pending = entries.entries();
  async function worker() {
    for (const [index, entry] of pending) await upload(entry, index);
  }
  const results = await Promise.allSettled([worker(), worker()]);
  const failed = results.find((result) => result.status === "rejected");
  if (failed) throw failed.reason;
}

export async function sendPhoto(url, file, progress) {
  let offset = 0;
  const put = (body, range) =>
    new Promise((resolve) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", url);
      xhr.timeout = 120_000;
      xhr.setRequestHeader("Content-Type", "image/jpeg");
      xhr.setRequestHeader("Content-Range", range);
      xhr.upload.onprogress = (e) => {
        if (body && e.lengthComputable) progress(Math.min(1, (offset + e.loaded) / file.size));
      };
      xhr.onloadend = () => resolve(xhr);
      xhr.send(body);
    });

  function nextOffset(range, end) {
    if (!range) return 0;
    const match = /^bytes=0-(\d+)$/.exec(range);
    const next = match ? Number(match[1]) + 1 : NaN;
    if (!Number.isSafeInteger(next) || next > end || next >= file.size)
      throw new Error("Drive returned an invalid upload position.");
    return next;
  }

  let retries = 0;
  let probe = false;
  while (offset < file.size) {
    const end = Math.min(offset + 4 * 1024 * 1024, file.size);
    const result = probe
      ? await put(null, `bytes */${file.size}`)
      : await put(file.slice(offset, end), `bytes ${offset}-${end - 1}/${file.size}`);
    if (result.status === 200 || result.status === 201) {
      progress(1);
      return;
    }
    if (result.status === 0 || result.status >= 500) {
      if (retries === 2) throw new Error("Connection interrupted. Keep this page open and retry.");
      retries++;
      await new Promise((resolve) => setTimeout(resolve, retries * 1000));
      if (document.hidden)
        await new Promise((resolve) => document.addEventListener("visibilitychange", resolve, { once: true }));
      probe = true;
      continue;
    }
    if (result.status !== 308)
      throw new Error("Drive couldn't continue this upload. Retry this photo.");
    const next = nextOffset(result.getResponseHeader("Range"), end);
    if (!probe && next <= offset)
      throw new Error("Upload did not advance. Keep this page open and retry.");
    offset = next;
    progress(offset / file.size);
    probe = false;
  }
}

export async function photoHash(file) {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (n) => n.toString(16).padStart(2, "0")).join("");
}
