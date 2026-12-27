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
6. **Verification**: how to check every requirement.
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
- Every requirement appears in the verification section and in the plan.
- No limitation contradicts a requirement.
- The document separates what was tested from what is assumed.

When feedback changes one section, update the sections that depend on it: a new
requirement also changes the tests, the limitations, and the plan.
