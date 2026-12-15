# pdf2zh: known advisories in the pinned dependencies

Maintainer notes, deliberately kept out of `SKILL.md`: that file is loaded into
context every time the skill runs, and an agent translating a PDF does not need
dependency triage to do it.

## Why the advisories cannot simply be fixed

`pdf2zh-next` hard-pins transitive dependencies that carry published
advisories, and the pins cannot move until upstream does. `pdf2zh-next` 2.10.2
requires `gradio<5.36`, which in turn caps `pillow<12.0`, so the `pillow` fix
release 12.3.0 is unreachable. Several `gradio` advisories are fixed only in
6.x, which the same pin also blocks.

## Keep babeldoc at 0.7.1 or later

`babeldoc` does the PDF parsing. Releases before 0.7.0 carry advisories that
untrusted PDF content reaches directly:

| Advisory | Impact | Fixed in |
| --- | --- | --- |
| GHSA-m8gf-v64p-gfmg (CVE-2026-54071) | CMap name from the PDF reaches `pickle.loads`: code execution | 0.6.3 |
| GHSA-h972-phhq-7368 | Unbounded FlateDecode output: decompression bomb | 0.7.0 |
| GHSA-wrv8-h9rp-6fqq | ToUnicode CMap range expansion exhausts memory | 0.7.0 |

`requirements.in` pins `babeldoc==0.7.1` explicitly so a resolver change can
never pull a 0.6.x release back in. The lockfile was generated with
`--exclude-newer` two weeks in the past, with `pdf2zh-next` and `babeldoc`
exempted because only their newest releases carry these fixes.

## How to triage an alert

Dependabot alerts track these; there is no `pip audit` CI job (see
[CLAUDE.md, DevSecOps](../../CLAUDE.md) for why a blocking job was the wrong
tool here). Triage each alert against how this skill actually runs `pdf2zh`: a
batch CLI invocation, a positional PDF plus `--gemini`, never `--gui`, inside
the container described under [Isolation guarantees](SKILL.md). The entrypoint
refuses `--gui`, `--share`, every non-Gemini engine, and the other flags listed
in `entrypoint.sh`. That usage splits the advisories into three groups.

### Not reachable: the web stack never starts

`gradio`, `gradio-pdf`, `starlette`, `fastapi`, `uvicorn`, `python-multipart`,
`msgpack`.

Every advisory in these needs an attacker to reach a running Gradio UI or HTTP
server, and we never launch one: `pdf2zh-next` imports `gradio` only under
`--gui`, which the entrypoint refuses. Dismiss as *vulnerable code is not
actually used*.

### Not reachable: outbound calls go only to Gemini

`aiohttp`, `httpx`, `urllib3`, `cryptography`, `idna`.

These need a malicious redirect target, TLS peer, or hostname. The only outbound
destination is the trusted Gemini endpoint, and the input is a local PDF path,
never a URL we follow. `egress_proxy.py` enforces the destination: the
translator container sits on an internal network, and the proxy tunnels only
to `generativelanguage.googleapis.com:443`. With `--engine ollama`, the proxy
relays only to the host's Ollama port and Gemini is unreachable. The layout
model, fonts, and cmaps are downloaded at image build time, not at run time.
Dismiss as *tolerable risk*.

### Reachable, and contained rather than absent

`pillow`, `pymupdf`, `babeldoc`, `opencv-python-headless`, `onnxruntime`.

These decode the input PDF and the images embedded in it, so a crafted file can
hit them. This matters because `add-paper-from-url` feeds this skill PDFs
fetched from arbitrary URLs. `pymupdf` wraps MuPDF, a C parser with a history
of memory-safety bugs.

**Treat a new advisory in these as genuinely relevant.** The container bounds
the blast radius — non-root, `--cap-drop ALL`, `no-new-privileges`, read-only
rootfs, input mounted `:ro`, memory and CPU caps, and a crash dies with the
throwaway container — but it does not prevent the bug.

## Other upstream behavior to keep in mind

- `--debug` logs the full settings object, Gemini API key included. The
  entrypoint refuses the flag.
- With no engine flag, `pdf2zh-next` uses SiliconFlowFree, which sends the PDF
  text to a proxy run by the upstream project. The entrypoint always passes
  `--gemini` and refuses every other engine flag, abbreviations included,
  because argparse expands any unambiguous prefix.
- At startup `pdf2zh-next` downloads missing assets from HuggingFace,
  hf-mirror.com, ModelScope, or GitHub. The image ships every asset, and the
  smoke test proves the warmup step succeeds with `--network none`.

## When to revisit

Re-read this file whenever `pdf2zh-next` or `babeldoc` is bumped, and drop the
accepted risk as soon as the `gradio` pin moves far enough to allow `pillow`
12.3.0.
