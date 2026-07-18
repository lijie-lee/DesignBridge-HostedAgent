import { DesignCommand, validateCommand } from "./command";
import { executeCommand } from "./executor";


type BridgeResponse = {
  ok: boolean;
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

export async function generateAndExecute(
  prompt: string,
  apiBase: string,
  api: any,
  fetcher: BridgeFetcher = fetch,
  executor: Executor = executeCommand,
) {
  const input = prompt.trim();
  if (!input) throw new Error("Design prompt is required");

  const response = await fetcher(`${apiBase}/designs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prompt: input }),
  });
  const body = await response.json();
  if (!response.ok) {
    throw new Error(body?.error?.message ?? "Design generation failed");
  }

  validateCommand(body);
  const command = body as DesignCommand;
  const result = await executor(command, api, fetcher);
  return { command, result };
}