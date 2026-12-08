# Model & Agent Optimizer

**Evaluate LLMs, plan model assignments for AI agents, and review configuration changes before applying them.**

[![Tests](https://github.com/azyrelabs/model-agent-optimizer/actions/workflows/tests.yml/badge.svg)](https://github.com/azyrelabs/model-agent-optimizer/actions/workflows/tests.yml)
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)](#quick-start)

**Languages:** English (overview) · [Русская документация / Russian documentation](README.ru.md) · [User guide (RU)](USER-GUIDE.md)

Model & Agent Optimizer is a **public, development-stage AI agent skill and Python toolkit** for comparing model options, inspecting local agent configurations, testing candidate models, and preparing controlled changes across AI coding environments. It is designed to help developers choose models based on *task fit, reliability, quality, and resource constraints*, rather than relying on a single headline leaderboard.

The project includes executable Python modules, fixture-based tests, example plans, and detailed operational guidance. It is **not** a hosted model, a turnkey LLM router, or a claim that every supported client has been validated in production.

> **Project status:** Local automated testing has been performed. Real-client acceptance, live model access, and end-to-end Grok Build validation are not yet complete. Always verify your installed client's version and configuration schema before applying changes.

## Why this project exists

Multi-agent coding environments often have different models, subscriptions, API limits, agent roles, and configuration formats. Choosing the most capable model for every role can waste shared quotas; choosing the cheapest model everywhere can hurt results. Model & Agent Optimizer provides a structured workflow to:

1. Identify the environment, agents, configuration scope, and available model routes.
2. Compare candidate models using current evidence and task-relevant evaluations.
3. Evaluate individual assignments and system-wide resource constraints.
4. Review a proposed configuration change, including the exact diff and rollback path.
5. Apply only explicitly authorized changes, then check whether the client actually loaded them.

**Default priorities:** task fit 50%, quality/reliability 30%, cost and resource usage 20%, speed 0%. Speed is deliberately excluded from the scoring objective; available budgets still constrain the plan.

## What is implemented

| Area | Current scope |
| --- | --- |
| Agent and model discovery | Limited inspection of supported local configuration formats and model registry workflows |
| Model evaluation | Research workflow, evaluation guidance, and a constrained benchmark runner for supported routes |
| System optimization | Per-agent selection scenarios, workload/resource analysis, simulations, and comparisons |
| Configuration adapters | Scoped inspection and supported field edits for several agent/configuration formats |
| Change safety | Preview/approval workflow, transaction records, conflict checks, and rollback facilities |
| Operational records | Local resource snapshots, routing history, calibration workflows, and example artifacts |
| Automated tests | Python `unittest` suite using fixtures and a local HTTP server; live Grok execution is **not** part of the current test evidence |

The nine manually invoked skill modes are `optimize`, `audit`, `research`, `benchmark`, `rollback`, `status`, `simulate`, `compare`, and `calibrate`. See [the full Russian README](README.ru.md#режимы-работы) for their definitions and limitations.

## Grok Build integration: current state and roadmap

Grok Build is a relevant target for the project's agent-configuration workflow. The repository already contains an **initial, limited local file adapter** for agent definitions under `.grok/agents/`, alongside `.cursor/agents/`.

**Implemented today**

- The `cursor-grok` adapter recognizes supported Markdown agent files in `.grok/agents/`.
- It can inspect supported agent metadata and prepare changes to the agent's **`model` field** under the project's safety and approval rules.
- The adapter intentionally does **not** claim to edit tools, permissions, prompts, arbitrary settings, or all Grok Build features.
- Local tests cover aspects of this configuration adapter; they do **not** prove successful integration with an installed Grok Build client.

**Next milestones**

- Validate discovery and model-field edits against a real, version-identified Grok Build environment.
- Add reproducible compatibility fixtures and document supported/unsupported configuration patterns.
- Explore Grok models in matched coding and multi-agent evaluation tasks, subject to API access, cost, and data-sharing consent.
- Publish reproducible findings, adapter improvements, and actionable compatibility feedback.

**Important distinction:** The current benchmark runner has **no direct xAI/Grok API route**. A dedicated Grok API integration remains a *planned improvement*, not an existing feature. A file-format adapter does not establish access to Grok models, credits, or the Grok Build product.

For implementation details, see [`scripts/client_adapters.py`](scripts/client_adapters.py), [`references/adapters.md`](references/adapters.md), and the [adapter runtime guide](references/adapter-runtime.md). The Grok Build subagent format referenced by this project is documented at [Grok Build — Subagents](https://docs.grok.com/build/agents-window/subagents); check the currently installed client's format before using it.

## Quick start

**Prerequisites:** Python 3.11+ recommended for adapters; Python 3.10+ for the basic script. Install PyYAML 6.x if required by the modules you use. A compatible AI client is necessary to invoke the agent skill itself; Python scripts alone do not perform online model research or autonomous agent optimization.

```bash
# From the project root
python -m pip install -r requirements-adapters.txt

# List locally implemented adapter profiles
python scripts/client_adapters.py profiles

# Inspect supported configuration files in a project you are authorized to inspect
python scripts/client_adapters.py scan --root /path/to/your/project

# See the local utility commands
python scripts/optimizer.py --help

# Run automated tests
python -m unittest discover -s tests -v
```

These inspection commands do not independently verify which models your account can access. Do not pass your API keys through chat or commit them to the repository.

### Using the agent skill

Read [`SKILL.md`](SKILL.md) and [`references/manual-invocation.md`](references/manual-invocation.md) before installation. The skill is designed for **explicit user invocation only**. Some clients or versions may not honor the no-implicit-invocation flags. If that cannot be confirmed, keep the skill outside automatically discovered skill folders and reference its path manually.

An example *request to the agent after explicit invocation* is:

```text
Run model-agent-optimizer in optimize --full mode.
```

This is an instructional skill request, **not** a Python command and not a guarantee of native slash-command registration. It should gather required permissions and resource information before accessing external services, using models, storing private state, or changing files.

## Supported configuration profiles

The project contains limited adapters or discovery guidance for the following environments. **Support depends on client version, effective settings, and file schema**; listed formats do not imply live end-to-end verification.

| Client / environment | Current approach |
| --- | --- |
| Grok Build / Cursor | Limited Markdown agent adapter for `.grok/agents/` and `.cursor/agents/`; `model` field only |
| Claude Code | Supported Markdown agent frontmatter fields |
| Codex | Supported TOML agent fields |
| GigaCode CLI | Limited agent discovery and `model` field changes |
| OpenCode | Supported version-specific JSON/JSONC configurations |
| OpenClaw | Supported JSONC agent entries/list formats |
| Continue | Limited model entries in supported YAML/JSON configurations |
| Cline SDK / agents-squad | Limited supported agent profile formats |
| Roo Code | Discovery guidance; use the client's UI for API-profile selection |
| Other clients | Research and documented manual/native configuration; no universal file writer |

Detailed compatibility boundaries: [`references/adapters.md`](references/adapters.md), [`references/extended-adapters.md`](references/extended-adapters.md), and [`references/adapter-runtime.md`](references/adapter-runtime.md).

## Evaluation and resource planning

The project favors source-backed, reproducible evaluation over unsourced claims about the “best model.” Its workflows distinguish official provider specifications, independent benchmarks, measured local results, estimates, and unknowns. Available model IDs, permissions, prices, limits, and context windows must be rechecked before a configuration is applied.

- **Model discovery:** [`references/model-discovery.md`](references/model-discovery.md) and [`references/model-registry.md`](references/model-registry.md)
- **Evaluation methodology:** [`references/evaluation.md`](references/evaluation.md) and [`references/research.md`](references/research.md)
- **System-wide optimization:** [`references/system-optimization.md`](references/system-optimization.md)
- **Russian-language evaluation:** [`references/russian-language.md`](references/russian-language.md)
- **Benchmark runner:** [`references/benchmark-runner.md`](references/benchmark-runner.md)
- **Routing and history:** [`references/routing-history.md`](references/routing-history.md)

Live API calls, private prompt sharing, state persistence, and nonzero spending require explicit authorization. A provider appearing in the research workflow does not mean that a direct benchmark adapter is implemented for that provider.

## Safety principles

- **Manual activation:** No implicit or scheduled execution is intended. Verify actual behavior in your installed client.
- **Review before write:** Show the exact proposed changes and request permission to apply them; recording a model recommendation does not authorize file edits.
- **Rollback and conflicts:** Use the documented preview, checks, and appropriate transaction mechanism; do not assume every client has atomic updates.
- **Secrets and privacy:** Do not publish API keys, raw private prompts, credentials, or personal logs. Keep private state and backups outside the repository.
- **Budget and network consent:** Do not send project data to models or spend API credits without permission.
- **Evidence boundaries:** Fixture-based tests do not establish native integration, account access, live model quality, or provider rate limits.

See [`references/security-transactions.md`](references/security-transactions.md) and [`references/manual-invocation.md`](references/manual-invocation.md).

## Repository map

```text
model-agent-optimizer/
├── README.md                  # English project overview
├── README.ru.md               # Full Russian documentation
├── SKILL.md                   # Skill instructions (Russian)
├── USER-GUIDE.md              # Practical user guide (Russian)
├── agents/                    # Client invocation policy example
├── assets/                    # Example plans and test artifacts
├── references/                # In-depth methodology and adapter docs (Russian)
├── scripts/                   # Python implementation
├── tests/                     # Unit and integration-style local tests
└── .github/workflows/         # CI tests
```

## Documentation and contribution status

The full operational documentation is currently in Russian: [README.ru.md](README.ru.md), [SKILL.md](SKILL.md), and [USER-GUIDE.md](USER-GUIDE.md). This English page is a practical overview, not a full translation of the skill protocol.

Bug reports, reproducible compatibility findings, and suggestions for Grok Build support are welcome through GitHub issues. Please avoid posting secrets or confidential configurations.

**Licensing:** A license file has not yet been added. Public availability of the repository **does not automatically grant permission** to reuse or redistribute its code. An explicit open-source license should be added by the rights holder before the project is described as licensed open source.

---

Maintained under **[AzyreLabs](https://github.com/azyrelabs)** · [Source repository](https://github.com/azyrelabs/model-agent-optimizer)
