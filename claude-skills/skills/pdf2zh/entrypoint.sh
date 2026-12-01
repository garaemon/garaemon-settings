#!/bin/bash
# Container entrypoint. Selects the translation engine from
# TRANSLATION_ENGINE (gemini by default, or ollama), loads the Gemini API key
# from a read-only mount when Gemini is used, rejects pdf2zh flags that would
# leak the key or send the PDF anywhere else, links the baked assets, then
# execs pdf2zh with that engine forced.

set -euo pipefail

readonly KEY_FILE="/secrets/gemini.key"
readonly ENGINE="${TRANSLATION_ENGINE:-gemini}"

# Flags refused because of what they do:
# - gui and share start an unauthenticated web UI, share via a public tunnel.
# - debug logs the full settings, API key included.
# - config-file can select another translation engine.
# - gemini-api-key would expose the key in the process list.
# - rpc-doclayout sends page images to an arbitrary host.
# - warmup and the offline-asset flags download or write assets.
# - Every other engine, SiliconFlowFree in particular, sends the PDF text
#   to a third party. SiliconFlowFree is also pdf2zh's default engine.
#   select_engine adds whichever of gemini and ollama is not in use.
readonly COMMON_DENIED_FLAGS=(
  gui share auth-file debug config-file gemini-api-key rpc-doclayout
  warmup generate-offline-assets restore-offline-assets
  openai bing google deepl deepseek xinference azureopenai
  modelscope zhipu siliconflow siliconflowfree tencentmechinetranslation
  azure anythingllm dify grok groq qwenmt openaicompatible aliyundashscope
  claudecode clitranslator
)
# The term-* flags pick a separate glossary-extraction engine. Leaving them
# unset makes that step reuse the selected engine.
readonly DENIED_FLAG_PREFIX="term-"

die() {
  echo "entrypoint: $*" >&2
  exit 2
}

load_api_key() {
  if [[ ! -f "${KEY_FILE}" ]]; then
    die "${KEY_FILE} not mounted"
  fi
  local api_key
  api_key="$(cat "${KEY_FILE}")"
  if [[ -z "${api_key}" ]]; then
    die "${KEY_FILE} is empty"
  fi
  export PDF2ZH_GEMINI_API_KEY="${api_key}"
}

# Sets ENGINE_FLAG and DENIED_FLAGS for the selected engine.
select_engine() {
  case "${ENGINE}" in
    gemini)
      ENGINE_FLAG="--gemini"
      DENIED_FLAGS=("${COMMON_DENIED_FLAGS[@]}" ollama)
      load_api_key
      ;;
    ollama)
      ENGINE_FLAG="--ollama"
      DENIED_FLAGS=("${COMMON_DENIED_FLAGS[@]}" gemini)
      ;;
    *)
      die "TRANSLATION_ENGINE must be gemini or ollama, not '${ENGINE}'"
      ;;
  esac
}

# argparse accepts any unambiguous prefix of a long flag, so "--gu" means
# "--gui". Refuse a flag whenever its name is a prefix of a denied flag.
ensure_args_allowed() {
  local arg
  local flag_name
  local denied_flag
  for arg in "$@"; do
    [[ "${arg}" == --?* ]] || continue
    flag_name="${arg#--}"
    flag_name="${flag_name%%=*}"
    if [[ "${flag_name}" == "${DENIED_FLAG_PREFIX}"* \
        || "${DENIED_FLAG_PREFIX}" == "${flag_name}"* ]]; then
      die "flag '--${flag_name}' is not allowed (matches --${DENIED_FLAG_PREFIX}*)"
    fi
    for denied_flag in "${DENIED_FLAGS[@]}"; do
      if [[ "${denied_flag}" == "${flag_name}"* ]]; then
        die "flag '--${flag_name}' is not allowed (matches --${denied_flag})"
      fi
    done
  done
}

main() {
  select_engine
  ensure_args_allowed "$@"
  /app/link-assets.sh
  exec pdf2zh "${ENGINE_FLAG}" "$@"
}

main "$@"
