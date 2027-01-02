#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
用法
  build-release.sh --version vX.Y.Z --arch amd64|arm64 --app-image REF --proxy-image REF --output DIR
  build-release.sh --version vX.Y.Z --arch amd64|arm64 --app-image REF --proxy-image REF --output DIR \
    --offline --dependency-dir DIR

在线包保存镜像引用。离线包从本地 Docker 镜像和 fetch-docker.sh 的输出生成。
发布时使用带摘要的镜像引用。可用已有镜像标签构建并验证本地制品。
EOF
}

fail() {
    printf '打包失败：%s\n' "$1" >&2
    exit 1
}

version=''
arch=''
app_image=''
proxy_image=''
output=''
dependency_dir=''
offline=false
while (($#)); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --offline) offline=true; shift ;;
        --version|--arch|--app-image|--proxy-image|--output|--dependency-dir)
            if (($# < 2)) || [[ -z "$2" || "$2" == --* ]]; then
                fail "请为 $1 指定值。"
            fi
            case "$1" in
                --version) version="$2" ;;
                --arch) arch="$2" ;;
                --app-image) app_image="$2" ;;
                --proxy-image) proxy_image="$2" ;;
                --output) output="$2" ;;
                --dependency-dir) dependency_dir="$2" ;;
            esac
            shift 2
            ;;
        *) fail '参数无效，请使用 --help 查看用法。' ;;
    esac
done

export LC_ALL=C
[[ "$version" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ && ${#version} -le 48 ]] ||
    fail '版本必须是 vX.Y.Z，且数字部分不带前导零。'
[[ -n "$output" ]] || fail '请用 --output 指定输出目录。'

image_component='[a-z0-9]+([._-]+[a-z0-9]+)*'
image_path="([a-z0-9][a-z0-9.-]*:[0-9]{1,5}/)?$image_component(/$image_component)*"
image_ref="^${image_path}(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[a-f0-9]{64})$"
[[ "$app_image" =~ $image_ref && "$proxy_image" =~ $image_ref ]] ||
    fail '镜像引用必须带有显式标签或 SHA-256 摘要。'

[[ "$arch" == amd64 || "$arch" == arm64 ]] || fail '请选择 amd64 或 arm64。'
command -v python3 >/dev/null || fail '验证发布内容需要 Python 3。'
suffix=
if $offline; then
    [[ -n "$dependency_dir" ]] || fail '离线包需要通过 --dependency-dir 提供 Docker 依赖。'
    command -v docker >/dev/null || fail '离线包需要可访问的 Docker。'
    suffix=-offline
else
    [[ -z "$dependency_dir" ]] || fail '离线依赖目录仅在 --offline 时使用。'
fi
artifact="sspp-$version-linux-$arch$suffix.tar.gz"

repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
mkdir -p -- "$output"
output="$(cd -- "$output" && pwd -P)"
exec {output_lock}<"$output"
flock -x "$output_lock"
[[ ! -e "$output/$artifact" && ! -L "$output/$artifact" ]] ||
    fail '输出目录已有同名制品，请选择另一个目录。'

umask 077
work="$(mktemp -d -- "$output/.sspp-release.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
stage="$work/payload"
mkdir -- "$stage"

copy_file() {
    local source="$1" target="$2" mode="$3"
    [[ -f "$source" && ! -L "$source" && "$(realpath -e -- "$source")" == "$source" ]] ||
        fail "无法复制归档文件：${source##*/}。"
    install -D -m "$mode" -- "$source" "$target"
}

make_inventory() {
    local directory="$1"
    (
        cd -- "$directory"
        find . -type f ! -path './SHA256SUMS' -printf '%P\0' |
            sort -z | xargs -0 -r sha256sum --
    )
}

verify_digest() {
    local actual
    actual="$(sha256sum < "$1")"
    [[ "${actual%% *}" == "$2" ]] || fail "归档文件摘要不符：${1##*/}。"
}

copy_docker_licenses() {
    local source="$1" destination="$2" name digest url extra count=0
    while IFS=$'\t' read -r name digest url extra; do
        [[ -n "$name" && "$name" != \#* ]] || continue
        [[ "$name" =~ ^[A-Za-z0-9-]+\.txt$ && "$digest" =~ ^[a-f0-9]{64}$ &&
            "$url" == https://raw.githubusercontent.com/* && -z "$extra" &&
            ! -e "$destination/$name" ]] || fail 'Docker 许可证清单无效。'
        copy_file "$source/$name" "$destination/$name" 0644
        verify_digest "$destination/$name" "$digest"
        count=$((count + 1))
    done < "$repo/deploy/linux/docker-license-sources.tsv"
    ((count > 0)) || fail 'Docker 许可证清单为空。'
}

copy_dependencies() {
    local directory engine_sha compose_sha file
    directory="$(cd -- "$dependency_dir" && pwd -P)" || fail '无法读取离线依赖目录。'
    [[ -f "$repo/deploy/linux/docker-dependencies.tsv" ]] || fail '找不到 Docker 固定版本清单。'
    read -r engine_sha compose_sha < <(
        awk -F '\t' -v arch="$arch" '$1 == arch {print $4, $6; exit}' "$repo/deploy/linux/docker-dependencies.tsv"
    ) || fail '固定版本清单缺少目标架构。'
    [[ "$engine_sha" =~ ^[a-f0-9]{64}$ && "$compose_sha" =~ ^[a-f0-9]{64}$ ]] ||
        fail 'Docker 固定版本清单中的摘要无效。'

    local destination="$stage/dependencies/docker"
    for file in docker.tgz SOURCES.txt SHA256SUMS; do
        copy_file "$directory/$file" "$destination/$file" 0644
    done
    copy_file "$directory/docker-compose" "$destination/docker-compose" 0755
    verify_digest "$destination/docker.tgz" "$engine_sha"
    verify_digest "$destination/docker-compose" "$compose_sha"
    printf '%s  %s\n' "$engine_sha" docker.tgz "$compose_sha" docker-compose |
        cmp -s - "$destination/SHA256SUMS" || fail '离线依赖校验清单与固定版本不符。'
    copy_docker_licenses "$directory/LICENSES" "$destination/LICENSES"
}

archive_images() {
    local component reference image_id platform tag existing
    for component in app proxy; do
        reference="$app_image"
        if [[ "$component" == proxy ]]; then reference="$proxy_image"; fi
        read -r image_id platform < <(
            docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$reference"
        ) || fail "找不到本地 $component 镜像。"
        [[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ && "$platform" == "linux/$arch" ]] ||
            fail "本地 $component 镜像必须是 linux/$arch。"
        tag="sspp-offline/$component:$version-$arch-${image_id#sha256:}"
        if existing="$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null)"; then
            [[ "$existing" == "$image_id" ]] || fail '离线镜像标签已被其他镜像使用。'
        else
            docker image tag "$image_id" "$tag"
        fi
        if [[ "$component" == app ]]; then app_image="$tag"; else proxy_image="$tag"; fi
    done
    mkdir -- "$stage/images"
    docker image save --platform "linux/$arch" -o "$stage/images/sspp-images.tar" "$app_image" "$proxy_image"
    python3 -B "$repo/deploy/linux/image_archive.py" --archive "$stage/images/sspp-images.tar" \
        --arch "$arch" --app-image "$app_image" --proxy-image "$proxy_image" > "$stage/images/identities.env"
}

copy_public_guides() {
    local file english_file directory
    local files=(
        readme.md README.zh-CN.md SECURITY.md SECURITY.en.md
        docs/README.md docs/architecture.svg docs/en/architecture.svg
        docs/approvals.md docs/audit.md docs/branding.md docs/cloud-sms.md docs/console.md docs/configuration-fields.md
        docs/demo.md docs/deployment.md
        docs/directory.md docs/doctor.md docs/employee.md docs/factors.md docs/file-config.md docs/global-channels.md
        docs/graph-mail.md docs/http-sms.md
        docs/internationalization.md docs/linux-install.md docs/lockout.md docs/managed-config.md docs/monitoring.md
        docs/notifications.md docs/oidc.md docs/platform-integration.md docs/plugins.md docs/providers.md
        docs/platform-wework.md docs/platform-ding.md docs/platform-feishu.md
        docs/radius.md docs/realms.md docs/recovery.md docs/regional-messaging.md docs/saml.md docs/setup.md
        docs/sms-networks.md docs/teams-app.md docs/upgrade.md docs/workplace-approvals.md docs/workplace-signin.md
    )
    local media=(
        account-menu.png approval.png change-password.png employee-desktop.png employee-mobile.png
        feishu-center.png feishu-mobile.png feishu-redirect.png feishu-workbench.png
        home-desktop.png login.png login-mobile.png management.png realms.png
        recovery.png recovery-code.png recovery-demo.mp4 recovery-factors-demo.mp4 recovery-passkey.png recovery-totp.png
        reset-password.png security.png sms-code.png sms-recovery-demo.mp4 sms-request.png sms-success.png unlock.png
        wecom-center.png wecom-redirect.png wecom-workbench.png workplace-demo.mp4 workplace-mobile.png
    )
    for file in "${files[@]}"; do
        copy_file "$repo/$file" "$stage/$file" 0644
        if [[ "$file" == readme.md || "$file" == README.zh-CN.md ]]; then
            # 产品介绍页仅随源码提供。
            sed -Ei '\@^\[[^]]+\]\(website/index\.html(\?lang=(en|zh-CN))?\)[[:space:]]*$@d' "$stage/$file"
        fi
        if [[ "$file" == *.md ]]; then
            # 保留源码路径供查阅，安装包只携带公开手册。
            # shellcheck disable=SC2016
            sed -Ei 's@\[([^]]+)\]\((\.\./(apps|utils|tests)/[A-Za-z0-9_./-]+\.py)\)@\1（`\2`）@g' "$stage/$file"
        fi
        if [[ "$file" == docs/*.md ]]; then
            english_file="docs/en/${file#docs/}"
            copy_file "$repo/$english_file" "$stage/$english_file" 0644
            # shellcheck disable=SC2016
            sed -Ei 's@\[([^]]+)\]\((\.\./\.\./(apps|utils|tests)/[A-Za-z0-9_./-]+\.py)\)@\1 (`\2`)@g' "$stage/$english_file"
        fi
    done
    for directory in docs/screenshot docs/en/screenshot; do
        for file in "${media[@]}"; do
            copy_file "$repo/$directory/$file" "$stage/$directory/$file" 0644
        done
    done
    for file in entra-{workbench,redirect,center,mobile}.png slack-{workbench,redirect,center,mobile}.png global-workplace-demo.mp4; do
        copy_file "$repo/docs/en/screenshot/$file" "$stage/docs/en/screenshot/$file" 0644
    done
}

build_linux() {
    local file digest examples
    for file in install.sh deploy/linux/sspp deploy/linux/fetch-docker.sh deploy/linux/lib/core.sh \
        deploy/linux/lib/dependencies.sh deploy/linux/lib/lifecycle.sh; do
        copy_file "$repo/$file" "$stage/$file" 0755
    done
    for file in LICENSE .env.example conf/config.yaml.example conf/config.en.yaml.example conf/config.schema.json \
        deploy/linux/compose.yaml \
        deploy/linux/docker-dependencies.tsv deploy/linux/docker-license-sources.tsv \
        deploy/linux/compose.setup.yaml deploy/linux/lib/lifecycle_state.py deploy/restart/agent.py deploy/restart/file_agent.py \
        deploy/teams/build_app.py deploy/teams/color.png deploy/teams/outline.png; do
        copy_file "$repo/$file" "$stage/$file" 0644
    done
    examples=$(cd -- "$repo" && python3 -B -m deploy.linux.plugin_examples) || fail '无法读取插件配置示例。'
    while read -r file digest; do
        [[ -n "$file" ]] || continue
        copy_file "$repo/$file" "$stage/$file" 0644
        verify_digest "$stage/$file" "$digest"
    done <<< "$examples"
    copy_docker_licenses "$repo/deploy/linux/docker-licenses" "$stage/deploy/linux/docker-licenses"
    copy_public_guides
    if $offline; then
        copy_dependencies
        archive_images
    fi
    printf '%s\n' "$version" > "$stage/VERSION"
    printf 'APP_IMAGE=%s\nPROXY_IMAGE=%s\n' "$app_image" "$proxy_image" > "$stage/release.env"
    make_inventory "$stage" > "$stage/SHA256SUMS"
    tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
        -czf "$work/$artifact" -C "$stage" .
}

build_linux
mv -- "$work/$artifact" "$output/$artifact"
(
    cd -- "$output"
    for name in "sspp-$version-linux-amd64.tar.gz" "sspp-$version-linux-amd64-offline.tar.gz" \
        "sspp-$version-linux-arm64.tar.gz" "sspp-$version-linux-arm64-offline.tar.gz"; do
        if [[ -f "$name" && ! -L "$name" ]]; then sha256sum -- "$name"; fi
    done
) > "$work/SHA256SUMS"
mv -T -- "$work/SHA256SUMS" "$output/SHA256SUMS"
printf '%s\n' "$output/$artifact"
