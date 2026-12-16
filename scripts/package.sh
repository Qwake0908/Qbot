#!/usr/bin/env bash
# Build the plugin from an annotated tag, including that tag's file list.
set -euo pipefail
export LC_ALL=C
cd "$(dirname "$0")/.."

fail() { printf '%s\n' "$1" >&2; exit 1; }
tag=${1:-}
[[ $# == 1 && $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail '请运行 bash scripts/package.sh vX.Y.Z'

ref="refs/tags/$tag"
[[ $(git cat-file -t "$ref") == tag ]] || fail "需要附注标签 $tag"
commit=$(git rev-parse --verify "$ref^{commit}")
version=$(git show "$commit:metadata.yaml" | sed -nE 's/^version: *"([0-9.]+)" *$/\1/p')
[[ v$version == "$tag" ]] || fail '标签与 metadata.yaml 中的版本不一致'

[[ $(git ls-tree "$commit" -- scripts/plugin-files.txt) == "100644 blob "* ]] ||
    fail '打包清单缺失或类型错误'
# Bash 会丢弃 NUL，先将它替换成文件名中禁止的字符。
manifest=$(git cat-file blob "$commit:scripts/plugin-files.txt" | tr '\0' '?')
mapfile -t files <<< "$manifest"

root_file='^(LICENSE|metadata\.yaml|_conf_schema\.json|main\.py)$'
module='[a-z][a-z0-9]*(_[a-z0-9]+)*'
python_file="^qbot/($module/)?($module|__init__)\.py$"
# Rebuild the flat layout of published releases through v0.13.0 for rollbacks.
if [[ $tag =~ ^v0\.([0-9]|1[0-2])\.[0-9]+$ || $tag == v0.13.0 ]]; then
    python_file='^[a-zA-Z_][a-zA-Z0-9_]*\.py$'
fi
identifier='[a-z][a-z0-9_-]{0,63}'
segment='[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}'
role_file="^roles/$identifier/(role\.toml|prompts/$identifier\.md|resources/($segment/)*$segment\.(txt|md))$"

declare -A seen=()
for file in "${files[@]}"; do
    [[ $file =~ $root_file || $file =~ $python_file || $file =~ $role_file ||
        $file == qbot/qq/card.css || $file == qbot/qq/layout.js ]] ||
        fail "不支持的插件文件名 $file"
    [[ ! ${seen[$file]+yes} ]] || fail "打包清单重复列出 $file"
    seen[$file]=1
    # A directory path would include all of its children in git archive.
    [[ $(git --literal-pathspecs ls-tree "$commit" -- "$file") == "100644 blob "*$'\t'"$file" ]] ||
        fail "清单文件缺失或类型错误 $file"
done
for required in main.py metadata.yaml LICENSE; do
    [[ ${seen[$required]+yes} ]] || fail "打包清单缺少 $required"
done

out="dist/$tag/astrbot_plugin_qbot.zip"
mkdir -p "dist/$tag"
tmp=$(mktemp "dist/$tag/.package.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
TZ=UTC git --literal-pathspecs archive --format=zip "$commit" -- "${files[@]}" > "$tmp"
mv -fT -- "$tmp" "$out"
printf '%s  %s\n' "$tag" "$commit"
sha256sum "$out"
