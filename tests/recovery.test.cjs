const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const crypto = require("node:crypto").webcrypto;
const config = { user: { sub: "leader" }, max_files: 2, max_file_bytes: 10 };

function setup() {
  const context = vm.createContext({ crypto });
  vm.runInContext(fs.readFileSync("public/photos/upload.js", "utf8"), context);
  const values = new Map();
  const storage = {
    get length() {
      return values.size;
    },
    key: (i) => [...values.keys()][i],
    removeItem: (k) => values.delete(k),
    getItem: (k) => values.get(k) || null,
    setItem: (k, v) => values.set(k, v),
  };
  return { context, storage, values };
}
test("checkpoint survives reopening without storing bytes or usable upload credentials", () => {
  const { context, storage, values } = setup();
  const entry = {
    file: { name: "photo.jpg", size: 10 },
    sha256: "a".repeat(64),
    receipt: "signed.upload.receipt",
    url: "SECRET_URL",
    done: true,
  };
  context.saveRecovery(
    storage,
    "leader",
    { title: "Camp" },
    "signed-album",
    [entry],
    2026,
    Date.now() + 10000,
    "batch",
  );
  const raw = [...values.values()][0];
  assert.ok(!raw.includes("SECRET"));
  const reloaded = setup().context.loadRecovery(storage, config, "batch");
  assert.equal(reloaded.files[0].receipt, "signed.upload.receipt");
  assert.equal(reloaded.files[0].done, undefined); // Never trust a saved success flag: verify with Drive again.
  assert.equal(context.loadRecovery(storage, { ...config, user: { sub: "another-leader" } }, "batch"), null);
});
test("recovery checks the configured batch and file size limits", () => {
  const { context, storage } = setup();
  const entry = { file: { name: "photo.jpg", size: 10 }, sha256: "a".repeat(64) };
  context.saveRecovery(storage, "leader", { title: "Camp" }, "album", [entry, entry], 2026, 1, "batch");
  for (const limit of [{ max_files: 1 }, { max_file_bytes: 9 }]) {
    assert.throws(() => context.loadRecovery(storage, { ...config, ...limit }, "batch"), /damaged/);
  }
  assert.equal(context.loadRecovery(storage, config, "batch").files.length, 2);
});

test("wrong photo with matching name and size is rejected by hash", async () => {
  const { context } = setup();
  const original = { name: "same.jpg", size: 3, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
  const wrong = { ...original, arrayBuffer: async () => new Uint8Array([3, 2, 1]).buffer };
  const entry = {
    file: { name: "same.jpg", size: 3 },
    needsFile: true,
    sha256: await context.photoHash(original),
  };
  assert.equal(await context.matchRecoveryFile([entry], wrong), false);
  assert.equal(entry.needsFile, true);
  const kept = { ...entry, done: true };
  assert.equal(await context.matchRecoveryFile([kept], original), false);
  assert.equal(await context.matchRecoveryFile([entry], original), true);
  assert.equal(entry.needsFile, false);
});

test("keep-in-current-album is saved as a skip choice, not an upload verification", () => {
  const { context, storage } = setup();
  context.saveRecovery(
    storage,
    "leader",
    { title: "Camp" },
    "album",
    [{ file: { name: "photo.jpg", size: 10 }, sha256: "a".repeat(64), kept: true, done: true }],
    2026,
    Date.now() + 10000,
    "batch",
  );
  const saved = context.loadRecovery(storage, config, "batch");
  assert.equal(saved.files[0].kept, true);
  saved.selected.fromSuggestion = true;
  storage.setItem(context.recoveryKey("leader", "batch"), JSON.stringify(saved));
  assert.throws(() => context.loadRecovery(storage, config, "batch"), /damaged/);
  assert.equal(saved.files[0].done, undefined);
});
test("storage failure and corrupted checkpoints stop recovery instead of silently starting again", () => {
  const { context, storage, values } = setup();
  assert.throws(
    () =>
      context.saveRecovery(
        {
          setItem() {
            throw new Error();
          },
        },
        "u",
        {},
        "",
        [],
        2026,
        1,
        "batch",
      ),
    /Cannot save/,
  );
  values.set(context.recoveryKey("leader", "batch"), "bad JSON");
  assert.throws(() => context.loadRecovery(storage, config, "batch"), /damaged/);
});

test("separate batches remain scoped to their owner", () => {
  const { context, storage } = setup();
  const entry = { file: { name: "photo.jpg", size: 10 }, sha256: "a".repeat(64) };
  for (const batch of ["first", "second"])
    context.saveRecovery(
      storage,
      "leader",
      { title: "Camp" },
      batch,
      [entry],
      2026,
      Date.now() + 10000,
      batch,
    );
  assert.deepEqual(Array.from(context.recoveryBatches(storage, "leader")).sort(), ["first", "second"]);
  assert.deepEqual(Array.from(context.recoveryBatches(storage, "other")), []);
  storage.removeItem(context.recoveryKey("leader", "first"));
  assert.equal(context.loadRecovery(storage, config, "second").album, "second");
});

test("only the same active batch is blocked; locks release after success and failure", async () => {
  const { context } = setup();
  const held = new Set();
  const locks = {
    async request(name, options, fn) {
      if (held.has(name)) return fn(null);
      held.add(name);
      try {
        return await fn({});
      } finally {
        held.delete(name);
      }
    },
  };
  let release;
  const active = context.withBatchLock(
    locks,
    "leader",
    "first",
    () => new Promise((resolve) => (release = resolve)),
  );
  await assert.rejects(
    context.withBatchLock(locks, "leader", "first", () => assert.fail("Must not upload")),
    /another tab/,
  );
  assert.equal(await context.withBatchLock(locks, "leader", "second", () => 42), 42);
  assert.equal(await context.withBatchLock(locks, "other", "first", () => 43), 43);
  release();
  await active;
  await assert.rejects(
    context.withBatchLock(locks, "leader", "first", () => {
      throw new Error("network");
    }),
    /network/,
  );
  assert.equal(await context.withBatchLock(locks, "leader", "first", () => 44), 44);
  await assert.rejects(
    context.withBatchLock(null, "leader", "first", () => assert.fail()),
    /current browser/,
  );
});
