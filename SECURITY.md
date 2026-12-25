# Security policy

## Reporting a vulnerability

**Please don't report security problems in public issues, discussions or pull requests.**

Report them privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**.
Include:

- what the problem is and which part of Gridwright it affects (main app, a connector, the web app);
- steps to reproduce it, or a proof of concept;
- what an attacker could do with it.

We will acknowledge your report within **5 working days**, keep you updated while we work on a fix, and credit you
when the fix is released (unless you'd rather stay anonymous).

## Supported versions

Gridwright is young and has no long-term-support releases yet. Security fixes go into the `main` branch and the
latest release.

## Deploying Gridwright safely

Gridwright is designed to run inside an organisation's network. If you deploy it:

- **Keep secrets out of the repository.** Put API keys in `backend/.env` or `backend/secrets/` (both are ignored by
  git), or in your platform's secret store.
- **Protect connector traffic.** Set `GRIDWRIGHT_STUDY_API_KEY` and `GRIDWRIGHT_VOICE_API_KEY` when the connectors
  are reachable by anyone but the main app, and don't expose connector ports to the internet.
- **Seal workspace files.** `.nahb` workspaces are encrypted with keys from `backend/secrets/nahb_keys.txt` (create one
  with `uv run gridwright nahb keygen`). Keep that file backed up and private.
- **Mind the data.** Network data usually belongs to a utility and may be confidential. Restrict who can reach the
  app, and review what the AI providers you configure are allowed to receive.
- **Self-host public services for production.** The default OpenStreetMap endpoints (Nominatim, Photon, OSRM) are
  shared public instances with usage limits.
