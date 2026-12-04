# Stage 1D validation notes

- Parsed user-supplied `boot-h918.img` (40 MiB), verified Android magic, v0 header, stock SHA-1 checksum, 22 appended DTBs (one matches H918 rev 1.0).
- Parsed stock ARM64 decompressed Image header: Image file length 28,695,552; `image_size` 31,420,416; `text_offset` 524,288. These are **stock 3.18** numbers, not Linux 7.4 numbers.
- Built synthetic H918 Stage 1B/1C-shaped DTB with 14 expected reservations and two expected RAM banks using `dtc` for local testing. It was not the user's compiled DTB.
- Audited synthetic DTB + stock 3.18 Image + Stage 1C generated cpio.gz: passed.
- Wrote an optional *offline* 40 MiB candidate using synthetic inputs: v0 checksum / DTB append validated.
- Tested failure behavior: kernel Image header with enlarged `image_size` rejected; malformed initramfs rejected.

No TWRP testing, Fastboot capability, USB console, kernel boot, or on-device recovery procedure was performed. No image produced during these tests is being distributed to the user.
