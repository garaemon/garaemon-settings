---
name: pdf2zh
description: |
  Translate a PDF to Japanese (or another target language) with the `pdf2zh`
  (PDFMathTranslate-next) CLI using Gemini. The CLI runs inside a hardened Docker
  container with a read-only Gemini API key file mount. Outputs a monolingual
  PDF and a bilingual side-by-side PDF while preserving formulas and layout.
  Trigger when the user wants a PDF translated, or says things like
  "この論文翻訳して", "PDFを日本語に", "pdf2zhで翻訳", "translate this PDF",
  "英語の論文を日本語にして".
  Scope: translation only. Uploading the translated PDF to Paperpile is out
  of scope and belongs in a separate skill.
allowed-tools: Bash($CLAUDE_PLUGIN_ROOT/skills/pdf2zh/run.sh:*)
---

# pdf2zh Skill

Translate a PDF file using the
[PDFMathTranslate-next](https://github.com/PDFMathTranslate-next/PDFMathTranslate-next)
CLI (`pdf2zh`) backed by Gemini. The CLI runs inside a hardened Docker container
so it cannot touch the host filesystem beyond the single input PDF, the chosen
output directory, and a read-only mount of the Gemini API key.

## Prerequisites

- Docker is installed and the daemon is running.
- A Gemini API key from Google AI Studio with access to the chosen model.
  Not needed with `--engine ollama`.
- For `--engine ollama` only: Ollama running on the host with the model
  pulled. On Linux, Ollama must listen on the docker0 address
  (`OLLAMA_HOST=172.17.0.1:11434`), because a container cannot reach the
  host's loopback. Docker Desktop on macOS needs no change.
- Input PDF accessible on the host filesystem.

## One-time setup

1. Save the Gemini API key to the default location and tighten permissions:

   ```bash
   mkdir -p ~/.config/pdf2zh
   printf '%s' "$YOUR_GEMINI_API_KEY" > ~/.config/pdf2zh/gemini.key
   chmod 600 ~/.config/pdf2zh/gemini.key
   ```

   To use a different path, export `GEMINI_KEY_FILE` pointing at the file.

2. Build the Docker image once:

   ```bash
   docker build -t pdf2zh:local \
     "$CLAUDE_PLUGIN_ROOT/skills/pdf2zh"
   ```

   The build downloads about 340 MB of layout model, fonts, and cmaps, and
   bakes them into the image. Rebuild after updating the skill to pick up
   script or dependency changes.

## Usage

```text
run.sh <input.pdf> [--engine gemini|ollama] [--output DIR]
                   [--source-lang LANG] [--target-lang LANG]
                   [--model MODEL] [--pages RANGE] [-- <extra pdf2zh args>]
```

| Flag | Default | Description |
| --- | --- | --- |
| `<input.pdf>` | (required) | Absolute or relative path to the source PDF |
| `--engine ENGINE` | `gemini` | `gemini`, or `ollama` for the host's local Ollama |
| `--output DIR` | `/tmp/pdf2zh` | Directory the translated PDFs are written to |
| `--source-lang LANG` | `en` | Source language code (pdf2zh `--lang-in`) |
| `--target-lang LANG` | `ja` | Target language code (pdf2zh `--lang-out`) |
| `--model MODEL` | `${PDF2ZH_GEMINI_MODEL:-gemini-3.5-flash}`, or `${PDF2ZH_OLLAMA_MODEL:-gemma3:4b}` for Ollama | Model name for the chosen engine |
| `--pages RANGE` | (all pages) | Page range, e.g. `1-3,5` (pdf2zh `--pages`) |

Arguments after a literal `--` are forwarded to pdf2zh verbatim, for cases
where an advanced flag is needed. The container refuses flags that would
select another translation engine, start the web UI, enable debug logging,
or send data anywhere but Gemini; see the list in `entrypoint.sh`.

### Output file naming contract

`run.sh` writes two files into the output directory, named from the input
basename:

- `<basename>-mono.pdf` — translated text only
- `<basename>-dual.pdf` — original and translated side-by-side

These names are a stable contract so downstream skills (e.g. a future
Paperpile uploader) can find the files without additional configuration.
pdf2zh-next itself names them `<basename>.no_watermark.<lang>.<kind>.pdf`,
and `run.sh` renames them. pdf2zh-next also leaves the extracted glossary as
`<basename>.no_watermark.<lang>.glossary.csv`.

### Example invocations

```bash
# Translate a single PDF with defaults (en→ja, Gemini 3.1 Flash-Lite preview).
skills/pdf2zh/run.sh ~/Downloads/paper.pdf

# Pick a specific model and pages, write into a project-local directory.
skills/pdf2zh/run.sh ~/Downloads/paper.pdf \
  --output ./translations \
  --model gemini-2.5-pro \
  --pages 1-5
```

## Isolation guarantees

Each `run.sh` invocation starts a container with:

- `--read-only` root filesystem, writable `/tmp` tmpfs only
- `--cap-drop ALL` and `--security-opt no-new-privileges`
- `--memory 2g --cpus 1.0` resource limits
- Non-root `nobody` user inside the container
- Gemini API key mounted read-only at `/secrets/gemini.key`
- Input PDF mounted read-only at `/input/<basename>.pdf`
- Output directory mounted read-write at `/output`
- An internal Docker network with no route out. A companion proxy container
  tunnels HTTPS to `generativelanguage.googleapis.com:443` only and refuses
  every other host, so the PDF and the key cannot reach anywhere but Gemini.
  External DNS lookups fail too. With `--engine ollama`, the proxy instead
  relays one port to the host's Ollama (`host.docker.internal:11434`) and
  offers no other route, and no Gemini key is mounted.
- Layout model, fonts, and cmaps baked into the image at build time, each
  verified against a hash shipped in babeldoc, so a run downloads nothing
- Gemini forced as the translation engine; the API key reaches pdf2zh through
  an environment variable, never the command line

`run.sh` additionally guards against common misconfigurations before
launching:

- Refuses to run if the Docker image is missing and prints the build command.
- Removes the proxy container and the internal network on exit.
- Rejects the key file if it is a symlink or not a regular file.
- Requires mode `600` or `400` on the key file.
- Fails fast if the input PDF does not exist or is not a regular file.

## When to use

- The user asks to translate a PDF, a paper, or a document into Japanese.
- The user mentions pdf2zh, PDFMathTranslate, or bilingual PDFs.
- A PDF path or URL is provided together with a translation request (resolve
  the URL to a local path before invoking this skill; downloading is the
  caller's responsibility).

## Out of scope

This skill only translates a PDF. It does NOT:

- Download PDFs from URLs.
- Upload translated PDFs to Paperpile (belongs in a separate skill).
- Summarise or otherwise post-process the translation.
