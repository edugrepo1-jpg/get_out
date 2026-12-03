#!/usr/bin/env bash
set -euo pipefail

case "$TARGET" in
  r8s|x1s|y2s|z3s|c1s|c2s) ;;
  *) echo "::error::Select a single OTA target." >&2; exit 1 ;;
esac
if [[ ! "$OTA_MODEL" =~ ^SM-[A-Z0-9]+$ ]] ||
   ! jq -e --arg model "$OTA_MODEL" '.models | index($model) != null' \
        "QuantumROM/targets/$TARGET/device.json" >/dev/null; then
  echo "::error::Select an exact Samsung model in the target's device.json." >&2
  exit 1
fi
if [[ ! "$SOURCE_REF" =~ ^[a-f0-9]{40}$ || ! "$OTA_BASE_REVISION" =~ ^[a-f0-9]{40}$ ||
      "$OTA_BASE_REVISION" == "$SOURCE_REF" ]]; then
  echo "::error::OTA_BASE_REVISION must be the different, full commit of the installed base." >&2
  exit 1
fi
if [[ ! "$OTA_ROOT_SHA256" =~ ^[a-f0-9]{64}$ || ! "$OTA_CANDIDATE_RECIPIENT" =~ ^age1[0-9a-z]{58}$ ]]; then
  echo "::error::Configure the approved TUF root SHA-256 and the offline station's public age recipient." >&2
  exit 1
fi

root="$RUNNER_TEMP/sleepyhead-ota-public-root.json"
if [[ "${1:-}" == prepare ]]; then
  curl --fail --silent --show-error --proto '=https' --max-time 25 --max-filesize 65536 \
    https://sleepyhead-ota-metadata.pages.dev/metadata/1.root.json -o "$root"
fi
if ! printf '%s  %s\n' "$OTA_ROOT_SHA256" "$root" | sha256sum --check --status; then
  echo "::error::The OTA root does not match the approved SHA-256." >&2
  exit 1
fi
if [[ "${1:-}" == prepare ]]; then exit 0; fi

destination="out/target/$TARGET"
if [[ -d "$destination" ]] && compgen -G "$destination/*_UNSIGNED.zip" >/dev/null; then
  echo "::error::Remove stale unsigned packages from this run's build directory." >&2
  exit 1
fi
./build.sh "$OTA_MODEL" erofs --zip --kernel --ota-model "$OTA_MODEL" \
  --ota-source-build "$OTA_BASE_REVISION" --ota-tuf-root "$root" --ota-tuf-sha256 "$OTA_ROOT_SHA256"

shopt -s nullglob
packages=("$destination"/*_UNSIGNED.zip)
if (( ${#packages[@]} != 1 )) || [[ ! -f "${packages[0]}" || -L "${packages[0]}" ]]; then
  echo "::error::Build did not produce exactly one unsigned recovery OTA ZIP." >&2
  exit 1
fi
mkdir -p "$RUNNER_TEMP/ota-candidate"
age --encrypt --recipient "$OTA_CANDIDATE_RECIPIENT" \
  --output "$RUNNER_TEMP/ota-candidate/${packages[0]##*/}.age" "${packages[0]}"
