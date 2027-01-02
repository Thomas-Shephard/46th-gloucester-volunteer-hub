const { unstable_startWorker } = require("wrangler");

async function withWorker(entrypoint, run, secrets = {}, moduleRoot = process.cwd()) {
  const bindings = {};

  for (const [name, value] of Object.entries(secrets)) {
    bindings[name] = { type: "secret_text", value };
  }

  const worker = await unstable_startWorker({
    config: "wrangler.tools.jsonc",
    entrypoint,
    bindings,
    build: {
      moduleRoot,
      moduleRules: [
        { type: "PythonModule", globs: ["src/hub/**/*.py", "hub/**/*.py"] },
        { type: "ESModule", globs: ["tokens.mjs"] },
      ],
    },
    envFiles: [],
    dev: {
      server: { hostname: "127.0.0.1", port: 0 },
      inspector: false,
      watch: false,
      persist: false,
      logLevel: "error",
    },
  });

  try {
    await worker.ready;
    return await run(worker);
  } finally {
    await worker.dispose();
  }
}

module.exports = { withWorker };
