---
name: pr-walkthrough
description: |
  Explain a pull request or branch as a browser page, so the user understands
  the change before (or instead of) reading the raw diff. The page answers
  three questions: why the change is needed, how the idea lands in the code,
  and why each condition in the code is there. The page opens on a short
  overview: a one-sentence summary, the motivation, a flowchart of the
  mechanism, and the ideas of the design (each with a color). The reader
  clicks "Start reading" or an idea and walks the ideas one by one, each
  with its code grouped by step, or opens "All changes" to go from a line
  of code up to the reason. The page shows the real code
  from git and opens in the browser when it is ready. The reader can also
  type: ask Claude a question about an idea or a line, or switch to the review
  mode, comment on lines, and send the comments to Claude.
  This skill explains; it does not look for bugs. Use branch-review for that.
  Use this skill when the user wants to understand or get a tour of a change,
  or says things like "PRを解説して", "このPRを理解したい", "変更を説明して",
  "ウォークスルー作って", "pr-walkthrough", "explain this PR",
  "walk me through this branch", "why does this PR exist".
allowed-tools: Bash(uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/gather_review_context.py:*), Bash(uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/render_walkthrough.py:*), Bash(uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/serve_walkthrough.py:*), Bash(git log:*), Bash(git show:*), Bash(gh pr view:*), Bash(gh issue view:*)
---

# PR Walkthrough Skill

**Goal: the reader grasps a large diff in an instant, then drills down into
the parts they care about.** Serve that goal in every edit to this skill and
to its renderer: overview first, details strictly on demand.

Build a page that lets a reader understand a change in a few minutes. The
reader is a developer who knows the language but has not seen this change, and
may not know this part of the codebase.

The page answers three questions, in this order:

1. **Why is the change needed?** The problem, and what was wrong or missing
   before.
2. **How does the idea land in the code?** The design in a few sentences, then
   the code, in the order that makes it easiest to follow.
3. **Why is each condition there?** Every guard, branch, constant, and ordering
   constraint that a reader would stop at gets a note that answers the question.

## The page

The overview reads top to bottom in one column and shows no code:

- **Summary**: one sentence that names the change.
- **Why**: the motivation, cut to three lines until the reader expands it.
- **Flowchart**: the mechanism, drawn from `approach.diagram`. Clicking a
  node opens the idea it belongs to.
- **Ideas**: one row per approach point, with a letter, a color, the full
  title, the first paragraph of its text, and its file count. A "Start
  reading" button opens the first idea.
- A quiet link at the bottom opens the full diff.

An idea's color appears on its letter, on its flowchart nodes, and as the
thin bar beside its code lines, and nowhere else. Hovering an idea lights
its flowchart nodes, and hovering a node lights its idea.

The page has two views, plus Review when it is served:

- **Overview** is the guided path. Clicking an idea opens the reading view:
  the ideas become a rail on the left, and the pane shows the idea's text,
  then its code grouped under its steps in reading order. A step that serves
  several ideas shows under each, with a quiet line that names the others.
  "Previous" and "Next idea" in the pane header, the button at the end of
  the code, and the keys `k` and `j` walk the ideas; after the last idea,
  "Next" returns to the overview. Esc, the Overview tab, and "Overview" in
  the pane header also return. A line marked `?` shows its note, and "Full
  diff" on an excerpt opens the line in All changes with a way back.
- **All changes** is the full diff, one folded section per file, each
  marked explained, partly explained, or not explained. Its header counts
  the explained, skipped, and partly unexplained files. Hovering a line
  shows the chain from that line upward: its note, its step, its idea, and
  the motivation.
- Code shows side by side by default: the base revision on the left, the
  head revision on the right, deletions paired with the additions that
  replace them. The Split | Unified toggle and Wrap lines sit in the header
  of the code on screen. A code area narrower than about 700 pixels falls
  back to one column by itself.
- **Ask Claude** is a tab of the pane. The reader types a question about the
  idea or line they selected, and your reply appears there.
- **Review** is a third view. The reader clicks lines, writes comments, and
  clicks "Finish review" to send them to you together.

All of it comes from one `walkthrough.json`, so write it to serve every view:

- The `summary` must let a reader name the change without reading anything
  else. Name the effect, not the mechanics.
- An idea `title` heads its row and the reading view. Keep it under about
  six words.
- The first paragraph of an idea `text` shows under its title on the
  overview, so make that paragraph a one- or two-line answer to "what
  changes".
- A step summary must make sense to a reader who arrives from one line of
  code, without having read the steps before it.
- A point must make sense on its own too, because the reader meets it next to
  a line of code in All changes.
- Order the points in the order a reader should read them: the reading view
  walks them in that order.
- Changed lines that no excerpt covers fold away in the full diff and mark
  their file as partly explained. Cover the changed lines that matter, and
  expect the renderer to report how many added lines it found uncovered.

## Principles

- **Explain, do not review.** Do not hunt for bugs, suggest fixes, or grade the
  change. If you notice a real defect while reading, tell the user in the chat
  after the page is open. Keep it out of the page.
- **Ground every claim.** Take the motivation from the pull request
  description, the linked issues, the commit messages, and the code and its
  comments. When none of them states a reason, say that the reason is your
  inference. Never invent a motivation.
- **Order steps by understanding, not by file.** Start where a reader gets the
  idea fastest, usually the entry point or the new behavior, and move inward.
  One step is one idea, and it may span several files.
- **Show less code, explain more.** An excerpt shows the lines that carry the
  step. The renderer rejects an excerpt longer than 120 lines.
- **Never paste code into the JSON.** Name the file and the lines. The
  renderer reads the code from git, so the page cannot disagree with the change.

## Scripts

The scripts live in the branch-review skill, next to this one. Always run them
with `uv run --project ${CLAUDE_SKILL_DIR}/../branch-review`, never with a bare
`python3`. Every script takes `--help`.

| Script | Use it for |
| --- | --- |
| `gather_review_context.py` | Resolving the range, the review language, and printing the diff |
| `render_walkthrough.py` | Checking `walkthrough.json` and rendering it into `WALKTHROUGH.html` |
| `serve_walkthrough.py` | Serving the page, waiting for the reader's messages, and replying to them |

## Workflow

### Step 1: Resolve the range

```bash
uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/gather_review_context.py --patch
```

With no scope flag the range is the whole current branch against the branch it
merges into. Pass a scope flag when the user names a narrower range:

| The user says | Flag |
| --- | --- |
| "直近のcommitだけ", "just the last commit" | `--last 1` |
| "このコミットだけ", "explain commit abc123" | `--commit abc123` |
| an explicit range | `--range abc123..def456` |
| "developブランチとの差分" | `--base develop` |

The script explains a branch that is checked out. When the user names a pull
request whose branch is not checked out, ask them to check it out first (for
example with `gh pr checkout <number>`); do not switch branches yourself.

From the `review range` block, keep these values for Step 3:

- `from:` and `to:`, whose first word is the `base` and `head` revision. When
  `to:` is `HEAD`, use `HEAD`.
- `scope:`, `head_ref:`, and `pull_request:`.

Write the page in the language that the `review language` block reports. When
the block says `(unset)`, use the language the user writes in.

### Step 2: Collect the reasons

Read the sources that state why the change exists:

- The pull request, when the range block names one:
  `gh pr view <number> --json title,body,url`. Follow issue links in the body
  with `gh issue view <number>`.
- The commit messages: `git log --format='%h %s%n%n%b' <base>..<head>`.
- The code around the change. Read the changed files, and the callers of
  anything the change adds, until you can say why each condition exists.

A lookup that fails (no `gh`, no pull request) is not an error. Continue with
the sources that remain.

### Step 3: Write walkthrough.json

Write `walkthrough.json` into the session scratchpad directory, or into a
directory from `mktemp -d` when the session has none. Do not write it into the
repository.

```json
{
  "title": "Walkthrough: retry flaky uploads",
  "language": "ja",
  "branch": "2026.01.02-retry-uploads",
  "range": "whole branch against main",
  "pull_request": "https://github.com/octo/repo/pull/12",
  "base": "1a2b3c4",
  "head": "HEAD",
  "summary": "Uploads that hit a 503 now retry three times with a growing delay.",
  "motivation": {
    "text": "Markdown. The problem, who hits it, what was wrong before.",
    "figures": [{"path": "/abs/path/failed-upload.png", "caption": "The error users saw."}]
  },
  "approach": {
    "points": [
      {"id": "bound", "title": "Bound the retries", "text": "Markdown. One idea of the design."},
      {"id": "backoff", "title": "Wait longer each time", "text": "Markdown."}
    ],
    "diagram": {
      "caption": "An upload retries with a growing delay until the bound.",
      "nodes": [
        {"id": "upload", "label": "upload()", "column": 0, "row": 0},
        {"id": "retry", "label": "retry loop", "column": 1, "row": 0, "point": "bound"},
        {"id": "sleep", "label": "sleep(2^n s)", "column": 1, "row": 1, "point": "backoff"}
      ],
      "edges": [
        {"from": "upload", "to": "retry", "label": "on 503"},
        {"from": "retry", "to": "sleep", "label": "before each try"}
      ]
    }
  },
  "steps": [
    {
      "title": "Retry with a growing delay, three times at most",
      "summary": "Markdown. What this step does and why it is needed.",
      "points": ["bound", "backoff"],
      "excerpts": [
        {
          "path": "src/upload.py",
          "start_line": 40,
          "end_line": 62,
          "points": ["bound"],
          "notes": [
            {
              "line": 47,
              "question": "Why stop after three attempts?",
              "answer": "Markdown. The reason, with the evidence for it."
            }
          ]
        },
        {
          "path": "src/upload.py",
          "start_line": 70,
          "end_line": 78,
          "points": ["backoff"]
        }
      ]
    }
  ],
  "skipped": [{"path": "uv.lock", "reason": "Generated lockfile."}]
}
```

Follow these rules:

- `start_line`, `end_line`, and a note's `line` are line numbers of the file
  **at `head`**, both ends inclusive. Read them from the `+` side of the diff
  hunk headers, or from the file itself.
- An excerpt may show unchanged code, for example the caller that the change
  plugs into. Lines that the range deleted appear automatically next to the
  lines that replaced them.
- Write a note for every line where a reader would ask "why": a condition or
  guard, an early return, a constant, an ordering constraint, error handling,
  or a surprising choice. Phrase `question` as the reader's question and start
  `answer` with the reason. Do not write a note that restates the code.
- Every changed file must appear in an excerpt or in `skipped`. Use `skipped`
  for lockfiles, generated files, mechanical renames, and deleted files, and
  give the reason in one sentence. A deleted file, a binary file, and a file
  whose change touches no line (a mode change, an empty file) cannot be
  excerpted and must go to `skipped`; explain an important deletion in the
  summary of the step that replaces it.
- Use 2 to 7 steps for a typical change.
- `summary` is required: one line of at most 160 characters.
- Split the approach into 1 to 6 points. A point is one idea of the design,
  not one file. Give each point an `id` of lowercase letters, digits, and
  hyphens. Every step lists the points it implements in `points`, and every
  point needs at least one step. The renderer gives each point a color and a
  letter, and uses them everywhere the point appears.
- When a step serves several ideas, give each excerpt its own `points`, a
  subset of the step's points. Selecting an idea then shows only the
  excerpts of that idea instead of every excerpt of the step. A note may
  narrow its line further with its own `points`. Without `points`, an
  excerpt serves all of its step's points.
- For a large change, prefer more, shorter excerpts over a few long ones.
  The reading view shows every excerpt of the idea open, one block per
  excerpt under its step, so a short excerpt keeps each block easy to scan,
  and the reader can fold any block they do not need.
- `skipped` files count toward the file counts in the header of All changes
  and appear in one folded group at the end of the full diff.
- Text fields accept a markdown subset: paragraphs, fenced code blocks, inline
  code, `**bold**`, flat bullet and numbered lists, and `>` quotes.

#### Think visually

A picture often explains a mechanism faster than prose. Decide on a diagram
and on figures before you write the text:

- Draw `approach.diagram` when the change has a mechanism: a data flow, a
  call order, a state change, or a before-and-after. Skip it when one
  sentence says the same thing faster.
- Depict the mechanism, not the file list. A node is a thing that acts or
  holds data, such as a function, a setting, a face, or a queue. An edge is
  what happens between two nodes. Label every edge with that action, such as
  "read at load" or "on 503".
- Join two nodes with at most one edge. A request and its reply are one
  edge whose label names both directions, such as "request / reply"; the
  renderer rejects a second edge between the same two nodes, in either
  direction.
- Keep edges of unrelated nodes out of each other's way. The renderer
  rejects two edges that share no node but would run along the same stretch
  of a gap, for example `a -> c` and `b -> d` with all four on one row; move
  a node to another row or column. Edges from one node may share a trunk.
- Place each node on a grid with `column` (0-4) and `row` (0-7). Read the
  flow left to right or top to bottom. Leave a cell empty rather than squeeze
  nodes together; edges run in the gaps between cells.
- Keep labels short. A node label fits two lines of 17 characters, and an
  edge label fits 24 characters; a CJK character counts as two.
- Tie a node to a point with `point` when the node is where that idea lives.
  The node then takes the point's color and lights up with it.
- Attach `figures` when the change is visual: a screenshot that the change
  adds, or one that shows the problem or the result. Figures may sit on the
  motivation, on a point, or on a step. The renderer embeds PNG, JPEG, GIF,
  and WebP files up to 1.5 MB each, and 8 MB together. A relative `path`
  starts at the directory of `walkthrough.json`. Never present an
  illustration you made as a real screenshot; say so in the caption.

### Step 4: Render and serve the page

Render the page:

```bash
uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/render_walkthrough.py <dir>/walkthrough.json --output-dir <dir>
```

The script checks the file before it writes anything. When it lists problems,
fix `walkthrough.json` and run it again; do not work around a check.

Then serve the page. This is not a background command: `--detach` serves from
a process of its own and returns once the page is up, so Claude Code's limit
on background commands cannot stop the page.

```bash
uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/serve_walkthrough.py serve <dir> --open --detach
```

The server opens the page in the default browser and serves it on
`127.0.0.1` until the page has been closed for 30 minutes. Running the command
again while it serves reuses the server. Read the line
`serving http://127.0.0.1:<port>/`, and tell the user that URL together with
two or three sentences on what the change does.

### Step 5: Wait for the reader

Run this command **in the background** as well, with `timeout: 86400000`:

```bash
uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/serve_walkthrough.py wait <dir>
```

The command exits when the reader sends something. Do not poll it, and do not
ask the user to type anything in the chat. The user may also keep talking to
you in the chat while it waits; answer them as usual.

When the command exits, read the JSON that it printed:

- `"status": "closed"`: the page is gone. Stop the loop.
- `"status": "gone"` (exit status 2): the server died without cleaning up,
  for example because its background task was killed. Tell the user, and
  serve the page again if they still want it.
- `"status": "messages"`: handle every message as described below, then do
  what `next_step` says: run `next_command` in the background again, with
  `timeout: 86400000`. A question or comment you have not replied to comes
  again from the next `wait`, so reply to each one.
- No JSON, because Claude Code stopped the command at its time limit: the
  page is still served. Run the `wait` command again. Claude Code caps a
  background command at 2 hours unless the user sets `BASH_MAX_TIMEOUT_MS`;
  offer to add `"env": { "BASH_MAX_TIMEOUT_MS": "86400000" }` to
  `~/.claude/settings.json`, merged into the existing file.

Each message carries `path`, `line`, `step`, and `point`, which name what the
reader had selected. `point` is the `id` of an approach point. A comment on a
line the range deleted carries `old_line`, the line number at the base, in
place of `line`. A field is `null` when the reader selected nothing of that
kind.

**A `question`** asks you to explain. Read the code again if you need to, and
answer the question that was asked:

1. Write the answer as markdown into a file in `<dir>`.
2. Attach it to the question:

   ```bash
   uv run --project ${CLAUDE_SKILL_DIR}/../branch-review ${CLAUDE_SKILL_DIR}/../branch-review/scripts/serve_walkthrough.py reply <dir> --id <message id> --file <dir>/reply-<message id>.md
   ```

3. When the question shows that the page lacks something a reader needs, add a
   note or a step to `walkthrough.json` and render again. The page then offers
   the reader a reload.

**A `comment`** is review feedback, and comments arrive together once the
reader finishes a review round (`"review_finished": true`). For each comment:

1. Decide what the comment asks for. A question gets an answer. A request for
   a change gets the change, made in the working tree, when the branch under
   review is checked out. Do not commit, push, or post to GitHub unless the
   user asks.
2. Reply with the `reply` command above, and say what you did or why you did
   nothing.

`"review_finished": true` with no messages means the reader approved the
change without a comment. Tell the user so in the chat.

Reply text accepts the same markdown subset as `walkthrough.json`.

### When the server cannot run

When the session cannot keep a background command, or no browser can reach
`127.0.0.1`, skip the `serve` command of Step 4 and all of Step 5. Pass `--open` to
`render_walkthrough.py` instead. The page then opens from the file, shows both
views, and hides the typing features.
