import assert from "node:assert/strict";
import test from "node:test";

import { processNextJob } from "../src/queue";


const apiBase = "http://localhost:7071/api";
const command = { version: 1, name: "Dashboard", variables: [], nodes: [{ type: "FRAME" }] };

test("returns null when no queued job is available", async () => {
  let executed = false;
  const result = await processNextJob(
    apiBase,
    {},
    async () => ({
      ok: true,
      status: 204,
      json: async () => null,
      arrayBuffer: async () => new ArrayBuffer(0),
    }),
    async () => {
      executed = true;
      return { pageId: "1:2", rootNodeIds: [] };
    },
  );

  assert.equal(result, null);
  assert.equal(executed, false);
});

test("executes and completes the next queued job", async () => {
  const requests: Array<{ url: string; init?: RequestInit }> = [];
  const fetcher = async (url: string, init?: RequestInit) => {
    requests.push({ url, init });
    return {
      ok: true,
      status: 200,
      json: async () => url.endsWith("/jobs/next")
        ? { code: "ABCD2345", command, claimToken: "claim-token" }
        : { status: "completed" },
      arrayBuffer: async () => new ArrayBuffer(0),
    };
  };

  const result = await processNextJob(apiBase, {}, fetcher, async (input) => {
    assert.deepEqual(input, command);
    return { pageId: "1:2", rootNodeIds: [] };
  });

  assert.equal(result?.name, "Dashboard");
  assert.equal(requests[0].url, `${apiBase}/jobs/next`);
  assert.equal(requests[1].url, `${apiBase}/jobs/ABCD2345/complete`);
  assert.deepEqual(JSON.parse(String(requests[1].init?.body)), {
    claimToken: "claim-token",
    result: { pageId: "1:2", rootNodeIds: [] },
  });
});

test("reports execution failures before rethrowing", async () => {
  const requests: Array<{ url: string; init?: RequestInit }> = [];
  const fetcher = async (url: string, init?: RequestInit) => {
    requests.push({ url, init });
    return {
      ok: true,
      status: 200,
      json: async () => url.endsWith("/jobs/next")
        ? { code: "ABCD2345", command, claimToken: "claim-token" }
        : { status: "completed" },
      arrayBuffer: async () => new ArrayBuffer(0),
    };
  };

  await assert.rejects(
    processNextJob(apiBase, {}, fetcher, async () => {
      throw new Error("Figma write failed");
    }),
    /Figma write failed/,
  );

  assert.deepEqual(JSON.parse(String(requests[1].init?.body)), {
    claimToken: "claim-token",
    result: { status: "failed", message: "Figma write failed" },
  });
});

test("preserves messages from non-Error Figma failures", async () => {
  const requests: Array<{ url: string; init?: RequestInit }> = [];
  const fetcher = async (url: string, init?: RequestInit) => {
    requests.push({ url, init });
    return {
      ok: true,
      status: 200,
      json: async () => url.endsWith("/jobs/next")
        ? { code: "ABCD2345", command, claimToken: "claim-token" }
        : { status: "completed" },
      arrayBuffer: async () => new ArrayBuffer(0),
    };
  };

  await assert.rejects(
    processNextJob(apiBase, {}, fetcher, async () => {
      throw { message: "Cannot set this Figma node position" };
    }),
  );

  assert.deepEqual(JSON.parse(String(requests[1].init?.body)), {
    claimToken: "claim-token",
    result: { status: "failed", message: "Cannot set this Figma node position" },
  });
});