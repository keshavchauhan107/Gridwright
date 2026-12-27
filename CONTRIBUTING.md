# Contributing to Gridwright

Thank you for helping. Gridwright welcomes contributions of every size: a typo fix, a bug report, a new design rule,
a connector, or a feature.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Ways to help

- **Report a bug** or **suggest a feature**: open an issue using one of the templates.
- **Improve the docs**: if something confused you, it will confuse the next person too.
- **Add or improve a design rule**: rules live in `backend/src/gridwright/rules/` and are documented in
  [docs/rulebook.md](docs/rulebook.md). Please include a source for every rule (a standard, a regulation or published
  practice).
- **Write code**: look for issues labelled `good first issue` or `help wanted`, or open an issue to discuss your idea
  first if it is large.
- **Build a connector**: see [docs/connectors.md](docs/connectors.md#add-a-new-connector).

Security problems are different: please follow [SECURITY.md](SECURITY.md) and don't open a public issue.

## The one rule about data and secrets

Gridwright is used with real electricity networks, and that data usually belongs to a utility. **Never commit,
attach or paste**:

- network databases or exports (CYME `.mdb`, CIM files, `.nahb` workspaces), or drawings made from them;
- real feeder, substation or customer names and ids in code, tests, fixtures, docs, issues or screenshots;
- API keys, passwords or `.env` files;
- chat histories or logs from a real deployment.

Use made-up names in examples (for example "Riverside substation", feeder `RVS-11KV-0042`) and build test networks in
code. `.gitignore` excludes the usual locations (`training data/`, `backend/var/`, `**/secrets/`, `.env`), but
please check `git status` before every commit.

## Set up your development environment

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), Node.js 22+ and git.

```bash
git clone https://github.com/<your-fork>/gridwright.git
cd gridwright

# main app (backend)
cd backend
uv sync
uv run pytest -m "not e2e"          # should pass before you change anything

# web app (frontend)
cd ../frontend
npm ci
npx ng build
npx ng test --watch=false

# run it
cd ../backend
uv run gridwright serve             # http://localhost:8010
```

For live reload of the UI, run `npx ng serve` in `frontend/` and open http://localhost:4200.

Each connector is its own project. Work on one from its folder:

```bash
cd gridwright-study                 # or gridwright-vision, gridwright-voice, gridwright-3d, gridwright-etl
uv sync --all-extras
uv run pytest
```

> On Windows with the repository inside OneDrive, keep Python environments outside the synced folder; see
> [the guide](docs/guide.md#run-for-development).

## Find your way around

- [README](README.md): what the project is and how it fits together.
- [docs/flows/00-folder-structure.md](docs/flows/00-folder-structure.md): what each folder and module holds, the
  layering rules, and **where new code goes**.
- [docs/flows/](docs/flows/README.md): one page per feature, following a request through the code.
- [docs/adr/](docs/adr/): the decisions behind the design. If you want to change one, propose a new ADR.
- [docs/naming.md](docs/naming.md): names to use, and the old identifiers that must not be renamed.

## Make a change

1. **Open or pick an issue** so others know you are working on it. For anything large, agree on the approach in the
   issue first.
2. **Fork and branch** from `main`: `git checkout -b fix/short-description`.
3. **Keep the change focused.** One pull request, one purpose. Unrelated clean-ups go in their own pull request.
4. **Add tests.** Bug fixes come with a test that failed before the fix. New behaviour comes with tests for it.
5. **Update the docs** in the same pull request: the README or guide for anything users see, the page in
   `docs/flows/` for the feature you changed (add a row to its change log), and `.env.example` for new settings.
6. **Run the quality gates** below and make sure they pass.
7. **Open a pull request** using the template. Explain what changed and why, and how you tested it.

### Quality gates

These are the same checks CI runs:

```bash
# backend
cd backend
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest -m "not e2e"

# frontend
cd ../frontend
npx ng build
npx ng test --watch=false
```

Tests that need private data (the real CYME or CIM files) skip themselves when the data is absent, so the suite
passes on a fresh clone.

### Code style

- **Python**: formatted and linted by `ruff` (line length 110), type-checked by `mypy`. Type-annotate new code.
  Keep the domain layer (`domain/`) free of I/O.
- **TypeScript/Angular**: standalone components, signals, and the existing structure under `frontend/src/app/`.
- **Names**: follow [docs/naming.md](docs/naming.md).
- **Comments**: explain *why*, not *what*.

### Commit messages

Write a short summary line in the imperative ("Add capacitor placement study", "Fix tie switch on looped feeders"),
then, if needed, a blank line and a few lines on why. Reference the issue (`Fixes #123`).

## Licensing of contributions

Gridwright is licensed under the [GNU Affero General Public License v3.0 or later](LICENSE). By submitting a
contribution, you agree that it is licensed under the same terms and that you have the right to submit it. Don't
contribute code you copied from elsewhere unless its license is compatible and you say where it came from.

## Questions

Open a GitHub Discussion or an issue. There are no silly questions.
