const { test } = require("node:test");
const assert = require("node:assert/strict");
const { batchProgress, photoHash, sendPhoto, uploadQueue } = require("../public/photos/upload.js");

test("progress weights file sizes and counts duplicates as complete", () => {
  assert.deepEqual(batchProgress([]), { percent: 0, done: 0 });
  const pending = { file: { size: 90 } };
  const entries = [{ file: { size: 10 }, outcome: "duplicate" }, pending];
  assert.deepEqual(batchProgress(entries), { percent: 10, done: 1 });
  pending.progress = 0.5;
  assert.deepEqual(batchProgress(entries), { percent: 55, done: 1 });

  pending.progress = 1;
  assert.deepEqual(batchProgress(entries), { percent: 100, done: 1 });
  pending.progress = 0.2;
  assert.deepEqual(batchProgress(entries), { percent: 28, done: 1 });
  pending.outcome = "uploaded";
  assert.deepEqual(batchProgress(entries), { percent: 100, done: 2 });
});

test("the queue uploads two photos at a time and preserves batch indices", async () => {
  const photos = ["a", "b", "c", "d", "e"];
  const seen = [];
  let active = 0;
  let peak = 0;
  await uploadQueue(photos, async (photo, index) => {
    assert.equal(photos[index], photo);
    active++;
    peak = Math.max(peak, active);
    await new Promise((resolve) => setImmediate(resolve));
    seen.push(photo);
    active--;
  });
  assert.equal(peak, 2);
  assert.deepEqual(seen.sort(), photos);
});

test("the queue waits for active work before reporting a failure", async () => {
  let finished = false;
  await assert.rejects(
    uploadQueue([0, 1], async (entry) => {
      if (entry === 0) throw new Error("unexpected");
      await new Promise((resolve) => setImmediate(resolve));
      finished = true;
    }),
    /unexpected/,
  );
  assert.equal(finished, true);
});

function simulateUpload(t, responses, bytes, document = {}) {
  const requests = [];
  const progress = [];
  const uploadUrl = "https://example.org/upload";
  class XHR {
    upload = {};
    headers = new Headers();
    open(method, url) {
      assert.equal(method, "PUT");
      assert.equal(url, uploadUrl);
    }
    setRequestHeader(key, value) {
      this.headers.set(key, value);
    }
    getResponseHeader(name) {
      return name.toLowerCase() === "range" ? this.range : null;
    }
    send(body) {
      assert.equal(this.headers.get("Content-Type"), "image/jpeg");
      requests.push({ range: this.headers.get("Content-Range"), body });
      assert.ok(responses.length, "Unexpected request");
      const { status, range, loaded } = responses.shift();
      if (loaded) this.upload.onprogress({ lengthComputable: true, loaded });
      this.status = status;
      this.range = range;
      this.onloadend();
    }
  }
  globalThis.XMLHttpRequest = XHR;
  globalThis.document = document;
  t.mock.method(globalThis, "setTimeout", queueMicrotask);
  t.after(() => {
    delete globalThis.XMLHttpRequest;
    delete globalThis.document;
  });
  const file = {
    size: bytes,
    slice(start, end) {
      return { start, end };
    },
  };
  const promise = sendPhoto(uploadUrl, file, (fraction) => progress.push(fraction));
  return { promise, requests, progress };
}

test("a small photo uploads in one request", async (t) => {
  const { promise, requests } = simulateUpload(t, [{ status: 200 }], 100);
  await promise;
  assert.deepEqual(requests, [{ range: "bytes 0-99/100", body: { start: 0, end: 100 } }]);
});

test("large uploads use 4 MiB chunks and finish with the remaining bytes", async (t) => {
  const responses = [{ status: 308, range: "bytes=0-4194303" }, { status: 200 }];
  const { promise, requests } = simulateUpload(t, responses, 5_000_000);
  await promise;
  assert.deepEqual(requests, [
    { range: "bytes 0-4194303/5000000", body: { start: 0, end: 4194304 } },
    { range: "bytes 4194304-4999999/5000000", body: { start: 4194304, end: 5000000 } },
  ]);
});

test("interrupted upload waits for visibility and checks Drive before resending", async (t) => {
  const page = new EventTarget();
  page.hidden = true;
  const responses = [{ status: 0 }, { status: 308, range: "bytes=0-49" }, { status: 201, loaded: 25 }];
  const { promise, requests, progress } = simulateUpload(t, responses, 100, page);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(requests.length, 1);
  page.hidden = false;
  page.dispatchEvent(new Event("visibilitychange"));
  await promise;
  assert.deepEqual(progress, [0.5, 0.75, 1]);
  assert.deepEqual(requests, [
    { range: "bytes 0-99/100", body: { start: 0, end: 100 } },
    { range: "bytes */100", body: null },
    { range: "bytes 50-99/100", body: { start: 50, end: 100 } },
  ]);
});

test("a probe without a range restarts even after partial progress", async (t) => {
  const responses = [{ status: 308, range: "bytes=0-49" }, { status: 503 }, { status: 308 }, { status: 200 }];
  const { promise, requests, progress } = simulateUpload(t, responses, 100);
  await promise;
  assert.deepEqual(progress, [0.5, 0, 1]);
  assert.deepEqual(requests.map((request) => request.range), [
    "bytes 0-99/100",
    "bytes 50-99/100",
    "bytes */100",
    "bytes 0-99/100",
  ]);
});

test("a malformed range stops recovery", async (t) => {
  const responses = [{ status: 503 }, { status: 308, range: "invalid" }];
  const { promise } = simulateUpload(t, responses, 100);
  await assert.rejects(promise, /invalid upload position/);
});

test("a status probe cannot skip bytes that were never sent", async (t) => {
  const responses = [{ status: 503 }, { status: 308, range: "bytes=0-4194304" }];
  const { promise, requests } = simulateUpload(t, responses, 5_000_000);
  await assert.rejects(promise, /invalid upload position/);
  assert.equal(requests.length, 2);
});

test("a lost response to the final chunk does not repeat the upload", async (t) => {
  const { promise, requests } = simulateUpload(t, [{ status: 503 }, { status: 200 }], 100);
  await promise;
  assert.deepEqual(requests, [
    { range: "bytes 0-99/100", body: { start: 0, end: 100 } },
    { range: "bytes */100", body: null },
  ]);
});

test("network errors stop after two status checks without resending the photo", async (t) => {
  const { promise, requests } = simulateUpload(t, [{ status: 0 }, { status: 502 }, { status: 0 }], 100);
  await assert.rejects(promise, /Connection interrupted/);
  assert.deepEqual(requests.slice(1), [
    { range: "bytes */100", body: null },
    { range: "bytes */100", body: null },
  ]);
});

test("Drive cannot confirm completion with a 308 even when it reports every byte", async (t) => {
  const { promise } = simulateUpload(t, [{ status: 308, range: "bytes=0-99" }], 100);
  await assert.rejects(promise, /invalid upload position/);
});

test("a chunk must advance the upload position", async (t) => {
  await assert.rejects(simulateUpload(t, [{ status: 308 }], 100).promise, /did not advance/);
});

test("an expired upload session stops the transfer", async (t) => {
  await assert.rejects(simulateUpload(t, [{ status: 404 }], 100).promise, /couldn't continue/);
});

test("photo hashes match the lowercase SHA-256 format used by Drive", async () => {
  const hash = await photoHash(new Blob(["abc"]));
  assert.equal(hash, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
});
