#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

python_version=3.15.1
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
distributions=(full subject-project agent-room subject-abilities)

digest() { sha256sum -- "$1" | cut -d ' ' -f 1; }

verify_commit() {
  [[ $2 =~ ^[0-9a-f]{40}$ ]]
  [[ $(git -C "$1" rev-parse HEAD) == "$2" ]]
}

prepare() (
  local repo=$1 commit=$2 output=$3
  verify_commit "$repo" "$commit"
  mkdir -- "$output"
  cd -- "$repo"
  uv export --locked --python "$python_version" --no-dev --no-emit-project \
    --format requirements.txt --output-file "$output/requirements.txt"
  uv build --python "$python_version" --wheel --out-dir "$output" .
  local wheels=("$output"/ghrah_toolchain-*.whl)
  [[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]]
  jq -n --arg commit "$commit" --arg lock "$(digest uv.lock)" \
    --arg wheel "$(basename -- "${wheels[0]}")" --arg sha256 "$(digest "${wheels[0]}")" \
    --arg requirements "$(digest "$output/requirements.txt")" \
    --arg uv "$(uv --version)" --arg python "$python_version" \
    '{commit:$commit, lock_sha256:$lock, wheel:$wheel, wheel_sha256:$sha256,
      requirements_sha256:$requirements, uv:$uv, python:$python}' > "$output/toolchain.json"
)

install_tool() {
  local input=$1 commit=$2 env_dir=$3 wheel
  jq -e --arg commit "$commit" --arg python "$python_version" \
    '.commit == $commit and .python == $python and
     (.wheel | test("^ghrah_toolchain-[A-Za-z0-9_.-]+\\.whl$"))' "$input/toolchain.json" >/dev/null
  wheel=$(jq -r .wheel "$input/toolchain.json")
  [[ $(digest "$input/$wheel") == "$(jq -r .wheel_sha256 "$input/toolchain.json")" ]]
  [[ $(digest "$input/requirements.txt") == "$(jq -r .requirements_sha256 "$input/toolchain.json")" ]]
  uv venv --python "$python_version" "$env_dir" >&2
  uv pip sync --python "$env_dir/bin/python" --require-hashes "$input/requirements.txt" >&2
  uv pip install --python "$env_dir/bin/python" --no-deps "$input/$wheel" >&2
  uv pip check --python "$env_dir/bin/python" >&2
  "$env_dir/bin/ghrah" --help >/dev/null
}

build() {
  local repo=$1 product=$2 tool=$3 tool_commit=$4 scratch=$5 output=$6
  local id manifest release archive wheel_sha
  verify_commit "$repo" "$product"
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  wheel_sha=$(jq -r .wheel_sha256 "$tool/toolchain.json")
  mkdir -- "$output"
  for id in "${distributions[@]}"; do
    manifest="examples/$id-v2/distribution.toml"
    if [[ $id == full ]]; then manifest=examples/full-v0.3.0/distribution.toml; fi
    release="$scratch/$id"
    "$scratch/tool-env/bin/ghrah" check --distribution-manifest "$repo/$manifest" --json
    "$scratch/tool-env/bin/ghrah" build --repo "$repo" --ref "commit:$product" \
      --distribution-manifest "$manifest" --cache-dir "$scratch/component-cache" --out "$release"
    jq -e --arg product "$product" --arg distro "$id" --arg python "$python_version" \
      '.source_commit == $product and .schema == 2 and .id == $distro and .system.python == $python' \
      "$release/runtime-plan.json" >/dev/null
    jq -e --arg product "$product" '.source_commit == $product' "$release/build-receipt.json" >/dev/null
    [[ -d $release/components && -f $release/runtime-requirements.txt ]]
    mkdir -- "$output/$id"
    archive="$id-linux-x86_64.tar.gz"
    tar -C "$release" -czf "$output/$id/$archive" .
    jq -n --arg id "$id" --arg product "$product" --arg tool "$tool_commit" \
      --arg wheel "$wheel_sha" --arg archive "$archive" --arg sha "$(digest "$output/$id/$archive")" \
      --arg plan "$(digest "$release/runtime-plan.json")" --arg receipt "$(digest "$release/build-receipt.json")" \
      --arg pnpm "$(pnpm --version)" --arg node "$(node --version)" \
      '{id:$id, product_commit:$product, toolchain_commit:$tool, wheel_sha256:$wheel,
        archive:$archive, archive_sha256:$sha, runtime_plan_sha256:$plan, build_receipt_sha256:$receipt,
        platform:"linux-x86_64", node:$node, pnpm:$pnpm}' > "$output/$id/candidate.json"
  done
}

accept() {
  local id=$1 product=$2 tool=$3 tool_commit=$4 input=$5 scratch=$6 output=$7
  local receipt="$input/candidate.json" archive="$id-linux-x86_64.tar.gz" release="$scratch/release"
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  jq -e --arg id "$id" --arg product "$product" --arg tool "$tool_commit" --arg archive "$archive" \
    --arg wheel "$(jq -r .wheel_sha256 "$tool/toolchain.json")" \
    '.id == $id and .product_commit == $product and .toolchain_commit == $tool and
     .wheel_sha256 == $wheel and .archive == $archive' "$receipt" >/dev/null
  [[ $(digest "$input/$archive") == "$(jq -r .archive_sha256 "$receipt")" ]]
  mkdir -- "$release"
  tar -C "$release" -xzf "$input/$archive"
  [[ $(digest "$release/runtime-plan.json") == "$(jq -r .runtime_plan_sha256 "$receipt")" ]]
  [[ $(digest "$release/build-receipt.json") == "$(jq -r .build_receipt_sha256 "$receipt")" ]]
  uv run --no-project --python "$python_version" python "$script_dir/release_smoke.py" \
    "$id" "$scratch/tool-env/bin/ghrah" "$release" "$output" "${GHRAH_RELEASE_TMP_PARENT:-/tmp}"
  jq -e '.exit_code == 0 and .temp_removed' "$output/cleanup.json" >/dev/null
  jq --slurpfile ready "$output/ready.json" --slurpfile stopped "$output/final-status.json" \
    '. + {generation:$ready[0].generation, ready_services:$ready[0].init.service_count,
          final_state:$stopped[0].state}' "$receipt" > "$output/accepted.json"
}

summary() {
  local published=$1 accepted=$2 output=$3 id candidate record archive
  local records=()
  for id in "${distributions[@]}"; do
    candidate="$published/release-$id/candidate.json"
    archive="$published/release-$id/$id-linux-x86_64.tar.gz"
    record="$accepted/evidence-$id/accepted.json"
    [[ $(digest "$archive") == "$(jq -r .archive_sha256 "$candidate")" ]]
    jq -e --slurpfile received "$candidate" \
      'del(.generation, .ready_services, .final_state) == $received[0]' "$record" >/dev/null
    records+=("$record")
  done
  jq -e -s --slurpfile tool "$published/release-toolchain/toolchain.json" \
    'if all(.[]; .final_state == "stopped" and .wheel_sha256 == $tool[0].wheel_sha256
              and .toolchain_commit == $tool[0].commit) and
        (map(.product_commit) | unique | length) == 1 and
        (map(.id) | sort) == ["agent-room","full","subject-abilities","subject-project"]
     then {toolchain:$tool[0], distributions:.} else error("发布验收回执不一致") end' \
    "${records[@]}" > "$output"
}

unpack_full() {
  local input=$1 output=$2
  [[ $(digest "$input/full-linux-x86_64.tar.gz") == "$(jq -r .archive_sha256 "$input/candidate.json")" ]]
  mkdir -- "$output"
  tar -C "$output" -xzf "$input/full-linux-x86_64.tar.gz"
  [[ $(digest "$output/runtime-plan.json") == "$(jq -r .runtime_plan_sha256 "$input/candidate.json")" ]]
  [[ $(digest "$output/build-receipt.json") == "$(jq -r .build_receipt_sha256 "$input/candidate.json")" ]]
}

upgrade() {
  local a=$1 b=$2 tool=$3 tool_commit=$4 product_commit=$5 scratch=$6 output=$7
  local wheel
  install_tool "$tool" "$tool_commit" "$scratch/tool-env"
  wheel=$(jq -r .wheel_sha256 "$tool/toolchain.json")
  jq -e --arg wheel "$wheel" --arg tool "$tool_commit" --arg product "$product_commit" \
    '.id == "full" and .wheel_sha256 == $wheel and .toolchain_commit == $tool and .product_commit == $product' \
    "$b/full/candidate.json" >/dev/null
  jq -e --slurpfile candidate "$a/full/candidate.json" \
    '(.distributions[] | select(.id == "full" and .final_state == "stopped")
      | del(.generation, .ready_services, .final_state)) == $candidate[0]' "$a/release-summary.json" >/dev/null
  unpack_full "$a/full" "$scratch/a"
  unpack_full "$b/full" "$scratch/b"
  mkdir -p -- "$output"
  jq -n --slurpfile a "$a/full/candidate.json" --slurpfile b "$b/full/candidate.json" \
    --arg wheel "$wheel" '{baseline:$a[0], candidate:$b[0], validating_wheel_sha256:$wheel}' \
    > "$output/inputs.json"
  export UV_PYTHON_INSTALL_DIR="$(uv python dir)"
  uv run --no-project --python "$python_version" python "$script_dir/verify_release_upgrade.py" \
    --ghrah "$scratch/tool-env/bin/ghrah" --a "$scratch/a" --b "$scratch/b" \
    --evidence "$output" --temp-parent "${GHRAH_RELEASE_TMP_PARENT:-/tmp}"
}

case ${1:-} in
  prepare|build|accept|summary|upgrade) command_name=$1; shift; "$command_name" "$@" ;;
  *) printf '%s\n' '用法: distribution_release.sh prepare|build|accept|summary|upgrade …' >&2; exit 2 ;;
esac
