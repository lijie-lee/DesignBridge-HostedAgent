**IMPORTANT:** This repository is a hackathon prototype. Review and test all
generated output before using it in production. AI responses can be inaccurate,
and design-changing actions should remain under human supervision.

# Foundry Figma Design Bridge

Foundry Figma Design Bridge lets a Microsoft Foundry hosted agent inspect and
modify existing Figma designs and generate native, editable Figma content. It
bridges a cloud-hosted conversational agent to Figma without copying the user's
Figma OAuth grant into Azure.

The project deliberately supports two paths:

- **Official Figma MCP:** the hosted agent queues work for a persistent local
  companion, which invokes the official Figma MCP using the local user's OAuth.
- **Native command generation:** the Figma plugin asks the hosted agent for a
  validated `DesignCommand` and applies it with the Figma Plugin API.

The first path provides high-fidelity access to an existing Figma URL. The
second path creates native Figma nodes and remains the reliable hackathon
fallback when the local MCP path is unavailable.

## What This Project Does

- Accepts conversational design requests through a Foundry hosted agent.
- Reads or modifies an existing Figma Design, FigJam, Slides, or Make URL with
  the official Figma MCP.
- Generates structured design commands from prompts and validates them against
  a shared JSON schema.
- Creates editable frames, text, variables, images, components, component sets,
  and instances through the Figma plugin.
- Streams hosted-agent progress over SSE, including heartbeats during long
  operations.
- Optionally exposes read-only GitHub tools through a Foundry toolbox and
  managed identity.

## Architecture

The system has four runtime components:

| Component | Location | Responsibility |
| --- | --- | --- |
| Foundry hosted agent | `src/github-copilot-invocations` | Conversation, model calls, tool routing, structured design generation, and SSE responses |
| Azure Function bridge | `src/design-bridge-api` | Job storage, validation, agent invocation, companion liveness, and plugin-facing HTTP routes |
| Local MCP companion | `src/figma-mcp-companion` | Claims official-Figma jobs and runs a restricted Copilot CLI process with local Figma OAuth |
| Figma plugin | `src/figma-plugin` | Sends prompts or redeems jobs, validates commands, and creates native Figma nodes |

The shared command contract is
[`contracts/design-command.schema.json`](contracts/design-command.schema.json).
The Function and hosted-agent copies are kept beside their runtimes for
packaging.

### Official Figma MCP flow

```text
User
  -> Foundry hosted agent
  -> Azure Function job queue
  -> local companion on the signed-in Mac
  -> restricted Copilot CLI process
  -> OfficialFigma MCP
  -> existing Figma URL
```

The hosted agent submits the request and polls the bridge. The companion proves
liveness, claims the job, starts Copilot CLI with only `OfficialFigma` enabled,
and returns the bounded result through the bridge in the same invocation.

### Native plugin flow

```text
User in Figma
  -> Figma plugin
  -> Azure Function
  -> Foundry hosted agent
  -> validated DesignCommand
  -> Figma Plugin API
  -> native editable nodes
```

The development plugin can send a prompt directly to the Function and apply the
returned command. The hosted agent can also create a one-time plugin job for
later redemption.

## Repository Layout

```text
azure.yaml                         Foundry and azd service configuration
contracts/                         Canonical structured design contract
infra/function/                    Azure Function infrastructure
src/github-copilot-invocations/    Hosted agent
src/design-bridge-api/             Function bridge and job store
src/figma-mcp-companion/           Persistent local official-MCP worker
src/figma-plugin/                  Native Figma plugin
toolboxes/                         Optional Foundry toolbox definitions
```

## Setup

The setup progresses from local dependencies to Azure deployment, then connects
the local Figma OAuth path and plugin.

### 1. Install prerequisites

- Python 3.10 or newer
- Node.js 20 or newer
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli)
- [Azure Developer CLI](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd)
- [Azure Functions Core Tools 4](https://learn.microsoft.com/azure/azure-functions/functions-run-local)
- [GitHub Copilot CLI](https://docs.github.com/copilot/how-tos/set-up/install-copilot-cli)
- Figma Desktop

On macOS, Azure Functions Core Tools can be installed with:

```bash
brew tap azure/functions
brew install azure-functions-core-tools@4
```

Install the Foundry azd extension used by this project:

```bash
azd ext install microsoft.foundry
```

### 2. Install project dependencies

From the repository root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r src/github-copilot-invocations/requirements.txt
.venv/bin/pip install -r src/design-bridge-api/requirements.txt
npm install --prefix src/figma-plugin
```

The local companion uses only the Python standard library and has no separate
package installation step.

### 3. Authenticate and configure the azd environment

```bash
az login
azd auth login
azd env new
```

If an environment already exists, select it with `azd env select` instead.
Configure the model and bridge values used by `azure.yaml`:

```bash
azd env set AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-5.4-mini
azd env set FIGMA_BRIDGE_API_URL=https://<function-app>.azurewebsites.net
azd env set FIGMA_BRIDGE_API_SCOPE=api://<bridge-app-id>/.default
```

`FIGMA_BRIDGE_API_SCOPE` is optional when the bridge has no Entra protection.
Do not put Figma OAuth tokens or other user credentials in azd variables.

### 4. Deploy the bridge and hosted agent

Provision resources once, then deploy the Function before the agent so its URL
is available to the agent runtime:

```bash
azd provision
azd deploy design-bridge-api
azd deploy DesignBridge-Hackathon
```

For an already-provisioned environment, repeat only the affected `azd deploy`
command. On Apple Silicon, use azd's remote build; the hosted service requires a
`linux/amd64` image.

The Function needs `TABLE_STORAGE_ENDPOINT` for durable production jobs. The
infrastructure provider currently owns the Foundry project and hosted agent;
confirm the Function App, Table Storage, managed identity, RBAC, and production
authentication for each environment.

### 5. Connect the official Figma MCP locally

Register the official server and authenticate as the same macOS user and
`HOME` that will run the companion:

```bash
copilot --version
copilot mcp add --transport http OfficialFigma https://mcp.figma.com/mcp
copilot
```

In the interactive Copilot session, ask it to call `OfficialFigma` `whoami`,
then complete the browser authorization. Verify that a restricted,
non-interactive process can reuse the grant:

```bash
copilot -p \
  'Call OfficialFigma whoami. Do not modify any Figma file.' \
  --disable-builtin-mcps \
  --available-tools=OfficialFigma \
  --allow-tool=OfficialFigma \
  --no-custom-instructions \
  --no-ask-user \
  --no-remote \
  --no-remote-export \
  --max-ai-credits=30 \
  --output-format=json
```

### 6. Start the local companion

For a local bridge:

```bash
export FIGMA_BRIDGE_API_URL=http://localhost:7071
.venv/bin/python src/figma-mcp-companion/companion.py
```

For an Entra-protected deployed bridge:

```bash
export FIGMA_BRIDGE_API_URL=https://<function-app>.azurewebsites.net
export FIGMA_BRIDGE_API_SCOPE=api://<bridge-app-id>/.default
.venv/bin/python src/figma-mcp-companion/companion.py
```

The companion gets a short-lived bridge token from the signed-in Azure CLI. Use
`--once` to run the Figma preflight and claim at most one job.

This development Mac also uses the user LaunchAgent
`com.foundaryfigma.companion` so the worker starts after login and restarts
after failure. That LaunchAgent is local machine configuration, not a portable
project artifact. Inspect it and its logs with:

```bash
launchctl print gui/$(id -u)/com.foundaryfigma.companion
tail -f ~/Library/Logs/FoundaryFigma/companion.log
tail -f ~/Library/Logs/FoundaryFigma/companion-error.log
```

### 7. Build and import the Figma plugin

For the deployed bridge:

```bash
FIGMA_BRIDGE_API_URL=https://<function-app>.azurewebsites.net/api \
  npm run build --prefix src/figma-plugin
```

For local Function development, use
`FIGMA_BRIDGE_API_URL=http://localhost:7071/api` instead. In Figma Desktop, open
**Plugins > Development > Import plugin from manifest** and select
`src/figma-plugin/manifest.json`.

### 8. Verify the running system

Check companion liveness:

```bash
curl -sS https://<function-app>.azurewebsites.net/api/figma-mcp/companion
```

Invoke the deployed agent against an existing Figma URL:

```bash
azd ai agent invoke \
  'Use the official Figma tools to inspect https://www.figma.com/design/<file-key>/<name> and summarize the selected design.'
```

This invokes the deployed model and may incur usage. A no-model local check is
to start the companion with `--once` while the queue is empty and confirm it
prints `Companion ready` after the `whoami` preflight.

## Local Development

Copy the Function settings template and set `FIGMA_AGENT_ENDPOINT` to the
version-independent hosted-agent invocations endpoint:

```bash
cp src/design-bridge-api/local.settings.json.example \
  src/design-bridge-api/local.settings.json
```

Keep `local.settings.json` local. Start Azurite and the Function in separate
terminals:

```bash
npx azurite --silent --location .azurite
```

```bash
cd src/design-bridge-api
func start --port 7071
```

Run the hosted agent locally on port 8088:

```bash
azd ai agent run
```

Invoke it with:

```bash
azd ai agent invoke --local '{"input":"Create a compact settings panel in Figma."}'
```

Rebuild the plugin whenever its source or bridge URL changes:

```bash
FIGMA_BRIDGE_API_URL=http://localhost:7071/api \
  npm run build --prefix src/figma-plugin
```

## Figma Workarounds and Limitations

These constraints are intentional for the hackathon prototype:

- **OAuth stays local.** Copilot CLI owns and refreshes Figma OAuth in the
  local user's credential store. The grant is never copied into the Foundry
  container, Function configuration, source code, or azd environment.
- **The cloud agent cannot call that grant directly.** It queues work through
  the Function for the persistent local companion.
- **The Mac must stay available.** The signed-in user session, Copilot CLI
  authentication, network connection, and companion must remain online during
  official Figma work. New jobs fail fast when companion heartbeats expire.
- **Official MCP targets an existing URL.** Creating a new Figma file is not
  supported because organization or team selection can require interaction.
- **Each job starts a fresh restricted process.** Only `OfficialFigma` is
  enabled; built-in MCPs, custom instructions, remote sessions, and interactive
  prompts are disabled. The minimum credit budget is 30.
- **The plugin is the native fallback.** Structured commands continue to work
  independently of local official-MCP delivery and create editable nodes.
- **Image hosts are temporarily broad.** The plugin manifest permits arbitrary
  HTTPS image hosts for the hackathon. Replace this with an explicit allowlist
  before publishing the plugin.
- **The direct plugin endpoint needs production hardening.** Require
  authentication and authorization, enforce rate limits, and restrict CORS
  before exposing it as a public service. The plugin must contain no secrets.

## Configuration and Operations

### Runtime settings

| Variable | Component | Default | Purpose |
| --- | --- | --- | --- |
| `AZURE_AI_MODEL_DEPLOYMENT_NAME` | Hosted agent | Required | Foundry model deployment |
| `FIGMA_BRIDGE_API_URL` | Agent, companion, plugin build | Required for bridge flows | Function base URL |
| `FIGMA_BRIDGE_API_SCOPE` | Agent, companion | Empty | Entra scope for a protected bridge |
| `FIGMA_MCP_TIMEOUT` | Agent, companion | 900 seconds | Complete official-MCP operation budget |
| `DESIGN_GENERATION_TIMEOUT` | Hosted agent | 900 seconds | Structured generation budget |
| `FIGMA_AGENT_TIMEOUT` | Function | 900 seconds | Function-to-agent operation budget |
| `FIGMA_JOB_TTL_SECONDS` | Function | 960 seconds | Job lifetime, leaving one minute for delivery |
| `SSE_HEARTBEAT_INTERVAL` | Hosted agent | 10 seconds | Keeps quiet invocation streams active |
| `TABLE_STORAGE_ENDPOINT` | Function | In-memory when empty | Durable production job storage |
| `TOOLBOX_ENDPOINT` | Hosted agent | Empty | Optional read-only GitHub toolbox |

Individual bridge HTTP calls use a 30-second timeout. The 15-minute settings
bound complete operations, while the 16-minute TTL leaves time to deliver the
result. Invalid or non-positive duration values fall back to safe defaults.

### Optional read-only GitHub toolbox

The toolbox definition is
[`toolboxes/designbridge-tools.yaml`](toolboxes/designbridge-tools.yaml). Its
GitHub credential belongs in a Foundry project connection and is not injected
into the hosted container. Once the connection exists, create the toolbox with:

```bash
azd ai toolbox create designbridge-tools \
  --from-file toolboxes/designbridge-tools.yaml \
  --no-prompt
```

`azure.yaml` maps the generated endpoint to `TOOLBOX_ENDPOINT`. Without it, the
agent keeps the Figma tools and simply omits GitHub tools.

## Testing

Run each suite from its package directory so local imports resolve correctly:

```bash
cd src/github-copilot-invocations
../../.venv/bin/python -m unittest discover -s tests -v
```

```bash
cd src/design-bridge-api
../../.venv/bin/python -m unittest discover -s tests -v
```

```bash
cd src/figma-mcp-companion
../../.venv/bin/python -m unittest discover -s tests -v
```

```bash
cd src/figma-plugin
npm test
npm run check
```

## Troubleshooting

### Companion is offline

Confirm the same macOS user completed Figma OAuth, then check the process,
bridge URL, optional scope, and liveness endpoint. A heartbeat older than 15
seconds is treated as offline.

### Figma authorization is requested repeatedly

The interactive authorization and companion must use the same user, `HOME`, and
MCP server name (`OfficialFigma`). Re-run the restricted `whoami` command from
the setup section before restarting the companion.

### A long invocation reports a network error

Confirm the deployed agent has `SSE_HEARTBEAT_INTERVAL=10` and that proxies do
not remove SSE comment frames. Also confirm the 900-second operation budgets and
960-second job TTL are aligned across the agent, Function, and companion.

### Local Function does not start

Verify Azure Functions Core Tools is installed, `local.settings.json` exists,
and Azurite is running when `AzureWebJobsStorage` is
`UseDevelopmentStorage=true`.

### Hosted image fails after a local build

Foundry requires `linux/amd64`. Prefer `azd deploy`, which performs a compatible
remote build. If a local image is unavoidable, build it with
`docker build --platform=linux/amd64`.
