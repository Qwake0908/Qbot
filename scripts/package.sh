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

directory="dist/$tag"
if [[ -n ${QBOT_FONT_DIR:-} ]]; then
    directory="$directory/with-fonts"
fi
out="$directory/astrbot_plugin_qbot.zip"
mkdir -p "$directory"
tmp=$(mktemp "dist/$tag/.package.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
TZ=UTC git --literal-pathspecs archive --format=zip "$commit" -- "${files[@]}" > "$tmp"
if [[ -n ${QBOT_FONT_DIR:-} ]]; then
    # Read the checksums from the same tag. Only the three approved binaries may enter.
    python3 -I - "$tmp" "$commit" "$QBOT_FONT_DIR" <<'PY'
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

archive, commit, directory = sys.argv[1:]
manifest = subprocess.check_output(["git", "show", f"{commit}:scripts/qq-fonts.sha256"])
entries = [line.split() for line in manifest.decode("ascii").splitlines()]
if [name for _, name in entries] != ["fs.ttf", "fz.ttf", "kai.ttf"]:
    raise SystemExit("公文字体清单无效")
with zipfile.ZipFile(archive, "a") as package:
    for digest, name in entries:
        font = Path(directory) / name
        if font.is_symlink() or not font.is_file() or font.stat().st_size > 16 * 1024**2:
            raise SystemExit(f"公文字体文件无效 {name}")
        data = font.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit(f"公文字体校验失败 {name}")
        entry = zipfile.ZipInfo("qbot/qq/fonts/" + name)
        entry.external_attr = 0o100644 << 16
        package.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
PY
fi
mv -fT -- "$tmp" "$out"
printf '%s  %s\n' "$tag" "$commit"
sha256sum "$out"
