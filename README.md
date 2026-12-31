# openDesign · Open-source AI design studio

**English** · [简体中文](README.zh-CN.md)

**Build your own AI design team.** Start with a brief on an infinite canvas. Work with AI agents to compare concepts, refine copy and organize assets. Reuse your team and workflows on the next project.

[Quick start](#start) · [Brand example](#luma) · [Custom agents](#agents) · [Build a team](#teams) · [ModelScope](#models) · [Installation](#setup)

[![Apache 2.0](https://img.shields.io/badge/license-Apache_2.0-3264aa)](LICENSE) [![AgentScope](https://img.shields.io/badge/agents-AgentScope-6941c6)](#agents) [![ModelScope](https://img.shields.io/badge/models-ModelScope-087e8b)](#models)

| 16 design assistants | 7 built-in teams | Local-first infinite canvas |
| --- | --- | --- |
| Customize roles, tools, skills and models with AgentScope | Choose members, delegate tasks and review their work | Connect briefs, references and drafts with version history |

Connect **ModelScope** or another provider for text, vision, image editing, video and music. Projects and assets stay on your device by default. Cloud models receive the content needed for each request and may incur charges.

![Kitten short film with a brief, art direction, storyboard, reference frame and video connected on the canvas](docs/assets/readme/screenshots/02-canvas-overview.png)

**From brief to short film.** Follow the connections from left to right. The story and art direction feed into a shot list. Compare the reference frame with the video on the right to check that the kitten and lighting stay consistent.

![In-canvas Agent sidebar: team "短片组" processing, with Storyboard Planner, Art Director, and Edit Director all active](docs/assets/readme/screenshots/06-agent-team-demo.png)

**The film team at work.** The shot list stays on the canvas while the Agent sidebar shows the storyboard planner, art director and edit director working in parallel.

<a id="start"></a>

## Quick start

1. Install Bun 1.3.9, Node.js 20+, Python 3.12+ and uv. Run `./start-web.sh` from the repository root or `start-web.bat` on Windows. See [desktop and Docker setup](#setup).
2. Open the [local workspace](http://localhost:3000). In **Model Settings → Model Services (Channels)**, add your provider credentials and enable a chat model.
3. Create a canvas, open the assistant and select the brand design team. Try the brief below.

<a id="luma"></a>

## Example · A brand identity for LUMA Coffee

> Propose two visual directions for LUMA, a neighborhood coffee shop for office workers. Keep the look simple and warm. Compare how recognizable each identity would be on a cup and a storefront poster. Refine your recommended direction and prepare one poster for generation.

The diagram illustrates a possible workflow. The screenshots show the actual agent and team settings screens.

```mermaid
flowchart TD
    A["Brand brief"]
    B["Strategy and copy"]
    C["Visual concepts"]
    D["Use the recommended direction"]
    E["Refine on the canvas"]
    F["Confirm generation and review"]
    A --> B --> C --> D --> E --> F
    F -->|Revise| E
```

After choosing cream and dark brown, ask the team to check whether the wordmark reads clearly on a small cup. Compare drafts on the canvas. For a mockup, choose a compatible ModelScope image model. The assistant prepares drafts and lists the models and quantities in the sidebar. Expand the details to check prompts and parameters. Click **Confirm generation** once to submit the batch, or cancel to keep the drafts without generating.

| Custom agent | Custom team |
| --- | --- |
| ![Custom agent editor drawer showing name, description, persona, capability scope, allowed tools, model, and skills](docs/assets/readme/screenshots/04-agent-editor.png) | ![Team editor drawer with name, description, team persona, capability scope, model and skills, three team members, and Add member action](docs/assets/readme/screenshots/05-team-editor.png) |

<a id="agents"></a>

## Custom AI agents with AgentScope

New conversations start with **openDesign**. Use the canvas assistant header to choose from 16 assistants and 7 built-in teams. In Assistants → Design templates, edit the display name, instructions, model and tools, adjust usage limits, reorder members or restore defaults. You can copy templates or create a team from scratch. Clearing all tools limits the assistant to advice. Disabling a member makes dependent teams unavailable.

| Field | Description |
| --- | --- |
| Name and description | Names are unique per user; description summarizes responsibilities |
| Persona | Natural-language responsibilities, tone, and working style; affects the assistant's behavior and voice without changing canvas data |
| Capability scope | Read-only or canvas editor; Director permission is reserved for the built-in Director, so custom agents top out at "Canvas Editor" |
| Allowed tools | Filtered from AgentScope built-in tools by the capability ceiling: Read, Glob, Grep, FileWrite, FileEdit, Bash, PowerShell, AskUser; `Bash` / `PowerShell` execution requires confirmation, and write tools go through approval; Plan Mode exposes only read-only tools plus AskUser |
| Skills and model | All skills or selected skills; default model or a specific enabled model |
| Management | Create, edit, copy, disable, and delete; preset assistants cannot be deleted, granted Director permission, or turned into teams, but can be copied into custom assistants for further changes |

<details>
<summary>Examples, team controls and recovery</summary>

- **Solo** Select a text node, ask to change Friday to Saturday in its title and review the edit on the canvas. You can undo the turn. Depending on the role, assistants can create text or image drafts, connect selected nodes, move selections, configure media drafts, bind referenced assets and propose generation. An image draft contains no generated output. A media reference alone does not establish visual access.
- **Image inspection** Disabled by default. An administrator can set `OPENDESIGN_DESIGN_VISION_MODEL` to a verified image-capable model key. Outside plan mode, a permitted role can send one local PNG analysis attachment (up to 2 MiB) and the question to that matching model when you type `/看图 Describe the layout`. This may incur an extra charge. Clear the variable and restart the backend to disable it.
- **Team controls** Sending a brief starts a series of model requests that may incur charges. Before sending, expand the work plan to select deliverables or turn off automatic progress to work step by step. Intermediate stages do not resend attachments or skills. At delivery the lead can act on the original selection. Stop further steps to let the current stage finish. Budget limits, blocking reviews, errors and disconnects stop progress. Reconnecting does not restart the run. You can add requirements while paused and continue manually after resuming. Use @ to find members or canvas assets. Consult a member without advancing or assign a ready task. When starting a sequence manually, Balanced stops before review and delivery. Autonomous can include both.
- **Team** Choose the brand team and supply a name, audience, applications and constraints. Open the avatars to inspect members and handoffs. Expand the progress header for stage details. Browse results by stage, return to the original messages or check usage in the work log. The team uses its first choice and recommended options. If a required choice has no recommendation, use the form below the conversation. All deliverables are included by default. Selecting a subset previews prerequisites. After clearing a selection, choose an item or restore all deliverables. The team keeps prerequisites and review. The interface team uses the recommended page for variants. Automatic choices apply only to this run. In manual mode, choose the direction and page yourself. With long-term memory enabled, opt in to reuse a direction in later project conversations. Return blocking review issues to their authors for revision. If the same blocker recurs on unchanged work, review it and start a new conversation. Cancelling the team run stops further stages and invalidates pending proposals while preserving completed operations. Check the affected versions before rework. Earlier drafts and manual canvas edits are preserved. Start a new conversation after changing the team configuration. Each step can incur model charges.
- **Storyboards** Select a film or storyboard role and start the message with `/分镜 ` to enable script tools for that turn. Select the script and any linked media whose draft prompts could be updated.
- **Preview** Filter templates by type, discipline, tool or availability. Open the local preview to check tool access, stage dependencies, decisions and request limits. It does not save settings or send a brief. After two saves, open the revision comparison and enter an earlier revision number. Comparing saved settings leaves permissions and unsaved edits unchanged.
- **Resume** Stage buttons omit composer data by default. Opt in to share selected nodes, attachments and pinned skills for one step. Unsent text stays in the composer. Expand a stage to inspect usage, versions and authorized references. Stages removed from the scope retain their usage history. After interruption, review the canvas and history before reconciling usage. Reconciliation never resends operations. Retrying the same draft with the same assistant in one conversation reuses its nodes. Ask for a new batch to create a separate copy.
- **Methods** Add any of the 24 local design methods on the Skills page and pin a version in chat. Check installation and reselect the version if validation fails. Stage records stay local, but participating models receive relevant material. Keep credentials out of briefs.

</details>

<details>
<summary>Built-in roles, approvals, memory and workspace</summary>

openDesign's agent runtime is built on **AgentScope** (Apache-2.0, SysML team of Alibaba Tongyi Lab): [repository](https://github.com/agentscope-ai/agentscope) · [official documentation](https://docs.agentscope.io/). The backend uses `agentscope==2.0.13`, isolated to a single adapter at `backend-py/src/opendesign_backend/domains/assistant_engine/agentscope_adapter.py`.

- **Built-in and preset assistants**: The built-in "Director" coordinates canvas creation, can read and edit the canvas, and prepares generation proposals; its identity, tool boundaries, and enabled state are locked in code, while its name, description, persona, skills, and model can be adjusted. Three preset assistants are also seeded: "Visual Analysis", "Storyboard Planner", and "Prompt Engineer".

- **Creation and safety mechanisms**: Generation plans are frozen as proposals and only submitted after explicit user confirmation; design drafts are applied directly by default. Explicit per-write confirmation, command and skill script approvals still apply. The assistant supports Plan Mode, AskUser parking with answer / cancel resume, automatic and manual context compaction, turn budgets, session persistence, and resume after interruption.
- **Long-term memory and workspace sandbox**: Long-term memory is stored as local Markdown files under `<dataDir>/agent-memory/<userId>/<agentId>/Memory/` (isolated by user and assistant, with view and clear actions scoped to that assistant). File / command tools are confined by default to `<dataDir>/assistant-workspace/<userId>/` plus up to 8 additional configured workspace roots, constrained with `realpath` and sensitive-file filtering.

| Assistants list (with New Assistant / Build Team) | Custom agent editor drawer (persona, capability, tools, model, skills) |
| --- | --- |
| ![Assistants list with built-in agents, custom agents, team card, and New Assistant / Build Team actions](docs/assets/readme/screenshots/03-agents-list.png) | ![Custom agent editor drawer showing name, description, persona, capability scope, allowed tools, model, and skills](docs/assets/readme/screenshots/04-agent-editor.png) |

</details>

<a id="teams"></a>

## Build your own multi-agent design team

| Built-in design team | Example task |
| --- | --- |
| Branding | Compare positioning, palettes and packaging concepts |
| Graphic design | Plan poster layouts and information hierarchy |
| UI/UX | Map user flows and define interface guidelines |
| E-commerce | Plan product shots and detail pages |
| Illustration and IP | Keep characters consistent across views |
| Product design | Explore form, materials and use cases |
| Film and video | Turn scripts into storyboards and shot lists |

In Assistants, create a team, describe its responsibilities and add enabled agents. For example, ask a copywriter to draft headlines and a reviewer to check them against the brand voice.

- **Building a team**: Create teams with up to **8 members**, selected from enabled, non-Director, non-team, non-self assistants. Team leaders are bounded by the canvas-editor capability ceiling; each member has independent permissions and tools via their own `toolMode` / `toolIds`. Team depth is fixed at 1: members cannot own teams or obtain Director permission.
- **Delegation and synthesis**: Teams use AgentScope `TeamPipeline`; the leader delegates tasks and synthesizes member conclusions. Delegation cards show member status and task summaries, while member tool logs are not leaked into the main conversation.
- **Per-turn switching and context**: The in-canvas Agent sidebar can switch assistant identity per turn (switching is disabled while a reply is streaming and only affects the next message); context is partitioned per session + assistant, and history restores identity labels and delegation cards.
- **Approval and confirmation**: Team leaders can edit the canvas and prepare generation proposals; tasks are submitted only after the user clicks "Confirm generation", and cancelling produces no generation. Design stages are read-only. The team lead can edit the canvas after delivery according to the brief. Tool permissions for other teams are unchanged.

<details>
<summary>Film team and generation approval example</summary>

| Team editor drawer (persona and members) | Generation proposal card (actual run state) |
| --- | --- |
| ![Team editor drawer with name, description, team persona, capability scope, model and skills, three team members, and Add member action](docs/assets/readme/screenshots/05-team-editor.png) | ![Team-synthesized Confirm generation proposal card with model, 5 seconds, 16:9, 720p, English prompt, and confirmation button](docs/assets/readme/screenshots/06b-generation-proposal.png) |

> Note: the proposal card screenshot comes from an actual run in which the Edit Director was marked incomplete and the team status was "partially completed"; the screenshot preserves that state as-is.

</details>

<a id="models"></a>

## ModelScope integration

Use your own access token with the built-in ModelScope channel for API-Inference. These are plugin presets. Availability depends on the provider.

| Capability | Built-in preset models | Notes |
| --- | --- | --- |
| Text + vision multimodal | `Qwen/Qwen3.5-35B-A3B` | OpenAI-compatible chat; reference images are passed as `image_url` content arrays for image understanding and prompt reverse-engineering |
| Async image generation / editing | `MiniMax/MiniMax-H3-Image`, `Qwen/Qwen-Image-2.1-Turbo`, `openmoss/MOSS-Image-SFT` | Async tasks; reference image limits depend on the preset (e.g. H3-Image supports 1 image, Qwen-Image-2.1-Turbo supports 2, MOSS-Image-SFT is text-to-image only) |
| Async video generation | `MiniMax/MiniMax-H3` | Text-to-video and single-image-to-video; durations 3 / 5 / 10 s, multiple aspect ratios, and 480p / 720p / 1080p tiers |
| Async music generation | `ACE-Step/acestep-v15-xl-sft`, `MiniMax/MiniMax-Music3` | Async tasks using `prompt` + `lyrics` + `duration` |

> Model IDs change as ModelScope adds or removes models; always check the API-Inference example on the model page.

1. Register and sign in to a ModelScope account, **bind an Alibaba Cloud account, and complete real-name verification** (free inference is powered by Alibaba Cloud).
2. Obtain an Access Token (`ms-...`) from the [Access Token page](https://modelscope.cn/my/myaccesstoken).
3. In **Model Settings → Model Services (Channels)**, choose **ModelScope**, enter the API key, keep the default Base URL `https://api-inference.modelscope.cn/v1`, select the preset models to enable, and save.
4. Credentials are stored locally in `<dataDir>/local-model-config.json` (AES-256-GCM encrypted, file mode `0600`, masked as placeholders when read back) and are never echoed in plaintext.

Automatic discovery lists chat models only. For images, video and music, use presets or add compatible models by ID with `modelscope-image`, `modelscope-video` or `modelscope-audio`, respectively.

<details>
<summary>Quotas, restrictions and official documentation</summary>

- ModelScope API-Inference is free for registered users and positioned as a **non-commercial, non-profit** service with **no SLA** and dynamic rate limiting based on platform load; single concurrency is recommended. Use [API-Provider](https://www.modelscope.cn/docs/model-service/API-Inference/api-provider) for high concurrency or larger quotas.
- Check current platform rules for free quotas, Magicube credits and charges.
- Upstream errors carry readable reasons (such as insufficient balance or a full queue) and are surfaced in task failure diagnostics and retry entry points.

- [API-Inference introduction](https://www.modelscope.cn/docs/model-service/API-Inference/intro) · [API-Inference limits](https://www.modelscope.cn/docs/model-service/API-Inference/limits)
- [AIGC model gallery](https://www.modelscope.cn/aigc/models) · [Token management](https://www.modelscope.cn/docs/accounts/token)
- [Account registration](https://www.modelscope.cn/docs/accounts/registration) · [Bind Alibaba Cloud account](https://www.modelscope.cn/docs/accounts/aliyun-binding-and-authorization)
- [Magicube overview](https://www.modelscope.cn/docs/magicube/intro) · [Feedback](https://www.modelscope.cn/docs/community/contact-us)

</details>

## Infinite Canvas and Local-First Storage

Canvases, projects, assets, tasks, and model configuration live in the local workspace by default; credentials stay local and are never written into canvases, assets, or task records.

- **Freeform infinite canvas**: Zoom, pan, node connections, undo / redo, and reusable workflows; revision CAS conflict checks, snapshots and version history, node media projection, and reference asset review.
- **22 built-in node types**: Image, Text, Drawing, Storyboard Script (with storyboard table), Skill, Generation Config, Video, Audio, Backdrop/Frame, Reusable Workflow, Workflow Progress, Markdown, SVG, HTML, Panorama, Compare, Chart, Color Grade, Media Conversion, AI Upscale, Batch Creation Table, and 3D Director Stage; plugins can register new namespaced node types through the node registry.
- **Local-first data boundary**:

| Data | Location and mechanism |
| --- | --- |
| Main database | `<dataDir>/open_ai_canvas.db` (single-file SQLite, WAL mode, `busy_timeout=5000`) |
| Media and outputs | Materialized under `<dataDir>/` by `resource_store` / `resource_derive` |
| Model configuration and keys | `<dataDir>/local-model-config.json` (encrypted envelope on disk) and `<dataDir>/.settings-key` (`0600`, AES-256-GCM); keys stay local and never enter canvases, assets, or task records |
| Assistant long-term memory | `<dataDir>/agent-memory/<userId>/<agentId>/Memory/` (Markdown + `MEMORY.md` index, isolated by user and assistant) |
| Assistant workspace sandbox | `<dataDir>/assistant-workspace/<userId>/`, with up to 8 additional workspace roots; all paths are constrained via `realpath` with sensitive-file filtering |

- **Default data directories**: macOS `~/Library/Application Support/openDesign`, Windows `%APPDATA%\openDesign`, Linux `${XDG_CONFIG_HOME:-~/.config}/openDesign`.
- **Shared by web and desktop**: The web development backend and Electron desktop app use the same local data directory by default, sharing `open_ai_canvas.db` and encrypted model configuration. A workspace instance lock prevents two processes from opening the same directory; to run both simultaneously, give one side a separate directory with `--data-dir <dir>` (desktop) or `CANVAS_BACKEND_DATA_DIR=<dir>` (web backend).
- **Works offline**: Canvas editing, browsing local assets, and configuring local channels work offline; network access is needed only for generation, marketplaces, and similar actions. The desktop app does not bundle preconfigured models or keys; channels are configured by the user.

## Skills, Plugins, Workflows, and Production

- **Skill system (SKILL.md)**: Import and archive skills, record versions, switch and roll back versions, create private editable copies, pin skills to assistants, and import / sync from GitHub repositories; skill invocations run after confirmation. The skill marketplace and submissions depend on an external hub endpoint (see Current Limitations).
- **Plugins and multi-provider channels**: 73 declarative protocol plugins with `manifest.json` and 4 code plugins (`opendesign-plugin-ll2`, `opendesign-plugin-market`, `opendesign-plugin-modelscope`, `opendesign-plugin-slot-test`); plugin SDK and slot system; custom channels, Base URLs, locally encrypted keys, connectivity tests, custom proxies and outbound allowlists, and model capability admission.

![Plugins page: app plugin list, status, and install entry](docs/assets/readme/screenshots/09-plugins.png)

- **Script to final cut**: Project library and templates, characters and shots, project assets and candidates, chapter application and project workflows, style profiles, prompt templates; timeline render plans, timeline tasks, and browser-side FFmpeg (wasm) export; video smart erase, video upscaling (configured by channel + model), and the `tools/depth-capture/` tool source.
- **Durable task runtime**: Persistent tasks with leases and renewal, lease reclaim after crashes, cancellation state machine, idempotent submission, result materialization back into nodes, failure classification with readable Chinese reasons, and backend pricing / quota gates with cost estimation (the UI does not display billing copy). Failure cards in the real UI keep the reason plus retry / view-details actions.
- **Engineering and security**: AgentScope anti-corruption layer enforced by import-linter; secret scanning, public-doc audit, public-export audit, structure-budget, and brand audit scripts; diagnostics collection and redacted diagnostic-bundle export; Electron desktop packaging and auto-update framework; plugin SDK, local HTTP API, and read-only client write gate.

<details>
<summary>Workspace screenshot</summary>

![Home workspace with new canvas, quick actions, and recent projects](docs/assets/readme/screenshots/01-home-overview.png)

[更多图注 / Screenshot captions](docs/assets/readme/captions.md)

</details>

<a id="setup"></a>

## Installation and deployment

**Requirements:**

- **Bun** 1.3.9 (`web/package.json` specifies `bun@1.3.9`; Docker images use `oven/bun:1.3.13`)
- **Node.js 20+** (for `scripts/*.mjs` helper scripts and some tests)
- **Python 3.12+** (backend and `tools/depth-capture`; `backend-py/.python-version` is `3.12`)
- **uv** (Python dependency sync and execution)
- **Docker** (optional, for running backend and web via Compose)
- Desktop packaging needs native platform build tools. Desktop installers do not bundle ffmpeg / ffprobe; install ffmpeg on `PATH` or set `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` when video frame extraction or transcoding is needed.

**Desktop (build an installer for the current platform):**

```bash
# macOS / Linux; on Windows use package-desktop.ps1 or package-desktop.bat and build on the target OS
./package-desktop.sh --installer   # build current-platform installer; --dir builds an unpacked app only
```

See [docs/desktop-and-windows.md](docs/desktop-and-windows.md) for detailed desktop steps, native / cross Windows builds, and loopback-channel troubleshooting. Electron desktop build scripts cover macOS / Windows / Linux, and the Python sidecar must be packaged natively on the target OS.

**Web development (macOS / Linux):**

```bash
./start-web.sh                     # on Windows use start-web.ps1 or start-web.bat
```

The script installs dependencies, starts the Python backend (default `127.0.0.1:8080`) and Vite frontend (default `http://localhost:3000`), and injects local development variables `OPENDESIGN_UI_BOOTSTRAP`, `OPENDESIGN_ALLOWED_ORIGINS`, and `VITE_OWNER_TOKEN`.

**Docker Compose:**

```bash
# Local image mode
docker compose -f docker-compose.local.yml up --build

# Dev hot-reload mode (create local bind-mount directories first)
mkdir -p .local/project-workbench-debug .local/cache/uv .local/cache/backend-venv
docker compose -f docker-compose.dev.yml up
```

Open `http://localhost:3000`. The server profile has no launch token, so never expose the backend publicly; the dev Compose file binds the backend port to `127.0.0.1`.

<details>
<summary>Environment variables and developer reference</summary>

### Environment Variables

The table lists variable names and purposes only, never values. Put local configuration in the ignored `.env` or your shell environment; do not commit it.

| Variable | Purpose |
| --- | --- |
| `CANVAS_PROFILE` | Backend runtime profile (e.g. local or `server` mode) |
| `CANVAS_BACKEND_ADDR` | Backend listen address (usually injected by Compose in containers) |
| `CANVAS_BACKEND_DATA_DIR` | Backend local data directory |
| `CANVAS_WORKER_CONCURRENCY` | Background task worker concurrency |
| `CANVAS_ALLOW_PRIVATE_UPSTREAMS` | Allow upstreams on private networks (enable cautiously for local debugging) |
| `CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS` | Allowlist for private upstream hosts |
| `CANVAS_BUILD_VERSION` | Override build / runtime version; otherwise reads root `VERSION` |
| `VITE_API_PROXY_TARGET` | Vite dev-server `/api` proxy target |
| `VITE_CANVAS_BACKEND_URL` | Explicit backend URL for the frontend |
| `OPENDESIGN_FULL_MEDIA_RESOURCES` | Whether to build / package full media resources (`0` builds the slim variant) |
| `OPENDESIGN_DIST_PLATFORM` | Target platform for third-party notices and sidecar generation; set to `windows-amd64` for cross-built Windows sidecars |
| `OPENDESIGN_GATE_MODE` | Secret-scan gate mode; release audits use `strict` |
| `MODELSCOPE_ACCESS_TOKEN` | ModelScope token that local probe scripts may use; never commit, rotate if distributed |
| `OPENDESIGN_OWNER_TOKEN` / `VITE_OWNER_TOKEN` | Local admin API auth token; never commit. In web development, `VITE_OWNER_TOKEN` must equal `agent_owner_token` in the backend data directory |
| `OPENDESIGN_UI_BOOTSTRAP` | Set to `1` to allow local same-origin pages to issue built-in assistant UI sessions (local web development only) |
| `OPENDESIGN_ALLOWED_ORIGINS` | Comma-separated additional same-origin origins; allows the Vite dev URL in local web development |
| `VITE_DESKTOP_LAUNCH_TOKEN` | Local launch token used by the desktop shell when starting web; never commit |
| `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` | Path to the ffmpeg executable for video frame extraction / transcoding |

> Never commit anything from `.env`, `.local/`, `data/`, or `artifacts/`. The repository `.gitignore` and public-export scripts exclude these paths.

### Plugin and Agent Development Entry Points

- Plugin SDK and types: `packages/plugin-sdk/README.md`, `packages/plugin-sdk/index.d.ts`
- Declarative protocol plugins: `plugin-packages/*/manifest.json`, `plugin-packages/generate-catalog.mjs`, `plugin-packages/build-packages.sh`
- Built-in code plugin examples: `plugin-packages/opendesign-plugin-ll2/`, `opendesign-plugin-market/`, `opendesign-plugin-modelscope/`, `opendesign-plugin-slot-test/`
- Plugin development docs: [docs/content/docs/plugins/plugin-development.mdx](docs/content/docs/plugins/plugin-development.mdx)
- Host plugin installation and validation: `backend-py/src/opendesign_backend/domains/plugins/`
- Agent runtime and single adapter: `backend-py/src/opendesign_backend/domains/assistant_engine/` (AgentScope may appear only in `agentscope_adapter.py`)

Before submitting a plugin, verify the manifest's `license`, author, and third-party origin notices. Never put real API keys in source code or fixtures.

### Tests, Audits, and Versioning

```bash
# Secret scan (strict mode; non-git workspaces skip private/generated directories)
OPENDESIGN_GATE_MODE=strict node scripts/audit-secrets.mjs

# Public docs audit
sh scripts/audit-public-docs.sh .

# Public export and exported-tree audit
sh scripts/public-release-export.sh "$PWD" /tmp/opendesign-public-export
sh scripts/public-release-audit.sh /tmp/opendesign-public-export

# Structure budget
node scripts/structure-budget.mjs

# Frontend
cd web && bun run typecheck && bun run lint && bun run test

# Backend
cd backend-py && PYTHONPATH=src uv run lint-imports && uv run pytest tests/ -q

# Desktop
cd desktop && bun run typecheck && bun test test/

# Script unit tests
node --test scripts/audit-secrets.test.mjs scripts/audit-brand.test.mjs scripts/configure-ubuntu-apt.test.mjs
```

Some browser tests depend on Playwright / Chromium and local system dependencies; if a browser or system dependency is missing, install what the failure requires rather than skipping or faking results.

- Root `VERSION` is the release version source (`vMAJOR.MINOR.PATCH`), currently `v1.0.0`.
- `desktop/package.json` and desktop installer versions follow `VERSION` (without the `v` prefix); `web/package.json` and `backend-py/pyproject.toml` are synced with `VERSION` at release.
- `packages/plugin-sdk`, `plugins/*`, and `plugin-packages/*` are independently versioned distribution units.

</details>

## Current Limitations

- **Skill marketplace / community endpoints**: Without `OPENDESIGN_SKILLHUB_URL`, skill-market, submission, and device-code routes return 503 (`market_not_configured`); local skill import / management, GitHub import, and version rollback remain available. External discovery endpoints such as the featured plugin repository also await authoritative configuration.
- **Bundled CLI**: The installer does not include an `opendesign` CLI; one-click external-agent onboarding returns `cli_unavailable`. The local HTTP API, client registration, and read-only client write gate are available.
- **Official hosted compute**: The official hosted compute channel is not enabled, and official hosted media services have been retired. Generation relies on user-configured channels (the built-in ModelScope preset works by entering your own token; the desktop app bundles no preconfigured models or keys).
- **Installer signing and notarization**: The first macOS package is not formally signed or notarized (`identity: null`, `hardenedRuntime: false`), and Windows installers are unsigned by default. Configure platform signing certificates and notarization before formal distribution.
- **Specialized media processing**: Processing capabilities such as video upscaling / smart erase depend on user-configured channel + model pairs; depth-capture component downloads and some specialized runtimes depend on external components or authoritative download sources and are not all turnkey out of the box.
- **ModelScope AIGC model discovery**: `/v1/models` returns chat models only; use presets or add other compatible AIGC models manually by model-page ID with the correct protocol. Model availability and credit rules are controlled by ModelScope.

## Community

- **QQ group: 663050824**
- GitHub repository: [Everytimeyumi/open-design](https://github.com/Everytimeyumi/open-design)
- Issues and pull requests are welcome. Report security vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a public issue.

## License and Acknowledgements

**Commercial use, modification and redistribution are allowed.** The [Apache License 2.0](LICENSE) covers openDesign’s own code unless otherwise stated.

- **When distributing the software or a modified version**, include the license, retain applicable copyright, patent, trademark and [attribution notices](NOTICE), and prominently mark changed files. See Section 4 for the full conditions.
- **Using the tool to create work or run a service** without distributing the software does not require public credit. We welcome “Made with openDesign (© 2026 EveryTime玉米).” This credit cannot replace required distribution notices.
- **Users are responsible** for checking rights to inputs, model services and outputs and for their own use and publication. The software is provided as is, with no guarantee that outputs are free of third-party claims. Sections 7 and 8 cover warranties and liability, subject to mandatory law.

Thanks to [Open AI Canvas](https://github.com/ddcat-ai/open-ai-canvas) and [AgentScope](https://github.com/agentscope-ai/agentscope). See [Third-Party Notices](THIRD_PARTY_NOTICES.md) for plugins, fonts, media components and assets.

## Contributing, Security, and Governance

- Contributing guide: [CONTRIBUTING.md](CONTRIBUTING.md)
- Security reporting: [SECURITY.md](SECURITY.md)
- Project governance: [GOVERNANCE.md](GOVERNANCE.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
