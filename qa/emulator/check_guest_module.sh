#!/usr/bin/env bash
# Verify the module inside a disposable, booted Android emulator.
set -euo pipefail

adb=$1
serial=$2
module=$3
guest_module=/vendor/lib/modules/virtio_snd.ko
device=("$adb" -s "$serial")

if [[ ! "$serial" =~ ^emulator-[0-9]+$ ]]; then
    echo "Select a dedicated test emulator." >&2
    exit 1
fi
qemu=$(timeout 10 "${device[@]}" shell 'getprop ro.kernel.qemu; getprop ro.boot.qemu' | tr -d '\r')
if ! grep -Fxq 1 <<< "$qemu"; then
    echo "The selected Android device did not identify itself as an emulator." >&2
    exit 1
fi

wait_for_uid() {
    local uid=$1
    local deadline=$((SECONDS + 25))
    until [[ "$(timeout 4 "${device[@]}" shell id -u 2>/dev/null | tr -d '\r' || true)" == "$uid" ]]; do
        if (( SECONDS >= deadline )); then
            echo "The guest ADB did not switch to UID $uid." >&2
            return 1
        fi
        sleep 1
    done
}

restore_shell() {
    timeout 10 "${device[@]}" unroot && wait_for_uid 2000
}
trap 'restore_shell || true' EXIT
timeout 10 "${device[@]}" root
wait_for_uid 0
if ! timeout 10 "${device[@]}" shell test -d /sys/module/virtio_snd; then
    echo "The guest kernel did not load virtio_snd." >&2
    exit 1
fi
read -r expected_hash _ < <(sha256sum "$module")
actual=$(timeout 10 "${device[@]}" shell sha256sum "$guest_module" | tr -d '\r')
printf '%s\n' "$actual"
if [[ "$actual" != "$expected_hash "* ]]; then
    echo "The guest did not mount the expected VirtIO module." >&2
    exit 1
fi
restore_shell
trap - EXIT
printf '%s\n' 'Loaded VirtIO module and mounted SHA-256 match. ADB shell restored.'
