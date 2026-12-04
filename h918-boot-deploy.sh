#!/usr/bin/env bash
# H918 normal boot deployment. Never writes LAF, recovery, userdata or GPT.
set -euo pipefail
ROOT=${H918_ROOT:-$HOME/h918-mainline}
cd "$ROOT"
export H918_RPROC04_LAYOUT=${H918_RPROC04_LAYOUT:-1}
ADB=(adb -s LGH9182db4203e)
IMG=h918-boot-native-OFFLINE.img
AUDIT=h918-boot-native-audit.json
VALIDATOR=tools/boot-validator/h918_stage1d.py
RAMDISK=initramfs/h918-hw-initramfs.cpio.gz
BACKUPS=phone-backups/boot-history
MODE=${1:---preflight}
fail(){ echo "ERROR: $*" >&2; exit 1; }
info(){ echo "$*"; }
sha(){ sha256sum "$1" | awk '{print $1}'; }
remote(){ "${ADB[@]}" shell "$1" | tr -d '\r'; }
validate(){
    python3 - "$1" "$2" "$VALIDATOR" <<'PY'
import hashlib,json,pathlib,sys
image, report, validator = map(pathlib.Path,sys.argv[1:])
sys.path.insert(0,str(validator.resolve().parent))
from h918_stage1d import parse_candidate
raw=image.read_bytes(); parse_candidate(raw)
r=json.loads(report.read_text())
if len(raw)!=41943040 or len(raw)!=r.get('candidate_partition_bytes'):
    raise SystemExit('Invalid candidate size')
if hashlib.sha256(raw).hexdigest()!=r.get('candidate_sha256'):
    raise SystemExit('Candidate/audit SHA256 mismatch')
if r.get('dtb',{}).get('dtb_model')!='LG Electronics LG V20 (H918)':
    raise SystemExit('Wrong audited device model')
print('PASS: candidate structure, H918 model, size and audit SHA256')
PY
}
# Install only a verified pair; keep the existing pair for rollback.
publish(){
    validate "$1" "$2"
    # Do not accumulate another 40 MiB copy for an identical valid image.
    # Still publish the fresh candidate so offline reproducibility checks can
    # distinguish a new packaging run from stale output.
    if [[ -f "$IMG" && -f "$AUDIT" ]] && \
       [[ $(sha "$IMG") == $(sha "$1") ]] && \
       validate "$IMG" "$AUDIT" >/dev/null; then
        info 'Identical existing candidate: skipping redundant history backup'
    elif [[ -e "$IMG" || -e "$AUDIT" ]]; then
        mkdir -p previous-candidates
        local dest
        dest=$(mktemp -d previous-candidates/boot-XXXXXXXX)
        for f in "$IMG" "$AUDIT"; do
            if [[ -e "$f" ]]; then mv -v -- "$f" "$dest/"; fi
        done
    fi
    mv -- "$1" "$IMG"
    mv -- "$2" "$AUDIT"
    validate "$IMG" "$AUDIT"
    info "PASS: $IMG is ready for TWRP preflight"
}
case "$MODE" in
    --import|--package)
        tmp=$(mktemp -d "$ROOT/.h918-boot-pack.XXXXXXXX")
        trap 'rm -rf -- "$tmp"' EXIT
        if [[ "$MODE" == --import ]]; then
            cp -- h918-stage5-native-OFFLINE.img "$tmp/candidate.img"
            cp -- h918-stage5-native-audit.json "$tmp/audit.json"
        else
            python3 - boot-h918.img "$tmp/header.img" <<'PY'
import sys
from pathlib import Path
orig=bytearray(Path(sys.argv[1]).read_bytes())
if orig[:8]!=b'ANDROID!': raise SystemExit('Invalid legacy boot header')
cmd=bytes(orig[64:576]).split(b'\0',1)[0]
flags=b' console=tty0 fbcon=nodefer loglevel=7 ignore_loglevel log_buf_len=8M'
if len(cmd+flags)>511: raise SystemExit('Stock boot cmdline too long')
orig[64:576]=(cmd+flags).ljust(512,b'\0')
Path(sys.argv[2]).write_bytes(orig)
PY
            python3 "$VALIDATOR" --stock-boot "$tmp/header.img" \
                --image build-h918-native/arch/arm64/boot/Image \
                --dtb build-h918-native/arch/arm64/boot/dts/qcom/msm8996-lg-h918.dtb \
                --ramdisk "$RAMDISK" \
                --output "$tmp/candidate.img" --report "$tmp/audit.json"
        fi
        publish "$tmp/candidate.img" "$tmp/audit.json"
        exit 0;;
    --validate-offline) validate "$IMG" "$AUDIT"; exit 0;;
    --preflight|--flash) validate "$IMG" "$AUDIT"; payload=$IMG;;
    --restore) [[ $# == 2 ]] || fail 'Usage: --restore phone-backups/boot-history/boot-XXXX';;
    *) fail 'Usage: --import | --package | --validate-offline | --preflight | --flash | --restore BACKUP_DIRECTORY';;
esac
[[ $(remote 'id -u') == 0 ]] || fail 'ADB shell must be root'
twrp=$(remote 'getprop ro.twrp.version'); [[ -n "$twrp" ]] || fail 'TWRP not detected'
boot=$(remote 'readlink -f /dev/block/bootdevice/by-name/boot')
laf=$(remote 'readlink -f /dev/block/bootdevice/by-name/laf')
rec=$(remote 'readlink -f /dev/block/bootdevice/by-name/recovery')
[[ "$boot" =~ ^/dev/block/sd[a-z][0-9]+$ && "$laf" == /dev/block/sda1 && "$rec" == /dev/block/sde2 && "$boot" != "$laf" && "$boot" != "$rec" ]] || fail 'Unexpected or overlapping partition identities'
sys=/sys/class/block/${boot##*/}
remote "test -b '$boot' && grep -qx 'PARTNAME=boot' '$sys/uevent'" || fail 'Boot GPT label not confirmed'
start=$(remote "cat '$sys/start'")
sectors=$(remote "cat '$sys/size'")
size=$(remote "blockdev --getsize64 '$boot'")
mm=$(remote "cat '$sys/dev'")
[[ "$start" =~ ^[0-9]+$ && "$sectors" =~ ^[0-9]+$ && "$size" =~ ^[0-9]+$ && "$mm" =~ ^[0-9]+:[0-9]+$ ]] || fail 'Invalid boot geometry'
(( sectors*512 == size && size>0 && size%4096==0 )) || fail 'Invalid boot size/alignment'
remote "test -z \"\$(ls -A '$sys/holders')\" && ! grep -Eq '^[^ ]+ [^ ]+ $mm ' /proc/self/mountinfo" || fail 'Boot partition mounted or has holders'
locked=$(remote 'getprop ro.boot.flash.locked'); state=$(remote 'getprop ro.boot.vbmeta.device_state'); verified=$(remote 'getprop ro.boot.verifiedbootstate')
info "TWRP=$twrp BOOT=$boot START_512=$start SIZE_512=$sectors BYTES=$size"
info "LAF=$laf (untouched) RECOVERY=$rec (untouched)"
info "Bootloader properties: flash.locked=${locked:-unknown} device_state=${state:-unknown} verifiedbootstate=${verified:-unknown}"
[[ "$locked" != 1 && "$state" != locked ]] || fail 'Bootloader reports locked; do not attempt custom boot'
geometry=$(printf '%s\n' "$boot" "$start" "$sectors" "$size")
if [[ "$MODE" == --restore ]]; then
    dir=$(realpath -- "$2")
    [[ -f "$dir/boot.img" && -f "$dir/boot.sha256" && -f "$dir/geometry.txt" ]] || fail 'Incomplete boot backup'
    [[ $(cat "$dir/geometry.txt") == "$geometry" ]] || fail 'Backup geometry does not match current boot partition'
    payload=$dir/boot.img
    [[ $(stat -c %s "$payload") == "$size" && $(sha "$payload") == $(cat "$dir/boot.sha256") ]] || fail 'Backup integrity check failed'
fi
bytes=$(stat -c %s "$payload")
(( bytes>0 && bytes<=size && bytes%4096==0 )) || fail 'Payload does not fit boot partition'
info "Payload: $payload ($bytes bytes), SHA256=$(sha "$payload")"
[[ "$MODE" != --preflight ]] || { info 'PASS: read-only preflight (normal boot acceptance not yet tested)'; exit 0; }
# Backup current complete boot partition, even before a restoration.
mkdir -p "$BACKUPS"
backup=$(mktemp -d "$BACKUPS/boot-$(date +%Y%m%d-%H%M%S)-XXXXXXXX")
rtmp=/tmp/h918-boot-deploy-$$
remote "mkdir '$rtmp'" || fail 'Cannot create staging directory'
trap '"${ADB[@]}" shell "rm -rf $rtmp" >/dev/null 2>&1 || true' EXIT
rsha(){ remote "sha256sum '$1'" | awk '{print $1}'; }
# Stage the snapshot in recovery RAM; do not rely on raw exec-out.
before=$(rsha "$boot")
remote "dd if='$boot' of='$rtmp/backup.img' bs=4096 count=$((size/4096)) && sync"
[[ $(remote "wc -c < '$rtmp/backup.img'" | xargs) == "$size" && $(rsha "$rtmp/backup.img") == "$before" && $(rsha "$boot") == "$before" ]] || fail 'On-device boot snapshot mismatch'
"${ADB[@]}" pull "$rtmp/backup.img" "$backup/boot.img"
[[ $(stat -c %s "$backup/boot.img") == "$size" && $(sha "$backup/boot.img") == "$before" ]] || fail 'Host backup mismatch; no partition write performed'
printf '%s\n' "$before" > "$backup/boot.sha256"
printf '%s\n' "$geometry" > "$backup/geometry.txt"
info "PASS: verified current boot backup: $backup"
remote "rm '$rtmp/backup.img'"
localsha=$(sha "$payload")
"${ADB[@]}" push "$payload" "$rtmp/candidate.img"
[[ $(remote "wc -c < '$rtmp/candidate.img'" | xargs) == "$bytes" && $(rsha "$rtmp/candidate.img") == "$localsha" ]] || fail 'Staged payload mismatch'
confirm='FLASH H918 BOOT'; [[ "$MODE" != --restore ]] || confirm='RESTORE H918 BOOT'
read -r -p "Type $confirm to write ONLY $boot: " reply
[[ "$reply" == "$confirm" ]] || fail 'Cancelled'
[[ $(rsha "$boot") == "$before" ]] || fail 'Boot changed since backup'
remote "dd if='$rtmp/candidate.img' of='$boot' bs=4096 && sync"
remote "rm '$rtmp/candidate.img' && dd if='$boot' of='$rtmp/readback.img' bs=4096 count=$((bytes/4096))"
actual=$(rsha "$rtmp/readback.img")
info "Expected SHA256: $localsha"
info "Readback SHA256: $actual"
[[ $(remote "wc -c < '$rtmp/readback.img'" | xargs) == "$bytes" && "$actual" == "$localsha" ]] || fail "Readback mismatch; remain in TWRP, verified rollback: $backup"
info "PASS: boot write verified. Rollback: $backup"
info 'LAF, recovery, userdata and GPT were not written. Normal boot remains to be tested.'
