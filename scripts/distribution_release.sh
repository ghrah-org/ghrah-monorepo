#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python_request=$(<"$script_dir/../.python-version")
# 默认分支的旧调度工作流仍使用 release-full 作为内部制品名。
artifact_suffix=${GHRAH_RELEASE_ARTIFACT_SUFFIX:-full}

digest() { sha256sum -- "$1" | cut -d ' ' -f 1; }

verify_commit() {
  [[ $2 =~ ^[0-9a-f]{40}$ ]]
  [[ $(git -C "$1" rev-parse HEAD) == "$2" ]]
}

verify_python_version() {
  local version=$1
  if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
    [[ $version != "$python_request" && ${version%.*} != "$python_request" ]]; then
    printf 'Python 版本 %s 不满足源码请求 %s\n' "$version" "$python_request" >&2
    return 1
  fi
}

prepare() (
  local repo=$1 commit=$2 output=$3 python python_version
  local mei=null export_options=()
  export SOURCE_DATE_EPOCH=315532800
  verify_commit "$repo" "$commit"
  python=$(uv python find --system "${UV_PYTHON:-$python_request}")
  python_version=$("$python" -c 'import platform; print(platform.python_version())')
  verify_python_version "$python_version"
  mkdir -- "$output"
  cd -- "$repo"
  if grep -q '^name = "mei"$' uv.lock; then
    : "${MEI_COMMIT:?当前工具链需要提供 mei 仓库和完整提交号}"
    : "${MEI_REPO:?需要指定 mei 仓库的绝对路径}"
    verify_commit "$MEI_REPO" "$MEI_COMMIT"
    uv build --no-sources --python "$python" --wheel --out-dir "$output" \
      --build-constraints "$MEI_REPO/uv-build-constraints.txt" "$MEI_REPO"
    local mei_wheels=("$output"/mei-*.whl)
    [[ ${#mei_wheels[@]} == 1 && -f ${mei_wheels[0]} ]]
    "$python" - "${mei_wheels[0]}" <<'PY'
import hashlib
import sys
import tomllib
from pathlib import Path

wheel = Path(sys.argv[1])
packages = tomllib.loads(Path("uv.lock").read_text())["package"]
entry, = (record for record in packages if record["name"] == "mei")
digest = "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()
if not any(w["filename"] == wheel.name and w["hash"] == digest for w in entry.get("wheels", ())):
    raise SystemExit("mei wheel 与工具链锁定版本或摘要不一致")
PY
    mkdir -p wheelhouse
    cp -- "${mei_wheels[0]}" wheelhouse/
    mei=$(jq -n --arg commit "$MEI_COMMIT" --arg wheel "$(basename -- "${mei_wheels[0]}")" \
      --arg digest "$(digest "${mei_wheels[0]}")" \
      '{commit:$commit, wheel:$wheel, wheel_sha256:$digest}')
    export_options+=(--no-emit-package mei)
  fi
  uv export --locked --python "$python" --no-dev --no-emit-project "${export_options[@]}" \
    --format requirements.txt --output-file "$output/requirements.txt"
  uv build --no-sources --build-constraints uv-build-constraints.txt --python "$python" --wheel --out-dir "$output" .
  local wheels=("$output"/ghrah_toolchain-*.whl)
  [[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]]
  jq -n --arg commit "$commit" --arg lock "$(digest uv.lock)" --argjson mei "$mei" \
    --arg wheel "$(basename -- "${wheels[0]}")" --arg sha256 "$(digest "${wheels[0]}")" \
    --arg requirements "$(digest "$output/requirements.txt")" \
    --arg uv "$(uv --version)" --arg python "$python_version" \
    '{commit:$commit, lock_sha256:$lock, wheel:$wheel, wheel_sha256:$sha256, mei:$mei,
      requirements_sha256:$requirements, uv:$uv, python:$python}' > "$output/toolchain.json"
)

install_tool() {
  local input=$1 commit=$2 env_dir=$3 wheel python_version
  jq -e --arg commit "$commit" \
    '.commit == $commit and
     (.wheel | test("^ghrah_toolchain-[A-Za-z0-9_.-]+\\.whl$"))' "$input/toolchain.json" >/dev/null
  python_version=$(jq -er '.python | strings' "$input/toolchain.json")
  verify_python_version "$python_version"
  wheel=$(jq -r .wheel "$input/toolchain.json")
  [[ $(digest "$input/$wheel") == "$(jq -r .wheel_sha256 "$input/toolchain.json")" ]]
  [[ $(digest "$input/requirements.txt") == "$(jq -r .requirements_sha256 "$input/toolchain.json")" ]]
  local wheels=("$input/$wheel") mei_wheel
  if jq -e '.mei != null' "$input/toolchain.json" >/dev/null; then
    mei_wheel=$(jq -er --arg commit "${MEI_COMMIT:-}" \
      '.mei | select(.commit == $commit) | .wheel | select(test("^mei-[A-Za-z0-9_.-]+\\.whl$"))' \
      "$input/toolchain.json")
    [[ $(digest "$input/$mei_wheel") == "$(jq -r .mei.wheel_sha256 "$input/toolchain.json")" ]]
    wheels+=("$input/$mei_wheel")
  fi
  uv venv --python "$python_version" "$env_dir" >&2
  [[ $("$env_dir/bin/python" -c 'import platform; print(platform.python_version())') == "$python_version" ]]
  uv pip sync --python "$env_dir/bin/python" --require-hashes "$input/requirements.txt" >&2
  uv pip install --python "$env_dir/bin/python" --no-deps "${wheels[@]}" >&2
  uv pip check --python "$env_dir/bin/python" >&2
  "$env_dir/bin/ghrah" --help >/dev/null
}

build_ghrah() {
  local repo=$1 product=$2 tool=$3 tool_commit=$4 scratch=$5 output=$6
  local manifest=examples/ghrah/distribution.toml release="$scratch/ghrah"
  local archive=ghrah-linux-x86_64.tar.gz wheel_sha
  verify_commit "$repo" "$product"
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  wheel_sha=$(jq -r .wheel_sha256 "$tool/toolchain.json")
  "$scratch/tool-env/bin/ghrah" check --distribution-manifest "$repo/$manifest" --json
  UV_PYTHON="$scratch/tool-env/bin/python" \
    "$scratch/tool-env/bin/ghrah" build --repo "$repo" --ref "commit:$product" \
    --distribution-manifest "$manifest" --cache-dir "$scratch/component-cache" --out "$release"
  jq -e --arg product "$product" --slurpfile tool "$tool/toolchain.json" \
    '.source_commit == $product and .schema == 2 and .id == "ghrah" and
     .system.python == $tool[0].python and .services.observer.settings.port == 4112 and
     (.services | (has("agent-runtime") or has("room") or has("room-composer")) | not) and
     (.components | has("ghrah-agent-room-example") | not) and
     (.templates | has("project-agent-runtime"))' \
    "$release/runtime-plan.json" >/dev/null
  jq -e --arg product "$product" '.source_commit == $product' "$release/build-receipt.json" >/dev/null
  [[ -d $release/components && -f $release/runtime-requirements.txt ]]
  mkdir -- "$output"
  tar -C "$release" -czf "$output/$archive" .
  jq -n --arg product "$product" --arg tool "$tool_commit" \
    --arg wheel "$wheel_sha" --arg archive "$archive" --arg sha "$(digest "$output/$archive")" \
    --arg plan "$(digest "$release/runtime-plan.json")" --arg receipt "$(digest "$release/build-receipt.json")" \
    --arg pnpm "$(pnpm --version)" --arg node "$(node --version)" \
    '{id:"ghrah", product_commit:$product, toolchain_commit:$tool, wheel_sha256:$wheel,
      archive:$archive, archive_sha256:$sha, runtime_plan_sha256:$plan, build_receipt_sha256:$receipt,
      platform:"linux-x86_64", node:$node, pnpm:$pnpm}' > "$output/candidate.json"
}

accept_ghrah() {
  local product=$1 tool=$2 tool_commit=$3 input=$4 scratch=$5 output=$6
  local receipt="$input/candidate.json" release="$scratch/release"
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  jq -e --arg product "$product" --arg tool "$tool_commit" \
    --arg wheel "$(jq -r .wheel_sha256 "$tool/toolchain.json")" \
    '.id == "ghrah" and .product_commit == $product and .toolchain_commit == $tool and
     .wheel_sha256 == $wheel' "$receipt" >/dev/null
  unpack_release "$input" "$release" ghrah
  "$scratch/tool-env/bin/python" "$script_dir/release_smoke.py" \
    ghrah "$scratch/tool-env/bin/ghrah" "$release" "$output" "${GHRAH_RELEASE_TMP_PARENT:-/tmp}"
  jq -e '.exit_code == 0 and .temp_removed' "$output/cleanup.json" >/dev/null
  jq --slurpfile ready "$output/ready.json" --slurpfile stopped "$output/final-status.json" \
    '. + {generation:$ready[0].generation, ready_services:$ready[0].init.service_count,
          final_state:$stopped[0].state}' "$receipt" > "$output/accepted.json"
}

summary() {
  local published=$1 accepted=$2 output=$3
  local artifact="release-$artifact_suffix"
  local candidate="$published/$artifact/candidate.json"
  local archive="$published/$artifact/ghrah-linux-x86_64.tar.gz"
  [[ $(digest "$archive") == "$(jq -r .archive_sha256 "$candidate")" ]]
  jq -e --arg artifact "$artifact" \
    --slurpfile tool "$published/release-toolchain/toolchain.json" --slurpfile received "$candidate" \
    'if .id == "ghrah" and .final_state == "stopped" and .wheel_sha256 == $tool[0].wheel_sha256
        and .toolchain_commit == $tool[0].commit
        and del(.generation, .ready_services, .final_state) == $received[0]
     then {toolchain:$tool[0], distributions:[.], release_artifact:$artifact}
     else error("发布验收回执不一致") end' \
    "$accepted/evidence-$artifact_suffix/accepted.json" > "$output"
}

baseline_artifact() {
  jq -er '(.release_artifact // "release-full")
    | select(. == "release-ghrah" or . == "release-full")' "$1"
}

unpack_release() {
  local input=$1 output=$2 id=$3
  local archive="$id-linux-x86_64.tar.gz" receipt="$input/candidate.json"
  jq -e --arg id "$id" --arg archive "$archive" \
    '.id == $id and .archive == $archive' "$receipt" >/dev/null
  [[ $(digest "$input/$archive") == "$(jq -r .archive_sha256 "$receipt")" ]]
  mkdir -- "$output"
  tar -C "$output" -xzf "$input/$archive"
  [[ $(digest "$output/runtime-plan.json") == "$(jq -r .runtime_plan_sha256 "$receipt")" ]]
  [[ $(digest "$output/build-receipt.json") == "$(jq -r .build_receipt_sha256 "$receipt")" ]]
  jq -e --arg id "$id" '.id == $id' "$output/runtime-plan.json" >/dev/null
}

upgrade() {
  local a=$1 b=$2 tool=$3 tool_commit=$4 product_commit=$5 scratch=$6 output=$7
  local baseline="$a/$artifact_suffix" candidate="$b/$artifact_suffix" wheel baseline_id
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  wheel=$(jq -r .wheel_sha256 "$tool/toolchain.json")
  jq -e --arg wheel "$wheel" --arg tool "$tool_commit" --arg product "$product_commit" \
    '.id == "ghrah" and .wheel_sha256 == $wheel and .toolchain_commit == $tool and .product_commit == $product' \
    "$candidate/candidate.json" >/dev/null
  baseline_id=$(jq -er '.id | select(. == "ghrah" or . == "full")' "$baseline/candidate.json")
  jq -e --arg id "$baseline_id" --slurpfile receipt "$baseline/candidate.json" \
    '(.distributions[] | select(.id == $id and .final_state == "stopped")
      | del(.generation, .ready_services, .final_state)) == $receipt[0]' "$a/release-summary.json" >/dev/null
  unpack_release "$baseline" "$scratch/a" "$baseline_id"
  unpack_release "$candidate" "$scratch/b" ghrah
  mkdir -p -- "$output"
  jq -n --slurpfile a "$baseline/candidate.json" --slurpfile b "$candidate/candidate.json" \
    --arg wheel "$wheel" '{baseline:$a[0], candidate:$b[0], validating_wheel_sha256:$wheel}' \
    > "$output/inputs.json"
  export UV_PYTHON_INSTALL_DIR="$(uv python dir)"
  "$scratch/tool-env/bin/python" "$script_dir/verify_release_upgrade.py" \
    --ghrah "$scratch/tool-env/bin/ghrah" --a "$scratch/a" --b "$scratch/b" \
    --evidence "$output" --temp-parent "${GHRAH_RELEASE_TMP_PARENT:-/tmp}"
}

case ${1:-} in
  build-ghrah|build-full) shift; build_ghrah "$@" ;;
  accept-ghrah|accept-full) shift; accept_ghrah "$@" ;;
  baseline-artifact) shift; baseline_artifact "$@" ;;
  prepare|summary|upgrade) command_name=$1; shift; "$command_name" "$@" ;;
  *) printf '%s\n' '用法: distribution_release.sh prepare|build-ghrah|accept-ghrah|baseline-artifact|summary|upgrade …' >&2; exit 2 ;;
esac
