#!/usr/bin/env bash
set -euo pipefail

script="$(realpath "$(dirname "$0")/recovery-ota-build.sh")"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p QuantumROM/targets/c2s runner
printf '{"models":["SM-N985F","SM-N986B"]}\n' > QuantumROM/targets/c2s/device.json
printf '{"root":"test"}\n' > runner/sleepyhead-ota-public-root.json
cat > build.sh <<'BUILD'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$@" > arguments
mkdir -p "out/target/$TARGET"
if [[ " $* " == *' --ota-source-build '* ]]; then
  printf 'test candidate\n' > "out/target/$TARGET/sample_UNSIGNED.zip"
else
  printf 'test base %s\n' "$TARGET" > "out/target/$TARGET/sample_$TARGET.zip"
fi
BUILD
chmod +x build.sh

age-keygen -o fixture.agekey
export OTA_CANDIDATE_RECIPIENT="$(age-keygen -y fixture.agekey)"
export RUNNER_TEMP="$work/runner" TARGET=c2s OTA_MODEL=SM-N985F
export SOURCE_REF=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export OTA_BASE_REVISION=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
root_pin="$(sha256sum runner/sleepyhead-ota-public-root.json | cut -d' ' -f1)"
export OTA_ROOT_SHA256="$root_pin"

expect_error() {
  local message="$1"; shift
  if "$@" > log 2>&1; then
    printf 'Unexpected success. Expected %s\n' "$message" >&2
    exit 1
  fi
  grep -F "$message" log
  test ! -e arguments
}
expect_error 'exact Samsung model' env OTA_MODEL=SM-G780F bash "$script"
expect_error 'different, full commit' env OTA_BASE_REVISION="$SOURCE_REF" bash "$script"
expect_error 'does not match the approved SHA-256' env \
  OTA_ROOT_SHA256=0000000000000000000000000000000000000000000000000000000000000000 bash "$script"

bash "$script"
grep -Fx 'SM-N985F' arguments
grep -Fx -- '--ota-source-build' arguments
grep -Fx -- "$OTA_BASE_REVISION" arguments
grep -Fx -- '--ota-tuf-root' arguments
grep -Fx -- "$OTA_ROOT_SHA256" arguments
test "$(find runner/ota-candidate -type f | wc -l)" -eq 1
age --decrypt --identity fixture.agekey runner/ota-candidate/sample_UNSIGNED.zip.age | \
  cmp - out/target/c2s/sample_UNSIGNED.zip
rm -- arguments
expect_error 'stale unsigned packages' bash "$script"


rm -- out/target/c2s/sample_UNSIGNED.zip
for model in r8s x1s y2s z3s c1s c2s; do
  TARGET="$model" bash "$script" base
  grep -Fx "$model" arguments
  grep -Fx -- '--ota-tuf-root' arguments
  ! grep -Fx -- '--ota-source-build' arguments
  age --decrypt --identity fixture.agekey "runner/ota-base/sample_$model.zip.age" | \
    cmp - "out/target/$model/sample_$model.zip"
done
