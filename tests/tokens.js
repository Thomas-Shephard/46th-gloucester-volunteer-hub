import { createInterface } from "node:readline";
import * as tokens from "../src/tokens.mjs";

for await (const line of createInterface({ input: process.stdin })) {
  const [operation, ...args] = JSON.parse(line);
  try {
    console.log(JSON.stringify({ value: await tokens[operation](...args) ?? null }));
  } catch (error) {
    if (error.code == null && !(error instanceof TypeError)) throw error;
    console.log(JSON.stringify({ error: error.code ?? "Invalid token" }));
  }
}
