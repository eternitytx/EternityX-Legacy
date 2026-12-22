<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/recall-dark.svg">
  <img src="docs/recall.svg" alt="EternityX" width="100%">
</picture>

<p align="center"><strong>EternityX · 0.99 Beta</strong></p>

<p align="center"><strong>Shared long-term memory for Codex, Hermes and your own AI tools.</strong></p>
<p align="center">
  <a href="README.md">简体中文</a> ·
  <a href="docs/quickstart.md">Quick start</a> ·
  <a href="docs/connectors.md">Connectors</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="LICENSE">Apache 2.0</a>
</p>

You scheduled a review for Thursday in Codex, then moved it to Friday. Open a new chat in Hermes and pick up where you left off.

> **You**　When is the Pine Forest project review this week?
>
> **Hermes**　Friday at 10 am. Thursday is for field tests. On Friday we'll check the offline maps and off-route alerts.

**EternityX** (formerly Recall) is a self-hosted memory service. Give each client its own credential for the same identity and project. Both can retrieve the current decision. Open the version history in Studio to see the original Thursday schedule.

![EternityX Studio showing the revised Friday review, its source, visibility and version number.](docs/recall-studio.png)

*The conversation is illustrative. The screenshot shows Studio with fictional project data. The interface and detailed guides are primarily in Chinese.*

## Run locally

Upgrading from Recall? Keep your existing data directory. The launcher, the `recall` MCP server name and the `RECALL_*` environment variables retain their original names.

Start from the source directory and choose one option. The first run downloads dependencies and a Chinese embedding model of about 48 MB. **Saving, searching and viewing earlier versions work without a cloud API key.**

**macOS** — Install the Apple Command Line Tools and double-click [Start Recall.command](Start%20Recall.command). A cold install can take more than 20 minutes. Studio opens automatically. Leave the terminal open and press `Control-C` to stop.

**Docker Compose** — Run the following command and open the single-use sign-in link printed in the terminal within two minutes.

```sh
sh scripts/docker.sh
```

Both launchers default to loopback at `127.0.0.1:19745` and use separate storage. [Change the port, prepare the model offline or stop the container](docs/quickstart.md).

To try it, save a private note in Studio with the review scheduled for Thursday. Edit it to Friday, search for the review and compare the result with the previous revision.

## Connect your tools

In Studio, open Devices and Keys and choose one-time pairing. Send the prompt to Codex or Hermes on the new device. Within 10 minutes, return to the same Studio window, verify the account, space and device, and enter the six-digit code shown on the new device. Pair each client separately. Keep long-term keys out of chat. For manual setup, follow `/connect.md` on your EternityX server and enter the device key in a local terminal. Full setup requires Python 3.11 or later.

Codex uses Streamable HTTP at `/mcp` alongside locally reviewed hooks. A new Hermes profile keeps its native memory provider and adds MCP for capability checks and draft proposals. Check existing connections before installing to avoid duplicate profiles.

Issue a separate credential for each client in Studio. Use the same identity and project across devices when you want continuity. Choose read-only access for clients that only need to look things up.

| Client | Integration |
| --- | --- |
| [Codex](docs/connectors.md#codex) | Install and trust the hooks for automatic recall at prompt time. Opt in to learning at the end of a turn. |
| [Hermes](docs/connectors.md#hermes) | The native MemoryProvider retrieves relevant context before a reply and can sync selected information after a turn. |
| [Other MCP clients](docs/connectors.md#mcp) | Search, read sources and propose private drafts. Automatic invocation depends on the host. |
| [Your application](docs/http.md) | Use the HTTP API. Configure [HTTPS](docs/https.md) before connecting across devices. |

## What does EternityX remember?

**When you ask**, keyword and vector search run locally first. Routine automatic recall supplies up to four relevant memories and skips recognized conflicts. To opt out for a turn, say “Do not remember or recall anything this turn.”.

**After a turn**, [optional learning](docs/automatic-learning.md) selects durable preferences, corrections and project decisions. Your policy determines what becomes active and what stays in draft. Drafts stay out of routine recall. Inspect the evidence and undo writes in Studio.

**As projects grow**, you can [configure and authorize models](docs/agent-config.md) for background work. Astra leads project discovery. Flash assists with classification and retrieval. A separate [daily optimization](docs/retrieval-optimization.md) option can validate and apply changes to local ranking and Flash follow-up searches. You can roll changes back.

With project discovery, daily full access and delegated Astra review enabled, Astra reads every authorized private memory in batches. It then compares sources across batches, names projects and updates their timelines, including work without local matches. Astra also groups related deliverables under a parent project. Open Projects to see the evidence for each grouping and each child’s timeline. The dashboard counts top-level projects. Individual records and formal milestones remain separate.

## Verify clients and backups

The [MCP walkthrough](docs/r10-b-harness.md) uses a disposable local fixture to check search, readback, private proposals, revocation on a live connection and read-only access after reconnecting.

Four local interfaces are available to integrators.

- [Incremental intake](adapters/r11_chatgpt.py) starts at the consent checkpoint and accepts one confirmed excerpt at a time. Supply a trusted identity and continuous sequence. No ChatGPT connection or history access is enabled by default.
- [Encrypted incremental backups](r11_backup.py) support individual runs, retry checks and recovery point inventories. Capacity is checked before writing. Specify the mount point for a mounted target. Scheduling and pruning are separate operations.
- [Export inspection](portable_impact.py) verifies selected JSON exports against their original digests and counts copies and references without deleting records.
- [Body clearing](body_clear.py) is a local integration helper for use after explicit owner confirmation. It clears the current and historical bodies of a private note, removes search indexes and archives the title. Existing backups and exports are unchanged.

## Your data

- The default Mac profile is `~/Library/Application Support/Recall Beta`. Docker mounts a persistent volume at `/data`. Memory text is readable in the database. Protect the profile and its [backups](docs/operations.md).
- Keep credentials out of the [sample configuration](.env.example). Cloud-assisted curation and [deeper searches](docs/adaptive-retrieval.md) send authorized content to selected models. Clients may also include retrieved text in their own model context.
- Pause learning globally or disable one connection in Studio. Manual saves and searches remain available when learning is paused.

[Agent guide](docs/agent.md) · [Image search](docs/images.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)
