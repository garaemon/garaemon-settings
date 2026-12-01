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

test_ollama_mode_needs_no_key() {
  echo "Test: Ollama mode starts without a Gemini key"
  local output
  local exit_status=0
  output=$(docker run --rm --network none --read-only --tmpfs /tmp \
      -e TRANSLATION_ENGINE=ollama \
      "${IMAGE}" --help 2>&1) || exit_status=$?
  if (( exit_status != 0 )); then
    fail "expected --help in Ollama mode to exit 0; got ${exit_status}. output: ${output}"
  fi
  echo "  OK"
}

test_ollama_mode_rejects_gemini() {
  echo "Test: Ollama mode rejects switching back to Gemini"
  local output
  local exit_status=0
  output=$(docker run --rm --network none \
      -e TRANSLATION_ENGINE=ollama \
      "${IMAGE}" /input/paper.pdf --gemini 2>&1) || exit_status=$?
  if (( exit_status == 0 )); then
    fail "expected --gemini to be rejected in Ollama mode; got exit 0"
  fi
  grep -q "not allowed" <<<"${output}" \
    || fail "expected 'not allowed'; got: ${output}"
  echo "  OK"
}

test_unknown_engine_rejected() {
  echo "Test: entrypoint rejects an unknown TRANSLATION_ENGINE"
  local output
  local exit_status=0
  output=$(docker run --rm --network none \
      -e TRANSLATION_ENGINE=siliconflowfree \
      "${IMAGE}" --help 2>&1) || exit_status=$?
  if (( exit_status == 0 )); then
    fail "expected an unknown engine to be rejected; got exit 0"
  fi
  grep -q "TRANSLATION_ENGINE" <<<"${output}" \
    || fail "expected stderr to mention TRANSLATION_ENGINE; got: ${output}"
  echo "  OK"
}

readonly PROXY_TEST_SUFFIX="smoke-$$"
readonly PROXY_TEST_NETWORK="pdf2zh-${PROXY_TEST_SUFFIX}"
readonly PROXY_TEST_PROXY="pdf2zh-proxy-${PROXY_TEST_SUFFIX}"
readonly PROXY_TEST_UPSTREAM="pdf2zh-upstream-${PROXY_TEST_SUFFIX}"

# Sends one request line through the egress proxy from a client on the
# internal network and prints the proxy's status line. With a second
# argument, also sends that HTTP request through the tunnel and prints the
# upstream's status line.
send_via_proxy() {
  local request_line="$1"
  local tunneled_request="${2:-}"
  docker run --rm --network "${PROXY_TEST_NETWORK}" --entrypoint python \
      "${IMAGE}" -I -c '
import socket, sys
sock = socket.create_connection((sys.argv[1], 3128), timeout=10)
sock.sendall(sys.argv[2].encode() + b"\r\n\r\n")
print(sock.recv(4096).decode().splitlines()[0])
if sys.argv[3]:
    sock.sendall(sys.argv[3].encode() + b"\r\n\r\n")
    print(sock.recv(4096).decode().splitlines()[0])
' "${PROXY_TEST_PROXY}" "${request_line}" "${tunneled_request}"
}

start_proxy_fixture() {
  docker network create --internal "${PROXY_TEST_NETWORK}" >/dev/null
  docker run -d --rm --name "${PROXY_TEST_UPSTREAM}" \
      --network "${PROXY_TEST_NETWORK}" --entrypoint python \
      "${IMAGE}" -I -m http.server 8000 --directory /app >/dev/null
  docker run -d --rm --name "${PROXY_TEST_PROXY}" \
      --network "${PROXY_TEST_NETWORK}" --read-only \
      --entrypoint python "${IMAGE}" \
      -I /app/egress_proxy.py --allow "${PROXY_TEST_UPSTREAM}:8000" \
      --forward "9000=${PROXY_TEST_UPSTREAM}:8000" >/dev/null
  local attempt
  for attempt in $(seq 1 50); do
    if docker logs "${PROXY_TEST_PROXY}" 2>&1 | grep -q "listening"; then
      return 0
    fi
    sleep 0.2
  done
  fail "egress proxy did not start (attempts: ${attempt})"
}

stop_proxy_fixture() {
  docker rm -f "${PROXY_TEST_PROXY}" "${PROXY_TEST_UPSTREAM}" \
      >/dev/null 2>&1 || true
  docker network rm "${PROXY_TEST_NETWORK}" >/dev/null 2>&1 || true
}

test_proxy_tunnels_allowed_target() {
  echo "Test: egress proxy tunnels CONNECT to an allowed target"
  local output
  output=$(send_via_proxy "CONNECT ${PROXY_TEST_UPSTREAM}:8000 HTTP/1.1" \
      "GET / HTTP/1.0") || fail "client failed: ${output}"
  grep -q "^HTTP/1.1 200" <<<"${output}" \
    || fail "expected the proxy to answer 200; got: ${output}"
  grep -q "^HTTP/1.0 200" <<<"${output}" \
    || fail "expected the upstream to answer 200 through the tunnel; got: ${output}"
  echo "  OK"
}

test_proxy_rejects_unlisted_target() {
  echo "Test: egress proxy rejects CONNECT to a target not on the allowlist"
  local output
  output=$(send_via_proxy "CONNECT api1.pdf2zh-next.com:443 HTTP/1.1") \
    || fail "client failed: ${output}"
  grep -q "^HTTP/1.1 403" <<<"${output}" \
    || fail "expected 403; got: ${output}"
  echo "  OK"
}

test_proxy_rejects_plain_http() {
  echo "Test: egress proxy rejects plain HTTP requests"
  local output
  output=$(send_via_proxy "GET http://${PROXY_TEST_UPSTREAM}:8000/ HTTP/1.1") \
    || fail "client failed: ${output}"
  grep -q "^HTTP/1.1 405" <<<"${output}" \
    || fail "expected 405; got: ${output}"
  echo "  OK"
}

test_proxy_forwards_fixed_port() {
  echo "Test: egress proxy forwards a fixed port to its configured target"
  local output
  output=$(docker run --rm --network "${PROXY_TEST_NETWORK}" --entrypoint python \
      "${IMAGE}" -I -c '
import socket, sys
sock = socket.create_connection((sys.argv[1], 9000), timeout=10)
sock.sendall(b"GET / HTTP/1.0\r\n\r\n")
print(sock.recv(4096).decode().splitlines()[0])
' "${PROXY_TEST_PROXY}") || fail "client failed: ${output}"
  grep -q "^HTTP/1.0 200" <<<"${output}" \
    || fail "expected the upstream to answer 200 through the forward; got: ${output}"
  echo "  OK"
}

run_proxy_tests() {
  trap stop_proxy_fixture EXIT
  start_proxy_fixture
  test_proxy_tunnels_allowed_target
  test_proxy_rejects_unlisted_target
  test_proxy_rejects_plain_http
  test_proxy_forwards_fixed_port
  stop_proxy_fixture
  trap - EXIT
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
  test_ollama_mode_needs_no_key
  test_ollama_mode_rejects_gemini
  test_unknown_engine_rejected
  run_proxy_tests
  echo "All pdf2zh smoke tests passed."
}

main "$@"
