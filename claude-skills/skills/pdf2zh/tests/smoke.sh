#!/usr/bin/env bash
# Smoke tests for the pdf2zh Docker image.
# Verifies the entrypoint's key-missing guard and that pdf2zh --help works
# when a dummy key is mounted. No real Gemini credentials or network are
# required.

set -euo pipefail

readonly IMAGE="${IMAGE:-pdf2zh:local}"

fail() {
  echo "smoke test failed: $*" >&2
  exit 1
}

test_missing_key_fails() {
  echo "Test: entrypoint exits non-zero when /secrets/gemini.key is missing"
  local output
  if output=$(docker run --rm "${IMAGE}" 2>&1); then
    fail "expected non-zero exit without key; got 0. output: ${output}"
  fi
  grep -q "gemini.key" <<<"${output}" \
    || fail "expected stderr to mention gemini.key; got: ${output}"
  echo "  OK"
}

test_empty_key_fails() {
  echo "Test: entrypoint exits non-zero when the key file is empty"
  local tmpdir
  tmpdir=$(mktemp -d)
  : >"${tmpdir}/gemini.key"
  # Grant world read so the container user (UID 1000) can read the test key
  # regardless of the host UID. Real keys go through run.sh which enforces 600.
  chmod 644 "${tmpdir}/gemini.key"
  local output
  local exit_status=0
  output=$(docker run --rm \
      -v "${tmpdir}/gemini.key:/secrets/gemini.key:ro" \
      "${IMAGE}" 2>&1) || exit_status=$?
  rm -rf "${tmpdir}"
  if (( exit_status == 0 )); then
    fail "expected non-zero exit with empty key; got 0. output: ${output}"
  fi
  grep -q "empty" <<<"${output}" \
    || fail "expected stderr to mention empty key; got: ${output}"
  echo "  OK"
}

test_help_with_dummy_key() {
  echo "Test: pdf2zh --help prints usage when a dummy key is mounted"
  local tmpdir
  tmpdir=$(mktemp -d)
  printf 'dummy-key-for-smoke-test' >"${tmpdir}/gemini.key"
  # Grant world read so the container user (UID 1000) can read the test key
  # regardless of the host UID. Real keys go through run.sh which enforces 600.
  chmod 644 "${tmpdir}/gemini.key"
  local output
  local exit_status=0
  output=$(docker run --rm \
      -v "${tmpdir}/gemini.key:/secrets/gemini.key:ro" \
      "${IMAGE}" --help 2>&1) || exit_status=$?
  rm -rf "${tmpdir}"
  if (( exit_status != 0 )); then
    fail "expected --help to exit 0; got ${exit_status}. output: ${output}"
  fi
  grep -Eiq "usage|options" <<<"${output}" \
    || fail "expected help output to mention 'usage' or 'options'; got: ${output}"
  echo "  OK"
}

test_assets_load_without_network() {
  echo "Test: babeldoc assets are baked into the image and load offline"
  local output
  local exit_status=0
  output=$(docker run --rm \
      --network none \
      --read-only --tmpfs /tmp \
      --entrypoint /bin/sh \
      "${IMAGE}" -c '/app/link-assets.sh && python -I -c "import babeldoc.assets.assets as assets; assets.warmup()"' \
      2>&1) || exit_status=$?
  if (( exit_status != 0 )); then
    fail "expected offline warmup to exit 0; got ${exit_status}. output: ${output}"
  fi
  echo "  OK"
}

# Runs the image with a dummy key and the given args, and asserts that the
# entrypoint refuses them before pdf2zh starts.
assert_args_rejected() {
  local tmpdir
  tmpdir=$(mktemp -d)
  printf 'dummy-key-for-smoke-test' >"${tmpdir}/gemini.key"
  chmod 644 "${tmpdir}/gemini.key"
  local output
  local exit_status=0
  output=$(docker run --rm \
      --network none \
      -v "${tmpdir}/gemini.key:/secrets/gemini.key:ro" \
      "${IMAGE}" "$@" 2>&1) || exit_status=$?
  rm -rf "${tmpdir}"
  if (( exit_status == 0 )); then
    fail "expected args '$*' to be rejected; got exit 0. output: ${output}"
  fi
  grep -q "not allowed" <<<"${output}" \
    || fail "expected 'not allowed' for args '$*'; got: ${output}"
}

test_gui_flag_rejected() {
  echo "Test: entrypoint rejects --gui"
  assert_args_rejected --gui
  echo "  OK"
}

test_debug_flag_rejected() {
  echo "Test: entrypoint rejects --debug because it logs the API key"
  assert_args_rejected /input/paper.pdf --debug
  echo "  OK"
}

test_other_engine_rejected() {
  echo "Test: entrypoint rejects translation engines other than Gemini"
  assert_args_rejected /input/paper.pdf --siliconflowfree
  echo "  OK"
}

test_abbreviated_engine_rejected() {
  echo "Test: entrypoint rejects an abbreviated engine flag argparse would expand"
  assert_args_rejected /input/paper.pdf --siliconflowf
  echo "  OK"
}

test_term_engine_rejected() {
  echo "Test: entrypoint rejects a separate glossary-extraction engine"
  assert_args_rejected /input/paper.pdf --term-siliconflowfree
  echo "  OK"
}

test_rpc_doclayout_rejected() {
  echo "Test: entrypoint rejects sending page images to a layout RPC host"
  assert_args_rejected /input/paper.pdf --rpc-doclayout=http://example.com
  echo "  OK"
}

test_api_key_flag_rejected() {
  echo "Test: entrypoint rejects API keys passed on the command line"
  assert_args_rejected /input/paper.pdf --gemini-api-key=leaked
  echo "  OK"
}

main() {
  test_missing_key_fails
  test_empty_key_fails
  test_help_with_dummy_key
  test_assets_load_without_network
  test_gui_flag_rejected
  test_debug_flag_rejected
  test_other_engine_rejected
  test_abbreviated_engine_rejected
  test_term_engine_rejected
  test_rpc_doclayout_rejected
  test_api_key_flag_rejected
  echo "All pdf2zh smoke tests passed."
}

main "$@"
