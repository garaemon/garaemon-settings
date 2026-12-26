# claude-skills

This is my private set of Claude Code skills, hosted in the `claude-skills/`
directory of the garaemon-settings monorepo.

This directory is the single source of truth for my skills: `~/.claude/skills`
is a symlink to `skills` here, so every skill is available globally and
edits are live (no copy/sync step). See [Installation](#installation) below.

## Skills

### Remote-control & automation

These skills are designed and implemented with the intent of being used from the
Claude app on smartphones or desktop via Claude Code's `/remote-control`.

- [add-paper-from-url](skills/add-paper-from-url/SKILL.md) — Add a paper to Paperpile from a PDF URL and attach a Japanese Ochiai-format summary as a note via the [`paperpile`](https://github.com/garaemon/paperpile) CLI.
- [spotify-sheets](skills/spotify-sheets/SKILL.md) — Search and browse the user's Spotify library (liked songs, followed artists) exported to Google Sheets. Runs in a hardened Docker container with a read-only service-account key mount.
- [spotify-daily-digest](skills/spotify-daily-digest/SKILL.md) — Produce a morning digest of the songs liked in the last 24 hours, enriched with web-searched background for each track and artist.
- [slack-post](skills/slack-post/SKILL.md) — Post a message to a Slack channel (or DM) via the Slack Web API. Runs in a hardened Docker container with the bot token mounted read-only; designed for scheduled jobs like a daily morning digest.
- [news-digest](skills/news-digest/SKILL.md) — Produce a morning news digest for a configured topic (AI, software, NBA, …) with web-searched headlines, category grouping, and cross-day deduplication against a persistent history file. Topics are markdown configs under `topics/`, so adding a new topic requires no code change.
- [pdf2zh](skills/pdf2zh/SKILL.md) — Translate a PDF to Japanese via the `pdf2zh` (PDFMathTranslate-next) CLI using Gemini. Runs in a hardened Docker container with a read-only Gemini API key file mount.
- [artist-live-digest](skills/artist-live-digest/SKILL.md) — Produce a Japanese digest of upcoming live concerts in a configured city (default: Los Angeles) for the user's followed Spotify artists. Delegates the artist list to `spotify-sheets`, enriches via web search within a configurable day window, and dedupes against a persistent history file. A Friday-morning systemd timer, managed by chezmoi in `dotfiles/`, posts via `slack-post`.
- [morning-brief](skills/morning-brief/SKILL.md) — Produce a Japanese morning brief of today's Google Calendar events (across all calendars), today's unread inbox mail, and the GitHub items needing attention (review requests, recent own PRs, recently-active assigned issues), triaged and rendered directly in the chat so the user engages with it rather than receiving a hands-off digest. Reads Calendar and Gmail via the `gws-secure` wrapper and GitHub via `gh search`; Slack posting is opt-in.
- [daily-wrapup](skills/daily-wrapup/SKILL.md) — Wrap up the user's day (the end-of-day counterpart to `morning-brief`): write a Japanese summary of the user's GitHub activity for a day (pull requests and issues they touched, commits they authored, grouped by repository) plus the day's events from their own (primary) Google Calendar into their org-roam daily note as a Claude-generated, unreviewed subtree, then commit and push the org repo after the user confirms, and open the note in Emacs when a server is reachable. Reads GitHub with `gh search` and the calendar through the `gws-secure` wrapper.

### Local development workflow

These are general-purpose coding-workflow skills, used in any repository. They
carry no network access or credentials of their own beyond `gh`/`git`, except
`review-bot-prs`, which also queries `api.osv.dev` with public package names.
Some ship Python helpers and need `uv` to run them.

- [branch-review](skills/branch-review/SKILL.md) — Review changes on the current branch against the branch they merge into — the pull request's own base branch when one is open, so a stacked PR reviews only its own changes — or against a narrower commit range. When the branch has a pull request, it reads the description as a hint to the author's intent and flags claims that do not match the diff. Runs the review in the main conversation, so follow-up questions about the findings keep the full context. Produces a structured `REVIEW.md` plus a `REVIEW.html` page that opens with a summary of every finding and highlights the code in each one. A local review server on `127.0.0.1` then shows every finding at its line of the diff, where the user discusses the findings with Claude, drops false positives, and comments on any line. Claude writes the pull request review as a draft, and only the user's click in the page creates it, as a pending GitHub review (github.com or GitHub Enterprise) that the user reads and submits on GitHub.
- [branch-review-loop](skills/branch-review-loop/SKILL.md) — Iterative review-and-fix loop: run the `branch-review` skill via a subagent (the user picks the model for the first pass; later passes run on the cheaper of that choice and Opus), fix every reported issue, then re-review until no findings remain (up to 5 iterations). `REVIEW.md` and `REVIEW.html` accumulate the findings of every iteration, each marked fixed or open.
- [pr-walkthrough](skills/pr-walkthrough/SKILL.md) — Explain a pull request or branch as a browser page instead of reviewing it, built to grasp a large diff in an instant and then drill down. The overview reads as one column without code: a one-sentence summary, the motivation, a flowchart that the renderer draws as inline SVG, and the ideas of the design (each with its own color). "Start reading" walks the ideas one by one, each with its code grouped by step, with Previous and Next to move on. The All changes view opens the full diff with folded files and hunks, and explains any line up to the reason. Code shows side by side by default, with a toggle to a unified view. Served from a local server on `127.0.0.1`, the page also lets the reader ask Claude a question and leave review comments. The renderer (in `branch-review/scripts`) reads every excerpt from git, refuses a walkthrough that leaves a changed file unexplained, and writes `WALKTHROUGH.html`.
- [create-pr](skills/create-pr/SKILL.md) — Automate the full pull-request workflow: stage changes, commit, push, and open a GitHub PR.
- [respond-to-review](skills/respond-to-review/SKILL.md) — Read the reviewer comments on a pull request, decide with the user how to handle each one, apply the chosen fixes one commit per comment, and reply on GitHub only after the user approves the drafts. Asks up front whether to push and whether to reply to every comment, only to the ones answered without a code change, or to none. Reads and writes GitHub through `gh api` (REST).
- [fix-agent-todo](skills/fix-agent-todo/SKILL.md) — Find every `TODO(agent)` marker in the codebase, implement the change each one describes, and remove the comment afterward. Other TODO variants are left untouched.
- [fix-merge-conflict](skills/fix-merge-conflict/SKILL.md) — Merge the base branch into the current PR branch, resolve every conflicted hunk while keeping the intent of both sides, verify with the tests and linters, and commit the merge.
- [gist-report](skills/gist-report/SKILL.md) — Write a report as Markdown in Japanese and English and upload both as one GitHub gist with `gh`, embedding any image files (pushed through the gist's git repository, with links rewritten to raw URLs). A script derives `GH_HOST` from the `origin` remote URL (github.com or GitHub Enterprise), creates a secret gist by default, and prints the URL. chezmoi also links the script onto `PATH` as `post-gist` (`dotfiles/dot_local/bin/symlink_post-gist.tmpl`), so you can run it by hand.
- [review-bot-prs](skills/review-bot-prs/SKILL.md) — Review open Dependabot, Renovate, and `github-actions[bot]` pull requests in the current repository: check the diff, CI, and version bump, look up every new version in the OSV database (CVE / GHSA) with a standard-library Python script (`check_cve.py`), and squash-merge only the PRs that pass every check. The script diffs an npm lockfile and workflow files itself; other ecosystems go through its single-package mode.
- [improve-english](skills/improve-english/SKILL.md) — Improve English in changes bound for a PR: fix spelling in identifiers, smooth comment grammar, and translate Japanese comments into English, scoped to the diff against `origin/main`.
- [technical-writing](skills/technical-writing/SKILL.md) — Checklist for applying Google's Technical Writing style to prose: README files, design docs, PR descriptions, commit messages, and comments.
- [design-doc](skills/design-doc/SKILL.md) — Structure and content rules for a design document: open with the problem in concrete scenes that say which machine or actor does what, state requirements with testable pass conditions, map each requirement to a test, and introduce the implementation from the outside in.
- [optimize-performance](skills/optimize-performance/SKILL.md) — Speed up code with a measure-first loop: ask the user how to measure, record a baseline, profile, apply one optimization at a time (lowering the computational complexity before caching or parallelism), verify that the results stay the same (preferably with a test, and asking the user when they change), measure again after each change, and keep a change only when its speedup justifies the complexity it adds.
- [project-init](skills/project-init/SKILL.md) — Scaffold a new project from a language-specific template (Python, TypeScript/Node, Go), wiring up linters, formatters, git pre-commit hooks, a Claude Code `SessionStart` hook, and a GitHub Actions CI workflow so the project is lint-clean and CI-green from the first commit. New languages are added by dropping a directory under `templates/`.

## Installation

### Workstation

`~/.claude/skills` is a symlink to this directory's `skills`, so all
skills are available in every directory and editing a skill here takes effect
immediately. chezmoi creates that symlink from
`dotfiles/dot_claude/symlink_skills.tmpl`, so a machine that applies the
dotfiles needs no further setup.

Without chezmoi, clone the monorepo and create the symlink by hand:

```bash
git clone git@github.com:garaemon/garaemon-settings.git ~/ghq/github.com/garaemon/garaemon-settings
ln -s ~/ghq/github.com/garaemon/garaemon-settings/claude-skills/skills ~/.claude/skills
```

Either way this directory owns every skill file. chezmoi stores the symlink and
never the files behind it, so a skill is edited here and nowhere else.

### Claude Code on the web

A cloud container starts from a fresh clone and never runs chezmoi, so the
`~/.claude/skills` symlink above does not exist there. Two mechanisms cover
that case.

Sessions **on this repository** need no setup: the repository-root
`.claude/skills` symlink points at this directory, so Claude Code loads every
skill as a project skill straight out of the clone. The symlink is committed,
which is why it survives the clone.

One thing that route does not bring: `branch-review` registers a `PostToolUse`
hook that checks a `review.json` as soon as it is written, and a `SKILL.md`
hooks entry cannot name the skill's own directory, so the hook hard-codes
`$HOME/.claude/skills/branch-review` and exits quietly when that path is
absent. The review still runs; only the early check of the findings file is
lost. To get the hook as well, link the skills into that path from the clone
the session already has:

```bash
claude-skills/scripts/link-skills.sh
```

Sessions **on another repository** cannot follow a symlink across repositories.
Clone this repository into the container instead, and link each skill into the
personal skills directory:

```bash
git clone --depth 1 https://github.com/garaemon/garaemon-settings.git ~/garaemon-settings
~/garaemon-settings/claude-skills/scripts/link-skills.sh
```

Run both commands in the session that needs the skills. Claude Code rescans
`~/.claude/skills` while a session runs, so a skill linked halfway through
becomes available without restarting the session. An environment that defines a
setup script can run the same two commands there instead, once per container.

The second line runs [`scripts/link-skills.sh`](scripts/README.md#link-skillssh--per-skill-symlinks-for-managed-containers),
which symlinks one skill at a time because the platform owns
`~/.claude/skills` in a managed container and puts its own skills there.

#### What a cloud container can run

The skills fall into three groups.

**Run unchanged**, because they read the checkout or the web and nothing else:
`technical-writing`, `design-doc`, `improve-english`, `fix-agent-todo`,
`optimize-performance`, and `news-digest`.
`project-init` also runs, as far as the toolchain the new project needs: it
calls `npm install`, `go mod tidy`, and `pre-commit install`, and a cloud
container ships the first two but not `pre-commit`.

**Run once `gh` is installed**: `branch-review`, `branch-review-loop`, and
`respond-to-review`. `uv` is already there; the `gh` CLI is not, so install it
alongside the skills:

```bash
apt-get install -y gh
```

`gh` then authenticates from the `GH_TOKEN` the environment exports, so
`gh auth login` is unnecessary. The session proxy allows GitHub's REST API and
refuses GraphQL, which is why every GitHub read in `branch-review` goes through
`gh api`.

**Stay unavailable**: `create-pr`, because `gh pr create` is a GraphQL call that
the proxy refuses, so open the pull request from the session's own GitHub tools
instead; and the skills that shell out to Docker, 1Password, or `gws-secure`,
none of which a cloud container has — `add-paper-from-url`,
`artist-live-digest`, `daily-wrapup`, `morning-brief`, `pdf2zh`, `slack-post`,
`spotify-daily-digest`, and `spotify-sheets`.

## Tools

### `gws-secure` — token-less Google Workspace CLI

`scripts/gws-secure` wraps the `gws` (Google Workspace CLI) so that **no OAuth
token is ever written to disk**. The OAuth client and refresh token live in
1Password; each call mints a short-lived access token in memory and passes it
to `gws` through `GOOGLE_WORKSPACE_CLI_TOKEN`, so `gws` persists no credential
(only the non-secret API discovery schema cache).

Unlike the Docker-backed skills above, `gws-secure` runs `gws` directly on the
host. This is a deliberate, documented exception to the repository's
Docker-isolation rule: the secret never reaches disk and `op` authentication is
host-bound, which provides isolation comparable to (and arguably stronger than)
a container. See `CLAUDE.md` for the rationale.

Setup:

1. Install the `gws` CLI and the other host prerequisites (`op`, `curl`,
   `jq`). `gws` ships as the `@googleworkspace/cli` npm package and must be
   on your `PATH`:

   ```bash
   npm install -g @googleworkspace/cli
   ```

2. Symlink the wrapper onto your `PATH` as `gws-secure`. Skills and
   automation call the bare `gws-secure` command (not the repo-relative
   `scripts/gws-secure` path), so this symlink is required, not optional:

   ```bash
   ln -s "$PWD/scripts/gws-secure" ~/.local/bin/gws-secure
   ```

3. Bootstrap once to mint a refresh token and store it in the 1Password
   item:

   ```bash
   gws-secure-bootstrap   # or: scripts/gws-secure-bootstrap
   ```

Usage — same arguments as `gws`:

```bash
gws-secure gmail users getProfile --params '{"userId":"me"}'
```

See [`scripts/README.md`](scripts/README.md) for prerequisites, configuration
variables, and details.
