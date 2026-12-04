# Omi CV1 pendant firmware (inxaos)

Upstream `BasedHardware/omi` tag in `UPSTREAM` plus `patches/` (git format-patch, applied with `git am`).
CI (`.github/workflows/omi-pendant-fw.yml`, hosted ubuntu-latest: public repo, runner policy) builds with NCS v2.9.0 in
`ghcr.io/zephyrproject-rtos/ci:v0.27.4`, signs with upstream's `bootloader/mcuboot/root-rsa-2048.pem`
(the key the stock CV1 MCUboot accepts) and fails unless every image verifies **and** has header
version `0.0.0+0`. Keeping 0.0.0+0 preserves rollback to official 3.0.21 (official 3.0.24 stamps
3.0.24+0, a one-way door). The DIS firmware-revision string carries the real version.

## 3.0.25-inxaos patches
1. upstream 5d74b2b stop status polls writing the SD card during live capture (`.github` failure-class/manifest parts dropped: upstream CI only)
2. upstream 1b1cfbf keep the one-second flush bound when there is no link
3. upstream 0817360 bound connection requests and expose negotiated link diagnostics (diagnostics char 19B10041 grows 25 -> 38 bytes; no inxaos bridge reads it)
4. upstream 6d41b19 quiet exhausted link retries and correct telemetry docs
5. drop the upstream-only CI metadata file
6. `CONFIG_BT_DIS_FW_REV_STR="3.0.25-inxaos"` (`parse_fw_version` -> (3,0,25) -> custody protocol)

Flashing: BLE OTA of the zip only (nRF Connect Device Manager on the Pixel). Never flash stock
MCUboot, `merged.hex`, or the netcore by wire (upstream 966d3d7).
