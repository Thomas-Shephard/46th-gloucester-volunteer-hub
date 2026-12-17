const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("hub gates links on sign-in, welcomes the volunteer and handles failed sign-out", async () => {
  const elements = new Map(
    [...fs.readFileSync("public/index.html", "utf8").matchAll(/id="([^"]+)"/g)].map((m) => [
      m[1],
      { hidden: true, textContent: "", disabled: false },
    ]),
  );
  const node = () => ({
    children: [],
    append(...items) {
      this.children.push(...items);
    },
    replaceChildren() {
      this.children = [];
    },
    setAttribute(key, value) {
      this[key] = value;
    },
  });
  elements.set("links", node());
  const config = { login_enabled: true, user: null, name: "Example Scout Group", short_name: "Example" };
  const context = vm.createContext({
    document: { getElementById: (id) => elements.get(id), createElement: node, createElementNS: node },
    fetch: async () => ({ ok: true, json: async () => config }),
    location: {
      search: "?signin=denied",
      reload() {
        this.reloaded = true;
      },
    },
  });
  vm.runInContext(fs.readFileSync("public/hub.js", "utf8"), context);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(elements.get("login-screen").hidden, false);
  assert.equal(elements.get("hub").hidden, true);
  assert.match(elements.get("login-description").textContent, /another Google account/);
  assert.equal(elements.get("login-heading").textContent, "Example Scout Group");
  assert.equal(context.document.title, "Volunteer hub · Example");
  config.user = { given_name: "Alex" };
  config.links = {
    Example: [
      ["Upload photos", "/photos/", "upload"],
      ["Shop", "https://example.org/", "shop"],
    ],
  };
  await context.start();
  assert.equal(elements.get("login-screen").hidden, true);
  assert.equal(elements.get("hub").hidden, false);
  assert.equal(elements.get("welcome").textContent, "Welcome, Alex");
  const [heading, upload, shop] = elements.get("links").children[0].children;
  assert.equal(heading.textContent, "Example");
  assert.equal(upload.href, "/photos/");
  assert.equal(upload.target, undefined);
  assert.equal(shop.children[1], "Shop");
  assert.equal(shop.rel, "noopener noreferrer");
  context.fetch = async () => ({ ok: false });
  await elements.get("sign-out").onclick();
  assert.equal(context.location.reloaded, undefined);
  assert.equal(elements.get("sign-out").disabled, false);
  assert.match(elements.get("feedback").textContent, /Could not sign out/);
  context.fetch = async () => ({ ok: true });
  await elements.get("sign-out").onclick();
  assert.equal(context.location.reloaded, true);
});

test("search matches headings and links, hides empty groups and clears", () => {
  const links = [{ textContent: "Upload photos" }, { textContent: "Photo archive" }];
  const group = { querySelector: () => ({ textContent: "Example Group" }), querySelectorAll: () => links };
  const elements = {};
  const document = { getElementById: (id) => (elements[id] ??= {}), querySelectorAll: () => [group] };
  vm.runInNewContext(fs.readFileSync("public/hub.js", "utf8"), {
    document,
    fetch: async () => ({ ok: false }),
  });
  const search = (value) => elements["link-search"].oninput({ target: { value } });
  search("Example ARCHIVE");
  assert.deepEqual(
    links.map((link) => link.hidden),
    [true, false],
  );
  search("missing");
  assert.equal(group.hidden, true);
  assert.equal(elements["no-links"].hidden, false);
  search("");
  assert.equal(group.hidden, false);
  assert.equal(elements["no-links"].hidden, true);
  assert.deepEqual(
    links.map((link) => link.hidden),
    [false, false],
  );
});
