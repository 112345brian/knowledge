# LearnHarness integration

The [LearnHarness](https://github.com/amosblomqvist/learnharness) desktop tutor can use the Knowledge database through a local plugin. This is a separate build target. Building the plugin does not rebuild the knowledge database, need a private configuration, or require LearnHarness itself to be installed.

## Install or upgrade on a computer

Install and open LearnHarness (version 0.9.3 or newer) once. Set up the Knowledge checkout on that computer in the [usual way](../../README.md#quick-start), and make sure its normal-tier database has been built. From the Knowledge checkout:

```sh
uv run python integrations/learnharness/build.py install
```

In LearnHarness, open **Settings → Community plugins**, exit restricted mode if needed, refresh the list, and enable **Knowledge Database**. For an update, repeat the install command and restart LearnHarness so it can reload the plugin. Its other plugin-owned data is preserved.

The install command detects the desktop profile on macOS, Windows and Linux. It records the checkout and Python interpreter locally in the plugin data directory, without writing machine paths or credentials into this repository. You can override these defaults:

```sh
uv run python integrations/learnharness/build.py install --learning-data /path/to/LearnHarness/data
uv run python integrations/learnharness/build.py install --knowledge-config /path/to/config.toml
```

The local `KNOWLEDGE_CONFIG` environment variable, if set, is recorded for later desktop launches. The usual [Knowledge configuration](../../README.md#configuration) applies. Use `check` to verify the filtered database and capture service without installing anything:

```sh
uv run python integrations/learnharness/build.py check
```

## Build the plugin package

```sh
uv run python integrations/learnharness/build.py build
```

The result is `dist/learnharness-knowledge-bridge.zip` (override with `--output`). The ZIP contains only the version-controlled LearnHarness runtime under `knowledge-bridge/dist/`. Its bytes are reproducible and the build does not read Knowledge data or copy local configuration. Builds are generated artifacts, kept out of Git. The install target builds from the same runtime files and binds them to the local Knowledge installation.

## Learning and review

| Tool | Purpose |
| --- | --- |
| `knowledge_search` | Full-text search of approved normal facts. |
| `knowledge_fact` | Retrieve one matching fact by stable source key, including its stored source citations. |
| `knowledge_subjects` | Find existing subjects with active normal facts. |
| `knowledge_submit_review` | Submit one sourced factual claim to the existing review queue. |

The tutor is instructed to consult the database when relevant, keep reference facts distinct from evidence of the learner's mastery, and propose newly sourced claims for review. It searches the physically filtered `knowledge-normal.db`, opens that database read-only, returns active facts and never falls back to the full database. It respects `mcp_mode = "off"`; even if the user's other MCP clients are in private mode, this integration stays in normal mode. Matching normal facts may be passed to the model selected in LearnHarness when the tutor invokes these tools.

Submissions reuse the Knowledge MCP service and its existing provenance, privacy rules, duplicate detection, storage, and review workflow. They always remain pending, including claims supported by a public URL. The URL is recorded in the source notes so the existing quote-verification route cannot automatically approve a LearnHarness submission. Public non-personal claims can request normal visibility; personal and original claims are submitted private. Review with the existing inbox or `know review-pending` and `know approve`, then adjust visibility using the usual Knowledge workflow if needed. When the facts files are the source of truth, new candidates appear in the inbox and `review-pending` after the existing background rebuild (or `know build`). A live source-of-truth database shows them immediately. The integration has no alternative review queue or database write path.

The plugin runs as trusted local code in LearnHarness and launches a child process in the existing Knowledge Python environment. No separate API key or network listener is required. Turning off the plugin in LearnHarness leaves the underlying Knowledge database and review queue available through their existing tools.
