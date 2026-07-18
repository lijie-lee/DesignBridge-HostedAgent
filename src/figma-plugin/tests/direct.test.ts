import assert from "node:assert/strict";
import test from "node:test";

import { generateAndExecute } from "../src/direct";


const command = { version: 1, name: "Dashboard", variables: [], nodes: [{ type: "FRAME" }] };

test("rejects blank prompts before network access", async () => {
  let requested = false;

  await assert.rejects(
    generateAndExecute("  ", "http://localhost:7071/api", {}, async () => {
      requested = true;
      throw new Error("unexpected request");
    }),
    /prompt/i,
  );

  assert.equal(requested, false);
});

test("validates generated commands before Figma writes", async () => {
  let executed = false;
  const fetcher = async () => ({
    ok: true,
    json: async () => ({ version: 1 }),
    arrayBuffer: async () => new ArrayBuffer(0),
  });

  await assert.rejects(
    generateAndExecute("Create a dashboard", "http://localhost:7071/api", {}, fetcher, async () => {
      executed = true;
      return { pageId: "1:2", rootNodeIds: [] };
    }),
    /invalid design command/i,
  );

  assert.equal(executed, false);
});

test("posts the prompt and executes the generated command", async () => {
  let request: { url?: string; init?: RequestInit } = {};
  let executed: unknown;
  const fetcher = async (url: string, init?: RequestInit) => {
    request = { url, init };
    return {
      ok: true,
      json: async () => command,
      arrayBuffer: async () => new ArrayBuffer(0),
    };
  };

  const result = await generateAndExecute(
    "Create a dashboard",
    "http://localhost:7071/api",
    {},
    fetcher,
    async (input) => {
      executed = input;
      return { pageId: "1:2", rootNodeIds: [] };
    },
  );

  assert.equal(request.url, "http://localhost:7071/api/designs");
  assert.deepEqual(JSON.parse(String(request.init?.body)), { prompt: "Create a dashboard" });
  assert.deepEqual(executed, command);
  assert.equal(result.command.name, "Dashboard");
});