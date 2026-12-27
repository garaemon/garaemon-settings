# emacs.d [![Build Status](https://github.com/garaemon/garaemon-settings/actions/workflows/emacs-test.yml/badge.svg)](https://github.com/garaemon/garaemon-settings/actions/workflows/emacs-test.yml)

my private emacs setting

## Requirements

Emacs 31.1 or later. An older Emacs does not run this configuration:
`init-org.el` calls the link preview API that Org added in 9.8
(`org-link-preview-refresh`, `org-link-preview-overlays`). Emacs 30 bundles
Org 9.7.11, which has neither, so every inline image refresh fails with
`void-function`.

The pinned version lives in two places, and both name 31.1:

- `scripts/build_emacs.py` builds `emacs-31.1` on a host whose Emacs is
  older. See [Building Emacs](#building-emacs).
- `.github/workflows/emacs-test.yml` runs the tests on 31.1.

Check the Emacs in use:

```sh
emacs --version | head -1
```

Recompile the installed packages after every Emacs upgrade. See
[Troubleshooting](#troubleshooting).

## Configuration Structure

This configuration follows a modular structure for better organization and maintainability.

### Initialization Files

- **early-init.el**: Early initialization file loaded before package system and GUI creation
  - GC optimization for startup performance
  - Disables GUI elements to prevent flashing
  - Native compilation settings
  - Loads `early-custom.el` last when it exists
  - Runs before `init.el`

- **init.el**: Main configuration entry point
  - Sets up load paths
  - Initializes package system (ELPA, MELPA)
  - Loads modular configuration files from `lisp/`
  - Resets GC threshold after startup

### Load Order

Emacs reads the configuration files in this order at startup.  A later file
overrides the settings of an earlier one:

1. `early-init.el`: sets the startup defaults before package.el and the
   first frame start.
2. `early-custom.el`: per-machine overrides of the `early-init.el` defaults.
   Loaded only when the file exists.
3. `init.el` up to the package setup: load paths, `package-archives`, and
   `use-package`.
4. `custom.el`: per-machine Customize settings.  Loaded only when the file
   exists.  `M-x customize` also saves to this file.
5. `lisp/init-*.el`: the modules, in the order that `init.el` requires them.
   A use-package `:custom` value here overrides `custom.el` for the same
   variable, even when `custom.el` sets it with `custom-set-variables`.
6. The rest of `init.el`: resets the GC threshold and starts the server.

### Per-Machine Overrides

Two untracked files under `user-emacs-directory` override the tracked
configuration on one machine.  Git ignores both files:

- **early-custom.el**: `early-init.el` loads this file at its end.  The
  settings run before `init.el` and package.el start, so put frame, GC, and
  native compilation settings here.
- **custom.el**: `init.el` loads this file before the `init-*.el` modules.
  Put package variables such as `org-directory` here.  Set `org-directory`
  with `setq`: `init-org.el` assigns its default whenever the variable is
  unbound, and `custom-set-variables` leaves it unbound until Org loads.

For example, keep the menu bar on one machine:

```elisp
;; ~/.emacs.d/early-custom.el
(push '(menu-bar-lines . 1) default-frame-alist)
(menu-bar-mode 1)
```

Behind a proxy, package.el may fail to verify the signatures of GNU ELPA
packages, for example when the proxy blocks the GnuPG keyserver.  Skip the
check on that machine only:

```elisp
;; ~/.emacs.d/early-custom.el
(setq package-check-signature nil)
```

Turning off the check also accepts tampered packages, so keep this setting
out of the tracked configuration.

### Modular Configuration (lisp/)

Configuration is split into focused modules in the `lisp/` directory:

- **init-basic.el**: Basic Emacs settings and behaviors
- **init-ui.el**: UI and appearance configuration
- **init-editor.el**: Editor behaviors and key bindings
- **init-prog.el**: Shared development tooling (shell environment, snippets,
  formatters, terminals, project navigation)
- **init-lang.el**: Per-language major modes, indentation and tree-sitter setup
- **init-lsp.el**: lsp-mode, lsp-ui, lsp-sourcekit and flycheck
- **init-git.el**: magit, forge and the git review/commit helpers
- **init-ai.el**: minuet, gptel and agent-shell
- **init-org.el**: Org-mode specific settings
- **init-utils.el**: Utility functions and helper tools

Standalone `my-*.el` modules under `lisp/` hold the logic that the init files
wire in. `my-keybind-stats.el` is described in
[Keybinding Stats](#keybinding-stats).

Each module is loaded via `(require 'init-*)` in `init.el`.

### Tests (tests/)

ERT tests for the standalone `my-*.el` modules. Three tests also read blocks
from `lisp/init-prog.el`:

- The `my-vterm-toggle` block must still bind `C-c t`.
- The `ghostel` block must still bind `C-c G`.
- The `vterm` block must still turn off the prompt suggestions of Claude Code.

CI runs the tests on every push that touches `emacs.d/`:

```sh
emacs -Q --batch --eval '(progn (require (quote package)) (package-initialize))' \
  -L lisp -L benchmarks -l ert \
  $(printf -- '-l %s ' tests/*.el) -f ert-run-tests-batch-and-exit
```

Pytest covers the Python scripts under `scripts/`. The root `uv.lock` pins
the pytest version:

```sh
uv run pytest tests/
```

### Benchmarks (benchmarks/)

Timings for the code paths whose cost grows with the size of a project, such
as the candidate collection behind `C-x b`. CI measures a pull request against
its base branch and posts the comparison as a comment, because an absolute
time from a shared runner says little on its own.

Run the scenarios by hand with:

```sh
emacs -Q --batch --eval '(progn (require (quote package)) (package-initialize))' \
  -L lisp -L benchmarks -l my-benchmarks \
  -f my-benchmark-run-batch results.json
```

Add a scenario with `my-benchmark-define`, in a file that `my-benchmarks.el`
requires. Give it an `:available-p` that returns nil when the code it measures
is absent, so that the branch a pull request starts from reports `n/a` instead
of failing.

## Dired Actions

`my-dired-actions.el` adds a context menu to dired. Each action belongs to a
set of file extensions. Press `.` to list the actions that match every target
file. The targets are the marked files, or the file at point. The list goes
through `completing-read`, so Vertico and Orderless narrow it as you type.
Each candidate shows its command as an annotation.

The `.` binding replaces `dired-clean-directory`. Run that command with
`M-x dired-clean-directory`.

`init-editor.el` registers these actions:

- Open externally: opens any file but a directory with the OS default
  application.
- ffmpeg actions for videos: change the speed, extract the audio, and
  convert to GIF.

Register an action with `my-dired-actions-add` in an init file:

```elisp
(my-dired-actions-add '("png" "jpg") "Shrink to 50% (ImageMagick)"
  "magick %i -resize 50%% %d/%b-small.%e")
```

Pass `t` as the extensions to match every entry, or `file` to match every
entry but a directory.

A command string expands once per file. The expansions run in one shell,
joined with `&&`, so the run stops at the first file whose command fails.
The placeholders expand shell-quoted:

| Placeholder         | Expands to                               |
| ------------------- | ---------------------------------------- |
| `%i`                | Absolute path of the file                |
| `%d`                | Directory of the file, no trailing `/`   |
| `%b`                | File name without directory or extension |
| `%e`                | Extension without the dot                |
| `%%`                | A literal `%`                            |
| `%{PROMPT:DEFAULT}` | A value typed after you pick the action  |

A prompt such as `%{Speed:2}` asks for a value once per run, even for many
files, and offers `2` as the default. The `:DEFAULT` part is optional. The
"Change speed" action uses the same prompt three times:

```elisp
"ffmpeg -nostdin -i %i -vf setpts=PTS/%{Speed:2} -af atempo=%{Speed:2} %d/%b-%{Speed:2}x.%e"
```

Pass a function instead of a string to receive the list of files. The output
of a command string goes to `*Dired Action*`, and the dired buffer refreshes
when the command ends.

A command string reads EOF from its standard input, so a confirmation prompt
fails instead of hanging. In a remote dired buffer over TRAMP, the command
runs on the remote host.

## Side-by-Side Diffs

`my-magit-side-by-side.el` draws the hunks of a revision buffer
(`magit-show-commit`) in two columns: the old file on the left and the new
file on the right. The commit message, the file headings, and the hunk
headings stay Magit's own, so `TAB`, `n`, and `p` work as before:

- `RET` on a row visits the working tree file at the new line of the row.
- A change of the window width draws the rows again once Emacs is idle.
- `M-x my-magit-side-by-side-mode` turns the two columns off and on.

Status, diff, and stash buffers keep the stacked diff, because staging and
discarding read the hunk text as a patch.

## Org Git Sync

Emacs and coding agents both write to the Org repository, so the sync runs
outside Emacs. `scripts/sync_org.py` at the repository root commits,
rebases, and pushes the Org repository whoever wrote it. Run these scripts
once per machine that holds the repository:

1. `scripts/setup_deploy_key.py --repository garaemon/org` gives the remote
   a deploy key that works without the 1Password SSH agent, which a
   background job cannot unlock.
1. `scripts/install_org_sync.py` runs the sync every five minutes.

The periodic job works this way:

- On macOS, a launchd agent runs the sync and logs to
  `~/Library/Logs/org-sync.log`.
- On Linux, the `org-sync.timer` systemd user timer runs the sync.
- `global-auto-revert-mode` reloads the buffers whose files a rebase
  changed.
- A rebase conflict is aborted and shown as a desktop notification. Resolve
  it by hand; the sync fails until then.

`lisp/my-org-git-sync.el` syncs from inside Emacs instead, for a machine
without the periodic job. `init-org.el` does not load it. To use it, add
these hooks to `custom.el`:

```elisp
(require 'my-org-git-sync)
(add-hook 'find-file-hook #'my-org-git-sync-fetch-on-find-file)
(add-hook 'after-save-hook #'my-org-git-sync-schedule-auto-commit)
```

The module works this way:

- Opening an Org file runs `git fetch` in the background, at most once a day
  per repository, and asks about a merge only when the branch fell behind.
- Saving an Org file schedules a commit and push that run after
  `my-org-git-sync-auto-commit-idle-delay` seconds of idle time (5 minutes).
- Each git process runs on a pipe with `GIT_TERMINAL_PROMPT=0` and ssh in
  batch mode, so a credential prompt fails instead of freezing Emacs.
- The `GIT_SSH_COMMAND` the module sets takes precedence over `GIT_SSH` and
  `core.sshCommand`, so pick a key for the Org remote in `~/.ssh/config`.
  Run `scripts/setup_deploy_key.py --repository garaemon/org` at the
  repository root once per machine to do so. The script gives the remote a
  deploy key that works without the 1Password SSH agent.
- A command that outlives `my-org-git-sync-command-timeout` gets a SIGINT,
  and a SIGKILL `my-org-git-sync-kill-grace-period` seconds later.
- The output of every command lands in the `*org-git-sync*` buffer.
  `M-x my-org-git-sync-reset` unblocks a chain that never reported back.

## Excalidraw Drawings

`C-c n e` in an Org buffer creates a drawing under
`org-excalidraw-default-directory` and inserts its `excalidraw:` link at
point. `my-org-excalidraw-name.el` names the drawing after the Org file
with the helpers in `my-org-drawing-name.el`, so no file name prompt
appears:

- `C-c n e` in `2026-10-25.org` creates `2026-10-25-1.excalidraw`, then
  `2026-10-25-2.excalidraw`.
- `C-u C-c n e` asks for a label and creates `2026-10-25-LABEL.excalidraw`.
- An `org-roam-dailies` capture buffer counts as the daily note it captures
  into.
- A buffer without a file falls back to the path prompt of
  `org-excalidraw-create-drawing`.

## draw.io Drawings

`my-org-drawio.el` stores draw.io drawings as `.drawio.svg` files. Such a
file is an SVG image that embeds the diagram, so Org shows it as an
ordinary inline image and no export step runs. Editing needs the draw.io
desktop app: the `drawio` command on Linux, or `draw.io.app` on macOS
(`brew install --cask drawio`).

`C-c n D` in an Org buffer works like `C-c n e`:

- The command creates `2026-10-25-1.drawio.svg` under
  `my-org-drawio-directory` and opens it in draw.io.
- The command inserts a `file:` link relative to the Org file, such as
  `[[file:../drawio/2026-10-25-1.drawio.svg]]`.
- `C-u C-c n D` asks for a label and creates
  `2026-10-25-LABEL.drawio.svg`.
- A buffer without a file asks for the path of the drawing.

`C-c C-o` on a link to a `.drawio.svg` file opens draw.io. Emacs refreshes
the inline images when it regains focus after you save in draw.io.

draw.io appends a "Text is not SVG - cannot display" warning to drawings
with formatted text labels. Emacs cannot render those labels, so it would
show the warning. `my-org-drawio.el` removes the warning from the inline
image but leaves the file unchanged.

## GitHub Links

`my-org-github-link.el` turns a GitHub URL that you yank into an Org buffer
into a link with a short description:

| Yanked URL | Description |
| --- | --- |
| `https://github.com/owner/repo/issues/20` | `owner/repo#20` |
| `https://github.com/owner/repo/issues/20#issuecomment-1` | `owner/repo#20 (comment)` |
| `https://github.com/owner/repo/pull/21#pullrequestreview-1` | `owner/repo#21 (review)` |
| `https://github.com/owner/repo/pull/21/files` | `owner/repo#21 (files)` |
| `https://github.com/owner/repo` | `owner/repo` |

The following yanks stay unchanged:

- Text other than a lone URL, such as a sentence that contains one.
- Other GitHub pages, such as file views and commits.
- A yank between `[[` and `]`, such as into the target of `[[]]`.

Only `github.com` URLs change by default. Add a GitHub Enterprise host to
`my-org-github-link-hosts`, for example in `custom.el`:

```elisp
(setopt my-org-github-link-hosts '("github.com" "github.example.com"))
```

## Page Title Links

`my-org-url-title.el` turns any other web URL that you yank into an Org buffer
into a link described by the page title:

```text
https://example.com  ->  [[https://example.com][Example Domain]]
```

The yank inserts the bare URL at once. The page loads in the background,
and the URL becomes a link when the title arrives. The bare URL stays in
these cases:

- The request fails, or the response is not HTML.
- The server answers with a non-2xx status, such as 401 or 403.
- The server redirects to a login page, such as `/login` or an SSO host.
- The page has neither a `<title>` nor an `og:title` meta tag.
- You edit the URL before the title arrives.
- The URL is a GitHub URL that `my-org-github-link.el` already formatted.

A title wider than 80 columns ends in `...`. Change the width, or set it to
`nil` to keep whole titles:

```elisp
(setopt my-org-url-title-max-length 120)
```

`my-org-url-title-login-url-regexp` decides which redirect targets count as
login pages. Extend it when a site's login URL slips through:

```elisp
(setopt my-org-url-title-login-url-regexp
        (concat my-org-url-title-login-url-regexp "\\|idp\\.example\\.com"))
```

## Slide Shows

`org-present` turns an Org file into a slide show, one top-level heading per
slide. Run `M-x org-present` on the first heading, move with the left and
right arrow keys, and quit with `C-c C-q`.

`my-org-present.el` styles the buffer for the show and undoes the styling on
quit:

- Larger text, with the level-1 heading scaled further than the body.
- A blank header line that pads the top of every slide.
- A 70-column centered text column through `visual-fill-column`.
- No mode line, line numbers, or fill-column indicator.
- Only the direct sub headings of a slide unfolded when the show lands on it.

`init-org.el` adds the helpers from org-present itself on top: the text
scaling of `org-present-big`, a hidden cursor, and a read-only buffer.

The face attributes live in `my-org-present-face-remappings` and the padding
in `my-org-present-top-padding-height`. Colors are left to the active theme.

## Fonts

`init-ui.el` picks the default face from `my-font-candidates`, taking the first
family that is actually installed. Monaco heads the list.

Monaco carries no Japanese glyphs, so Japanese falls back to another family
whose advance width has nothing to do with Monaco's. That breaks Org tables:
`org-table-align` pads cells by `string-width`, which counts a full-width
character as two columns, so at any ratio other than 1:2 the `|` separators of a
table containing Japanese drift apart row by row.

`my-tune-cjk-font` fixes this by pinning the Japanese family (Hiragino Sans and
friends, see `my-cjk-fallback-font-candidates`) to an explicit pixel size of
twice `frame-char-width` — a full-width glyph advances by its em box, so that
size makes it occupy exactly two columns. It runs at startup and again after
every `text-scale+` / `text-scale-` / `text-scale0`, since the pinned size is
absolute and cannot follow the ASCII font by itself.

The trade-off of keeping Monaco: Monaco advances only about 0.6 em, so twice
that is ~1.2 em and the Japanese font ends up visibly larger than the ASCII one.
Lines containing Japanese are therefore taller than pure-ASCII lines. Families
further down `my-font-candidates` (HackGen, UDEV Gothic, PlemolJP, Cica, …) ship
Japanese glyphs at exactly twice the half-width advance and need no tuning at
all, at the cost of not being Monaco; installing one and moving it to the front
of the list is all it takes to switch.

Run `M-x my-check-cjk-font-ratio` to check the result: it reports the measured
full-width/half-width ratio, which should be `2.000`.

## Markdown Preview

`C-c C-c g` in a Markdown buffer toggles `grip-mode`, a live preview in
GitHub's Markdown style. The preview refreshes shortly after you stop typing,
without saving. It opens in an xwidget window when Emacs is built with xwidgets and in the
default browser otherwise.

The preview needs the `go-grip` command, which renders locally with GitHub's
stylesheet and needs no GitHub token. mise installs it from
`dotfiles/dot_config/mise/config.toml`:

```sh
mise install go:github.com/chrishrb/go-grip
```

go-grip drops a reload that arrives while the page is still reloading from the
previous one. A write on every keystroke therefore leaves the preview one edit
behind. `my-grip-refresh.el` writes the preview file once,
`my-grip-refresh-delay` seconds (0.5) after the last change.

go-grip serves a copy of the buffer, not the file on disk. An edit from another
program, such as Claude Code, reaches the preview only after
`global-auto-revert-mode` reloads the buffer.

## Local AI Models

`init-ai.el`, `init-git.el` and `lisp/my-ollama.el` drive one local Ollama
server. `my-ollama.el` owns the host and the model names, so a switch touches
one file:

- `my-ollama-completion-model` (`qwen2.5-coder:3b`) answers the inline
  completions that minuet requests. The request is a fill-in-the-middle
  completion capped at 56 tokens, which a 3B model returns well inside
  `minuet-request-timeout`.
- `my-ollama-chat-model` (`gemma3:4b`) answers gptel and writes the commit
  messages that gptel-magit proposes.

`my-ollama-fim-suffix` replaces the suffix that minuet sends whenever the
cursor sits at the end of a buffer. Ollama reads an empty suffix as a request
that carries no fill-in-the-middle work, renders the prompt through the chat
template of the model, and an instruct model answers with prose and a markdown
code fence instead of code.

Emacs downloads the missing models itself. `my-ollama-ensure-models` runs from
`emacs-startup-hook`, asks the server which models it holds, and runs
`ollama pull` for each one of `my-ollama-required-models` that is absent:

- The check is one asynchronous HTTP request and downloads nothing when the
  server already holds every model.
- A machine that never starts Ollama gets no message. The check simply finds
  no server and stops.
- The download reports its start and its outcome in the echo area, and leaves
  the progress in the `*ollama-pull*` buffer.

Run `M-x my-ollama-ensure-models` to repeat the check after changing a model
name.

`lisp/my-ollama-rewrite.el` rewrites the region with the same server. The
prompts follow the AI commands of the
[Something](https://github.com/garaemon/Something) app:

- `C-c e` (`my-ollama-rewrite-proofread`) improves English text.
- `C-c T` (`my-ollama-rewrite-translate`) translates into English when kana and
  kanji outweigh the other letters, and into Japanese otherwise.

The answer streams into the `*ollama-rewrite*` buffer below the source. In that
buffer, `RET` replaces the region and keeps its surrounding whitespace, `w`
copies the answer, `g` asks again, and `q` cancels. The commands always use
Ollama, even when gptel chats with another backend. `init-ai.el` sets
`my-ollama-rewrite-model` to `gemma4:e2b` and adds the model to
`my-ollama-required-models`. The request turns thinking off, because gemma4
otherwise reasons for seconds before the first word of the answer.

## Keybinding Stats

`my-keybind-stats-mode` (enabled in `init-utils.el`) records every command,
the keys that ran it, and the major mode, so that the report can tell which
bindings earn their place. It skips typing and scrolling commands, keeps the
counts in memory, and appends them every 5 minutes as JSON lines to
`~/.emacs.d/keybind-stats/events-YYYY-MM.jsonl`:

```json
{"ts":"2026-09-11T10:05:00+0900","command":"forward-char","keys":"C-f","mode":"python-mode","mx":false,"bound":null,"count":12}
```

A command chosen through `M-x` is logged with keys `M-x`, and `bound` names the
key that would have run the command directly. The global keymap and the local
keymap of every major mode seen in a session go to
`~/.emacs.d/keybind-stats/bindings/<scope>.jsonl`, so that the report can list
bindings that never appear in the log.

Run `M-x my-keybind-stats-report` to flush the pending counts and open the
HTML report in the browser, or `C-u M-x my-keybind-stats-report` for the text
report in a buffer. The same report comes from the command line:

```sh
python scripts/keybind_stats.py                 # text report on stdout
python scripts/keybind_stats.py --days 30       # only the last 30 days
python scripts/keybind_stats.py --html           # HTML report, opened in the browser
python scripts/keybind_stats.py --html /tmp/keybind-stats.html --no-open
```

With `--html` and no file, the script writes `report.html` in the stats
directory. The script opens the page in the browser when the session is local.
The script skips the browser over SSH and on Linux without `DISPLAY` or
`WAYLAND_DISPLAY`. Pass `--no-open` to skip the browser always.

The report has these sections:

- **Top commands**: the most used commands, with a breakdown per key.
- **Forgotten bindings**: commands run through `M-x` although a key exists.
- **Unbound favorites**: commands run through `M-x` at least twice with no key.
- **Long key sequences**: sequences of three chords or more, sorted by use.
- **Unused bindings**: bound keys that never appear in the log, per scope.
- **By major mode**, **By hour**, **By weekday**: where and when the commands
  run.

Run `M-x my-keybind-stats-flush` to write the pending counts before building a
report from the command line, and `M-x my-keybind-stats-mode` to pause the
recorder.

## Remote Editing over TRAMP

Every ssh round trip costs tens of milliseconds, so the configuration removes
per-file remote calls from dired and `find-file`. Local buffers behave as usual.
Remote buffers differ in the following ways:

- **Projectile is off.** `projectile-project-root` returns nil for remote
  directories, so commands such as `projectile-find-file` do not work there.
  Root detection tests every marker file at every ancestor directory, which
  took 56% of CPU time when opening a file from dired.
- **VC is off.** `vc-ignore-dir-regexp` includes the TRAMP file name regexp, so
  the mode line shows no VC state. Use `magit` for git operations. Magit
  already drops its expensive status sections on remote hosts.
- **diff-hl is off.** The fringe shows no change markers in remote buffers.
- **Dired icons are generic.** Icons are chosen from the file name and the `d`
  in the permission column, without any stat call. Symlinks, git repositories
  and submodules get the plain file or directory icon.
- **Remote attributes stay cached until TRAMP flushes them.**
  `remote-file-name-inhibit-cache` is nil. A file changed by another process
  may look stale. Run `M-x tramp-cleanup-this-connection` or revert the buffer
  to refresh. Saving still checks the modification time, so Emacs warns before
  it overwrites a file that changed on the remote host.
- **Remote ACLs are ignored.** Saving skips `getfacl` and `setfacl`, which
  saves three ssh round trips per save. Emacs overwrites the file in place, so
  an existing ACL stays intact.
- **Remote files are not auto-saved on visit.**
  `remote-file-name-inhibit-auto-save-visited` is `t`.

The ssh connection stays open for 10 minutes after the last use
(`ControlPersist=10m`), so reconnecting within that window is fast.

The settings live in these places:

- `lisp/init-editor.el`: the `tramp` block.
- `lisp/init-prog.el`: `my-projectile-skip-remote-root`.
- `lisp/init-ui.el`: `diff-hl-disable-on-remote` and
  `my-all-the-icons-dired-icon-without-stat`.
- `tests/init-tramp-test.el`: checks that each setting is present.

## Building Emacs

`scripts/build_emacs.py` builds Emacs from
[emacs-mirror](https://github.com/emacs-mirror/emacs) and installs it under
`~/.local`. The script needs no root, so it also works on a shared host
without sudo. It needs Python 3.8 or later and nothing outside the standard
library:

```sh
scripts/build_emacs.py
```

The Ansible `emacs` role runs the same script. The role first installs the
build dependencies with apt, then passes
`--gui pgtk --gnutls yes --native-compilation aot` so that a
missing dependency fails the build instead of dropping a feature.

The script skips the build when `~/.local/bin/emacs` is already the pinned
version or newer. Pass `--force` to rebuild anyway, and `--help` for the
other options.

Without root, the script adapts to the host in these ways:

- It builds m4, autoconf, makeinfo, tree-sitter, and SQLite into
  `~/.local` when they are missing. Their sources are cached under
  `~/.cache/build-emacs`. Without SQLite, forge and org-roam cannot open
  their databases.
- It builds the pgtk GUI when the GTK 3 headers are installed, and a
  terminal-only Emacs otherwise. `--gui none` forces a terminal-only build,
  and `--gui pgtk` makes missing GTK 3 or image libraries fail the build.
- It turns off native compilation when libgccjit is missing.
  `--native-compilation aot` makes a missing libgccjit fail the build.
- It builds without GnuTLS when the GnuTLS headers are missing. package.el
  then cannot reach the https archives, so the script prints a warning.
  `--gnutls yes` makes missing GnuTLS headers fail the build.

The script stops and lists the Debian packages to ask an administrator for
when it lacks a requirement that it cannot build: git, a C compiler, make,
pkg-config, perl, or the ncurses development files.

`.github/workflows/emacs-build-test.yml` runs the script end to end as a user
without sudo, on a runner without makeinfo and tree-sitter, whenever the
script changes.

## Profiler Report Export

`profiler-report` opens call trees that are collapsed, so a copy of the buffer
loses everything behind the `+` markers. `lisp/my-profiler-export.el` expands
every entry and copies the plain text:

- `M-x my-profiler-export-copy-report` copies every open report (CPU and
  memory), each under a `===== buffer name =====` heading. The current buffer
  does not matter.
- `M-x profiler-auto-start-and-report` runs the command by itself once the
  report opens, so the result is already on the kill ring.

- The copy omits lines whose percent column reads `0%`. Set
  `my-profiler-export-min-percent` to a higher number to shorten it further, or
  to `0` to keep every line.

Paste the result into a coding agent as is.

## Scripts

Helper scripts kept under `scripts/`. They are not loaded automatically by Emacs; run them manually as described below.

- **profile-org-agenda.el**: Batch-mode profiler for the same code path that `org-agenda-quick` triggers. Measures cold (no buffers preloaded) and warm (buffers reused) wall-clock time, then writes expanded CPU profile reports for both runs.

  ```sh
  /Applications/Emacs.app/Contents/MacOS/Emacs --batch \
      -l init.el \
      -l scripts/profile-org-agenda.el
  ```

  Outputs:
  - `/tmp/org-agenda-profile-bench.txt` — per-phase wall-clock timings
  - `/tmp/org-agenda-profile-cold.txt` — CPU profile, cold run
  - `/tmp/org-agenda-profile-warm.txt` — CPU profile, warm run

  Use this to spot which hooks or globalized minor modes dominate cold agenda time when adding new Org-related packages.

- **keybind_stats.py**: Report of the keybinding usage log. See
  [Keybinding Stats](#keybinding-stats).

- **latest_directory_timestamp.py**: Print the most recent modification timestamp under a directory tree.

  ```sh
  python scripts/latest_directory_timestamp.py <root-directory>
  ```

## Troubleshooting

### `void-function compat--seconds-to-string` after an Emacs upgrade

A major Emacs upgrade leaves every `.elc` in `elpa/` compiled for the old
Emacs. Macros that pick their expansion from the Emacs version then call
helpers the new build no longer defines. Marginalia shows this as
`void-function compat--seconds-to-string` on every completion, which in turn
leaves `vertico-posframe--minibuffer-exit-hook` with no posframe to hide and
signals `wrong-type-argument stringp nil`.

Recompile the installed packages, then restart Emacs:

```sh
rm -rf ~/.emacs.d/eln-cache
emacs -Q --batch --eval '(progn (require (quote package)) (package-initialize) (package-recompile-all))'
```

### Community yasnippet snippets

`yas-snippet-dirs` names only `~/.emacs.d/snippets`. Install the
`yasnippet-snippets` package to add the community collection; it appends its
own directory to the list.
