#!/bin/sh
# J7 gate 1: induce REAL high disk usage on a REAL small filesystem and read
# back what df reports.
#
# Why a loopback filesystem: filling the actual root to 90% would take the
# machine down. A 64MB ext4 image is a genuine filesystem — df computes a
# genuine percentage from genuine block counts — so the watermark code is
# exercised against real measurements, not a mocked number.
#
# Runs in WSL as root (the app container is uid 10001 and cannot mount).
# Cleans up unconditionally.
set -e

IMG=/tmp/jgate.img
MNT=/tmp/jgate-mnt

cleanup() {
    umount "$MNT" 2>/dev/null || true
    rm -rf "$MNT" "$IMG"
}
trap cleanup EXIT

mkdir -p "$MNT"
dd if=/dev/zero of="$IMG" bs=1M count=64 2>/dev/null
mkfs.ext4 -q -F "$IMG"
# -m 0: drop the 5% root reserve so df's Use% tracks what we actually wrote.
tune2fs -m 0 "$IMG" >/dev/null 2>&1 || true
mount -o loop "$IMG" "$MNT"

echo "MOUNT_OK total_kb=$(df -P "$MNT" | awk 'NR==2 {print $2}')"

for TARGET in 65 72 85 93; do
    TOTAL=$(df -P "$MNT" | awk 'NR==2 {print $2}')
    USED=$(df -P "$MNT" | awk 'NR==2 {print $3}')
    NEED=$(( TOTAL * TARGET / 100 ))
    DELTA=$(( NEED - USED ))
    if [ "$DELTA" -gt 0 ]; then
        dd if=/dev/zero of="$MNT/fill-$TARGET" bs=1K count="$DELTA" 2>/dev/null || true
        sync
    fi
    ACTUAL=$(df -P "$MNT" | awk 'NR==2 {gsub(/%/,"",$5); print $5}')
    echo "MEASURED target=$TARGET actual_df_percent=$ACTUAL"
done

echo "PROBE_DONE"