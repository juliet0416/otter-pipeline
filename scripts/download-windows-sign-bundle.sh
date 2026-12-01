#!/usr/bin/env bash
set -euo pipefail

tag="${TAG:?release tag is required}"
expected="${BUNDLE_SHA256:?staged bundle checksum is required}"
name="win-sign-bundle-${tag}.tgz"
url="https://cdn.ottermind.ai/electron/signing-staging/${tag}/${name}"
mkdir -p bundle

verified() {
  printf '%s  %s\n' "$expected" "$1" | sha256sum --check --status
}

for attempt in 1 2 3; do
  echo "Downloading ${url} (attempt ${attempt}/3)"
  if timeout --kill-after=10s 600s curl -fL --connect-timeout 20 --retry 2 --retry-delay 5 \
    -o "bundle/${name}.part" "$url" && verified "bundle/${name}.part"; then
    mv "bundle/${name}.part" "bundle/${name}"
    exit 0
  fi
  rm -f "bundle/${name}.part"
  sleep "$((attempt * 10))"
done

echo 'CDN download failed verification or timed out; downloading the Actions artifact'
fallback=$(mktemp -d)
trap 'rm -rf "$fallback"' EXIT
GH_TOKEN="$PIPELINE_GH_TOKEN" timeout 900s gh run download "$GITHUB_RUN_ID" \
  -R "$GITHUB_REPOSITORY" --name "win-sign-bundle-${tag}" --dir "$fallback"
if ! verified "${fallback}/${name}"; then
  echo 'Windows sign bundle checksum mismatch' >&2
  exit 1
fi
mv "${fallback}/${name}" "bundle/${name}"
