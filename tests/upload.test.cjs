const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("AI previews are resized and re-encoded, leaving originals untouched and closing decoded images", async () => {
  let closed = 0,
    drawn;
  const bitmap = {
    width: 2048,
    height: 1024,
    close() {
      closed++;
    },
  };
  const preview = new Blob(["pixels"], { type: "image/jpeg" });
  const canvas = {
    getContext: () => ({
      fillRect() {},
      drawImage(...args) {
        drawn = args;
      },
    }),
    toBlob: (callback, type, quality) => {
      assert.equal(type, "image/jpeg");
      assert.equal(quality, 0.8);
      callback(preview);
    },
  };
  class FileReader {
    readAsDataURL(blob) {
      assert.equal(blob, preview);
      this.result = "data:image/jpeg;base64,PREVIEW";
      this.onload();
    }
  }
  const context = vm.createContext({
    FileReader,
    createImageBitmap: async () => bitmap,
    document: { createElement: () => canvas },
  });
  vm.runInContext(fs.readFileSync("public/photos/photo-copy.js", "utf8"), context);
  const blob = await context.photoPreview({ name: "original.jpg" });
  assert.equal(await context.captionPreview(blob), "PREVIEW");
  assert.equal(await context.captionPreview({ size: 150001 }), undefined);
  assert.equal(canvas.width, 512);
  assert.equal(canvas.height, 256);
  assert.equal(drawn[0], bitmap);
  assert.equal(closed, 1);
  canvas.toBlob = (callback) => callback(null);
  await assert.rejects(context.photoPreview({}), /Preview unavailable/);
  assert.equal(closed, 2);
});

test("capture dates suggest albums without assuming missing metadata or ignoring multi-day camps", () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  const camp = { startsAt: "2026-10-16T17:00:00Z", endsAt: "2026-10-18T15:00:00Z" };
  assert.match(context.captureDateHint("2026:10:17 14:32:00", null, camp), /selected event/);
  assert.match(context.captureDateHint("2026:10:17 14:32:00", camp, null), /current event/);
  assert.match(context.captureDateHint("2026:10:17 14:32:00", camp, camp), /Both/);
  assert.match(context.captureDateHint(null, camp, camp), /unavailable/);
  assert.match(context.captureDateHint("2026:02:30 14:32:00", null, camp), /could not be read/);
  assert.match(
    context.captureDateHint("2026-10-15T23:30:00Z", null, camp),
    /Taken 2026-10-16.*selected event/,
  );
  assert.match(context.captureDateHint("2025:10:17 14:32:00", null, camp), /No matching/);
});

test("queue overlaps two files, processes each once and waits for both workers", async () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  let active = 0,
    peak = 0;
  const seen = [];
  await context.uploadQueue([0, 1, 2, 3, 4], async (entry) => {
    active++;
    peak = Math.max(peak, active);
    await new Promise((resolve) => setTimeout(resolve, 10));
    seen.push(entry);
    active--;
  });
  assert.equal(peak, 2);
  assert.equal(active, 0);
  assert.deepEqual(seen.sort(), [0, 1, 2, 3, 4]);
});

test("unexpected queue error waits for other worker before releasing controls", async () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  let finished = false;
  await assert.rejects(
    context.uploadQueue([0, 1], async (entry) => {
      if (entry === 0) throw new Error("unexpected");
      await new Promise((resolve) => setTimeout(resolve, 10));
      finished = true;
    }),
    /unexpected/,
  );
  assert.equal(finished, true);
});

function run(responses, bytes, resuming = true) {
  const ranges = [];
  class XHR {
    upload = {};
    open() {}
    setRequestHeader(key, value) {
      if (key === "Content-Range") ranges.push(value);
    }
    getResponseHeader() {
      return this.range;
    }
    send() {
      const next = responses.shift();
      assert.ok(next, "Unexpected request");
      Object.assign(this, next);
      if (next.error) this.onerror();
      else this.onload();
    }
  }
  const context = vm.createContext({ XMLHttpRequest: XHR });
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  const file = {
    size: bytes,
    slice(start, end) {
      return { start, end };
    },
  };
  return {
    promise: context.sendPhoto(
      { url: "https://www.googleapis.com/upload/drive/v3/files", mime: "image/png" },
      file,
      () => {},
      resuming,
    ),
    ranges,
  };
}
test("fresh upload sends bytes immediately without a status probe", async () => {
  const r = run([{ status: 200 }], 100, false);
  await r.promise;
  assert.deepEqual(r.ranges, ["bytes 0-99/100"]);
});
test("resume starts after acknowledged bytes and chunks correctly", async () => {
  const r = run(
    [{ status: 308, range: "bytes=0-262143" }, { status: 308, range: "bytes=0-4456447" }, { status: 200 }],
    5000000,
  );
  await r.promise;
  assert.deepEqual(r.ranges, [
    "bytes */5000000",
    "bytes 262144-4456447/5000000",
    "bytes 4456448-4999999/5000000",
  ]);
});
test("completed session does not resend bytes", async () => {
  const r = run([{ status: 200 }], 100);
  await r.promise;
  assert.equal(r.ranges.length, 1);
});
test("network errors and nonadvancing uploads fail visibly", async () => {
  await assert.rejects(run([{ error: true }], 100).promise, /Connection interrupted/);
  await assert.rejects(run([{ status: 308 }, { status: 308 }], 100).promise, /did not advance/);
  await assert.rejects(run([{ status: 404 }], 100).promise, /session unavailable/);
});

test("overall progress weights bytes and keeps transfer completion separate from verification", () => {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  const entries = [
    { file: { size: 10 }, done: true },
    { file: { size: 90 }, sent: 45 },
  ];
  assert.equal(context.batchProgress(entries).percent, 55);
  assert.equal(context.batchProgress(entries).done, 1);
  entries[1].sent = 90;
  assert.equal(context.batchProgress(entries).percent, 100);
  assert.equal(context.batchProgress(entries).done, 1);
  entries[1].sent = 18;
  assert.equal(context.batchProgress(entries).percent, 28);
  entries[1].done = true;
  assert.equal(context.batchProgress(entries).done, 2);
  assert.equal(context.batchProgress(entries).percent, 100);
  assert.equal(context.batchProgress([]).percent, 0);
});

test("JPEGs keep only safe EXIF and discard trailing data even if not resized", async () => {
  const context = vm.createContext({ Blob });
  vm.runInContext(fs.readFileSync("public/photos/photo-copy.js", "utf8"), context);
  const tiff = Buffer.from(
    "49492a0008000000020012010300010000000600000025880400010000002600000000000000",
    "hex",
  );
  const secret = Buffer.from("secret location");
  const exif = Buffer.concat([Buffer.from("Exif\0\0"), tiff, secret]);
  const jpeg = Buffer.concat([
    Buffer.from([255, 216, 255, 225, 0, exif.length + 2]),
    exif,
    Buffer.from([255, 218, 0, 2, 42, 255, 217]),
    secret,
  ]);
  const output = Buffer.from(await (await context.preparePhoto(new File([jpeg], "a.jpg"))).arrayBuffer());
  assert.ok(!output.includes(secret));
  assert.ok(output.includes(Buffer.from("120103000100000006000000", "hex")));
  assert.deepEqual(output.subarray(-7), Buffer.from([255, 218, 0, 2, 42, 255, 217]));
  for (const ext of ["jpg", "png", "webp", "heic"]) {
    await assert.rejects(context.preparePhoto(new File([secret], "x." + ext)), /metadata/);
  }
});

test("large JPEGs use 88% quality at up to 4096px and require 15% savings", async () => {
  function jpeg(n) {
    return Buffer.concat([Buffer.from([255, 216, 255, 218, 0, 2]), Buffer.alloc(n), Buffer.from([255, 217])]);
  }
  let bytes = 1900000;
  const canvas = {
    getContext: () => ({ drawImage() {} }),
    toBlob(callback, type, quality) {
      assert.equal(quality, 0.88);
      assert.equal(canvas.width, 4096);
      assert.equal(canvas.height, 2048);
      callback(new Blob([jpeg(bytes)], { type }));
    },
  };
  const ctx = vm.createContext({
    Blob,
    document: { createElement: () => canvas },
    createImageBitmap: async () => ({ width: 6000, height: 3000, close() {} }),
  });
  vm.runInContext(fs.readFileSync("public/photos/photo-copy.js", "utf8"), ctx);
  const file = new File([jpeg(2100000)], "camp.jpg");
  assert.equal((await ctx.preparePhoto(file)).size, file.size);
  bytes = 1500000;
  assert.equal((await ctx.preparePhoto(file)).size, 1500008);
});
