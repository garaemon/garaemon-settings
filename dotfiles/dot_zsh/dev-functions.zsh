# -*- mode: shell-script -*-
# -*- coding: utf-8 -*-
# Development tools functions

# ROS catkin functions
function catkin-compile-commands-json() {
  local catkin_ws=$(echo $CMAKE_PREFIX_PATH | cut -d: -f1)/..
  # Verify catkin cmake args contains -DCMAKE_EXPORT_COMPILE_COMMANDS=ON.
  # If the arguments does not include the option, add to cmake args.
  (cd "${catkin_ws}" && catkin config | grep -- -DCMAKE_EXPORT_COMPILE_COMMANDS=ON >/dev/null)
  local catkin_config_contains_compile_commands=$?
  if [ $catkin_config_contains_compile_commands -ne 0 ]; then
    echo catkin config does not include -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
    (
      cd "${catkin_ws}" &&
        catkin config -a --cmake-args -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
    )
  fi
  # Run catkin build in order to run cmake and generate compile_commands.json
  (cd "${catkin_ws}" && catkin build)
  # Find compile_commands.json in build directory and create symlink to the top of the package
  # directories.
  local package_directories=$(find "${catkin_ws}/src" -name package.xml | xargs -n 1 dirname)
  for package_dir in $package_directories; do
    local package=$(echo $package_dir | xargs -n 1 basename)
    (
      cd "${catkin_ws}" || return
      if [ -e ${catkin_ws}/build/$package/compile_commands.json ]; then
        ln -sf ${catkin_ws}/build/$package/compile_commands.json \
           $(rospack find $package)/compile_commands.json
      fi
    )
  done
}

# Wrapper of catkin_test_results
function catkin-test-results() {
  local target_dir=$(realpath ${1:-.})
  if [ ${target_dir} = "/" ]; then
    :
  elif [ -e ${target_dir}/package.xml ]; then
    local pkg_name=$(basename $(readlink -f ${target_dir}))
    local catkin_ws=$(echo ${CMAKE_PREFIX_PATH} | cut -d: -f1)/..
    catkin_test_results --verbose ${catkin_ws}/build/${pkg_name}
  else
    catkin-test-results ${target_dir}/..
  fi
}

function roscode() {
  (roscd $1 && code .)
}

compctl -K "_roscomplete" "roscode"

# PDF translation utilities using pdf2zh
# pdf2zh is a command to translate a pdf into another language.
# Runs the pdf2zh Claude skill's Docker wrapper, so a manual translation gets
# the same container isolation and Gemini-only egress as the skill. The key
# comes from 1Password and lives in a mode-600 temp file only for the run.
pdf2ja-gemini(){
  local run_script="${HOME}/.claude/skills/pdf2zh/run.sh"
  if [[ ! -x "${run_script}" ]]; then
    echo "Error: ${run_script} not found. Install the claude-skills symlink first."
    return 1
  fi

  local vault="Private"
  if op vault get "Employee" &>/dev/null; then
    vault="Employee"
  fi

  local key_file
  key_file="$(mktemp "${XDG_RUNTIME_DIR:-/tmp}/pdf2zh-gemini.XXXXXX")" || return 1
  local exit_status=0
  op read "op://${vault}/generativelanguage.googleapis.com/apikey" > "${key_file}" \
    && GEMINI_KEY_FILE="${key_file}" "${run_script}" "$1" \
         --output "${PWD}" --model gemini-3-flash-preview \
    || exit_status=$?
  rm -f "${key_file}"
  return "${exit_status}"
}

# Translates with the host's Ollama through the same skill wrapper. On Linux,
# Ollama must listen on the docker0 address (OLLAMA_HOST=172.17.0.1:11434) so
# the container can reach it; run.sh reports when it cannot.
pdf2ja-gemma3(){
  local run_script="${HOME}/.claude/skills/pdf2zh/run.sh"
  if [[ ! -x "${run_script}" ]]; then
    echo "Error: ${run_script} not found. Install the claude-skills symlink first."
    return 1
  fi

  "${run_script}" "$1" --engine ollama --model "gemma3:4b" --output "${PWD}"
}

function llm-gemini() {
  local vault="Private"
  if op vault get "Employee" &>/dev/null; then
    vault="Employee"
  fi

  echo $@ | GEMINI_API_KEY="$(op read "op://${vault}/generativelanguage.googleapis.com/apikey")" \
                llm -m "gemini-3-flash-preview" -s "Answer in Japanese briefly"
}

function llm-local() {
  echo $@ | llm -m "gemma3:4b" -s "Answer in Japanese briefly"
}

# A function to convert a movie file to a mp3 file.
# We use 48kbps for the bit rate.
function ffmpeg-mp3-convert() {
  local target_file="$1"
  local output_file="${target_file%.*}.mp3"
  ffmpeg -i "${target_file}" -b:a 48k "${output_file}"
}

function gemini-docker() {
  local docker_args=(
    -it --rm
    -v "${PWD}:${PWD}"
    -w "${PWD}"
    -u "$(id -u):$(id -g)"
    -v "/etc/passwd:/etc/passwd:ro"
    -v "/etc/group:/etc/group:ro"
    -e "GEMINI_API_KEY=${GEMINI_API_KEY}"
    -e "HOME=/home/gemini"
  )

  # Mount gcloud config
  if [ -d "$HOME/.config/gcloud" ]; then
    docker_args+=(-v "$HOME/.config/gcloud:/home/gemini/.config/gcloud")
  fi

  # Mount gemini config
  if [ -d "$HOME/.config/gemini" ]; then
    docker_args+=(-v "$HOME/.config/gemini:/home/gemini/.config/gemini")
  fi

  # Mount .gemini directory
  if [ -d "$HOME/.gemini" ]; then
    docker_args+=(-v "$HOME/.gemini:/home/gemini/.gemini")
  fi

  # Mount Application Default Credentials
  if [ -d "$HOME/.config/google-cloud-sdk" ]; then
    docker_args+=(-v "$HOME/.config/google-cloud-sdk:/home/gemini/.config/google-cloud-sdk")
  fi

  docker run "${docker_args[@]}" \
    "us-docker.pkg.dev/gemini-code-dev/gemini-cli/sandbox:$(gemini --version)" \
    gemini "$@"
}
