#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
fetch-docker.sh --arch amd64|arm64 --output DIR [--source-dir DIR]

获取并校验 Docker 官方静态引擎与 Compose 插件，生成可装入离线包的目录。
--output 指向尚不存在的目录。
--source-dir 从本地取得已下载的固定版本制品，接受上游文件名或 docker.tgz、docker-compose。
EOF
}

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

arch=
output=
source_dir=
while (( $# )); do
    case "$1" in
        --arch|--output|--source-dir)
            if (( $# < 2 )) || [[ -z "$2" ]]; then
                die "缺少 $1 的值。"
            fi
            case "$1" in
                --arch) arch=$2 ;;
                --output) output=$2 ;;
                --source-dir) source_dir=$2 ;;
            esac
            shift 2
            ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数 $1。" ;;
    esac
done

case "$arch" in
    amd64) expected_upstream_arch=x86_64 ;;
    arm64) expected_upstream_arch=aarch64 ;;
    *) die '请用 --arch 指定 amd64 或 arm64。' ;;
esac
[[ -n "$output" ]] || die '请用 --output 指定制品目录。'
while [[ "$output" == */ && "$output" != / ]]; do
    output=${output%/}
done
[[ ! -e "$output" && ! -L "$output" ]] || die '输出目录已存在，请选用新目录。'
if [[ -n "$source_dir" && ! -d "$source_dir" ]]; then
    die '本地制品目录不存在。'
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
mapfile -t matches < <(awk -F '\t' -v wanted="$arch" '$1 == wanted { print }' "$script_dir/docker-dependencies.tsv")
[[ ${#matches[@]} -eq 1 ]] || die 'Docker 版本表缺少当前架构或存在重复项。'
IFS=$'\t' read -r locked_arch upstream_arch engine_version engine_digest compose_version compose_digest extra <<<"${matches[0]}"
if [[ "$locked_arch" != "$arch" || "$upstream_arch" != "$expected_upstream_arch" || -n "$extra" \
    || ! "$engine_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || ! "$compose_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ \
    || ! "$engine_digest" =~ ^[a-f0-9]{64}$ || ! "$compose_digest" =~ ^[a-f0-9]{64}$ ]]; then
    die 'Docker 版本表格式无效。'
fi

engine_name="docker-${engine_version}.tgz"
compose_name="docker-compose-linux-${upstream_arch}"
engine_url="https://download.docker.com/linux/static/stable/${upstream_arch}/${engine_name}"
compose_url="https://github.com/docker/compose/releases/download/${compose_version}/${compose_name}"

mkdir -p -- "$(dirname -- "$output")"
stage=$(mktemp -d -- "$(dirname -- "$output")/.docker-dependencies.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT

download_file() {
    curl --disable --fail --silent --show-error --location --max-redirs 5 \
        --proto '=https' --proto-redir '=https' --tlsv1.2 \
        --retry 2 --connect-timeout 15 --max-time 300 --output "$2" "$1"
}

prepare_file() {
    local original_name=$1
    local standard_name=$2
    local url=$3
    local source
    if [[ -n "$source_dir" ]]; then
        source="$source_dir/$original_name"
        if [[ ! -e "$source" && ! -L "$source" ]]; then
            source="$source_dir/$standard_name"
        fi
        [[ -f "$source" && ! -L "$source" ]] || die "本地目录缺少普通文件 $original_name 或 $standard_name。"
        cp -- "$source" "$stage/$standard_name"
    else
        download_file "$url" "$stage/$standard_name"
    fi
}

prepare_file "$engine_name" docker.tgz "$engine_url"
prepare_file "$compose_name" docker-compose "$compose_url"
printf '%s  %s\n' "$engine_digest" docker.tgz "$compose_digest" docker-compose >"$stage/SHA256SUMS"
(cd -- "$stage" && sha256sum --strict -c SHA256SUMS)
chmod 0644 "$stage/docker.tgz" "$stage/SHA256SUMS"
chmod 0755 "$stage/docker-compose"

cat >"$stage/SOURCES.txt" <<EOF
platform=linux/$arch

docker.tgz.version=$engine_version
docker.tgz.url=$engine_url
docker.tgz.upstream_checksum_url=$engine_url.sha256
docker.tgz.release=https://github.com/moby/moby/releases/tag/docker-v$engine_version
docker.tgz.sha256=$engine_digest

docker-compose.version=$compose_version
docker-compose.url=$compose_url
docker-compose.upstream_checksum_url=$compose_url.sha256
docker-compose.release=https://github.com/docker/compose/releases/tag/$compose_version
docker-compose.sha256=$compose_digest

# Go 1.27.4 和 1.27.5 的 LICENSE 与 PATENTS 内容相同
docker-compose.go_source=https://github.com/golang/go/tree/go1.27.4

# LICENSES 中各文件的 SHA-256 和对应源码版本
EOF

mkdir -- "$stage/LICENSES"
license_count=0
while IFS=$'\t' read -r name digest url; do
    [[ -n "$name" && "$name" != \#* ]] || continue
    if [[ ! "$name" =~ ^[A-Za-z0-9-]+\.txt$ || ! "$digest" =~ ^[a-f0-9]{64}$ \
        || "$url" != https://raw.githubusercontent.com/* || -e "$stage/LICENSES/$name" ]]; then
        die 'Docker 许可证来源表格式无效。'
    fi
    license="$script_dir/docker-licenses/$name"
    if [[ -f "$license" && ! -L "$license" ]]; then
        cp -- "$license" "$stage/LICENSES/$name"
    elif [[ -n "$source_dir" ]]; then
        license="$source_dir/LICENSES/$name"
        [[ -f "$license" && ! -L "$license" ]] || die "本地目录缺少许可证文件 $name。"
        cp -- "$license" "$stage/LICENSES/$name"
    else
        download_file "$url" "$stage/LICENSES/$name"
    fi
    (cd -- "$stage/LICENSES" && printf '%s  %s\n' "$digest" "$name" | sha256sum --strict --status -c -) \
        || die "许可证文件校验失败 $name。"
    chmod 0644 "$stage/LICENSES/$name"
    printf 'LICENSES/%s\t%s\t%s\n' "$name" "$digest" "$url" >>"$stage/SOURCES.txt"
    license_count=$((license_count + 1))
done <"$script_dir/docker-license-sources.tsv"
(( license_count > 0 )) || die 'Docker 许可证来源表为空。'
chmod 0644 "$stage/SOURCES.txt"

chmod 0755 "$stage"
mv -T --no-clobber -- "$stage" "$output"
[[ ! -d "$stage" ]] || die '输出目录在准备过程中被占用。'
trap - EXIT
printf 'Docker 离线依赖已校验并保存到 %s\n' "$output"
