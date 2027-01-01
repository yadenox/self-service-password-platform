#!/usr/bin/env bash

# The command dispatcher has already acquired the installation lock.
SSPP_STATE_HELPER=$(realpath -m -- "$(dirname -- "${BASH_SOURCE[0]}")/lifecycle_state.py")

sspp_lc_state() {
    local release=$1 work=$2 mode=$3 archive=$4 image source
    local -a archive_mount=()
    shift 4
    for source in "$SSPP_PREFIX" "$work" "$SSPP_STATE_HELPER" "$archive"; do
        [[ $source != *,* && $source != *[[:cntrl:]]* ]] || sspp_die 'A backup path contains unsupported characters.'
    done
    image=$(sspp_release_app_image "$release") || return
    if [[ -n $archive ]]; then
        archive_mount=(--mount "type=bind,source=$archive,target=/archive.tar.gz,readonly")
    fi
    docker run --rm --network none --pull never --read-only --user 0:0 --cap-drop ALL \
        --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER --security-opt no-new-privileges \
        --mount "type=bind,source=$SSPP_PREFIX,target=/installation$mode" \
        --mount "type=bind,source=$work,target=/work" \
        --mount "type=bind,source=$SSPP_STATE_HELPER,target=/lifecycle_state.py,readonly" \
        "${archive_mount[@]}" --entrypoint python "$image" /lifecycle_state.py "$@"
}

sspp_lc_database() {
    # Let Compose supply the exact process environment used by the app. Never source .env.
    sspp_release_compose "$1" run --rm --no-deps -T --user 0:0 --entrypoint python app -c '
import hashlib
import json
import os
import sys
from pathlib import PurePosixPath

from utils.config.config_manager import ConfigManager, ConfigurationError
from utils.config.django_runtime import build_runtime_settings


def current_database_target(config):
    from utils.config.django_runtime import _bool, _cache, _control_settings, _text

    control = config.get("control", {})
    if not isinstance(control, dict):
        raise ConfigurationError("control", "Expected a mapping.")
    if _bool(config, "control.enabled", False):
        database = control.get("database")
        if not isinstance(database, dict):
            raise ConfigurationError("control.database", "Expected a mapping.")
        fields = ("engine", "name", "host", "port", "user")
        target = ConfigManager()
        target._config = {"control": {"enabled": True, "database": {
            field: database[field] for field in fields if field in database
        }}}
        return _control_settings(target, {}, {})["DATABASES"]["default"]

    if not isinstance(config.get("cache", {}), dict):
        raise ConfigurationError("cache", "Expected a mapping.")
    backend = _text(config, "cache.backend", "memory").lower()
    if backend == "database":
        return _cache(config, False, {})["DATABASES"]["default"]
    if backend in ("memory", "redis", "file"):
        return {}
    raise ConfigurationError("cache.backend", "Unknown cache backend.")


try:
    config = ConfigManager()
    config.load_config(os.environ["APP_CONFIG_FILE"])
    if sys.argv[1] == "restore-current":
        database = current_database_target(config)
    else:
        config.validate()
        database = build_runtime_settings(config, os.environ)["DATABASES"]["default"]
    engine = database.get("ENGINE")
    if engine == "django.db.backends.postgresql":
        target = [str(database.get(field, "")) for field in ("HOST", "PORT", "NAME", "USER")]
        print("postgresql:" + hashlib.sha256(json.dumps(target).encode()).hexdigest())
    elif engine == "django.db.backends.sqlite3":
        name = str(database["NAME"])
        path = PurePosixPath(name).relative_to("/var/lib/sspp")
        if not path.parts or ".." in path.parts or any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError
        print("sqlite:" + path.as_posix())
    elif engine in (None, "", "django.db.backends.dummy"):
        print("none")
    else:
        raise ValueError
except ConfigurationError as error:
    sys.exit(f"Unable to validate the installation configuration ({error.field}).")
except (KeyError, TypeError, ValueError):
    sys.exit("Use a supported database. Store a persistent SQLite database under /var/lib/sspp.")
' "${2:-validate}"
}

sspp_lc_preflight() {
    local release=$1 operation=$2 expected=${3:-}
    # Parse the report inside the target image. The installer does not require host Python.
    sspp_release_compose "$release" run --rm --no-deps -T app python -c '
import io
import json
import sys
from pathlib import Path

import django
from django.conf import settings
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError

operation, expected = sys.argv[1:]
django.setup()
if "managed_config_preflight" in get_commands():
    args = ["--json"]
    if operation == "upgrade":
        args.append("--allow-uninitialized")
    if expected:
        args.extend(("--expected-version", expected))
    output = io.StringIO()
    try:
        call_command("managed_config_preflight", *args, stdout=output)
    except CommandError as error:
        sys.stderr.write(output.getvalue())
        sys.exit(str(error))
    report = json.loads(output.getvalue())
    version = report.get("published_version")
    if report.get("ok") is not True or type(version) is not int or version < 0:
        sys.exit("The managed configuration preflight returned an invalid result.")
    sys.stderr.write(output.getvalue())
elif operation == "rollback":
    # Installed releases that predate the command can use their own runtime validation.
    version = 0
    if getattr(settings, "SSPP_MANAGED_CONFIG", False):
        from django.db import connections, transaction
        from utils.config.managed_runtime import _read_published_config, _validate_revision

        database = connections["default"]
        if database.vendor == "sqlite":
            database.settings_dict["NAME"] = Path(database.settings_dict["NAME"]).as_uri() + "?mode=ro"
        with transaction.atomic():
            if database.vendor == "postgresql":
                with database.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
            published = _read_published_config()
            if published is not None:
                _validate_revision(published)
                version = published.version
else:
    sys.exit("The target release does not include managed_config_preflight.")
if expected and version != int(expected):
    sys.exit("The published configuration version changed during maintenance.")
print(version)
' "$operation" "$expected"
}

sspp_lc_target() {
    local version=$1 release
    [[ $version =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,79}$ ]] || sspp_die 'Invalid release version.'
    release=$SSPP_RELEASES/$version
    [[ -d $release && ! -L $release ]] || sspp_die "Release $version is not installed."
    sspp_managed_file "$release/VERSION" 0022
    [[ $(<"$release/VERSION") == "$version" ]] || sspp_die 'Installed release version does not match its directory.'
    printf '%s\n' "$release"
}

sspp_lc_running() {
    local release=$1 service containers
    for service in app proxy; do
        containers=$(sspp_release_compose "$release" ps --status running -q "$service") || return
        if [[ -n $containers ]]; then
            printf '%s\n' "$service"
        fi
    done
}

sspp_lc_pause_file_agent() {
    local unit dropin
    [[ -n ${SSPP_RESTART_OVERLAY:-} && -f $SSPP_RESTART_OVERLAY ]] || return 0
    unit=$(sspp_restart_unit_name) || return
    dropin=$(sspp_restart_file_dropin_path "$unit")
    [[ -f $dropin && ! -L $dropin && ! -L ${dropin%/*} ]] &&
        cmp -s -- "$dropin" <(sspp_restart_file_dropin) || return 0
    sspp_lc_file_agent_idle
    SSPP_LC_AGENT_PAUSED=yes
    if systemctl is-active --quiet "$unit"; then SSPP_LC_AGENT_WAS_ACTIVE=yes; fi
    # Wait for the file agent to settle before taking or applying a snapshot.
    systemctl stop "$unit" || return
    sspp_lc_file_agent_idle
}

sspp_lc_file_agent_idle() {
    local job="$SSPP_CONFIG_DIR/backups/.apply.json"
    [[ -e $job || -L $job ]] || return 0
    sspp_managed_file "$job" 0077
    if grep -Eq '"state": "(applying|recovering)"' "$job"; then
        sspp_die 'A file configuration apply or recovery is in progress. Wait for the result before retrying maintenance.'
    fi
}

sspp_lc_begin() {
    umask 077
    local setup
    sspp_require_release
    sspp_managed_file "$SSPP_CONFIG_FILE" 0037
    [[ -d $SSPP_BACKUP_DIR && ! -L $SSPP_BACKUP_DIR ]] || sspp_die 'The backup directory is invalid.'
    sspp_trusted_directory "$SSPP_BACKUP_DIR" yes
    setup=$(docker ps -q --filter "label=com.docker.compose.project=$SSPP_PROJECT_NAME-setup") ||
        sspp_die 'Could not check for active setup containers.'
    [[ -z $setup ]] || sspp_die 'Finish and stop the setup service before using lifecycle commands.'
    SSPP_LC_OLD=$SSPP_ACTIVE_RELEASE
    SSPP_LC_NEXT=
    SSPP_LC_VERSION=$SSPP_RELEASE_VERSION
    SSPP_LC_WORK=$(mktemp -d -- "$SSPP_BACKUP_DIR/.lifecycle.XXXXXX") || sspp_die 'Could not create a temporary backup directory.'
    SSPP_LC_CHECKPOINT=
    SSPP_LC_STOPPED=no
    SSPP_LC_REVERT=none
    SSPP_LC_STARTED=no
    SSPP_LC_OUTPUT_STAGE=
    SSPP_LC_RUNNING=
    SSPP_LC_AGENT_PAUSED=no
    SSPP_LC_AGENT_WAS_ACTIVE=no
    trap 'sspp_lc_cleanup' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    sspp_lc_pause_file_agent || sspp_die 'Could not pause the file configuration agent for maintenance.'
    SSPP_LC_DB=$(sspp_lc_database "$SSPP_LC_OLD" "${1:-validate}") || sspp_die 'Could not determine the database configuration.'
    SSPP_LC_RUNNING=$(sspp_lc_running "$SSPP_LC_OLD") || sspp_die 'Could not check the current service state.'
}

sspp_lc_cleanup() {
    local status=$?
    trap - EXIT
    if [[ $status != 0 && $SSPP_LC_REVERT != none ]]; then
        if (sspp_lc_recover); then
            sspp_note "Returned to release $SSPP_LC_VERSION."
        else
            sspp_note 'Automatic rollback did not complete. Check the active release and service state.'
            if [[ -n $SSPP_LC_CHECKPOINT ]]; then
                sspp_note "The original snapshot is available at $SSPP_LC_CHECKPOINT"
            fi
        fi
    elif [[ $SSPP_LC_STOPPED == yes && -n $SSPP_LC_RUNNING ]]; then
        if ! (sspp_lc_resume --no-recreate >/dev/null); then
            sspp_note 'Could not restart the services that were running before maintenance.'
            status=1
        fi
    fi
    if [[ -n $SSPP_LC_OUTPUT_STAGE ]]; then
        rm -f -- "$SSPP_LC_OUTPUT_STAGE" || status=1
    fi
    if [[ ${SSPP_LC_WORK%/*} == "$SSPP_BACKUP_DIR" && ${SSPP_LC_WORK##*/} == .lifecycle.* ]]; then
        rm -rf -- "$SSPP_LC_WORK" || status=1
    fi
    if [[ $SSPP_LC_AGENT_WAS_ACTIVE == yes ]]; then
        (
            SSPP_LC_AGENT_PAUSED=no
            sspp_require_release
            sspp_restart_agent_sync "$SSPP_ACTIVE_RELEASE"
        ) || sspp_note 'Could not resume the file configuration agent. Check restart-control status.'
    fi
    exit "$status"
}

sspp_lc_stop() {
    SSPP_LC_STOPPED=yes
    sspp_release_compose "$SSPP_LC_OLD" stop proxy app >&2 || sspp_die 'Could not stop the services safely.'
}

sspp_lc_resume() {
    local -a running wait=(--wait --wait-timeout 120)
    mapfile -t running <<< "$SSPP_LC_RUNNING"
    # The proxy probe requires the app, which may have been stopped before maintenance.
    if [[ $SSPP_LC_RUNNING == proxy ]]; then wait=(); fi
    sspp_release_compose "$SSPP_LC_OLD" up -d "$1" --no-deps --no-build --pull never "${wait[@]}" "${running[@]}"
}

sspp_lc_default_snapshot() {
    printf '%s/sspp-%s-%s-%s.tar.gz\n' "$SSPP_BACKUP_DIR" "$SSPP_LC_VERSION" "$(date -u +%Y%m%dT%H%M%SZ)" "$BASHPID"
}

sspp_lc_output_path() {
    local destination=$1 parent filename
    parent=$(realpath -e -- "$(dirname -- "$destination")") || sspp_die 'The backup output directory does not exist.'
    [[ -d $parent ]] || sspp_die 'The backup output directory is invalid.'
    sspp_trusted_directory "$parent" yes
    filename=$(basename -- "$destination")
    [[ $filename == *.tar.gz && $filename != *[[:cntrl:]]* ]] || sspp_die 'Name the backup file with a .tar.gz extension.'
    destination=$parent/$filename
    [[ ! -e $destination && ! -L $destination ]] || sspp_die 'The backup output file already exists.'
    printf '%s\n' "$destination"
}

sspp_lc_capture() {
    local destination scope=$2 parent
    destination=$(sspp_lc_output_path "$1") || exit 1
    parent=${destination%/*}
    sspp_lc_state "$SSPP_LC_OLD" "$SSPP_LC_WORK" ,readonly '' capture "$SSPP_LC_VERSION" "$SSPP_LC_DB" "$scope" ||
        sspp_die 'Could not capture the installation backup.'
    SSPP_LC_OUTPUT_STAGE=$(mktemp -- "$parent/.sspp-backup.XXXXXX") || sspp_die 'Could not stage the output archive.'
    cp -- "$SSPP_LC_WORK/snapshot.tar.gz" "$SSPP_LC_OUTPUT_STAGE" &&
        chmod 0600 -- "$SSPP_LC_OUTPUT_STAGE" && sync -f -- "$SSPP_LC_OUTPUT_STAGE" &&
        mv -nT -- "$SSPP_LC_OUTPUT_STAGE" "$destination" && [[ ! -e $SSPP_LC_OUTPUT_STAGE ]] ||
        sspp_die 'Could not publish the archive without overwriting an existing file.'
    SSPP_LC_OUTPUT_STAGE=
    sync -f -- "$parent" || sspp_die 'Could not flush the backup directory.'
    SSPP_LC_CHECKPOINT=$destination
}

sspp_lc_prepare_recovery() {
    local scope=full
    if [[ $SSPP_LC_DB == postgresql:* ]]; then scope=config; fi
    sspp_lc_capture "$(sspp_lc_default_snapshot)" "$scope"
    sspp_note "Saved the pre-change snapshot to $SSPP_LC_CHECKPOINT"
    mkdir -m 0700 -- "$SSPP_LC_WORK/revert" || sspp_die 'Could not prepare rollback state.'
    sspp_lc_state "$SSPP_LC_OLD" "$SSPP_LC_WORK/revert" ,readonly "$SSPP_LC_CHECKPOINT" inspect >/dev/null ||
        sspp_die 'Could not verify the pre-change snapshot.'
}

sspp_lc_recover() {
    if [[ $SSPP_LC_STARTED == yes ]]; then
        sspp_release_compose "$SSPP_LC_NEXT" stop proxy app >&2 || return
    fi
    if [[ $SSPP_LC_REVERT == state ]]; then
        sspp_lc_state "$SSPP_LC_OLD" "$SSPP_LC_WORK/revert" '' '' apply || return
    fi
    sspp_activate_release "$SSPP_LC_OLD" || return
    if [[ -n $SSPP_LC_RUNNING ]]; then
        sspp_lc_resume --force-recreate >&2 || return
        if [[ $SSPP_LC_RUNNING != proxy ]]; then sspp_restart_agent_sync "$SSPP_LC_OLD"; fi
    fi
}

sspp_lc_compare_database() {
    local candidate=$1
    [[ $candidate == "$SSPP_LC_DB" ]] ||
        sspp_die 'The database type, SQLite path, or external PostgreSQL target does not match the current installation.'
}

sspp_lc_start_target() {
    local release=$1
    shift
    SSPP_LC_NEXT=$release
    sspp_activate_release "$release" || sspp_die 'Could not activate the target release.'
    SSPP_LC_STARTED=yes
    (sspp_start_impl "$release" "$@" --force-recreate) || sspp_die 'The requested release failed validation, migration, startup, or health checks.'
    SSPP_LC_REVERT=none
    SSPP_LC_STOPPED=no
}

sspp_backup() (
    local output='' scope=full
    while (($#)); do
        case $1 in
            --output) (($# >= 2)) && [[ -z $output && -n $2 ]] || sspp_die 'Pass one backup output file.'
                output=$2; shift 2 ;;
            --config-only) scope=config; shift ;;
            *) sspp_die 'Use backup [--output FILE] [--config-only].' ;;
        esac
    done
    sspp_lc_begin
    if [[ $SSPP_LC_DB == postgresql:* ]]; then
        [[ $scope == config ]] || sspp_die 'Use --config-only for external PostgreSQL. Back up the database separately.'
        sspp_note 'Only configuration and certificates will be backed up. External PostgreSQL data is excluded.'
    fi
    output=$(sspp_lc_output_path "${output:-$(sspp_lc_default_snapshot)}") || exit 1
    if [[ $SSPP_LC_DB == sqlite:* && $scope == full ]]; then sspp_lc_stop; fi
    sspp_lc_capture "$output" "$scope"
    printf '%s\n' "$SSPP_LC_CHECKPOINT"
)

sspp_lc_candidate_database() (
    local release=$1 staged=$2
    export SSPP_ENV_FILE=$staged/config/.env
    export SSPP_CONFIG_FILE=$staged/config/config.yaml
    export SSPP_CANDIDATE_CONFIG=$SSPP_CONFIG_FILE
    export SSPP_TLS_DIR=$staged/certs/https
    export SSPP_LDAP_CA_DIR=$staged/certs/ldap
    sspp_lc_database "$release"
)

sspp_restore() (
    local archive='' scope=full metadata release declared_database declared_scope actual_database
    local -a values
    while (($#)); do
        case $1 in
            --config-only) scope=config; shift ;;
            -*) sspp_die 'Use restore FILE [--config-only].' ;;
            *) [[ -z $archive ]] || sspp_die 'Pass one backup archive.'; archive=$1; shift ;;
        esac
    done
    [[ -n $archive && -f $archive && ! -L $archive ]] || sspp_die 'Provide a regular backup archive, without a symbolic link.'
    archive=$(realpath -e -- "$archive") || sspp_die 'The backup archive does not exist.'
    sspp_lc_begin restore-current
    metadata=$(sspp_lc_state "$SSPP_LC_OLD" "$SSPP_LC_WORK" ,readonly "$archive" inspect) ||
        sspp_die 'The backup did not pass archive and data verification.'
    mapfile -t values <<< "$metadata"
    ((${#values[@]} == 3)) || sspp_die 'The backup metadata is invalid.'
    release=$(sspp_lc_target "${values[0]}") || exit 1
    declared_database=${values[1]}
    declared_scope=${values[2]}
    [[ $scope == "$declared_scope" ]] || sspp_die 'The archive scope does not match --config-only. Use the scope selected during backup.'
    sspp_lc_compare_database "$declared_database"
    actual_database=$(sspp_lc_candidate_database "$release" "$SSPP_LC_WORK/extracted") ||
        sspp_die 'The restored configuration did not pass validation.'
    sspp_lc_compare_database "$actual_database"
    sspp_lc_stop
    sspp_lc_prepare_recovery
    SSPP_LC_REVERT=state
    sspp_lc_state "$SSPP_LC_OLD" "$SSPP_LC_WORK" '' '' apply || sspp_die 'Could not restore the snapshot.'
    sspp_lc_preflight "$release" rollback >/dev/null ||
        sspp_die 'Could not validate managed configuration from the restored snapshot.'
    sspp_lc_start_target "$release" --skip-migrate
    if [[ $declared_database == postgresql:* ]]; then
        sspp_note 'Restored configuration and certificates. External PostgreSQL data was not restored.'
    fi
)

sspp_upgrade() (
    local package='' acknowledge=no release database SSPP_LC_EXPECTED_VERSION
    while (($#)); do
        case $1 in
            --ack-external-db) acknowledge=yes ;;
            -*) sspp_die 'Use upgrade PACKAGE_DIR [--ack-external-db].' ;;
            *) [[ -z $package ]] || sspp_die 'Pass one expanded release directory.'; package=$1 ;;
        esac
        shift
    done
    [[ -n $package ]] || sspp_die 'Pass an expanded release directory.'
    sspp_lc_begin
    [[ $SSPP_LC_DB != postgresql:* || $acknowledge == yes ]] ||
        sspp_die 'Back up external PostgreSQL and confirm backward schema compatibility, then add --ack-external-db.'
    release=$(sspp_stage_release "$package") || sspp_die 'Could not prepare the release.'
    [[ $release != "$SSPP_LC_OLD" ]] || sspp_die 'This release is already active.'
    database=$(sspp_lc_database "$release") || sspp_die 'The target release could not validate the installed configuration.'
    sspp_lc_compare_database "$database"
    SSPP_LC_EXPECTED_VERSION=$(sspp_lc_preflight "$release" upgrade) ||
        sspp_die 'The target release could not validate the published managed configuration.'
    sspp_lc_stop
    sspp_lc_prepare_recovery
    sspp_lc_preflight "$release" upgrade "$SSPP_LC_EXPECTED_VERSION" >/dev/null ||
        sspp_die 'Managed configuration changed or failed validation before switching releases. Retry after checking the publication.'
    SSPP_LC_REVERT=state
    sspp_lc_start_target "$release" --preflight-version "$SSPP_LC_EXPECTED_VERSION"
)

sspp_rollback() (
    local version='' acknowledge=no release database SSPP_LC_EXPECTED_VERSION
    while (($#)); do
        case $1 in
            --ack-external-db) acknowledge=yes ;;
            -*) sspp_die 'Use rollback VERSION [--ack-external-db].' ;;
            *) [[ -z $version ]] || sspp_die 'Pass one installed release version.'; version=$1 ;;
        esac
        shift
    done
    [[ -n $version ]] || sspp_die 'Pass an installed release version.'
    sspp_lc_begin
    [[ $SSPP_LC_DB != postgresql:* || $acknowledge == yes ]] ||
        sspp_die 'Confirm the old release supports the external PostgreSQL schema, then add --ack-external-db.'
    release=$(sspp_lc_target "$version") || exit 1
    [[ $release != "$SSPP_LC_OLD" ]] || sspp_die 'This release is already active.'
    database=$(sspp_lc_database "$release") || sspp_die 'The target release could not validate the installed configuration.'
    sspp_lc_compare_database "$database"
    SSPP_LC_EXPECTED_VERSION=$(sspp_lc_preflight "$release" rollback) ||
        sspp_die 'The target release could not validate the published managed configuration.'
    sspp_lc_stop
    sspp_lc_preflight "$release" rollback "$SSPP_LC_EXPECTED_VERSION" >/dev/null ||
        sspp_die 'Managed configuration changed or failed validation before switching releases. Retry after checking the publication.'
    SSPP_LC_REVERT=release
    sspp_lc_start_target "$release" --skip-migrate --preflight-version "$SSPP_LC_EXPECTED_VERSION"
    sspp_note 'Kept the installed configuration and database. No migrations were run.'
)
