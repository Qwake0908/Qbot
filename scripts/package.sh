#!/usr/bin/env bash
# Build the plugin from an annotated tag, including that tag's file list.
set -euo pipefail
cd "$(dirname "$0")/.."

fail() { printf '%s\n' "$1" >&2; exit 1; }
tag=${1:-}
[[ $# == 1 && $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail '请运行 bash scripts/package.sh vX.Y.Z'

ref="refs/tags/$tag"
[[ $(git cat-file -t "$ref") == tag ]] || fail "需要附注标签 $tag"
commit=$(git rev-parse --verify "$ref^{commit}")
version=$(git show "$commit:metadata.yaml" | sed -nE 's/^version: *"([0-9.]+)" *$/\1/p')
[[ v$version == "$tag" ]] || fail '标签与 metadata.yaml 中的版本不一致'

manifest=$(git show "$commit:scripts/plugin-files.txt")
mapfile -t files <<< "$manifest"
for required in main.py metadata.yaml LICENSE; do
    grep -Fxq "$required" <<< "$manifest" || fail "打包清单缺少 $required"
done
for file in "${files[@]}"; do
    [[ $file =~ ^(LICENSE|metadata\.yaml|_conf_schema\.json|[a-zA-Z_][a-zA-Z0-9_]*\.py)$ ]] ||
        fail "不支持的插件文件名 $file"
    [[ $(git ls-tree "$commit" -- "$file") == "100644 blob "* ]] ||
        fail "清单文件缺失或类型错误 $file"
done

out="dist/$tag/astrbot_plugin_qbot.zip"
mkdir -p "dist/$tag"
tmp=$(mktemp "dist/$tag/.package.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
TZ=UTC git archive --format=zip "$commit" -- "${files[@]}" > "$tmp"
mv -fT -- "$tmp" "$out"
printf '%s  %s\n' "$tag" "$commit"
sha256sum "$out"
