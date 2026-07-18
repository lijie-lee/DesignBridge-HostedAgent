import { generateAndExecute } from "./direct";
import { getErrorMessage } from "./errors";
import { processNextJob } from "./queue";


declare const FIGMA_BRIDGE_API_URL: string;

figma.showUI(__html__, { width: 360, height: 310, themeColors: true });

let polling = false;

async function pollForAgentJob() {
  if (polling) return;
  polling = true;
  try {
    const result = await processNextJob(
      FIGMA_BRIDGE_API_URL,
      figma as any,
      fetch,
    );
    if (result) {
      figma.ui.postMessage({ type: "queue-complete", name: result.name });
    }
  } catch (error) {
    figma.ui.postMessage({
      type: "queue-error",
      message: getErrorMessage(error),
    });
  } finally {
    polling = false;
  }
}

void pollForAgentJob();
setInterval(pollForAgentJob, 2000);

figma.ui.onmessage = async (message) => {
  try {
    if (message.type === "generate") {
      const { command } = await generateAndExecute(
        String(message.prompt ?? ""),
        FIGMA_BRIDGE_API_URL,
        figma as any,
        fetch,
      );
      figma.ui.postMessage({ type: "complete", name: command.name });
    }
  } catch (error) {
    figma.ui.postMessage({
      type: "error",
      message: getErrorMessage(error),
    });
  }
};