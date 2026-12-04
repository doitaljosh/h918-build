# LG V20 H918 — Linux 7.4-rc3 Stage 1D

**Scope: offline boot-image format audit and optional generation of an UNTESTED development boot image.**

No kernel patch is required in Stage 1D. Your Stage 0 → Stage 1A → Stage 1B → Stage 1C tree should remain unchanged. Nothing in this package calls `adb`, `fastboot`, `dd`, or writes to a device/partition.

## Verified from the stock H918 supplied image

- Device: LG-H918, Elsa rev 1.0, Qualcomm MSM8996.
- Original partition dump is **40 MiB** (`41,943,040` bytes), Android boot header v0, page size **4,096**.
- Kernel load address in boot header: `0x80008000`, ramdisk address `0x82200000`.
- Kernel section is gzip-compressed ARM64 Linux Image followed by **22 concatenated FDTs**. An FDT matching root board-id `0xC08` is present.
- Stock boot header SHA-1 digest matches kernel and ramdisk sections. The stock SHA-256 for the provided image is:
  `c52c876dd72c57dbfb5ad528b1c505da7bd692213265c55119680812099bad1c`.
- Stock board-ID properties match H918 Stage 0 root properties:
  - `qcom,msm-id = <0xf6 0x30001>`
  - `qcom,pmic-id = <0x20009 0x10013 0 0>`
  - `qcom,board-id = <0xc08 0>`

For Android-era devices, a DTB can be appended to a compressed kernel, and Android v0 boot images have a fixed header and page-aligned kernel/ramdisk: [Android DTB images](https://source.android.com/docs/core/architecture/bootloader/dtb-images), [legacy boot header](https://source.android.com/docs/core/architecture/bootloader/boot-image-header).

## Important limitations

**DO NOT FLASH the generated image.** A correctly formatted boot image isn't proof that the H918 bootloader will load it, verify it, or choose its single appended DTB. Firmware signing or verified boot can also prevent acceptance. A functioning recovery/restore route and an early logging path are still unverified. The Stage 1B individual ADSP/SLPI/GPU/Venus/MBA carveouts remain provisional. These issues must be resolved before an actual device boot.

The boot header's `kernel_addr` does not by itself prove the decompressed ARM64 Image load address. The script conservatively checks both the boot-header address and a likely 2 MiB-aligned base plus the Image's `text_offset`. Neither proves how the Qualcomm bootloader decompresses the kernel.

## Instructions on your Fedora PC

Assumed paths:

- `~/h918-mainline/linux-h918`: your kernel checkout (pinned at `d0f871bfb831705d9f55479f5b2b40f636ea7b16`, Linux 7.4-rc3)
- `~/h918-mainline/build-h918`: kernel build output
- `~/h918-mainline/h918-stage1c-linux-7.4-rc3/`: previously extracted Stage 1C utilities

### 1. Extract this toolkit

```bash
cd ~/h918-mainline
unzip -o ~/Downloads/h918-stage1d-linux-7.4-rc3.zip
```

### 2. Place the exact original stock image on the Fedora filesystem

Use your local copy of the same `boot-h918.img` you previously uploaded. If you already have it somewhere else, point `--stock-boot` there, or copy it to `~/h918-mainline/boot-h918.img`.

Do not use the earlier **corrupt 18.9 MB image**.

```bash
ls -lh ~/h918-mainline/boot-h918.img
sha256sum ~/h918-mainline/boot-h918.img
```

The original uploaded stock image SHA-256 is `c52c876dd72c57dbfb5ad528b1c505da7bd692213265c55119680812099bad1c`.

### 3. Ensure the kernel and diagnostic ramdisk are built

```bash
cd ~/h918-mainline/linux-h918
make O=../build-h918 ARCH=arm64 LLVM=1 -j"$(nproc)" Image qcom/msm8996-lg-h918.dtb
python3 ../h918-stage1c-linux-7.4-rc3/build_diag_initramfs.py \
  --output ../build-h918/h918-diag-initramfs.cpio.gz
```

Check that these configs are `y` in `~/h918-mainline/build-h918/.config`:

```bash
grep -E '^CONFIG_(BLK_DEV_INITRD|DEVTMPFS|PROC_FS|SYSFS)=y$' \
  ~/h918-mainline/build-h918/.config
```

All four settings must be enabled for the diagnostic program's intended behavior. A build alone does not guarantee these options.

### 4. Run **read-only** boot-format and load-address audit

```bash
cd ~/h918-mainline
python3 h918-stage1d-linux-7.4-rc3/h918_stage1d.py \
  --stock-boot ./boot-h918.img \
  --image ./build-h918/arch/arm64/boot/Image \
  --dtb ./build-h918/arch/arm64/boot/dts/qcom/msm8996-lg-h918.dtb \
  --ramdisk ./build-h918/h918-diag-initramfs.cpio.gz \
  --report ./h918-stage1d-audit.json
```

This checks:

1. Stock boot-image format, original SHA-1 digest, and presence of expected H918 board IDs among its 22 appended DTBs.
2. Compiled mainline DTB's `compatible`, board-ID, PMIC-ID, two stock-derived RAM banks, and 14 fixed reservations with no overlaps.
3. AArch64 Image magic and boot layout, including its header-reported in-memory size (`image_size`) and `text_offset`.
4. Diagnostic initramfs gzip and `newc` magic.
5. Repacked candidate's SHA-1 header and appended single-DTB format **in memory**, without creating the candidate.

If the kernel Image is too large or its memory footprint collides with the ramdisk address, the tool **stops**. Do not bypass that check; we'll adjust the kernel config or placement after confirming the loader requirements.

### 5. Optional: generate an OFFLINE candidate for inspection **only**

Only if the entire audit passes:

```bash
cd ~/h918-mainline
python3 h918-stage1d-linux-7.4-rc3/h918_stage1d.py \
  --stock-boot ./boot-h918.img \
  --image ./build-h918/arch/arm64/boot/Image \
  --dtb ./build-h918/arch/arm64/boot/dts/qcom/msm8996-lg-h918.dtb \
  --ramdisk ./build-h918/h918-diag-initramfs.cpio.gz \
  --output ./h918-stage1d-OFFLINE-NOT-FOR-FLASH.img
```

The tool refuses to overwrite existing output. This candidate keeps the stock v0 boot header's non-size fields, recomputes its SHA-1, appends a **single** H918 board DTB to the gzip-compressed kernel, and pads to the original 40 MiB partition size. It is a *format experiment*, not a boot-ready or signed image.

### 6. Check non-sensitive bootloader information (optional; no reboot)

```bash
adb shell su -c 'id'
adb shell su -c 'getprop ro.boot.flash.locked'
adb shell su -c 'getprop ro.boot.verifiedbootstate'
adb shell su -c 'getprop ro.boot.veritymode'
adb shell su -c 'ls -l /dev/block/bootdevice/by-name/boot /dev/block/bootdevice/by-name/recovery'
```

These properties may be missing or unreliable; they do not verify TWRP or recovery operation. Do not reboot into download/fastboot mode or use partition-writing commands merely to complete this stage.

## Next milestone

We need confirmed unlock and recovery access, a *demonstrated* way to restore the boot partition, bootloader acceptance of a single appended DTB, and an accessible diagnostic channel. Only then should we discuss booting the candidate. Stage 1D is **offline validation**, not a physical boot milestone.

## Author tests

Tested using the user's 40 MiB stock image, a DTC-built **synthetic H918 Stage 1B/1C reference tree**, and the Stage 1C diagnostic initramfs. Stock v0 SHA-1 matched; positive audit and offline repack passed; oversized Image and invalid ramdisk were rejected. **This was not tested using the user's actual compiled Linux 7.4-rc3 kernel** or on an H918 handset.
