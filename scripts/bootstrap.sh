#!/bin/bash
# Desktop installer only: no Python/PyPI, no account or GitHub mutations.
set -euo pipefail
if [[ "$(uname -s)" != Darwin ]]; then echo '此引导器仅用于 macOS。' >&2; exit 1; fi
case "$(uname -m)" in arm64) desk_arch=arm64 ;; x86_64) desk_arch=x64 ;; *) echo '不支持的架构' >&2; exit 1 ;; esac
desk_work=$(mktemp -d -t reference-hub)
desk_mount=''
cleanup() {
    if [[ -n "$desk_mount" ]]; then hdiutil detach "$desk_mount" -quiet || true; fi
    rm -rf "$desk_work"
}
trap cleanup EXIT
# Comma-separated HTTPS origin prefixes. "direct" is always tested as well.
desk_mirror_text=${REFERENCE_HUB_MIRRORS-'https://ghfast.top/,https://gh-proxy.com/'}
IFS=',' read -r -a desk_mirrors <<< "$desk_mirror_text"
printf '%s\n' '正在测速 GitHub 直连及镜像（镜像会接收公开下载请求）…'
desk_prefixes=('')
for desk_prefix in "${desk_mirrors[@]}"; do
    [[ -z "$desk_prefix" || "$desk_prefix" == direct ]] && continue
    if [[ ! "$desk_prefix" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/?$ ]]; then echo '镜像必须是无账户信息的 HTTPS 域名' >&2; exit 1; fi
    desk_prefixes+=("${desk_prefix%/}/")
done
desk_probe='https://github.com/XwenQing/visual-reference-hub/releases/latest/download/SHA256SUMS.txt'
for desk_i in "${!desk_prefixes[@]}"; do
    if desk_elapsed=$(curl --fail --location --silent --connect-timeout 3 --max-time 7 --max-filesize 2097152 --range 0-65535 -o /dev/null -w '%{time_total}' "${desk_prefixes[$desk_i]}$desk_probe"); then
        printf '%s %s\n' "$desk_elapsed" "$desk_i" >> "$desk_work/nodes"
    fi
done
[[ -s "$desk_work/nodes" ]] || { echo '所有下载线路均不可达，请检查网络或设置 REFERENCE_HUB_MIRRORS。' >&2; exit 1; }
sort -n "$desk_work/nodes" > "$desk_work/ranked"
desk_fastest=$(head -1 "$desk_work/ranked" | awk '{print $2}')
printf '最快线路：%s\n' "${desk_prefixes[$desk_fastest]:-GitHub 直连}"
download() {
    local desk_url=$1 desk_destination=$2 desk_rank desk_index
    while read -r desk_rank desk_index; do
        echo "下载：${desk_url##*/}（线路 ${desk_index}）"
        if curl --fail --location --progress-bar --connect-timeout 8 --max-time 1800 --retry 1 \
            --proto '=https' --proto-redir '=https' -o "$desk_destination.part" "${desk_prefixes[$desk_index]}$desk_url"; then
            mv "$desk_destination.part" "$desk_destination"
            return 0
        fi
    done < "$desk_work/ranked"
    echo '所有下载线路均失败。' >&2
    return 1
}
# Pin both artifact and checksums to the same release tag.
download 'https://api.github.com/repos/XwenQing/visual-reference-hub/releases/latest' "$desk_work/release.json"
desk_tag=$(/usr/bin/plutil -extract tag_name raw -o - "$desk_work/release.json")
[[ "$desk_tag" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo '发布版本格式无效。' >&2; exit 1; }
desk_filename="ReferenceDesk-${desk_tag#v}-macos-${desk_arch}.dmg"
desk_release="https://github.com/XwenQing/visual-reference-hub/releases/download/$desk_tag"
download "$desk_release/SHA256SUMS.txt" "$desk_work/SHA256SUMS.txt"
download "$desk_release/$desk_filename" "$desk_work/$desk_filename"
desk_expected=$(awk -v name="$desk_filename" '$2 == name || $2 == "*" name {print $1}' "$desk_work/SHA256SUMS.txt")
[[ "$desk_expected" =~ ^[0-9a-fA-F]{64}$ ]] || { echo 'SHA256SUMS.txt 缺少唯一有效的校验记录。' >&2; exit 1; }
desk_actual=$(shasum -a 256 "$desk_work/$desk_filename" | awk '{print $1}')
[[ "$(printf '%s' "$desk_expected" | tr 'A-F' 'a-f')" == "$desk_actual" ]] || { echo 'SHA-256 校验失败，立即中止，不运行安装包！' >&2; exit 1; }
echo 'SHA-256 校验通过。校验文件来自同一发布线路；请使用你信任的镜像。'
desk_mount="$desk_work/mount"
mkdir "$desk_mount"
hdiutil attach "$desk_work/$desk_filename" -readonly -nobrowse -mountpoint "$desk_mount" -quiet
desk_target='/Applications/参考图工作台.app'
desk_source="$desk_mount/参考图工作台.app"
[[ -d "$desk_source" ]] || { echo '安装包中缺少工作台应用。' >&2; exit 1; }
if [[ -x "$desk_target/Contents/MacOS/ReferenceDesk" ]]; then "$desk_target/Contents/MacOS/ReferenceDesk" --stop; fi
# Let macOS permissions fail visibly; never remove quarantine or bypass signing checks.
ditto "$desk_source" "$desk_target"
desk_python="$desk_target/Contents/Resources/runtime/bin/python3.12"
desk_entry="$desk_target/Contents/Resources/app/desktop.py"
desk_codex=$(command -v codex || true)
if [[ -z "$desk_codex" && -x /Applications/Codex.app/Contents/Resources/codex ]]; then desk_codex=/Applications/Codex.app/Contents/Resources/codex; fi
if [[ -n "$desk_codex" ]]; then
    "$desk_codex" mcp add visual-reference-hub -- "$desk_python" -B -X utf8 "$desk_entry" --mcp
else
    printf '未找到 Codex；安装 Codex 后运行：\ncodex mcp add visual-reference-hub -- "%s" -B -X utf8 "%s" --mcp\n' "$desk_python" "$desk_entry"
fi
open "$desk_target"
open 'http://127.0.0.1:8766/'
echo '验证：codex mcp list；在 Codex 调用 get_setup_verify → get_platform_status → run_download_preflight。'
echo '首次平台登录和扫码请本人完成；已保存的会话过期或平台验证时需重新登录。'
