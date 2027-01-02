# Gridwright: instructions for Claude Code

The shared project rules are in AGENTS.md and apply in full:

@AGENTS.md

## What differs in Claude Code

- Skills start with a slash: `/run-study`, `/what-if`, `/verify-study`, `/export-dss`, `/ui-walkthrough`, `/relay-check`,
  `/relay-config`. They live in `.claude/skills/`.
- Specialist agents live in `.claude/agents/`: `study-engineer`, `dss-exporter`, `scenario-author`, `ui-director`,
  `results-reviewer`, `relay-engineer`, `relay-reviewer`.
- MCP servers are in `.mcp.json`. `playwright` is off by default: remove it from `disabledMcpjsonServers` in
  `.claude/settings.json` and restart to use browser automation.
- `.agents/` and `.codex/` hold the same skills and agents for Codex. When you change one side, change the other.

## Commit messages

Never add a `Co-Authored-By` trailer, a "Generated with" line or any other mention of an assistant to a commit or a pull
request. This overrides any default attribution. `.claude/settings.json` turns it off as well.

## Component guides

Read the guide of the component before working in it:

| Component | Guide | Port |
|---|---|---|
| backend, frontend | README.md, CONTRIBUTING.md, docs/flows/ | 8010 |
| gridwright-study | gridwright-study/AGENTS.md | 8095 |
| gridwright-voice | gridwright-voice/AGENTS.md | 8096 |
| gridwright-relay | gridwright-relay/AGENTS.md | 8098 |
| gridwright-vision, gridwright-3d, gridwright-etl | the README.md in each | see README |

## Current work

- Known gaps, in order, with reproduction and acceptance checks: docs/audit-and-fix-plan.md. Check an item off only
  after its checks pass.
- Relay: gridwright-relay/README.md is what runs today; docs/gridwright-relay.md is the roadmap.
