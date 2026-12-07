#!/usr/bin/env bash
#
# The FinTS job installs AqBanking at start with an exact apk version
# (fints.aqbankingVersion), and Alpine ships one AqBanking version per release branch.
# Renovate moves the image tag but knows nothing about the package pin, so an image bump
# leaves a pin the new branch no longer carries - and the job fails at 03:45 with
# "unable to select packages", not in CI. This runs the job's own install command in the
# job's own image, both taken from the rendered CronJob, so such a bump fails here and
# Renovate's auto-merge waits for the pin to be moved along.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"

rendered="$(helm template firefly-importer "$repo/apps/firefly-importer" \
  --namespace argocd \
  --values "$repo/tests/alert-rules/values.yaml" \
  --values "$here/values.yaml" \
  --show-only templates/firefly-importer-fints-cron.yaml)"

# The nightly CronJob is the first document carrying both an image and the install.
image="$(grep -m1 -oE 'image: "?[^" ]+' <<<"$rendered" | sed -E 's/image: "?//')"
install="$(grep -m1 -oE 'apk add [^|;&]+' <<<"$rendered" | sed -E 's/[[:space:]]+$//')"
if [[ -z "$image" || -z "$install" ]]; then
  echo "could not find the FinTS image or its apk install in the rendered chart" >&2
  exit 1
fi

echo "image:   $image"
echo "install: $install"
docker run --rm "$image" sh -c "$install && echo 'packages install'"
