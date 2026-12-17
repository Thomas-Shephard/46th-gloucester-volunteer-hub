const { randomUUID } = require("node:crypto");
const { withWorker } = require("./worker.cjs");

async function main() {
  const {
    GOOGLE_SERVICE_ACCOUNT_EMAIL,
    GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY,
    GOOGLE_DRIVE_UPLOAD_ROOT_ID,
  } = process.env;
  if (!GOOGLE_SERVICE_ACCOUNT_EMAIL || !GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY || !GOOGLE_DRIVE_UPLOAD_ROOT_ID) {
    throw new Error(
      "Set GOOGLE_SERVICE_ACCOUNT_EMAIL, GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY and GOOGLE_DRIVE_UPLOAD_ROOT_ID"
    );
  }
  const RUN_TOKEN = randomUUID();
  const result = await withWorker("tools/index_worker.py", async worker => {
    const response = await worker.fetch("http://localhost/", { headers: { Authorization: RUN_TOKEN } });
    if (!response.ok) throw new Error("Drive inventory failed. No SQL written.");
    return await response.text();
  }, {
    GOOGLE_SERVICE_ACCOUNT_EMAIL,
    GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY,
    GOOGLE_DRIVE_UPLOAD_ROOT_ID,
    RUN_TOKEN,
  });
  process.stdout.write(result);
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
