#!/usr/bin/env bash
set -euo pipefail

repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd -- "$repo_dir"

lab_root=$(mktemp -d /tmp/sspp-linux-lab.XXXXXX)
trap 'rm -rf -- "$lab_root"' EXIT
(
  cd -- "$lab_root"
  apt-get download slapd libldap2 libltdl7 redis-server redis-tools libjemalloc2 liblzf1
  for package in ./*.deb; do
    dpkg-deb -x "$package" .
  done
)

multiarch=$(dpkg-architecture -qDEB_HOST_MULTIARCH)
PATH="$lab_root/usr/bin:$PATH" LD_LIBRARY_PATH="$lab_root/usr/lib/$multiarch" \
  python -B -m tests.lab.redis_concurrency

PATH="$lab_root/usr/bin:$PATH" LD_LIBRARY_PATH="$lab_root/usr/lib/$multiarch" SSPP_SLAPD_ROOT="$lab_root" \
  python -B -m django test \
  tests.lab.openldap_integration tests.lab.multirealm tests.lab.oidc_portal \
  tests.lab.office_portal tests.lab.webhook_receiver tests.lab.expiry_delivery \
  tests.lab.scope_integration \
  --settings=tests.settings --verbosity=2

postgres_image=public.ecr.aws/docker/library/postgres:16-alpine
if ! docker image inspect "$postgres_image" >/dev/null 2>&1; then
  docker pull "$postgres_image"
fi
python -B -m tests.lab.postgres_control
