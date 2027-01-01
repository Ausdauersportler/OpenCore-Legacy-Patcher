# AirPortAtheros40-Tahoe v1.0.2 (`700.74.6`) — Binary Patch Notes

This note documents the exact binary changes made on top of `AirPortAtheros40-Tahoe-v1.0.1.zip` (`700.74.5`) and why they were needed, for the kext's original author and anyone maintaining Atheros AR9380 support on macOS Tahoe.

## Root Cause on macOS Tahoe (>4 GB RAM)

The Qualcomm/Atheros AR9380 is a 32-bit DMA device, so `v1.0.1` allocates `<4 GB` TX and RX bounce buffers. On macOS Tahoe with >4 GB RAM, `mbuf` allocations regularly land above 4 GB, which exposed three gaps in `v1.0.1`'s bounce-buffer hooks:

1. **TX probe requests were dropped before reaching the TX bounce buffer (`___wbuf_map_sg`, `0x61e72`)**
   - In `v1.0.1`, the TX path called `___wbuf_map_single_tx` on the original `mbuf` before copying into the `<4 GB` bounce buffer. When the `mbuf` sat above 4 GB, that call returned `0` and the function returned early, so probe requests and data frames never reached the bounce buffer or the radio.
   - **Fix (`0x61e72..0x61e7c`, 10 bytes inline)**: Replaced `call ___wbuf_map_single_tx; test %rax,%rax; je ...` (`e8 42 73 03 00 48 85 c0 74 8a`) with `movl $1, 0xc8(%rbx)` (`c7 83 c8 00 00 00 01 00 00 00`), setting the mapped flag expected by `___wbuf_unmap_single` and letting TX frames proceed directly to the `<4 GB` TX bounce-buffer copy.

2. **EDMA RX checked `ds_done` in the unwritten `>4 GB` `mbuf` instead of the `<4 GB` RX bounce buffer (`_ath_rx_intr`, `0x20e0`)**
   - The AR9380 EDMA engine DMAs the 48-byte RX status descriptor plus frame payload into the `<4 GB` RX bounce buffer stored at `0xe8(%r14)`.
   - In `v1.0.1`, `_ath_rx_intr` passed `mbuf_data(bf->bf_mpdu)` (the original unwritten `>4 GB` `mbuf`) in `%r9` to `ah_procRxDescFast`. As a result, `ah_procRxDescFast` always read `ds_done == 0` (`HAL_EINPROGRESS`) and bailed out, delivering zero frames to `_ath_rx_handler` even while the chip fired EDMA RX interrupts (`HAL_INT_RXLP` / `HAL_INT_RXHP`).
   - **Fix (`0x20e0..0x20e6` -> cave `0x9b790`)**: Loads `0xe8(%r14)` into `%r9` (falling back to `%rax` / `mbuf_data` if NULL) before calling `ah_procRxDescFast`.

3. **RX bounce-buffer copy only ran on one branch of `_ath_rx_handler` and left stale `ds_done` bits behind (`_ath_rx_handler`, `0x2614` & `0x9b6c7`)**
   - In `v1.0.1`, the RX bounce-copy hook at `0x9b6c7` was only reached on one branch (`0x254d..0x2585`). Frames taking the other branch (`0x24c9..0x254d`, including 802.11n A-MPDU data frames) were never copied from `0xe8(%r15)` into `mbuf_data`, and the 48-byte RX status header in the bounce buffer was never cleared before reposting — causing severe packet loss (~20–40%), ~210 B/s throughput, and dropped associations.
   - **Fix (`0x2614..0x261f` -> cave `0x9b7c0`, plus `0x9b6c7` -> `0x9b712`)**:
     - Hooks the common entry of `_ath_rx_handler` at `0x2614` so every completed EDMA RX frame (management, data, 802.11n A-MPDU, and error/drop paths) runs the same copy and clear logic:
       - Validates kernel virtual addresses (`%r14` and `0xe8(%r15)`).
       - Copies `min(rs_datalen + 0x30, 0x800)` bytes from the `<4 GB` RX bounce buffer into `mbuf_data`.
       - Zeroes the 48-byte RX status header (`rep stosq` x 6) in the bounce buffer so a stale `ds_done` bit can never be consumed twice when the buffer is reposted.
     - Redirects the old single-branch hook at `0x9b6c7` straight to `0x9b712` so frames cannot be double-copied or double-cleared.

4. **Mach-O Relocation Safety**
   - All 6 patched ranges (`0x61e72`, `0x20e0`, `0x2614`, `0x9b6c7`, `0x9b790`, `0x9b7c0`) were verified against `LC_DYSYMTAB` to have **zero** overlapping Mach-O relocations so the kernel linker cannot corrupt the code caves at load time.

## Verification

- **Artifact**: `AirPortAtheros40-Tahoe-v1.0.2.zip`
- **Info.plist**: `CFBundleVersion` `700.74.6`, `CFBundleShortVersionString` `1.0.2`
- **Mach-O SHA256**: `c0c6997efed8a88b376b5130ce6236bce03efe3f95842a46193e53a122238e59`
- **Test machine**: `iMac12,2` (Mid-2011 27-inch, Qualcomm/Atheros AR9380 `pci168c,30`), macOS Tahoe 26.7.2 (`25G332`)
- **Before (`v1.0.1`)**: 0 networks discovered by CoreWLAN / Wi-Fi menu.
- **After (`v1.0.2`)**: 18 networks discovered (2.4 GHz & 5 GHz), clean DHCP association, 0% packet loss (router ping 1.8/3.7/6.1 ms, `1.1.1.1` ping 15.9/17.6/19.3 ms), `11.0 MB/s` sustained download (25 MB in 2.27 s), 27,429 RX / 6,116 TX packets, 0 errors, zero panics.

## Usage

1. Rebuild and install OpenCore with OCLP (**Build and Install OpenCore**) so `AirPortAtheros40-Tahoe.kext` (`700.74.6`) is placed in `EFI/OC/Kexts/` (with Legacy Wireless root patches installed).
2. Reboot into macOS Tahoe and verify with `kmutil showloaded | grep Atheros40` (expected version: `700.74.6`).
