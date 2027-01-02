const assert = require("node:assert/strict");
const { createServer } = require("node:http");
const { once } = require("node:events");
const { text } = require("node:stream/consumers");
const { test } = require("node:test");
const { withWorker } = require("../tools/worker.cjs");

test("Worker HTTP requests preserve responses and enforce timeouts", { timeout: 60_000 }, async t => {
  const stub = createServer(async (req, res) => {
    if (req.url === "/stall?token=private-marker") return;
    if (req.url === "/redirect") return res.writeHead(302, { Location: "/unexpected" }).end();
    if (req.url !== "/upload" || req.method !== "POST" || req.headers["x-test"] !== "upload") {
      return res.writeHead(400).end();
    }
    const body = await text(req);
    res.writeHead(body === "test" ? 201 : 400, { Location: "/session" });
    res.end(Buffer.from(Array.from({ length: 256 }, (_, i) => i)));
  });

  stub.listen(0, "127.0.0.1");
  await once(stub, "listening");
  t.after(() => {
    stub.close();
    stub.closeAllConnections();
  });

  const STUB_URL = "http://127.0.0.1:" + stub.address().port;
  await withWorker("tests/http_worker.py", async worker => {
    const response = await worker.fetch("http://localhost/");
    const body = await response.text();
    assert.equal(response.status, 200, body);
    assert.equal(body, "passed");
  }, { STUB_URL });
});

test("the Worker binds the sign-in callback to its flow cookie", { timeout: 60_000 }, async () => {
  await withWorker("src/worker.py", async worker => {
    const { origin } = await worker.url;
    const login = await fetch(origin + "/api/auth/login", { redirect: "manual" });
    assert.equal(login.status, 303);
    const cookie = login.headers.get("set-cookie").split(";")[0];
    const state = new URL(login.headers.get("location")).searchParams.get("state");
    const callback = origin + "/api/auth/callback?error=access_denied&state=" + state;
    for (const [value, target] of [[cookie, "/"], [cookie + "x", "/?signin=failed"]]) {
      const response = await fetch(callback, { headers: { cookie: value }, redirect: "manual" });
      assert.equal(response.status, 303);
      assert.equal(response.headers.get("location"), target);
    }
  }, {
    APP_ORIGIN: "http://localhost:8787",
    GOOGLE_CLIENT_ID: "example",
    GOOGLE_CLIENT_SECRET: "test",
    SESSION_SECRET: "test-session-secret-".repeat(3),
  }, "src");
});
