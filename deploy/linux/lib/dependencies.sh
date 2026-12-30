#!/usr/bin/env bash

# The launcher supplies sspp_die and chooses whether system installation is allowed.
_sspp_dependency_home=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)

_sspp_architecture() {
    case "$1" in
        x86_64|amd64) printf '%s\n' amd64 ;;
        aarch64|arm64) printf '%s\n' arm64 ;;
        *) return 1 ;;
    esac
}

detect_platform() {
    local release=${1:-/etc/os-release} key value id='' version='' machine
    [[ $(uname -s) = Linux ]] || { sspp_die '安装器需要在 Linux 上运行。'; return 1; }
    if [[ $# -eq 0 && ! -r $release ]]; then
        release=/usr/lib/os-release
    fi
    [[ -r $release ]] || { sspp_die '无法读取 Linux 发行版信息。'; return 1; }
    # Read data only. os-release uses quoted or unquoted shell assignments.
    while IFS='=' read -r key value || [[ -n $key ]]; do
        case "$value" in
            \"*\") value=${value:1:${#value}-2} ;;
            \'*\') value=${value:1:${#value}-2} ;;
        esac
        case "$key" in
            ID) id=$value ;;
            VERSION_ID) version=$value ;;
        esac
    done < "$release"

    case "$id" in
        ubuntu) [[ $version = 22.04 || $version = 24.04 ]] || id= ;;
        debian) [[ $version =~ ^(12|13)(\.[0-9]+)*$ ]] || id= ;;
        rocky|almalinux|rhel) [[ $version =~ ^(9|10)(\.[0-9]+)*$ ]] || id= ;;
        *) id= ;;
    esac
    if [[ -z $id ]]; then
        sspp_die '支持 Ubuntu 22.04/24.04、Debian 12/13、Rocky Linux、AlmaLinux 或 RHEL 9/10。'
        return 1
    fi
    machine=$(uname -m) || return 1
    SSPP_ARCH=$(_sspp_architecture "$machine") || { sspp_die '支持 amd64 和 arm64 架构。'; return 1; }
    case "$SSPP_ARCH" in
        amd64) SSPP_DOCKER_ARCH=x86_64 ;;
        arm64) SSPP_DOCKER_ARCH=aarch64 ;;
    esac
    export SSPP_OS_ID=$id SSPP_OS_VERSION=$version
}

_sspp_require_commands() {
    local command missing=()
    for command in "$@"; do
        if ! command -v "$command" >/dev/null 2>&1; then
            missing+=("$command")
        fi
    done
    if ((${#missing[@]})); then
        sspp_die "系统缺少工具 ${missing[*]}。请先从本发行版的软件包安装。"
        return 1
    fi
}

_sspp_check_engine() {
    local context endpoint info os arch root
    _sspp_require_commands timeout || return 1
    if [[ -n ${DOCKER_HOST-} && ${DOCKER_HOST-} != unix:///* ]]; then
        sspp_die '本机安装需要 Docker 的本地 Unix 套接字，请切换 Docker 环境后重试。'
        return 1
    fi
    if ! context=$(docker context show 2>/dev/null) ||
       ! endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' -- "$context" 2>/dev/null); then
        sspp_die '无法读取当前 Docker 上下文，请核对 Docker CLI 配置。'
        return 1
    fi
    if [[ $endpoint != unix:///* ]]; then
        sspp_die '本机安装需要本地 Docker 上下文。'
        return 1
    fi
    info=$(timeout 15 docker info --format '{{.OSType}}|{{.Architecture}}|{{.DockerRootDir}}' 2>/dev/null) || {
        sspp_die '已安装 Docker，但当前账号无法访问引擎。请检查服务状态和套接字权限。'
        return 1
    }
    IFS='|' read -r os arch root <<< "$info"
    if [[ $os != linux || $(_sspp_architecture "$arch") != "$SSPP_ARCH" || $root != /* ]]; then
        sspp_die 'Docker 引擎需要运行 Linux 容器，且架构与目标主机一致。'
        return 1
    fi
    SSPP_DOCKER_ROOT=$root
}

_sspp_supported_compose() {
    [[ $1 =~ ^v?([0-9]{1,3})\.([0-9]{1,3})\.[0-9]+([+.-][a-zA-Z0-9.+-]+)?$ ]] || return 1
    local major=$((10#${BASH_REMATCH[1]})) minor=$((10#${BASH_REMATCH[2]}))
    ((major > 2 || (major == 2 && minor >= 30)))
}

check_docker() {
    local version
    if ! command -v docker >/dev/null 2>&1; then
        sspp_die '未安装 Docker。可安装发行版适用的 Docker 和 Compose，或显式使用 --install-deps。'
        return 1
    fi
    _sspp_check_engine || return 1
    if ! version=$(timeout 15 docker compose version --short 2>/dev/null) || ! _sspp_supported_compose "$version"; then
        sspp_die '需要可用的 Docker Compose 插件，版本至少为 2.30.0。'
        return 1
    fi
}

_sspp_existing_plugin() {
    local stem plugin
    for stem in "${DOCKER_CONFIG:-${HOME:-/root}/.docker}"/cli-plugins \
        /usr/local/lib/docker/cli-plugins /usr/local/libexec/docker/cli-plugins \
        /usr/lib/docker/cli-plugins /usr/libexec/docker/cli-plugins; do
        plugin=$stem/docker-compose
        if [[ -e $plugin || -L $plugin ]]; then
            return 0
        fi
    done
    return 1
}

_sspp_engine_installable() {
    local unit load
    _sspp_require_commands systemctl iptables ip6tables tar || return 1
    if [[ ! -d /run/systemd/system ]]; then
        sspp_die '自动安装 Docker 需要运行中的 systemd。'
        return 1
    fi
    if command -v dockerd >/dev/null 2>&1 || command -v containerd >/dev/null 2>&1 \
        || [[ -e /etc/docker/daemon.json || -e /var/lib/docker || -e /run/docker.sock || -e /run/containerd/containerd.sock \
              || -e /var/lib/sspp-docker || -e /run/sspp-docker || -e /run/sspp-docker.pid \
              || -e /usr/local/bin/docker || -L /usr/local/bin/docker \
              || -e /usr/local/lib/sspp-docker || -L /usr/local/lib/sspp-docker ]]; then
        sspp_die '主机已有容器运行时或 Docker 数据，请先恢复可用的本地引擎。'
        return 1
    fi
    for unit in docker.service docker.socket containerd.service sspp-docker.service; do
        if ! load=$(systemctl show -p LoadState --value -- "$unit" 2>/dev/null) && [[ $load != not-found ]]; then
            sspp_die '无法核对 systemd 服务，请确认主机运行状态。'
            return 1
        fi
        if [[ $load != not-found ]]; then
            sspp_die '主机已有容器运行时服务，请先恢复可用的本地引擎。'
            return 1
        fi
    done
}

_sspp_check_dependency_package() {
    local folder=$1 row arch upstream engine engine_sum compose compose_sum extra
    local -a sums=()
    row=$(awk -F '\t' -v arch="$SSPP_ARCH" '$1 == arch { print; found++ } END { if (found != 1) exit 1 }' \
        "$_sspp_dependency_home/docker-dependencies.tsv") || {
            sspp_die '缺少当前架构的 Docker 依赖版本锁。'
            return 1
        }
    IFS=$'\t' read -r arch upstream engine engine_sum compose compose_sum extra <<< "$row"
    if [[ $arch != "$SSPP_ARCH" || $upstream != "$SSPP_DOCKER_ARCH" || -n $extra \
          || ! $engine =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || ! $compose =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ \
          || ! $engine_sum =~ ^[0-9a-f]{64}$ || ! $compose_sum =~ ^[0-9a-f]{64}$ ]]; then
        sspp_die 'Docker 依赖版本锁格式无效。'
        return 1
    fi
    mapfile -t sums < "$folder/SHA256SUMS" || return 1
    if [[ ${#sums[@]} -ne 2 || ${sums[0]-} != "$engine_sum  docker.tgz" || ${sums[1]-} != "$compose_sum  docker-compose" ]]; then
        sspp_die '依赖包的校验清单与当前架构的版本锁不一致。'
        return 1
    fi
    if ! (cd -- "$folder" && sha256sum --check --strict --status SHA256SUMS); then
        sspp_die 'Docker 依赖包 SHA256 校验失败。'
        return 1
    fi
}

_sspp_install_new_file() (
    # Link a complete file into place without replacing an existing file.
    local source=$1 target=$2 mode=$3 temporary
    temporary=$(mktemp -- "${target%/*}/.sspp-dependency.XXXXXXXX") || exit 1
    trap 'rm -f -- "$temporary"' EXIT
    install -m "$mode" -- "$source" "$temporary" && ln -T -- "$temporary" "$target"
)

_sspp_install_static_engine() {
    local files=$1 target=/usr/local/lib/sspp-docker binary
    local -a binaries=(docker dockerd containerd containerd-shim-runc-v2 ctr runc docker-init docker-proxy)
    mkdir -- "$files/extracted" || return 1
    local -a entries=("${binaries[@]/#/docker/}")
    if ! tar -xzf "$files/docker.tgz" -C "$files/extracted" --no-same-owner --no-same-permissions -- "${entries[@]}"; then
        sspp_die '无法解包已核验的 Docker Engine 归档。'
        return 1
    fi
    for binary in "${binaries[@]}"; do
        if [[ ! -f $files/extracted/docker/$binary || -L $files/extracted/docker/$binary ]]; then
            sspp_die 'Docker Engine 归档中的文件不完整。'
            return 1
        fi
    done

    cat > "$files/sspp-docker.service" <<'UNIT'
[Unit]
Description=Docker Engine (Password Self-Service deployment)
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
Environment=PATH=/usr/local/lib/sspp-docker:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ExecStart=/usr/local/lib/sspp-docker/dockerd --host=unix:///run/docker.sock --group=root --data-root=/var/lib/sspp-docker --exec-root=/run/sspp-docker --pidfile=/run/sspp-docker.pid --ip-forward-no-drop
Restart=on-failure
RestartSec=2
TimeoutStartSec=60s
Delegate=yes
KillMode=process
LimitNOFILE=infinity
TasksMax=infinity

[Install]
WantedBy=multi-user.target
UNIT
    mkdir -m 0755 -- "$target" || return 1
    for binary in "${binaries[@]}"; do
        install -m 0755 -- "$files/extracted/docker/$binary" "$target/$binary" || return 1
    done
    _sspp_install_new_file "$files/sspp-docker.service" /etc/systemd/system/sspp-docker.service 0644 || return 1
    ln -sT -- "$target/docker" /usr/local/bin/docker || return 1
    if ! systemctl daemon-reload || ! systemctl start sspp-docker.service; then
        sspp_die 'Docker 引擎未能启动，请查看 journalctl -u sspp-docker.service 后修复。'
        return 1
    fi
    if ! systemctl enable sspp-docker.service; then
        sspp_die 'Docker 已启动，设置自动启动失败。请核对 sspp-docker.service 的启用状态。'
        return 1
    fi
}

_sspp_install_dependencies() (
    local source_dir=$1 install_engine=$2 temporary payload name
    umask 077
    temporary=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$temporary"' EXIT
    payload=$temporary/payload
    if [[ -z $source_dir ]]; then
        bash "$_sspp_dependency_home/fetch-docker.sh" --arch "$SSPP_ARCH" --output "$payload" || exit 1
    else
        mkdir -- "$payload" || exit 1
        for name in docker.tgz docker-compose SHA256SUMS; do
            if [[ ! -f $source_dir/$name || -L $source_dir/$name ]]; then
                sspp_die '本地依赖目录缺少 docker.tgz、docker-compose 或 SHA256SUMS。'
                exit 1
            fi
            cp -- "$source_dir/$name" "$payload/$name" || exit 1
        done
    fi
    _sspp_check_dependency_package "$payload" || exit 1
    if [[ $install_engine = yes ]]; then
        _sspp_engine_installable || exit 1
        _sspp_install_static_engine "$payload" || exit 1
    fi

    local plugins=/usr/local/lib/docker/cli-plugins
    if ! { [[ -d $plugins ]] || (umask 022 && mkdir -p -- "$plugins"); } ||
       ! _sspp_install_new_file "$payload/docker-compose" "$plugins/docker-compose" 0755; then
        sspp_die '无法安装 Docker Compose 插件，请核对系统目录及已有插件。'
        exit 1
    fi
)

ensure_docker() {
    local source_dir=${1-} install_engine=no version
    if command -v docker >/dev/null 2>&1; then
        _sspp_check_engine || return 1
        if version=$(timeout 15 docker compose version --short 2>/dev/null); then
            if _sspp_supported_compose "$version"; then
                return 0
            fi
            sspp_die '已有 Docker Compose 插件版本不符合要求，请通过原安装方式升级。'
            return 1
        fi
    else
        install_engine=yes
        if [[ -n ${DOCKER_CONTEXT-} && ${DOCKER_CONTEXT-} != default ]] ||
           [[ -n ${DOCKER_HOST-} && ${DOCKER_HOST-} != unix:///var/run/docker.sock && ${DOCKER_HOST-} != unix:///run/docker.sock ]]; then
            sspp_die '自动安装 Docker 使用默认本地套接字，请先清除自定义的 Docker 上下文或连接地址。'
            return 1
        fi
    fi

    if ((EUID != 0)); then
        sspp_die '安装 Docker 依赖需要 root 权限。已有可用引擎时无需重新安装。'
        return 1
    fi
    if _sspp_existing_plugin; then
        sspp_die '检测到已有 Compose 插件，请先修复原插件。'
        return 1
    fi
    _sspp_require_commands mktemp sha256sum awk cp install ln timeout || return 1
    if [[ $install_engine = yes ]]; then
        _sspp_engine_installable || return 1
    fi
    _sspp_install_dependencies "$source_dir" "$install_engine" || return 1
    if [[ $install_engine = yes && :$PATH: != *:/usr/local/bin:* ]]; then
        export PATH="/usr/local/bin:$PATH"
    fi
    hash -r
    check_docker
}

_sspp_check_disk() {
    local path=$1 required=$2 available parent
    while [[ ! -e $path && ! -L $path ]]; do
        parent=$(dirname -- "$path") || return 1
        [[ $path != "$parent" ]] || break
        path=$parent
    done
    if [[ ! -d $path ]] || ! available=$(df -B1 --output=avail -- "$path" | awk 'NR == 2 { print $1 }'); then
        sspp_die '无法检查目标文件系统的可用空间。'
        return 1
    fi
    if [[ ! $available =~ ^[0-9]{1,18}$ ]] || ((10#$available < 10#$required)); then
        sspp_die "可用磁盘空间不足，需要至少 $required 字节。"
        return 1
    fi
}

check_host_resources() {
    local target=$1 required=$2 memory
    _sspp_require_commands df awk dirname || return 1
    if [[ -z $target || ! $required =~ ^[0-9]{1,18}$ ]]; then
        sspp_die '资源检查需要目标目录及所需字节数。'
        return 1
    fi
    _sspp_check_disk "$target" "$required" || return 1
    if [[ -n ${SSPP_DOCKER_ROOT-} && -d $SSPP_DOCKER_ROOT ]]; then
        _sspp_check_disk "$SSPP_DOCKER_ROOT" "$required" || return 1
    fi
    memory=$(awk '$1 == "MemTotal:" { print $2; exit }' /proc/meminfo) || return 1
    if [[ ! $memory =~ ^[0-9]+$ || $memory == 0 ]]; then
        sspp_die '无法读取主机内存信息。'
        return 1
    fi
    printf '主机内存 %s MiB。\n' "$((memory / 1024))"
}

check_host_ports() {
    local host=${HOST_IP:-127.0.0.1} port rows local_addr address
    local -a query
    host=${host#\[}
    host=${host%\]}
    _sspp_require_commands ss || return 1
    for port in "$@"; do
        if [[ ! $port =~ ^[0-9]{1,5}$ ]] || ((10#$port < 1 || 10#$port > 65535)); then
            sspp_die '发布端口应在 1 至 65535 之间。'
            return 1
        fi
        query=(-H -ltn "sport = :$((10#$port))")
        if [[ $host = *:* && $host != :: ]]; then
            query=(-6 -H -ltn "sport = :$((10#$port)) and ( src [$host] or src [::] )")
        fi
        rows=$(ss "${query[@]}") || { sspp_die '无法读取本机 TCP 监听端口。'; return 1; }
        while read -r _ _ _ local_addr _; do
            [[ -n $local_addr ]] || continue
            address=${local_addr%:*}
            address=${address#\[}
            address=${address%\]}
            if [[ $address == ::ffff:*.* ]]; then
                address=${address#::ffff:}
            fi
            # IPv6 wildcard listeners may also accept IPv4 on the same port.
            if [[ $address = "$host" || $address = '*' || $address = :: || $host = :: \
                  || ( $host != *:* && $address != *:* && ( $host = 0.0.0.0 || $address = 0.0.0.0 ) ) \
                  || ( $host = *:* && $address = *:* ) ]]; then
                sspp_die "本机 TCP 端口 $port 已被相同或重叠的监听地址占用。"
                return 1
            fi
        done <<< "$rows"
    done
}
