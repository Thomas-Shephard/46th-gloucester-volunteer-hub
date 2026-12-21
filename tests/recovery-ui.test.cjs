const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const crypto = require("node:crypto").webcrypto;

async function openUploader() {
  const elements = new Map();
  function element() {
    return {
      value: "",
      hidden: false,
      disabled: false,
      textContent: "",
      classList: { toggle() {}, add() {}, remove() {} },
      children: [],
      focus() {
        this.focused = true;
      },
      addEventListener() {},
      setAttribute() {},
      replaceChildren() {
        this.children = [];
      },
      append(...items) {
        this.children.push(...items);
      },
      add() {},
      checkValidity() {
        return true;
      },
      reportValidity() {
        return true;
      },
    };
  }
  const html = fs.readFileSync("public/photos/index.html", "utf8");
  const ids = [...html.matchAll(/id="([^"]+)"/g)].map((m) => m[1]);
  ids.forEach((id) => elements.set(id, element()));
  elements.get("event-year").value = "2026";
  const years = elements.get("album-year");
  years.add = (option) => {
    if (!years.children.length) years.value = String(option.value);
    years.append(option);
  };
  const values = new Map();
  const storage = {
    get length() {
      return values.size;
    },
    key: (i) => [...values.keys()][i],
    getItem: (k) => values.get(k) || null,
    setItem: (k, v) => values.set(k, v),
    removeItem: (k) => values.delete(k),
  };
  const calls = [],
    sent = [];
  let partialFinished = false;
  const context = vm.createContext({
    crypto,
    console,
    URL,
    AbortSignal,
    localStorage: storage,
    confirm: () => true,
    location: {
      href: "http://localhost:8787/photos/",
      origin: "http://localhost:8787",
      reload() {
        throw new Error("Unexpected reload");
      },
      replace(url) {
        this.redirected = url;
      },
    },
    window: { addEventListener() {} },
    navigator: { locks: { request: async (name, options, callback) => callback({}) } },
    Option: function (text, value) {
      this.text = text;
      this.value = value;
    },
    document: {
      getElementById: (id) => elements.get(id),
      querySelectorAll: () => [],
      createElement: element,
    },
    fetch: async (path, options = {}) => {
      calls.push(path);
      let body = {};
      let status = 200;
      if (path === "/api/config")
        body = {
          uploads_enabled: true,
          founding_year: 1953,
          extensions: [".jpg"],
          max_files: 200,
          max_file_bytes: 25 * 1024 * 1024,
          album_sections: ["Cubs", "Scouts", "Whole Group"],
          user: { sub: "leader", email: "leader@example.org", given_name: "Alex" },
        };
      else if (path.startsWith("/api/events")) body = { events: [] };
      else if (path === "/api/uploads/resume") body = { access: "fresh" };
      else if (path === "/api/uploads/recover") {
        assert.equal(options.headers["X-Upload-Access"], "fresh");
        assert.equal(JSON.parse(options.body).receipt, "partial");
        body = {
          sha256: await context.photoHash(original),
          url: "https://www.googleapis.com/upload/drive/v3/files",
          mime: "image/jpeg",
        };
      } else if (path === "/api/uploads/complete") {
        const ref = JSON.parse(options.body).receipt;
        if (ref === "complete" || partialFinished)
          body = { verified: true, folder_url: "https://drive.google.com/drive/folders/test" };
        else {
          status = 409;
          body = { detail: "Not yet complete" };
        }
      } else throw new Error("Unexpected endpoint " + path);
      return { ok: status === 200, status, json: async () => body };
    },
  });
  const scripts = [...html.matchAll(/<script src="([^"]+)"/g)].map((m) =>
    fs.readFileSync("public" + m[1], "utf8"),
  );
  const app = scripts.pop();
  for (const script of scripts) vm.runInContext(script, context);
  const original = {
    name: "partial.jpg",
    size: 3,
    arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer,
  };
  context.preparePhoto = async (file) => file;
  context.sendPhoto = async (session, file) => {
    sent.push(file.name);
    partialFinished = true;
  };
  vm.runInContext(app, context);
  await new Promise((resolve) => setImmediate(resolve));
  return { context, elements, years, original, storage, calls, sent };
}

test("resume verifies finished files and sends only the reselected original", async () => {
  const { context, elements, original, storage, calls, sent } = await openUploader();
  const digest = await context.photoHash(original);
  context.saveRecovery(
    storage,
    "leader",
    { title: "Camp" },
    "album",
    [
      { file: { name: "complete.jpg", size: 3 }, sha256: "a".repeat(64), receipt: "complete" },
      { file: original, sha256: digest, receipt: null },
    ],
    2026,
    Date.now() + 10000,
    "batch",
  );
  assert.equal(vm.runInContext("files.length", context), 0);
  context.restoreBatch("batch");
  assert.equal(elements.get("recovery-panel").hidden, false);
  assert.equal(elements.get("workspace").hidden, false);
  assert.equal(elements.get("dropzone").hidden, true);
  const locks = context.navigator.locks;
  context.navigator.locks = { request: async (name, options, fn) => fn(null) };
  const callsBeforeConflict = calls.length;
  await elements.get("upload").onclick();
  assert.equal(calls.length, callsBeforeConflict);
  assert.match(elements.get("feedback").textContent, /another tab/);
  context.navigator.locks = locks;
  // A different tab creates a session after this tab loaded the batch.
  const key = context.recoveryKey("leader", "batch");
  const newer = JSON.parse(storage.getItem(key));
  newer.files[1].receipt = "partial";
  storage.setItem(key, JSON.stringify(newer));
  await elements.get("upload").onclick();
  assert.equal(vm.runInContext("files[0].done", context), true);
  assert.equal(vm.runInContext("files[1].receipt", context), "partial");
  assert.equal(vm.runInContext("files[1].done", context), false);
  assert.deepEqual(sent, []);
  assert.ok(!calls.includes("/api/uploads/recover"));
  await elements.get("reselect").onchange({ target: { files: [original], value: "selected" } });
  context.preparePhoto = async () => ({ arrayBuffer: async () => new Uint8Array([4, 5, 6]).buffer });
  await elements.get("upload").onclick();
  assert.deepEqual(sent, []);
  assert.match(vm.runInContext("files[1].status", context), /different copy/);
  context.preparePhoto = async (file) => file;
  await elements.get("upload").onclick();
  assert.equal(calls.filter((path) => path === "/api/uploads/resume").length, 3);
  assert.deepEqual(sent, ["partial.jpg"]);
  assert.equal(vm.runInContext("files.every(e=>e.done)", context), true);
  assert.equal(elements.get("recovery-panel").hidden, true);
  assert.equal(elements.get("upload").hidden, true);
  assert.match(elements.get("feedback").textContent, /2 uploaded/);
  assert.equal(elements.get("upload").disabled, true);
  assert.equal(elements.get("clear").textContent, "Start another upload");
  assert.ok(!calls.includes("/api/uploads/start"));
  assert.ok(!calls.includes("/api/uploads/batch"));
  assert.equal(storage.getItem(key), null);
  const beforeStale = calls.length;
  await elements.get("upload").onclick();
  assert.equal(calls.length, beforeStale);
  assert.match(elements.get("feedback").textContent, /completed or discarded/);
});

test("retry reuses the original hash and skips renamed duplicates", async () => {
  const { context, elements, original, sent } = await openUploader();
  context.original = original;
  vm.runInContext(
    "files = [{file:original}, {file:{...original,name:'renamed.jpg'}}]; selected = {id:'camp',title:'Camp'}",
    context,
  );
  const duplicateCalls = [];
  context.fetch = async () => {
    throw new Error("Batch unavailable");
  };
  await elements.get("upload").onclick();
  assert.match(elements.get("feedback").textContent, /Batch unavailable/);
  const hash = context.photoHash;
  let hashes = 0;
  context.photoHash = (file) => {
    hashes++;
    return hash(file);
  };
  context.fetch = async (path) => {
    duplicateCalls.push(path);
    if (path.startsWith("/api/uploads/batch"))
      return { ok: true, json: async () => ({ album: "new-album" }) };
    if (path === "/api/uploads/start")
      return {
        ok: true,
        json: async () => ({
          duplicate: true,
          verified: true,
          folder_url: "https://drive.google.com/drive/folders/test",
        }),
      };
    throw new Error("Unexpected request " + path);
  };
  await elements.get("upload").onclick();
  assert.equal(hashes, 1); // Retry hashes only the prepared copy.
  context.photoHash = hash;
  assert.equal(vm.runInContext("files.length", context), 1);
  assert.equal(vm.runInContext("files[0].status", context), "Already in this album");
  assert.equal(duplicateCalls.filter((p) => p === "/api/uploads/start").length, 1);
  assert.deepEqual(sent, []);
  assert.match(elements.get("feedback").textContent, /2 duplicates skipped/);
  context.clearSelection();
  context.addFiles([original, { ...original, arrayBuffer: async () => new Uint8Array([3, 2, 1]).buffer }]);
  await elements.get("upload").onclick();
  assert.equal(vm.runInContext("files.length", context), 2);
  assert.equal(duplicateCalls.filter((p) => p === "/api/uploads/start").length, 3);
});

test("a conflicting photo stays put until the volunteer confirms a move", async () => {
  const { context, elements, original, sent } = await openUploader();
  for (const move of [false, true]) {
    context.clearSelection();
    vm.runInContext(
      "selected = {id:'camp',title:'Autumn camp',startsAt:'2026-10-16T17:00:00Z',endsAt:'2026-10-18T15:00:00Z'}",
      context,
    );
    context.addFiles([original]);
    let moves = 0;
    context.fetch = async (path) => {
      if (path.startsWith("/api/uploads/batch"))
        return { ok: true, json: async () => ({ album: "new-album" }) };
      if (path === "/api/uploads/start")
        return {
          ok: false,
          status: 409,
          json: async () => ({
            detail: {
              code: "different_album",
              message: "Already in another album",
              current_album: "Summer camp",
              target_album: "Autumn camp",
              taken_at: "2026:10:17 14:32:00",
              current_url: "https://drive.google.com/drive/folders/current",
              move_ticket: "signed-move",
            },
          }),
        };
      if (path === "/api/uploads/move") {
        moves++;
        return {
          ok: true,
          json: async () => ({ verified: true, folder_url: "https://drive.google.com/drive/folders/test" }),
        };
      }
      throw new Error("Unexpected request " + path);
    };
    await elements.get("upload").onclick();
    assert.equal(moves, 0);
    const entry = vm.runInContext("files[0]", context);
    assert.equal(entry.conflict.current_album, "Summer camp");
    assert.match(elements.get("feedback").textContent, /keep or move/);
    if (move) {
      context.confirm = () => false;
      await context.resolvePhoto(entry, true);
      assert.equal(moves, 0);
      assert.ok(!entry.done);
      context.confirm = (message) => {
        assert.match(message, /Summer camp.*Autumn camp/);
        return true;
      };
    }
    await context.resolvePhoto(entry, move);
    assert.equal(moves, move ? 1 : 0);
    assert.equal(entry.done, true);
    assert.equal(entry.status, move ? "Moved to selected event" : "Kept in Summer camp");
    assert.match(elements.get("feedback").textContent, move ? /0 uploaded\. 1 moved/ : /0 uploaded\. 1 kept/);
    assert.deepEqual(sent, []);
  }
});

test("descriptions reuse previews and queue failures without blocking uploads", async () => {
  const { context, elements, original, storage, sent } = await openUploader();
  for (const scenario of ["automatic", "unavailable", "unsupported"]) {
    context.clearSelection();
    vm.runInContext("config.captions_enabled = true; selected = {id:'camp',title:'Camp'}", context);
    context.addFiles([original]);
    let upload;
    let decoded = 0;
    if (scenario === "automatic") vm.runInContext("files[0].preview = 'thumbnail'", context);
    context.photoPreview = async () => {
      decoded++;
      if (scenario === "unsupported") throw new Error("unsupported");
      return "thumbnail";
    };
    context.captionPreview = async (blob) => {
      assert.equal(blob, "thumbnail");
      return "PREVIEW";
    };
    context.fetch = async (path, options) => {
      if (path.startsWith("/api/uploads/batch"))
        return { ok: true, json: async () => ({ album: "ai-album" }) };
      if (path === "/api/uploads/start") {
        upload = JSON.parse(options.body);
        return {
          ok: true,
          json: async () => ({
            receipt: "new",
            url: "https://www.googleapis.com/upload/drive/v3/files",
            pending_caption: ["unsupported", "unavailable"].includes(scenario),
          }),
        };
      }
      if (path === "/api/uploads/complete")
        return {
          ok: true,
          json: async () => ({ verified: true, folder_url: "https://drive.google.com/drive/folders/test" }),
        };
      throw new Error("Unexpected request " + path);
    };
    await elements.get("upload").onclick();
    assert.equal(upload.preview, ["automatic", "unavailable"].includes(scenario) ? "PREVIEW" : undefined);
    assert.equal(decoded, ["unavailable", "unsupported"].includes(scenario) ? 1 : 0);
    assert.equal(vm.runInContext("files[0].done", context), true);
    if (["unavailable", "unsupported"].includes(scenario))
      assert.match(elements.get("feedback").textContent, /retried automatically/);
  }
  context.clearSelection();
  const starts = [];
  context.photoPreview = async () => "thumbnail";
  context.addFiles([
    original,
    ...[4, 5].map((n) => ({ ...original, arrayBuffer: async () => new Uint8Array([n, 2, 1]).buffer })),
  ]);
  context.fetch = async (path, options) => {
    if (path.startsWith("/api/uploads/batch")) return { ok: true, json: async () => ({ album: "batch" }) };
    if (path === "/api/uploads/start") {
      starts.push(JSON.parse(options.body));
      return { ok: true, json: async () => ({ receipt: "ok", pending_caption: true }) };
    }
    if (path === "/api/uploads/complete")
      return { ok: true, json: async () => ({ verified: true, folder_url: "#" }) };
    throw new Error("Unexpected request " + path);
  };
  await elements.get("upload").onclick();
  assert.deepEqual(starts.map((body) => body.index).sort(), [0, 1, 2]);
  assert.ok(starts.every((body) => body.preview === "PREVIEW"));
  context.clearSelection();
  const writes = storage.setItem;
  const previousTransfers = sent.length;
  storage.setItem = (key, value) => {
    if (JSON.parse(value).files.some((file) => file.receipt)) throw new Error("Full");
    writes(key, value);
  };
  context.addFiles([original]);
  await elements.get("upload").onclick();
  assert.match(vm.runInContext("files[0].status", context), /Cannot save/);
  assert.equal(sent.length, previousTransfers);
  storage.setItem = writes;
});

test("shared event links open compactly and preserve sign-in redirects", async () => {
  const { context, elements } = await openUploader();
  context.location.href = "http://localhost:8787/photos/?event=a%26b&year=2024";
  let shared;
  const share = async (data) => {
    shared = data.url;
  };
  context.navigator.clipboard = {
    writeText: async (link) => {
      shared = link;
    },
  };
  context.fetch = async (path) => ({
    ok: true,
    json: async () =>
      path === "/api/config"
        ? {
            name: "Example",
            founding_year: 1953,
            user: { sub: "leader" },
            album_sections: [],
          }
        : { events: [{ title: "Changed name", id: "a&b", startsAt: "2024-01-01", sections: [] }] },
  });
  await context.start();
  assert.equal(context.document.title, "Upload photos · Example");
  assert.equal(vm.runInContext("selected.title", context), "Changed name");
  assert.equal(elements.get("destination-chooser").hidden, true);
  assert.equal(elements.get("destination-title").textContent, "Changed name");
  assert.equal(elements.get("destination-details").textContent, "Whole Group · 1 Jan 2024");
  elements.get("change-destination").onclick();
  assert.equal(elements.get("destination-chooser").hidden, false);
  assert.equal(elements.get("search").focused, true);
  assert.equal(elements.get("upload-links").hidden, false);
  await elements.get("share-upload").onclick();
  assert.equal(shared, context.location.href);
  shared = null;
  context.navigator.share = share;
  await elements.get("share-upload").onclick();
  assert.equal(shared, context.location.href);
  elements.get("search").value = "Changed";
  elements.get("search").oninput();
  assert.equal(vm.runInContext("selected.id", context), "a&b");
  elements.get("event-month").value = "03";
  elements.get("event-month").onchange();
  assert.equal(vm.runInContext("selected", context), null);
  assert.equal(elements.get("upload-links").hidden, true);
  await context.loadEvents("missing");
  assert.equal(vm.runInContext("selected", context), null);
  assert.equal(elements.get("upload-links").hidden, true);
  elements.get("search").value = "";
  context.location.href = "http://localhost:8787/photos/";
  context.fetch = async () => ({
    ok: true,
    json: async () => ({ uploads_enabled: false, user: null }),
  });
  context.navigator.locks = null;
  await context.start();
  assert.equal(elements.get("workspace").hidden, true);
  assert.equal(context.location.redirected, "http://localhost:8787/api/auth/login?photos=true");
  context.fetch = async () => ({ ok: true, json: async () => ({ requires_reauthentication: true, user: null }) });
  await context.start();
  assert.equal(context.location.redirected, "http://localhost:8787/api/auth/login?photos=true&renew=true");
});

test("event filters use London dates and match section names", async () => {
  const { context, elements } = await openUploader();
  vm.runInContext(
    `events = [
    {id:'boundary',title:'Summer camp',startsAt:'2026-06-30T23:30:00Z',endsAt:'2026-07-03T12:00:00Z',sections:[{id:'cubs',name:'Cubs'},{id:'scouts',name:'Scouts'}]},
    {id:'group',title:'Group camp',startsAt:'2026-07-15T12:00:00Z',sections:[]},
    {id:'winter',title:'Winter camp',startsAt:'2026-01-15T12:00:00Z',sections:[]}
  ]`,
    context,
  );
  elements.get("event-month").value = "07";
  elements.get("search").value = "scouts";
  context.renderEvents();
  assert.equal(elements.get("events").children.length, 1);
  assert.match(elements.get("events").children[0].children[1].children[1].textContent, /1\s*\u2013\s*3 Jul/);
  elements.get("search").value = "Whole Group";
  context.renderEvents();
  assert.equal(elements.get("events").children.length, 1);
  elements.get("search").value = "";
  context.renderEvents();
  assert.equal(elements.get("events").children.length, 2);
  elements.get("search").value = "Summer";
  context.renderEvents();
  assert.equal(elements.get("events").children.length, 1);
  elements.get("event-month").value = "01";
  context.renderEvents();
  assert.equal(elements.get("events").children.length, 0);
});

test("new albums match dates and sections and support sharing by year", async () => {
  const { context, elements, years } = await openUploader();
  let shared;
  context.navigator.share = async (data) => {
    shared = data.url;
  };
  elements.get("choose-new").onchange();
  assert.equal(elements.get("new-album-panel").hidden, false);
  elements.get("album-name").value = "Woodland walk";
  const [cubs, scouts, whole] = elements.get("album-sections").children.map((label) => label.children[0]);
  function check(input) {
    input.checked = true;
    input.oninput();
  }
  check(cubs);
  let lookups = 0;
  context.fetch = async (path) => {
    if (path.startsWith("/api/events?")) return { ok: true, json: async () => ({ events: [] }) };
    lookups++;
    return {
      ok: true,
      json: async () => ({
        matches: [
          {
            existing: "signed",
            title: "Camp",
            sections: ["Cubs", "Scouts"],
            destination: ["Photos", "1996", "Cubs and Scouts", "1996-06-01 Camp"],
          },
          {
            id: "other",
            title: "Walk",
            sections: ["Scouts"],
            destination: ["Photos", "1996", "Scouts", "1996-06-01 Walk"],
          },
        ],
      }),
    };
  };
  elements.get("album-date").value = "1996-06-01";
  elements.get("album-date").oninput();
  await new Promise((resolve) => setImmediate(resolve));
  const matches = elements.get("album-matches");
  assert.equal(matches.children.length, 1);
  matches.children[0].children[0].onclick();
  assert.equal(vm.runInContext("selected.existing", context), "signed");
  matches.children[0].children[0].onclick();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(vm.runInContext("selected.album.date", context), "1996-06-01");
  elements.get("year-only").checked = true;
  elements.get("year-only").oninput();
  assert.equal(matches.hidden, true);
  const beforeYearOnly = lookups;
  const currentYear = Number(
    new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", year: "numeric" }).format(new Date()),
  );
  assert.equal(vm.runInContext("selected.album.year", context), currentYear);
  assert.deepEqual(
    years.children.map((option) => option.value),
    Array.from({ length: currentYear - 1953 + 1 }, (_, i) => currentYear - i),
  );
  assert.equal(elements.get("album-date").disabled, true);
  assert.equal(elements.get("album-year").disabled, false);
  elements.get("album-year").value = "1995";
  elements.get("album-year").oninput();
  assert.equal(vm.runInContext("selected.album.date", context), null);
  assert.equal(vm.runInContext("selected.album.year", context), 1995);
  assert.equal(elements.get("upload-links").hidden, false);
  const originalFetch = context.fetch;
  context.fetch = async (path, opts) => {
    assert.equal(path, "/api/album-links");
    assert.deepEqual(JSON.parse(opts.body), {
      name: "Woodland walk",
      sections: ["Cubs"],
      year: 1995,
      date: null,
    });
    return { ok: true, json: async () => ({ id: "a".repeat(32) }) };
  };
  await elements.get("share-upload").onclick();
  assert.equal(shared, "http://localhost:8787/photos/?album=" + "a".repeat(32));
  context.fetch = originalFetch;
  check(whole);
  assert.equal(cubs.checked, false);
  assert.deepEqual([...vm.runInContext("selected.album.sections", context)], ["Whole Group"]);
  check(scouts);
  assert.equal(whole.checked, false);
  check(cubs);
  assert.deepEqual([...vm.runInContext("selected.album.sections", context)], ["Cubs", "Scouts"]);
  elements.get("album-name").value = "Walk/Run";
  elements.get("album-name").oninput();
  assert.equal(vm.runInContext("selected", context), null);
  elements.get("album-name").value = "Night hike";
  elements.get("album-name").oninput();
  assert.equal(vm.runInContext("selected.title", context), "Night hike");
  elements.get("choose-existing").onchange();
  assert.equal(elements.get("new-album-panel").hidden, true);
  assert.equal(vm.runInContext("selected", context), null);
  elements.get("choose-new").onchange();
  assert.equal(vm.runInContext("selected.album.name", context), "Night hike");
  assert.equal(lookups, beforeYearOnly);
  check(whole);
  elements.get("year-only").checked = false;
  elements.get("year-only").oninput();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(matches.children.length, 2);
  matches.children[1].children[0].onclick();
  assert.equal(vm.runInContext("selected.id", context), "other");
});

test("a failed album lookup leaves the new album selected", async () => {
  const { context, elements } = await openUploader();
  elements.get("choose-new").onchange();
  elements.get("album-name").value = "Camp";
  elements.get("album-sections").children[0].children[0].checked = true;
  elements.get("album-date").value = "2024-05-01";
  context.fetch = async () => ({ ok: false, status: 503, json: async () => ({}) });
  elements.get("album-date").oninput();
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(elements.get("album-matches").children[0].textContent, /Couldn't check for existing albums/);
  assert.equal(vm.runInContext("selected.album.name", context), "Camp");
});

test("a shared album opens without fetching events", async () => {
  const { context, elements } = await openUploader();
  const albumId = "b".repeat(32);
  context.location.href = "http://localhost:8787/photos/?album=" + albumId;
  const requests = [];
  context.fetch = async (path, options) => {
    requests.push([path, options.method ?? "GET"]);
    return {
      ok: true,
      json: async () =>
        path === "/api/config"
          ? { user: { sub: "leader" }, album_sections: [], founding_year: 1953 }
          : { name: "Hike", sections: ["Cubs"], date: "2024-05-01", year: 2024 },
    };
  };
  await context.start();
  assert.deepEqual(requests, [["/api/config", "GET"], ["/api/album-links/" + albumId, "GET"]]);
  assert.equal(elements.get("destination-chooser").hidden, true);
  assert.equal(elements.get("destination-title").textContent, "Hike");
  assert.equal(elements.get("destination-details").textContent, "Cubs · 1 May 2024");
});

test("album validation errors explain what to correct", async () => {
  const { context } = await openUploader();
  context.fetch = async () => ({
    ok: false,
    status: 422,
    json: async () => ({ detail: [{ type: "value_error", msg: "Value error, The album date and year must match" }] }),
  });
  await assert.rejects(context.api("/api/album-links", {}), { message: "The album date and year must match" });
});
