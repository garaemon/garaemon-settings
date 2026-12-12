# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Run CI checks locally before opening a PR

Linters live at the monorepo root and run per language, not per
subdirectory: `.github/workflows/lint.yml` calls `scripts/lint.py` for
shell, Markdown, YAML, Python, Ansible, and trailing whitespace.
Skill-specific jobs (Docker image builds, smoke tests, dependency audits,
the README skills-link check, the skill-symlink check) stay in
`.github/workflows/skills-ci.yml`. Run both locally before creating a pull
request and fix any failures.

### Markdown lint

Run the repository linter from the monorepo root:

```bash
scripts/lint.py markdown
```

The linter feeds markdownlint-cli2 the list of tracked Markdown files, so
the `REVIEW.md` artifact of the branch-review skill, which the root
`.gitignore` keeps out of git, never reaches it. The `whitespace` target
runs `git grep`, which likewise skips the ignored `REVIEW.md` and
`REVIEW.html`. Files under any `templates/` directory (for example
`project-init`'s per-language scaffolds) are excluded too: they contain
placeholders such as `__PROJECT_DESCRIPTION__` that are valid only once
substituted into a generated project.

Configuration lives in the root `.markdownlint.yaml`. It keeps the default
rule set but disables `MD013` (line length), `MD033` (inline HTML), and
`MD041` (first-line heading) so docs with YAML frontmatter pass cleanly.

### README skills-link check

Run the Python script that verifies every skill under
`skills/<name>/SKILL.md` is linked from `README.md`. The script
uses only the Python 3 standard library, so no virtualenv or pip install
is needed:

```bash
python3 scripts/check-readme-skills.py
```

Its own behaviour, including which link shapes count, is covered by
`scripts/tests/test_check_readme_skills.py`:

```bash
python3 -m unittest discover -s scripts/tests -t scripts/tests
```

The script exits non-zero and lists the missing skill names if any skill
has no link in `README.md`. When you add a new skill, add an entry under
the `## Skills` section of `README.md` that links to its `SKILL.md`.

### Skill symlink check

`scripts/tests/link-skills-test.sh` covers `link-skills.sh`: which names it
replaces, which it leaves alone, and the exit status an unattended setup script
reads. The `skill-links` job runs it, and also checks that the
repository-root `.claude/skills` symlink still resolves.

```bash
bash scripts/tests/link-skills-test.sh
```

### Run every check together

```bash
../scripts/lint.py markdown \
  && python3 scripts/check-readme-skills.py \
  && python3 -m unittest discover -s scripts/tests -t scripts/tests \
  && bash scripts/tests/link-skills-test.sh
```

## Run skill scripts inside Docker

Any command that (a) reaches the network, (b) reads or writes credentials,
or (c) shells out to a third-party CLI must run inside a hardened Docker
container. This holds regardless of whether the command comes from a script
the skill authored, a CLI the user installed, or a standard tool such as
`curl`. The goal is to keep the host filesystem, network, and credentials
off-limits even if the command behaves badly or a transitive dependency is
compromised.

Trivial host-side coreutils that do not touch credentials or the network
(`mkdir`, `date`, `basename`, `sed`, `awk`, `rm`, `file`, `sleep`, `head`,
etc.) may stay on the host — wrapping every one of them in Docker has no
security benefit and makes skills unreadable. When in doubt, isolate.

### Documented exception: `gws-secure` runs on the host

`scripts/gws-secure` is a deliberate, documented exception to the Docker
rule above: it reaches the network and shells out to the third-party `gws`
CLI, yet it runs directly on the host. The exception is justified because
the wrapper's security model is orthogonal to (and arguably stronger than)
container isolation:

- The OAuth client and refresh token live in 1Password, not on disk. Each
  call mints a short-lived access token in memory and passes it to `gws`
  through `GOOGLE_WORKSPACE_CLI_TOKEN`; `gws` persists no credential, only
  the non-secret API discovery schema cache.
- `op` (1Password CLI) authentication is host-bound (biometric / session),
  so the credential source cannot be relocated into a container without
  punching the host's `op` session through to it — which would weaken, not
  strengthen, isolation.

Treat this as a one-off, not a precedent: any new credential- or
network-touching skill still defaults to the Docker pattern unless it can
make an equally strong, written argument here.

### Documented exception: `gist-report` runs `gh` on the host

`skills/gist-report/scripts/post_gist.py` reaches the network through `gh` and
`git` on the host, like the local-development skills (`create-pr`,
`branch-review`). The exception rests on these facts:

- The skill carries no credential of its own. `gh` authenticates from the
  host's own login, and the script passes `gh auth git-credential` as the only
  credential helper for the gist clone and push.
- The `gh` login is host-bound (keyring or `GH_TOKEN` in the user's
  environment), so a container would need that credential punched through to it,
  which weakens isolation.
- The script uploads only the files named on its command line.

Treat this as a one-off, not a precedent.

### Documented exception: `pr-walkthrough` and `branch-review` run a loopback server on the host

`skills/pr-walkthrough` reads the pull request with `gh`, and serves the page it
renders from `branch-review/scripts/serve_walkthrough.py` on the host.
`skills/branch-review` serves its review session from
`branch-review/scripts/review_server.py` on the host. The exception rests on
these facts:

- Neither skill carries a credential of its own. `gh` authenticates from the
  host's own login. `pr-walkthrough` allows only the read-only `gh pr view`
  and `gh issue view`.
- Both servers bind `127.0.0.1` only. They reject requests whose `Host` or
  `Origin` is not their own, and accept a POST only as `application/json`.
- `serve_walkthrough.py` serves one generated file, `WALKTHROUGH.html`, and
  the reader's messages as JSON. It writes only inside the directory that
  holds the page, and makes no outbound request.
- `review_server.py` serves one page, which it renders once with the diff,
  and the session as JSON. It writes only inside the session directory. Its one outbound
  request runs when the user clicks "Create pending review on GitHub": it
  creates the draft the user read as a pending review, which nobody else sees
  until the user submits it on GitHub. `post_review.py` sends no review event,
  so it cannot submit, approve, or request changes.
- The browser that shows the page runs on the host, so a container would need
  a published port, which widens the exposure.

Treat this as a one-off, not a precedent.

### Documented exception: `review-bot-prs` runs `check_cve.py` on the host

`skills/review-bot-prs/scripts/check_cve.py` reaches the network and runs
directly on the host. The exception rests on these facts:

- The script imports only the Python standard library, so no third-party
  dependency can be compromised.
- The script carries and reads no credential.
- The only data it sends is public package names and versions, to
  `api.osv.dev`.
- The script must read the caller's git objects. The rest of the skill already
  drives `gh` and `git` on the host, like `create-pr`.

Treat this as a one-off, not a precedent.

### Skill layout

```text
skills/<name>/
├── SKILL.md            # Skill definition; allowed-tools points at run.sh
├── Dockerfile          # Builds the execution image
├── package.json        # (or requirements.txt, go.mod, ...) pinned deps
├── <entrypoint>        # The actual CLI/script copied into the image
├── run.sh              # Thin wrapper that launches docker run
└── tests/
    └── smoke.sh        # Builds-and-runs sanity test invoked by CI
```

### Dockerfile conventions

- Pin the base image to a major tag (e.g. `node:22-slim`, `python:3.12-slim`).
- Install only `--omit=dev` / `--no-dev` runtime dependencies.
- Commit a lockfile and use a deterministic installer (`npm ci`,
  `pip install --require-hashes`, `uv sync --frozen`, etc.) — see
  [DevSecOps: lock dependencies and audit them in CI](#devsecops-lock-dependencies-and-audit-them-in-ci).
- Drop privileges with `USER node` (or a dedicated non-root UID) before the
  `ENTRYPOINT`.
- Use `ENTRYPOINT ["…"]` (not `CMD`) so extra args from `run.sh` are passed
  through as CLI arguments.
- Keep the image self-contained: the entrypoint script must resolve its
  dependencies from paths inside the image (`/app/node_modules`, a virtualenv,
  etc.), not from `NODE_PATH` or other ambient globals.

### `run.sh` wrapper conventions

`run.sh` is the only tool the skill exposes via `allowed-tools`, e.g.

```yaml
allowed-tools: Bash($CLAUDE_PLUGIN_ROOT/skills/<name>/run.sh:*)
```

Every wrapper must:

1. Fail fast if the Docker image is missing, and print the exact
   `docker build` command the user should run (no auto-build — side effects
   on first invocation are surprising).
2. Validate all required environment variables up front.
3. For secret files (service-account keys, API tokens, etc.):
   - Default to `~/.config/<skill>/<name>.<ext>` and allow override via an
     env var.
   - Reject symlinks (`[[ -L "$path" ]]`) to prevent path confusion.
   - Require regular files (`[[ -f "$path" ]]`).
   - Require mode `600` or `400` (checked with `stat -c '%a'`, falling back
     to `stat -f '%Lp'` for portability).
   - Mount the file **read-only** (`-v "$path:/secrets/…:ro"`).
4. Launch the container with all of these isolation flags:

   ```bash
   docker run --rm \
     --network bridge \               # or --network none if no egress needed
     --read-only --tmpfs /tmp \
     --cap-drop ALL \
     --security-opt no-new-privileges \
     --memory 256m --cpus 0.5 \
     -v "$KEY_PATH:/secrets/…:ro" \
     -e <required env vars> \
     "$IMAGE_TAG" "$@"
   ```

   Only widen these defaults (higher memory, more mounts) when the skill
   documents a concrete reason.

### CI expectations for Docker-backed skills

Every Docker-backed skill must satisfy these jobs:

- The `shell` job of `.github/workflows/lint.yml` — shellcheck over every
  shell script in the monorepo, this skill's `run.sh` and
  `tests/smoke.sh` included. Run it locally with `../scripts/lint.py shell`.
- A `<name>-image` job in `.github/workflows/skills-ci.yml` that runs
  `docker build` and then executes the skill's `tests/smoke.sh`.
- A per-language dependency audit job (e.g. `npm audit`) when the skill
  ships its own manifest — see
  [DevSecOps: lock dependencies and audit them in CI](#devsecops-lock-dependencies-and-audit-them-in-ci).

Smoke tests should at minimum confirm:

- The image starts and exits non-zero when required env vars are missing.
- The image prints usage (or equivalent help output) when invoked with no
  subcommand.

They must not require real credentials or network access to external
services.

## DevSecOps: lock dependencies and audit them in CI

Docker isolation (see above) limits the blast radius of a compromised
dependency at runtime, but it does not stop a malicious or vulnerable
package from being pulled into the image in the first place. Every skill
that ships its own dependency manifest (`package.json`, `requirements.txt`,
`go.mod`, `Cargo.toml`, ...) must therefore pin exact versions with a
lockfile and audit them on every PR.

### Commit the lockfile

- Always commit `package-lock.json` (or `Pipfile.lock`, `poetry.lock`,
  `go.sum`, `Cargo.lock`). Regenerate it whenever dependencies change.
- Regenerate a Node lockfile without touching `node_modules` with:

  ```bash
  npm install --package-lock-only --omit=dev
  ```

### Install deterministically inside the Dockerfile

- Node: `COPY package.json package-lock.json ./` then `RUN npm ci`
  (not `npm install`). `npm ci` refuses to run if the lockfile and
  manifest disagree, guaranteeing the image matches the committed state.
- Python: `pip install --require-hashes -r requirements.txt`, or
  `poetry install --no-root`, or `uv sync --frozen` — anything that
  errors on an out-of-date lock.

### Audit runtime dependencies in CI

Add a per-skill audit job that runs on every PR. Example for a Node skill:

```yaml
npm-audit:
  name: npm audit (spotify-sheets)
  runs-on: ubuntu-latest
  steps:
    - uses: actions/checkout@v4
    - uses: actions/setup-node@v4
      with:
        node-version: '22'
    - name: Audit production dependencies
      working-directory: skills/spotify-sheets
      run: npm audit --omit=dev --audit-level=high
```

- `--omit=dev` limits the scan to dependencies that actually ship inside
  the image.
- `--audit-level=high` fails on high/critical advisories only;
  low/moderate findings still surface in the job logs but do not block CI.
  Tighten to `--audit-level=moderate` when a skill handles particularly
  sensitive data.
- For Python, use `pip-audit` (or `safety check`) with an equivalent
  severity threshold.

When an advisory lands on `main`, the audit job starts failing — fix it
by bumping the affected package and regenerating the lockfile rather
than silencing the rule.

### When the fix is blocked upstream, use Dependabot instead of a CI job

The rule above assumes bumping the package is possible. It sometimes is
not: `pdf2zh-next` hard-pins `gradio<5.36`, which caps `pillow<12.0`, so the
`pillow` fix release cannot be installed at all until upstream moves.

For those cases, rely on **Dependabot alerts** (enabled repository-wide)
rather than a per-skill audit job:

- Alerts surface the same advisories without blocking unrelated pull
  requests.
- Dismissing one records a reason (`vulnerable code is not actually used`)
  that persists and reopens if the situation changes, instead of an
  ignore list hand-maintained in a workflow file.
- The reachability argument belongs in the skill's own documentation, so
  it is version-controlled and reviewed. See
  [skills/pdf2zh/SECURITY.md](skills/pdf2zh/SECURITY.md), kept
  out of `SKILL.md` so it does not load into context on every skill run.

Keep the blocking CI job when the fix *is* actionable, as it is for the
Node skills where an `npm audit` failure is resolved by bumping.
