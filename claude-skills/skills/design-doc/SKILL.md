---
name: design-doc
description: >-
  Structure and content rules for a design document: open with the problem,
  state testable requirements, plan how to verify each one, and explain the
  implementation from the outside in. Use this skill when writing, rewriting,
  or reviewing a design doc, technical proposal, or architecture explanation in
  any format (Markdown, HTML, or a shared doc), or when the user says things
  like "設計書を書いて", "設計をまとめて", "設計を説明して", "design doc",
  "write up the design".
---

# Design Doc

Write for a reader who knows the field but has not followed the conversation
that led to the design. Follow the `technical-writing` skill for the prose.

## Section order

Keep this order, because each section answers the question that the previous
one raises:

1. **Problem**: what goes wrong today, in concrete scenes.
2. **Requirements**: what must hold once the problem is solved, and what is out
   of scope.
3. **Idea**: the insight that solves the problem, in a few sentences.
4. **Behavior**: the scenes from the problem section, replayed with the design.
5. **Implementation**: what to add or change, then how each part works.
6. **Verification**: how to check every requirement, with the traceability
   matrix.
7. **Limitations**: what the design deliberately leaves unsolved.
8. **Plan**: how to split the work, and which requirements each part meets.

Do not open with the solution, an architecture diagram, or a component list.
The reader cannot judge a solution before knowing the problem.

## Problem

- Describe two or three real scenes. Name the command the user runs, what
  happens, and what the user wants to happen instead.
- When several machines, processes, or people take part, introduce and name
  each one first. Use the same names through the whole document.
- State where every step happens. Tag each step with its actor, or give each
  actor its own column.
  - BAD: `Opening localhost:3000 fails.`
  - GOOD: `The browser on the local machine opens localhost:3000. That address
    means the local machine itself, but the server runs on the remote host, so
    the connection fails.`
- Mark the exact step that fails, then name the root cause.

## Requirements

- Number the requirements (R1, R2, ...), so that tests and plans can refer to
  them.
- Give each one a pass condition that a test can decide, such as a time limit,
  an exit code, or an observable result. Tell the user which numbers you
  chose yourself.
- Write them as a table with exactly these columns, so that a script can read
  it. Keep the header, the IDs, and the origin keywords in English. The other
  text may use any language.

  ```markdown
  | ID | Requirement | Assumption | Origin |
  | --- | --- | --- | --- |
  | R1 | `xdg-open URL` opens the URL on the local machine within 1 s | An SSH connection is open | request |
  | R2 | A URL that is not `http` or `https` is rejected | The remote host is not trusted | proposed |
  | R3 | A dropped connection leaves no socket behind | The local machine can disappear | from R1 |
  ```

- Fill in the origin honestly, because the user reads the last two kinds first:
  - `request`: the user asked for it.
  - `from R1`: it follows from R1.
  - `proposed`: you added it, and the user has to confirm it.
- Cover the environment the user really works in, such as the operating
  systems, terminal multiplexers, and reconnects. Ask when you do not know it.
- Cover the whole lifecycle of every resource the design acquires, such as a
  port, a socket, or a process: conflict, reuse, release, and leftovers after a
  crash.

## Implementation

- Go from the outside in. Name the program or module and say what it is, list
  the files to add or change and where they live, and only then describe
  subcommands, functions, or protocols.
- Never mention a part, such as a subcommand or an option, before introducing
  the thing it belongs to.
- Justify every moving part. For each daemon, service, dependency, or setting,
  ask whether the design works without it, and remove it if so.
- Prefer a clear error over a clever recovery when the case is rare and the
  user can fix the cause. Say what the user sees when the error occurs.

### State model

Add a state model when the design has three or more states and also retries,
timeouts, or partial failures, or when several machines share a state. Skip it
for straight-line code.

- Draw the states as a Mermaid `stateDiagram-v2`. Label every transition with
  its event.
- List what must never happen, such as "a port stays forwarded without a
  record". Write each one as a requirement, so that the matrix traces it.
- List the failures the model includes, such as "the cancel command fails after
  the record is gone", and the ones it leaves out. A check finds only the
  failures that somebody wrote down, so ask the user to review this list first.
- Put the transitions in a pure function, apart from I/O. A test can then
  explore every reachable state and compare the diagram with the code.
- Mermaid only draws. It renders an unreachable state without a warning, so a
  diagram without such a test verifies nothing.

## Verification

Design the verification together with the feature, not after it:

- Map every requirement to at least one test: the action, the expected result,
  and the level (unit, integration, or manual). A requirement without a test is
  either not testable yet or not a requirement.
- List what the design needs to be testable, such as a replaceable external
  command, configurable intervals, or decision logic separated from I/O.
- State where each test runs, and which combinations stay manual or untested.
- Reuse the scenes from the problem section as the manual acceptance check.
- Try the riskiest assumptions with a small experiment before finishing the
  document. Record the result, the environment, and what the design changed
  because of it. Label an assumption that nobody has tested.

### Traceability matrix

End the verification section with one row per requirement, so that the reader
can follow each requirement to the design, the code, and the check:

```markdown
| ID | Design | Code | Verification | Result |
| --- | --- | --- | --- | --- |
| R1 | Shim sends the URL to `serve` | `src/shim.py::open_url` | test: `tests/test_shim.py::test_open` | pass |
| R2 | `WebUrl` accepts two schemes | `src/web_url.py` | test: `tests/test_web_url.py` | unverified |
| - | Documents the setup | `README.md` | | |
```

- **Code**: paths from the repository root in backticks. `path::name` points at
  a name in the file, and a trailing `/` covers a directory.
- **Verification**: start with `test`, `analysis`, `inspection`, or `demo`. Use
  `demo` for what only the user can judge. A `test` names its file in
  backticks once the test exists.
- **Result**: `planned`, `pass`, `fail`, or `unverified`. Write `pass` only for
  a check that ran on the current code. Code that merely exists is
  `unverified`.
- **ID `-`**: files that serve no requirement, such as a changelog. Give the
  reason in the Design column. A long list of these rows means that a
  requirement is missing.

Find the gaps with the script, which reads a file or standard input (`-`):

```bash
# Before the design review: requirements without a design or a check.
python3 ~/.claude/skills/design-doc/scripts/check_traceability.py DESIGN.md

# After the implementation: also dead references, and changed files that no
# requirement explains. Commit first, because the script reads commits only.
python3 ~/.claude/skills/design-doc/scripts/check_traceability.py DESIGN.md --base origin/main
```

- Fix a gap in the design or the code. Never invent a requirement to silence
  the script. Ask the user whether an unexplained change belongs in the work.
- The script does not run tests or judge whether a test really covers its
  requirement. Check both yourself.
- When a requirement changes, set its row and every row derived from it back to
  `unverified`, then read those rows again.
- When the design document stays out of the repository, copy both tables into
  the pull request description. Requirement numbers in test names lose their
  meaning without them.

## Limitations

- Compare every limitation with the requirements. When the two conflict, change
  the design or the requirement. Do not leave the conflict in the document.
- Whenever a requirement is added, read the limitations again. A limitation may
  now be a bug to solve.
- Narrow each remaining limitation to the exact situation it affects, and ask
  the user to accept it.

## Check before delivery

Read the document from the top as a first-time reader, and confirm these
points:

- The problem is clear without reading the solution.
- Every step says which actor performs it.
- Every term, program, and file is introduced before its first use.
- Every requirement appears in the traceability matrix and in the plan, and
  `check_traceability.py` reports no gap.
- No limitation contradicts a requirement.
- The document separates what was tested from what is assumed.

When feedback changes one section, update the sections that depend on it: a new
requirement also changes the tests, the limitations, and the plan.
