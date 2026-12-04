#!/usr/bin/env bash
# Build the inxaos Omi CV1 pendant firmware: upstream tag + patches/*.patch, NCS v2.9.0.
# Runs inside ghcr.io/zephyrproject-rtos/ci:v0.27.4 (Zephyr SDK 0.17.0). Output: $OUT.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. <(grep -E '^[a-z_0-9]+=' "$HERE/UPSTREAM")
WORK=${WORK:-$PWD/_fw}; OUT=${OUT:-$PWD/_out}
mkdir -p "$WORK" "$OUT"
if [ ! -d "$WORK/omi/.git" ]; then
  git init -q "$WORK/omi"
  git -C "$WORK/omi" remote add origin "$repo"
  git -C "$WORK/omi" sparse-checkout set --cone omi/firmware
fi
git -C "$WORK/omi" fetch -q --depth 1 origin "refs/tags/$tag"
git -C "$WORK/omi" checkout -q -f FETCH_HEAD
test "$(git -C "$WORK/omi" rev-parse HEAD)" = "$commit"
git -C "$WORK/omi" -c user.email=ci@inxaos -c user.name=ci am -q --3way "$HERE"/patches/*.patch
FW=$WORK/omi/omi/firmware
KEY=$FW/bootloader/mcuboot/root-rsa-2048.pem
echo "$key_sha256  $KEY" | sha256sum -c -
grep -q "CONFIG_BT_DIS_FW_REV_STR=\"$version\"" "$FW/omi/omi.conf"
if [ ! -d "$WORK/ncs/.west" ]; then
  west init -m https://github.com/nrfconnect/sdk-nrf --mr "$ncs" "$WORK/ncs"
fi
cd "$WORK/ncs"
west update --narrow -o=--depth=1 >/dev/null
west zephyr-export >/dev/null
PIP="pip3 install -q"; $PIP --help 2>/dev/null | grep -q break-system-packages && PIP="$PIP --break-system-packages"
$PIP -r zephyr/scripts/requirements-base.txt -r nrf/scripts/requirements-build.txt \
  -r bootloader/mcuboot/scripts/requirements.txt ecdsa imgtool
python3 -c "import ecdsa, imgtool"
rm -rf "$WORK/build"
west build -p always -d "$WORK/build" -b omi/nrf5340/cpuapp "$FW/omi" --sysbuild -- \
  -DBOARD_ROOT="$FW" -DCONF_FILE=omi.conf
Z=$WORK/build/dfu_application.zip
test -f "$Z"
rm -rf "$OUT/x"; mkdir -p "$OUT/x"; (cd "$OUT/x" && unzip -q "$Z")
for b in "$OUT"/x/*.bin; do
  v=$(imgtool verify -k "$KEY" "$b")
  echo "$v"
  echo "$v" | grep -q "Image was correctly validated"
  echo "$v" | grep -q "Image version: 0.0.0+0"   # must stay 0.0.0+0 (rollback to official 3.0.21)
done
cp "$Z" "$OUT/Omi_CV1_OTA_v${version}-0.0.0.zip"
git -C "$WORK/omi" log --oneline "$commit"..HEAD > "$OUT/PATCHES.txt"
(cd "$OUT" && sha256sum Omi_CV1_OTA_*.zip x/*.bin > SHA256SUMS)
cat "$OUT/SHA256SUMS"
