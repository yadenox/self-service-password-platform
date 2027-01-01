#!/usr/bin/env bash

sspp_die() {
    printf 'sspp: %s\n' "$*" >&2
    exit 1
}

sspp_note() {
    printf 'sspp: %s\n' "$*" >&2
}

sspp_layout() {
    local part
    [[ $SSPP_PREFIX == /* && $SSPP_PREFIX != / && $SSPP_PREFIX != *[[:cntrl:],:]* &&
        $SSPP_PREFIX == "$(realpath -m -- "$SSPP_PREFIX")" ]] ||
        sspp_die 'Provide an absolute installation path without symlinks.'
    [[ $SSPP_PROJECT_NAME =~ ^[a-z0-9][a-z0-9_-]{0,38}$ ]] ||
        sspp_die 'The project name must contain only lowercase letters, numbers, hyphens, or underscores.'
    SSPP_RELEASES=$SSPP_PREFIX/releases
    SSPP_CURRENT=$SSPP_PREFIX/current
    SSPP_CONFIG_DIR=$SSPP_PREFIX/config
    SSPP_ENV_FILE=$SSPP_CONFIG_DIR/.env
    SSPP_CONFIG_FILE=$SSPP_CONFIG_DIR/config.yaml
    SSPP_TLS_DIR=$SSPP_PREFIX/certs/https
    SSPP_LDAP_CA_DIR=$SSPP_PREFIX/certs/ldap
    SSPP_DATA_DIR=$SSPP_PREFIX/data
    SSPP_BACKUP_DIR=$SSPP_PREFIX/backups
    SSPP_LOG_DIR=$SSPP_PREFIX/logs
    SSPP_RESTART_STATE=$SSPP_PREFIX/run
    SSPP_RESTART_DIR=$SSPP_RESTART_STATE/restart
    SSPP_RESTART_OVERLAY=$SSPP_RESTART_STATE/restart-compose.yaml
    SSPP_SETUP_FILE_DEFAULT=$SSPP_PREFIX/.setup-file-default
    SSPP_SYSTEMD_UNITS=/etc/systemd/system

    # Refuse paths controlled by another user. A sticky temporary parent is allowed.
    part=$SSPP_PREFIX
    while [[ $part != / ]]; do
        if [[ -e $part ]]; then
            [[ -d $part ]] || sspp_die 'The installation path crosses a non-directory.'
            sspp_trusted_directory "$part" "$([[ $part == "$SSPP_PREFIX" ]] && printf yes)"
        fi
        part=$(dirname -- "$part")
    done
}

sspp_trusted_directory() {
    local owner mode
    read -r owner mode < <(stat -c '%u %a' -- "$1")
    [[ $owner == 0 ]] && { (( (8#$mode & 0022) == 0 )) ||
        { [[ $2 != yes ]] && (( (8#$mode & 01000) != 0 )); }; } ||
        sspp_die "Require a root-owned directory protected against writes by other users: $1"
}

sspp_lock() {
    [[ $EUID == 0 ]] || sspp_die 'Run installation and maintenance commands as root.'
    if [[ ! -d $SSPP_PREFIX ]]; then
        mkdir -p -- "$SSPP_PREFIX"
        chmod 0750 -- "$SSPP_PREFIX"
    fi
    sspp_trusted_directory "$SSPP_PREFIX" yes
    if [[ -e $SSPP_PREFIX/.lock || -L $SSPP_PREFIX/.lock ]]; then
        sspp_managed_file "$SSPP_PREFIX/.lock" 0077
    fi
    exec {SSPP_LOCK_FD}>>"$SSPP_PREFIX/.lock"
    flock -n "$SSPP_LOCK_FD" || sspp_die 'Another maintenance command holds the installation lock.'
}

sspp_create_layout() {
    local path
    for path in "$SSPP_PREFIX/bin" "$SSPP_RELEASES" "$SSPP_CONFIG_DIR" "$SSPP_PREFIX/certs" \
        "$SSPP_TLS_DIR" "$SSPP_LDAP_CA_DIR" "$SSPP_BACKUP_DIR" "$SSPP_LOG_DIR"; do
        [[ ! -L $path && ( ! -e $path || -d $path ) ]] || sspp_die "Invalid installation directory: $path"
        if [[ -d $path ]]; then
            sspp_trusted_directory "$path" yes
        else
            install -d -m 0750 -- "$path"
        fi
    done
    chgrp 10001 -- "$SSPP_TLS_DIR" "$SSPP_LDAP_CA_DIR"
    chmod 0750 -- "$SSPP_TLS_DIR" "$SSPP_LDAP_CA_DIR"
    [[ ! -L $SSPP_DATA_DIR && ( ! -e $SSPP_DATA_DIR || -d $SSPP_DATA_DIR ) ]] ||
        sspp_die 'The data directory must be a real directory.'
    install -d -o 10001 -g 10001 -m 0700 -- "$SSPP_DATA_DIR"
}

sspp_regular() {
    [[ -f $1 && ! -L $1 ]] || sspp_die "Require a regular file: $1"
}

sspp_managed_file() {
    local owner mode links
    sspp_regular "$1"
    read -r owner mode links < <(stat -c '%u %a %h' -- "$1")
    [[ $owner == 0 && $links == 1 ]] && (( (8#$mode & $2) == 0 )) ||
        sspp_die "Fix ownership or permissions for $1"
}

sspp_read_env() {
    local input=$1 output_name=$2 line key
    local -n output=$output_name
    sspp_regular "$input"
    output=()
    while IFS= read -r line || [[ -n $line ]]; do
        line=${line%$'\r'}
        case $line in
            ''|\#*) continue ;;
        esac
        [[ $line =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ && $line != *[[:cntrl:]]* ]] ||
            sspp_die 'Use plain KEY=value entries and full-line comments in environment files.'
        key=${BASH_REMATCH[1]}
        [[ ! -v "output[$key]" ]] || sspp_die "Duplicate environment key: $key"
        output[$key]=${BASH_REMATCH[2]}
    done < "$input"
}

sspp_valid_origin() {
    local origin=$1
    [[ $origin =~ ^https://([a-zA-Z0-9][a-zA-Z0-9.-]*|\[[a-fA-F0-9:.]+\])(:([0-9]{1,5}))?/?$ ]] &&
        { [[ -z ${BASH_REMATCH[3]} ]] || (( 10#${BASH_REMATCH[3]} > 0 && 10#${BASH_REMATCH[3]} <= 65535 )); }
}

sspp_port() {
    [[ $1 =~ ^[1-9][0-9]{0,4}$ ]] && (( $1 >= $2 && $1 <= 65535 ))
}

sspp_runtime() {
    local -A settings
    sspp_managed_file "$SSPP_ENV_FILE" 0077
    sspp_read_env "$SSPP_ENV_FILE" settings
    SSPP_RUNTIME_HOME_URL=${settings[HOME_URL]:-}
    SSPP_RUNTIME_HOST_IP=${settings[HOST_IP]:-127.0.0.1}
    SSPP_RUNTIME_HTTP_PORT=${settings[HOST_HTTP_PORT]:-80}
    SSPP_RUNTIME_HTTPS_PORT=${settings[HOST_HTTPS_PORT]:-443}
    SSPP_RUNTIME_DJANGO_PORT=${settings[DJANGO_PORT]:-9000}
    SSPP_RUNTIME_RESTART_SOCKET=${settings[SSPP_RESTART_SOCKET]:-}
    sspp_valid_origin "$SSPP_RUNTIME_HOME_URL" || sspp_die 'Set HOME_URL to a valid HTTPS origin.'
    [[ $SSPP_RUNTIME_HOST_IP =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ||
        $SSPP_RUNTIME_HOST_IP =~ ^[0-9a-fA-F:]+:[0-9a-fA-F:]*$ ]] || sspp_die 'HOST_IP must be an IP address.'
    sspp_port "$SSPP_RUNTIME_HTTP_PORT" 1 && sspp_port "$SSPP_RUNTIME_HTTPS_PORT" 1 &&
        sspp_port "$SSPP_RUNTIME_DJANGO_PORT" 1024 &&
        [[ $SSPP_RUNTIME_HTTP_PORT != "$SSPP_RUNTIME_HTTPS_PORT" ]] ||
        sspp_die 'Set valid HTTP, HTTPS, and application ports. HTTP and HTTPS must differ.'
    export SSPP_RUNTIME_HOME_URL SSPP_RUNTIME_HOST_IP SSPP_RUNTIME_HTTP_PORT SSPP_RUNTIME_HTTPS_PORT SSPP_RUNTIME_DJANGO_PORT
    export SSPP_RUNTIME_RESTART_SOCKET
}

sspp_prepare_env() {
    local source=$1 origin=$2 ldap_ca=$3 key output
    local -A settings provided
    if [[ -n $source ]]; then
        sspp_read_env "$source" provided
    fi
    if [[ -e $SSPP_ENV_FILE || -L $SSPP_ENV_FILE ]]; then
        sspp_managed_file "$SSPP_ENV_FILE" 0077
        sspp_read_env "$SSPP_ENV_FILE" settings
        for key in "${!provided[@]}"; do
            [[ $key == HOME_URL && -n $origin ]] && continue
            [[ $key == DJANGO_SECRET_KEY && -z ${provided[$key]} ]] && continue
            [[ $key == LDAP_CA_CERTS_FILE && -n $ldap_ca && -z ${provided[$key]} ]] && continue
            [[ ${provided[$key]} == "${settings[$key]-}" ]] ||
                sspp_die "Edit $SSPP_ENV_FILE to change existing environment settings ($key)."
        done
        [[ -z $origin || ${origin%/} == "${settings[HOME_URL]%/}" ]] ||
            sspp_die "Edit $SSPP_ENV_FILE to change HOME_URL."
    else
        [[ -n $origin ]] && provided[HOME_URL]=${origin%/}
        if [[ -n $ldap_ca && -z ${provided[LDAP_CA_CERTS_FILE]:-} ]]; then
            provided[LDAP_CA_CERTS_FILE]=/run/sspp/ldap-ca/ca.pem
        fi
        sspp_valid_origin "${provided[HOME_URL]:-}" || sspp_die 'Pass --home-url or set HOME_URL in the supplied environment file.'
        if [[ -z ${provided[DJANGO_SECRET_KEY]:-} ]]; then
            provided[DJANGO_SECRET_KEY]=$(openssl rand -hex 48) || sspp_die 'Could not generate the Django signing key.'
        fi
        output=$(mktemp "$SSPP_CONFIG_DIR/.env.XXXXXX")
        for key in "${!provided[@]}"; do
            printf '%s=%s\n' "$key" "${provided[$key]}"
        done | LC_ALL=C sort > "$output"
        mv -T -- "$output" "$SSPP_ENV_FILE"
    fi
    sspp_runtime
}

sspp_verify_bundle() {
    local root=$1 line member path
    local -A files
    local -a required=(
        VERSION release.env install.sh .env.example conf/config.yaml.example
        deploy/linux/sspp deploy/linux/compose.yaml deploy/linux/compose.setup.yaml
        deploy/linux/lib/core.sh deploy/linux/lib/dependencies.sh deploy/linux/lib/lifecycle.sh
        deploy/linux/lib/lifecycle_state.py deploy/linux/fetch-docker.sh
        deploy/linux/docker-dependencies.tsv deploy/linux/docker-license-sources.tsv
    )
    sspp_regular "$root/SHA256SUMS"
    while IFS= read -r line || [[ -n $line ]]; do
        [[ $line =~ ^[[:xdigit:]]{64}\ [\ \*](\.\/)?([A-Za-z0-9_.][A-Za-z0-9_.+/-]*)$ ]] ||
            sspp_die 'The release checksum manifest contains an invalid entry.'
        member=${BASH_REMATCH[2]}
        [[ /$member/ != */../* && /$member/ != */./* && $member != SHA256SUMS &&
            -f $root/$member && ! -L $root/$member &&
            $(realpath -- "$root/$member") == "$root/$member" && ! -v "files[$member]" ]] ||
            sspp_die 'The release checksum manifest refers to an unsafe or duplicate path.'
        files[$member]=1
    done < "$root/SHA256SUMS"
    for member in "${required[@]}"; do
        [[ -v "files[$member]" ]] || sspp_die "Missing file from release checksum manifest: $member"
    done
    if [[ -e $root/conf/config.en.yaml.example || -L $root/conf/config.en.yaml.example ]]; then
        [[ -v 'files[conf/config.en.yaml.example]' ]] ||
            sspp_die 'The English configuration example is missing from the release checksum manifest.'
    fi
    if [[ -e $root/conf/config.schema.json || -L $root/conf/config.schema.json ]]; then
        [[ -v 'files[conf/config.schema.json]' ]] ||
            sspp_die 'The configuration schema is missing from the release checksum manifest.'
    fi
    if [[ -e $root/deploy/restart/agent.py || -L $root/deploy/restart/agent.py ]]; then
        [[ -v 'files[deploy/restart/agent.py]' ]] || sspp_die 'The restart agent is missing from the release checksum manifest.'
    fi
    if [[ -e $root/deploy/restart/file_agent.py || -L $root/deploy/restart/file_agent.py ]]; then
        [[ -v 'files[deploy/restart/file_agent.py]' ]] || sspp_die 'Missing file agent checksum.'
    fi
    for path in "$root"/deploy/linux/docker-licenses/*.txt; do
        [[ -e $path || -L $path ]] || continue
        member=${path#"$root"/}
        [[ -v "files[$member]" ]] || sspp_die 'A Docker license file is missing from the release checksum manifest.'
    done
    if [[ -e $root/images/sspp-images.tar || -L $root/images/sspp-images.tar ]]; then
        [[ -v 'files[images/sspp-images.tar]' && -v 'files[images/identities.env]' ]] ||
            sspp_die 'The image archive and its identities must be present in the release checksum manifest.'
    fi
    (cd -- "$root" && sha256sum --check --strict --status SHA256SUMS) ||
        sspp_die 'The release checksum verification failed.'
}

sspp_release_meta() {
    local release=$1
    local -A metadata
    sspp_regular "$release/VERSION"
    SSPP_RELEASE_VERSION=$(<"$release/VERSION")
    [[ $SSPP_RELEASE_VERSION =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,79}$ ]] ||
        sspp_die 'The release version is invalid.'
    sspp_read_env "$release/release.env" metadata
    [[ ${#metadata[@]} == 2 && ${metadata[APP_IMAGE]:-} =~ ^[A-Za-z0-9][A-Za-z0-9_./:@-]+$ &&
        ${metadata[PROXY_IMAGE]:-} =~ ^[A-Za-z0-9][A-Za-z0-9_./:@-]+$ ]] ||
        sspp_die 'release.env must specify the prebuilt APP_IMAGE and PROXY_IMAGE.'
    SSPP_APP_IMAGE=${metadata[APP_IMAGE]}
    SSPP_PROXY_IMAGE=${metadata[PROXY_IMAGE]}
    export SSPP_APP_IMAGE SSPP_PROXY_IMAGE
}

sspp_stage_release() (
    local package release stage digest archive before
    package=$(realpath -e -- "$1") || sspp_die 'The release package directory does not exist.'
    [[ -d $package ]] || sspp_die 'Expand the release package into a directory first.'
    sspp_verify_bundle "$package"
    sspp_release_meta "$package"
    release=$SSPP_RELEASES/$SSPP_RELEASE_VERSION
    digest=$(sha256sum -- "$package/SHA256SUMS") || exit 1
    digest=${digest%% *}
    if [[ -e $release || -L $release ]]; then
        [[ -d $release && ! -L $release ]] || sspp_die 'The existing release path is invalid.'
        sspp_managed_file "$release/.bundle-sha256" 0077
        [[ $(<"$release/.bundle-sha256") == "$digest" ]] ||
            sspp_die 'This version already refers to a different release package.'
    fi
    archive=$package/images/sspp-images.tar
    sspp_prepare_images "$archive"
    if [[ ! -d $release ]]; then
        stage=$(mktemp -d "$SSPP_RELEASES/.staging.XXXXXX") || exit 1
        trap 'rm -rf -- "$stage"' EXIT
        for before in VERSION release.env .env.example conf/config.yaml.example \
            deploy/linux/sspp deploy/linux/compose.yaml deploy/linux/compose.setup.yaml \
            deploy/linux/lib/core.sh deploy/linux/lib/dependencies.sh \
            deploy/linux/lib/lifecycle.sh deploy/linux/lib/lifecycle_state.py \
            deploy/linux/fetch-docker.sh deploy/linux/docker-dependencies.tsv \
            deploy/linux/docker-license-sources.tsv; do
            install -D -m 0644 -- "$package/$before" "$stage/$before" || exit 1
        done
        for before in conf/config.en.yaml.example conf/config.schema.json; do
            if [[ -f $package/$before ]]; then
                install -D -m 0644 -- "$package/$before" "$stage/$before" || exit 1
            fi
        done
        for before in "$package"/deploy/linux/docker-licenses/*.txt; do
            [[ -f $before ]] || continue
            install -D -m 0644 -- "$before" "$stage/${before#"$package"/}" || exit 1
        done
        if [[ -f $package/deploy/restart/agent.py ]]; then
            install -D -m 0644 -- "$package/deploy/restart/agent.py" "$stage/deploy/restart/agent.py" || exit 1
        fi
        if [[ -f $package/deploy/restart/file_agent.py ]]; then
            install -D -m 0644 -- "$package/deploy/restart/file_agent.py" "$stage/deploy/restart/file_agent.py" || exit 1
        fi
        if [[ -f $archive ]]; then
            install -D -m 0644 -- "$package/images/identities.env" "$stage/images/identities.env" || exit 1
        fi
        chmod 0755 -- "$stage/deploy/linux/sspp" || exit 1
        printf '%s\n' "$digest" > "$stage/.bundle-sha256" || exit 1
        mv -T -- "$stage" "$release" || exit 1
    fi
    printf '%s\n' "$release"
)

sspp_image_platform() {
    docker image inspect --format '{{.Os}}/{{.Architecture}}' -- "$1" 2>/dev/null
}

sspp_prepare_images() {
    local archive=$1 arch image
    local -A image_ids
    case $(uname -m) in
        x86_64|amd64) arch=amd64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) sspp_die 'Prebuilt releases are available for x86-64 and ARM64.' ;;
    esac
    if [[ $SSPP_APP_IMAGE == sspp-offline/* || $SSPP_PROXY_IMAGE == sspp-offline/* ]]; then
        [[ -f $archive ]] || sspp_die 'The offline bundle must include its image archive.'
    fi
    if [[ -f $archive ]]; then
        [[ $SSPP_APP_IMAGE =~ ^sspp-offline/app:[A-Za-z0-9_.-]+-${arch}-[a-f0-9]{64}$ &&
            $SSPP_PROXY_IMAGE =~ ^sspp-offline/proxy:[A-Za-z0-9_.-]+-${arch}-[a-f0-9]{64}$ ]] ||
            sspp_die 'The offline release image references must include the build architecture and full image IDs.'
        sspp_offline_identities "$(dirname -- "$archive")/identities.env" image_ids
        if ! sspp_image_id_matches "$SSPP_APP_IMAGE" "${image_ids[APP_CONFIG_ID]}" "${image_ids[APP_MANIFEST_ID]}" ||
            ! sspp_image_id_matches "$SSPP_PROXY_IMAGE" "${image_ids[PROXY_CONFIG_ID]}" "${image_ids[PROXY_MANIFEST_ID]}"; then
            docker load --input "$archive" >&2 || sspp_die 'Could not load the bundled images.'
        fi
        sspp_image_id_matches "$SSPP_APP_IMAGE" "${image_ids[APP_CONFIG_ID]}" "${image_ids[APP_MANIFEST_ID]}" &&
            sspp_image_id_matches "$SSPP_PROXY_IMAGE" "${image_ids[PROXY_CONFIG_ID]}" "${image_ids[PROXY_MANIFEST_ID]}" ||
            sspp_die 'The loaded images do not match the release identities.'
    fi
    for image in "$SSPP_APP_IMAGE" "$SSPP_PROXY_IMAGE"; do
        if ! sspp_image_platform "$image" >/dev/null; then
            [[ ! -f $archive ]] || sspp_die 'A required image is missing from the bundled image archive.'
            docker pull --platform "linux/$arch" -- "$image" >&2 || sspp_die "Could not retrieve image $image"
        fi
        [[ $(sspp_image_platform "$image") == "linux/$arch" ]] ||
            sspp_die "Image platform does not match this Linux host: $image"
    done
}

sspp_image_id() {
    docker image inspect --format '{{.Id}}' -- "$1" 2>/dev/null
}

sspp_offline_identities() {
    local path=$1 target=$2 field
    local -n identities=$target
    sspp_read_env "$path" "$target"
    [[ ${#identities[@]} == 4 ]] || sspp_die 'The offline image identity file is invalid.'
    for field in APP_CONFIG_ID APP_MANIFEST_ID PROXY_CONFIG_ID PROXY_MANIFEST_ID; do
        [[ ${identities[$field]:-} =~ ^sha256:[a-f0-9]{64}$ ]] ||
            sspp_die 'The offline image identity file is invalid.'
    done
    local suffix
    suffix=sha256:${SSPP_APP_IMAGE##*-}
    [[ $suffix == "${identities[APP_CONFIG_ID]}" || $suffix == "${identities[APP_MANIFEST_ID]}" ]] ||
        sspp_die 'The offline application image tag does not match the release identities.'
    suffix=sha256:${SSPP_PROXY_IMAGE##*-}
    [[ $suffix == "${identities[PROXY_CONFIG_ID]}" || $suffix == "${identities[PROXY_MANIFEST_ID]}" ]] ||
        sspp_die 'The offline proxy image tag does not match the release identities.'
}

sspp_image_id_matches() {
    local actual
    actual=$(sspp_image_id "$1") && [[ $actual == "$2" || $actual == "$3" ]]
}

sspp_release_app_image() (
    sspp_release_meta "$1"
    sspp_pin_offline_images "$1" || return
    printf '%s\n' "$SSPP_APP_IMAGE"
)

sspp_require_release() {
    [[ -L $SSPP_CURRENT ]] || sspp_die 'No active release. Run install first.'
    SSPP_ACTIVE_RELEASE=$(realpath -e -- "$SSPP_CURRENT") || sspp_die 'The current release path is invalid.'
    [[ $(dirname -- "$SSPP_ACTIVE_RELEASE") == "$SSPP_RELEASES" && -d $SSPP_ACTIVE_RELEASE ]] ||
        sspp_die 'The current release must be in the installation releases directory.'
    sspp_release_meta "$SSPP_ACTIVE_RELEASE"
}

sspp_activate_release() {
    local release=$1 next=$SSPP_PREFIX/.current.new
    [[ $release == "$SSPP_RELEASES/"* && -d $release && ! -L $release &&
        ( ! -e $SSPP_CURRENT || -L $SSPP_CURRENT ) ]] || return 1
    ln -sfnT -- "releases/$(basename -- "$release")" "$next" || return
    mv -Tf -- "$next" "$SSPP_CURRENT" || return
    ln -sfnT -- ../current/deploy/linux/sspp "$SSPP_PREFIX/bin/sspp" || return
    SSPP_ACTIVE_RELEASE=$release
}

sspp_compose_base() (
    local release=$1 template=$2 project=$3 unit dropin
    local -a files=(-f "$release/deploy/linux/$template")
    shift 3
    sspp_runtime
    sspp_release_meta "$release"
    sspp_pin_offline_images "$release" || return
    export SSPP_ENV_FILE SSPP_TLS_DIR SSPP_LDAP_CA_DIR SSPP_DATA_DIR
    export SSPP_COMPOSE_CONFIG_FILE=${SSPP_CANDIDATE_CONFIG:-$SSPP_CONFIG_FILE}
    if [[ $template == compose.yaml && -n ${SSPP_RESTART_OVERLAY:-} && -f $release/deploy/restart/agent.py &&
        ( -e $SSPP_RESTART_OVERLAY || -L $SSPP_RESTART_OVERLAY ) ]]; then
        [[ ! -L $SSPP_RESTART_STATE && ! -L $SSPP_RESTART_DIR && -d $SSPP_RESTART_DIR ]] ||
            sspp_die 'The restart socket directory is not trusted.'
        sspp_trusted_directory "$SSPP_RESTART_STATE" yes
        sspp_trusted_directory "$SSPP_RESTART_DIR" yes
        sspp_managed_file "$SSPP_RESTART_OVERLAY" 0077
        files+=(-f "$SSPP_RESTART_OVERLAY")
        export SSPP_RESTART_DIR
        if sspp_release_has_file_agent "$release" && unit=$(sspp_restart_unit_name); then
            dropin=$(sspp_restart_file_dropin_path "$unit")
            if [[ -f $dropin && ! -L $dropin && ! -L ${dropin%/*} ]] && sspp_file_mode_enabled; then
                export SSPP_RUNTIME_RESTART_SOCKET=/run/sspp-restart/control.sock
            fi
        fi
    fi
    sspp_check_project_owner "$project" || return
    docker compose --project-directory "$SSPP_PREFIX" --project-name "$project" --env-file /dev/null \
        "${files[@]}" "$@"
)

sspp_check_project_owner() {
    local containers record
    containers=$(docker ps -a --filter "label=com.docker.compose.project=$1" \
        --format '{{.ID}} {{.Label "com.docker.compose.project.working_dir"}}') || return
    while IFS= read -r record; do
        [[ -n $record ]] || continue
        [[ ${record#* } == "$SSPP_PREFIX" ]] ||
            sspp_die "A Docker container already uses Compose project $1 outside this installation."
    done <<< "$containers"
}

sspp_pin_offline_images() {
    local release=$1
    local -A image_ids
    [[ $SSPP_APP_IMAGE == sspp-offline/* || $SSPP_PROXY_IMAGE == sspp-offline/* ]] || return 0
    sspp_offline_identities "$release/images/identities.env" image_ids
    SSPP_APP_IMAGE=$(sspp_resolve_offline_image "${image_ids[APP_CONFIG_ID]}" "${image_ids[APP_MANIFEST_ID]}") || return
    SSPP_PROXY_IMAGE=$(sspp_resolve_offline_image "${image_ids[PROXY_CONFIG_ID]}" "${image_ids[PROXY_MANIFEST_ID]}") || return
}

sspp_resolve_offline_image() {
    local identity
    for identity in "$@"; do
        if sspp_image_id_matches "$identity" "$identity" "$identity"; then
            printf '%s\n' "$identity"
            return
        fi
    done
    sspp_die 'A verified offline image is unavailable. Run install again with the original offline bundle.'
}

sspp_release_compose() {
    local release=$1
    shift
    sspp_compose_base "$release" compose.yaml "$SSPP_PROJECT_NAME" "$@"
}

sspp_compose() {
    sspp_require_release
    sspp_release_compose "$SSPP_ACTIVE_RELEASE" "$@"
}

sspp_setup_compose() {
    local release=$1
    shift
    sspp_compose_base "$release" compose.setup.yaml "$SSPP_PROJECT_NAME-setup" "$@"
}

sspp_restart_unit_name() {
    systemd-escape --path --template=sspp-restart@.service -- "$SSPP_PREFIX"
}

sspp_restart_file_dropin_path() {
    printf '%s/%s.d/10-sspp-file-config.conf\n' "${SSPP_SYSTEMD_UNITS:-/etc/systemd/system}" "$1"
}

sspp_file_mode_enabled() {
    local -A mode_env
    sspp_managed_file "$SSPP_ENV_FILE" 0077
    sspp_read_env "$SSPP_ENV_FILE" mode_env
    [[ ${mode_env[SSPP_FILE_CONFIG]:-0} == 1 && ${mode_env[SSPP_MANAGED_CONFIG]:-0} != 1 ]]
}

sspp_release_has_file_agent() {
    [[ -f $1/deploy/restart/agent.py && ! -L $1/deploy/restart/agent.py &&
        -f $1/deploy/restart/file_agent.py && ! -L $1/deploy/restart/file_agent.py ]] &&
        grep -qxF 'sspp_restart_file_dropin() {' "$1/deploy/linux/sspp"
}

sspp_restart_agent_sync() {
    local release=$1 unit dropin action=restart
    [[ -n ${SSPP_RESTART_OVERLAY:-} && -f $SSPP_RESTART_OVERLAY ]] || return 0
    [[ ${SSPP_LC_AGENT_PAUSED:-no} != yes ]] || return 0
    [[ -f $release/deploy/restart/agent.py ]] || action=stop
    if ! unit=$(sspp_restart_unit_name); then
        sspp_note 'Could not locate the optional restart agent. Check restart-control status.'
        return
    fi
    dropin=$(sspp_restart_file_dropin_path "$unit")
    if [[ -f $dropin && ! -L $dropin && ! -L ${dropin%/*} ]] &&
        ! { sspp_release_has_file_agent "$release" && sspp_file_mode_enabled; }; then
        action=stop
    fi
    if ! systemctl "$action" "$unit"; then
        sspp_note 'Could not update the optional restart agent. Check restart-control status.'
    fi
}

sspp_validate_config() {
    local release=$1
    shift
    sspp_release_compose "$release" run --rm --no-deps -T -e SSPP_MANAGED_CONFIG=0 app python manage.py doctor "$@"
}

sspp_start_impl() {
    local release=$1 database preflight_operation=verify
    shift
    sspp_managed_file "$SSPP_CONFIG_FILE" 0037
    sspp_validate_config "$release" || return
    sspp_release_compose "$release" run --rm --no-deps -T proxy nginx -t || return
    if [[ ${1:-} == --skip-migrate ]]; then
        preflight_operation=rollback
        shift
    else
        database=$(sspp_lc_database "$release") || return
        if [[ $database != none ]]; then
            sspp_release_compose "$release" run --rm --no-deps -T -e SSPP_MANAGED_CONFIG=0 app \
                python manage.py migrate --noinput || return
        fi
    fi
    if [[ ${1:-} == --preflight-version ]]; then
        sspp_lc_preflight "$release" "$preflight_operation" "$2" >/dev/null || return
        shift 2
    fi
    sspp_release_compose "$release" up -d --no-build --pull never --wait --wait-timeout 120 "$@" || return
    sspp_restart_agent_sync "$release"
}

sspp_valid_ca() {
    openssl x509 -inform PEM -in "$1" -noout >/dev/null 2>&1 &&
        openssl crl2pkcs7 -nocrl -certfile "$1" -out /dev/null 2>/dev/null
}

sspp_cert_pair_is_valid() {
    local crt=$1 key=$2 name=$3 check=$4 cert_public key_public match
    cert_public=$(openssl x509 -in "$crt" -pubkey -noout 2>/dev/null) &&
        key_public=$(openssl pkey -in "$key" -passin pass: -pubout 2>/dev/null) &&
        [[ $cert_public == "$key_public" ]] &&
        openssl x509 -in "$crt" -checkend 0 -noout >/dev/null 2>&1 &&
        match=$(LC_ALL=C openssl x509 -in "$crt" -noout "-check$check" "$name" 2>/dev/null) &&
        [[ $match == *' does match certificate' ]]
}

sspp_prepare_certificates() (
    local supplied_crt=$1 supplied_key=$2 ldap_ca=$3 allow_self_signed=$4
    local cert=$SSPP_TLS_DIR/server.crt key=$SSPP_TLS_DIR/server.key
    local ca=$SSPP_LDAP_CA_DIR/ca.pem temporary='' name authority san check
    trap '[[ -z $temporary ]] || rm -rf -- "$temporary"' EXIT
    authority=${SSPP_RUNTIME_HOME_URL#https://}
    authority=${authority%/}
    if [[ $authority == \[* ]]; then
        name=${authority%%]*}
        name=${name#\[}
        san=IP:$name
        check=ip
    else
        name=${authority%%:*}
        if [[ $name =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
            san=IP:$name
            check=ip
        else
            san=DNS:$name
            check=host
        fi
    fi
    if [[ -n $supplied_crt || -n $supplied_key ]]; then
        [[ -n $supplied_crt && -n $supplied_key ]] ||
            sspp_die 'Pass --tls-cert and --tls-key together.'
        sspp_regular "$supplied_crt"
        sspp_regular "$supplied_key"
        sspp_cert_pair_is_valid "$supplied_crt" "$supplied_key" "$name" "$check" ||
            sspp_die 'Provide an unexpired certificate covering HOME_URL and its matching unencrypted key.'
    fi
    if [[ -e $cert || -L $cert || -e $key || -L $key ]]; then
        sspp_managed_file "$cert" 0037
        sspp_managed_file "$key" 0037
        sspp_cert_pair_is_valid "$cert" "$key" "$name" "$check" ||
            sspp_die 'The installed HTTPS certificate or key needs attention.'
        if [[ -n $supplied_crt ]]; then
            cmp -s -- "$cert" "$supplied_crt" && cmp -s -- "$key" "$supplied_key" ||
                sspp_die 'The HTTPS files already exist. Replace them during planned certificate maintenance.'
        fi
    elif [[ -z $supplied_crt ]]; then
        [[ $SSPP_RUNTIME_HOST_IP == 127.* || $SSPP_RUNTIME_HOST_IP == ::1 || $allow_self_signed == yes ]] ||
            sspp_die 'Provide trusted HTTPS files or explicitly use --self-signed for this listener.'
        temporary=$(mktemp -d "$SSPP_TLS_DIR/.certificate.XXXXXX") || exit 1
        supplied_crt=$temporary/server.crt
        supplied_key=$temporary/server.key
        openssl req -x509 -nodes -newkey rsa:3072 -days 30 -subj "/CN=$name" \
            -addext "subjectAltName=$san" -keyout "$supplied_key" -out "$supplied_crt" >/dev/null 2>&1 ||
            sspp_die 'Could not create the HTTPS certificate.'
        sspp_note "Created a 30-day self-signed HTTPS certificate in $SSPP_TLS_DIR."
    fi
    if [[ ! -e $cert ]]; then
        install -m 0640 -o root -g 10001 -- "$supplied_crt" "$cert" || exit 1
        install -m 0640 -o root -g 10001 -- "$supplied_key" "$key" || exit 1
    fi
    if [[ -n $ldap_ca ]]; then
        sspp_regular "$ldap_ca"
        sspp_valid_ca "$ldap_ca" ||
            sspp_die 'Provide a PEM LDAP CA certificate or bundle.'
        if [[ -e $ca || -L $ca ]]; then
            sspp_managed_file "$ca" 0022
            cmp -s -- "$ldap_ca" "$ca" || sspp_die 'The LDAP CA file already exists.'
        else
            install -m 0644 -o root -g 10001 -- "$ldap_ca" "$ca" || exit 1
        fi
    fi
)

sspp_export_config() {
    local release=$1 app
    sspp_managed_file "$SSPP_CONFIG_FILE" 0037
    app=$(sspp_release_app_image "$release") || return
    docker run --rm -i --network none --pull never --read-only --cap-drop ALL --security-opt no-new-privileges \
        --mount "type=bind,source=$SSPP_CONFIG_FILE,target=/run/sspp/config.yaml,readonly" \
        "$app" python - <<'PY'
import sys
import yaml


def redact(value, schema, ancestors=frozenset()):
    if id(value) in ancestors:
        return "<redacted>"
    ancestors = ancestors | {id(value)}
    if isinstance(value, dict):
        schema = schema if isinstance(schema, dict) else {}
        return {
            key if key in schema else f"<field-{index}>": redact(item, schema.get(key), ancestors)
            for index, (key, item) in enumerate(value.items(), 1)
        }
    if isinstance(value, list):
        return [redact(item, None, ancestors) for item in value]
    return "<redacted>"


try:
    with open("conf/config.yaml.example", encoding="utf-8") as stream:
        schema = yaml.load(stream, Loader=yaml.BaseLoader)
    with open("/run/sspp/config.yaml", encoding="utf-8") as stream:
        document = yaml.load(stream, Loader=yaml.BaseLoader)
    print(yaml.safe_dump(redact(document, schema), sort_keys=False, allow_unicode=True), end="")
except (OSError, ValueError, yaml.YAMLError, RecursionError):
    sys.exit("Could not export the configuration.")
PY
}
