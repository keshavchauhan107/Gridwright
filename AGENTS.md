# Gridwright development

Start with README.md and CONTRIBUTING.md. Use the component directory as the working directory for its commands.
When present, read gridwright-study/AGENTS.md before Study work and gridwright-voice/AGENTS.md before Voice work.
Paths in each guide are relative to that component. docs/AGENTS.md describes the application's own agents.

## Commits and pushes

You may commit and push completed work to the intended branch without asking again.
Review the staged diff and outgoing commits first. Include only changes within the task.
Get explicit approval before force-pushing, rewriting published history or deleting remote branches.

Keep the configured Git author as the sole author. Omit co-author trailers and all
acknowledgments of coding assistance from commit messages.

## Checks

- For Relay read `gridwright-relay/AGENTS.md`. Use `$relay-check` for offline verification and `$relay-config` for route configuration. Specialist roles are `relay-engineer` and `relay-reviewer`.

- In backend, run `uv run pytest -m "not e2e"`, `uv run ruff check src tests`,
  `uv run ruff format --check src tests` and `uv run mypy src` for backend changes.
- In frontend, use `npm run test:all` and `npm run build` for frontend changes.
- For Study and Voice, use the component guide. In PowerShell set
  `$env:UV_PROJECT_ENVIRONMENT = "$HOME/.venvs/gridwright-study"` before using uv in Study.
  Use `"$HOME/.venvs/gridwright-voice"` in Voice. Keep these settings local to the component shell.

## Study and Voice boundaries

Do not read backend/.env, backend/secrets/** or either component's .env.
Do not run rm -rf for these workflows.

## Study tools

Open Codex at the repository root. When available, use `$run-study`, `$what-if`, `$verify-study`, `$export-dss` or
`$ui-walkthrough` with the inputs shown in the corresponding SKILL.md under .agents/skills/.
The local MCP launchers use the Windows environments under ~/.venvs. Playwright is disabled by
default. To use browser automation, enable the playwright server in .codex/config.toml and restart Codex.
If a specialist is unavailable, use its instructions from .codex/agents/ directly and disclose when a review was performed inline.
