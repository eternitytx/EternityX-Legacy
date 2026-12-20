# Recall 0.9 Beta

[中文](README.md) · [Setup](docs/quickstart.md) · [Architecture](docs/architecture.md) · [Connectors](docs/connectors.md)

Recall is a self-hosted long-term memory service for AI clients. Record a project decision in Codex, retrieve the current revision in Hermes, and inspect its sources and history in Recall Studio. The interface and detailed guides are primarily in Chinese.

## Quick start

Start with an empty instance. The first run downloads dependencies and a Chinese BGE embedding model of about 48 MB. Saving and searching memories works without cloud credentials.

- **macOS** — Install the Apple Command Line Tools and double-click **Start Recall.command**. A cold install can take more than 20 minutes. Leave the terminal open. Press Control-C to stop.
- **Docker Compose** — With a local Docker engine and Compose supporting `--wait`, run the following command in the extracted source directory.

```sh
sh scripts/docker.sh
```

Open the single-use login link printed by the Docker launcher within two minutes. Do not share it. To get a new one, run `docker compose exec recall python scripts/studio.py`. To stop, run `docker compose down` without the volume deletion flag.

Both launchers use loopback port 19745 by default. Set `RECALL_BETA_PORT` to change it. Docker reads optional values from a local copy of [.env.example](.env.example) called `.env`. For macOS, export overrides in a terminal before running `/bin/zsh -f "Start Recall.command"`. The first owner and project default to `owner` and `Recall`. Changing them after initialization does not transfer ownership.

## Try a round trip

Create a private active note with a project name and a meeting day. Search for the project, update the day and inspect the previous revision. Connect a second client under the same identity and project with a separate read-only credential. Search for the decision again.

Recall combines SQLite, full-text search and local embeddings. It includes HTTP, MCP, Codex hooks, a Hermes provider and optional model-assisted learning, project discovery and retrieval planning. The native image tools require macOS. Model names are configurable presets. Configure credentials separately and review what each client and model may receive before enabling automation.

## Storage and privacy

The Mac profile is under `~/Library/Application Support/Recall Beta`. Docker uses a persistent volume mounted at `/data`. Keep databases, keys and backups private. Memory text is readable in the database. Clients can forward retrieved text to their own models. Use synthetic examples first and review [backup and restore](docs/operations.md) before moving data. Remote access requires separate [network configuration](docs/https.md).

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Apache-2.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
