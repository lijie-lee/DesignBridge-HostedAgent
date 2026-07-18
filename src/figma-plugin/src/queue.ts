import { DesignCommand, validateCommand } from "./command";
import { getErrorMessage } from "./errors";
import { executeCommand } from "./executor";


type BridgeResponse = {
  ok: boolean;
  status: number;
  json: () => Promise<any>;
  arrayBuffer: () => Promise<ArrayBuffer>;
};

type BridgeRequestInit = {
  method: "POST";
  headers: Record<string, string>;
  body: string;
};

type BridgeFetcher = (url: string, init?: BridgeRequestInit) => Promise<BridgeResponse>;
type Executor = (
  input: unknown,
  api: any,
  fetcher: (url: string) => Promise<{ arrayBuffer: () => Promise<ArrayBuffer> }>,
) => Promise<{ pageId: string; rootNodeIds: string[] }>;

async function completeJob(
  apiBase: string,
  code: string,
  claimToken: string,
  result: Record<string, unknown>,
  fetcher: BridgeFetcher,
) {
  const response = await fetcher(`${apiBase}/jobs/${code}/complete`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ claimToken, result }),
  });
  if (!response.ok) {
    const body = await response.json();
    throw new Error(body?.error?.message ?? "Could not complete the design job");
  }
}

export async function processNextJob(
  apiBase: string,
  api: any,
  fetcher: BridgeFetcher = fetch,
  executor: Executor = executeCommand,
) {
  const response = await fetcher(`${apiBase}/jobs/next`);
  if (response.status === 204) return null;

  const job = await response.json();
  if (!response.ok) {
    throw new Error(job?.error?.message ?? "Could not claim a design job");
  }

  validateCommand(job.command);
  const command = job.command as DesignCommand;
  try {
    const result = await executor(command, api, fetcher);
    await completeJob(apiBase, job.code, job.claimToken, result, fetcher);
    return { name: command.name, result };
  } catch (error) {
    const message = getErrorMessage(error);
    try {
      await completeJob(
        apiBase,
        job.code,
        job.claimToken,
        { status: "failed", message },
        fetcher,
      );
    } catch {}
    throw error;
  }
}