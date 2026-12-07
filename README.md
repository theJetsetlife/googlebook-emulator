# Googlebook Emulator for PS4

A self-contained QEMU/KVM emulator for **BOOT28**: the native Android 17 Googlebook desktop being ported to the **Sony PlayStation 4**. It runs the PS4 build (`candidate024q-virgl-010`) on a Linux PC, so the PS4 Android system can be used, tested and developed without the console.

What it reproduces from the PS4:

- **CPU:** the guest sees the PS4's AMD Jaguar (family 16h) CPU, with the same identity and instruction-set extensions. Instructions the Jaguar lacks, such as AVX2, BMI2, FMA, SHA and VAES, are turned off. Code that would crash on the console therefore crashes here as well.
- **Software:** the disk is the BOOT28 PS4 image itself: the Googlebook ("Ruby") Android 17 system with the libraries that needed rebuilding (BoringSSL, zlib, libhwui, Mesa) compiled for the Jaguar (`-march=btver2`), plus the PS4 vendor image. The kernel is the BOOT28 Android 6.18 kernel, built with QEMU's device drivers instead of the PS4's.

What it does not reproduce: the PS4's own hardware, meaning the Radeon GCN GPU, the Aeolia/Belize south bridge, the HDD controller and the controllers. In their place it uses:

- VirGL graphics (virtio-gpu) with a 1080p window or full screen;
- a virtual SATA disk;
- virtio networking with ADB;
- USB keyboard and tablet input, plus an absolute-pointer bridge that keeps the Android cursor on the host pointer.

Running on a real PS4 is a separate step of the BOOT28 project.

## Requirements

- Linux x86-64 with KVM (`/dev/kvm`) and an OpenGL desktop.
- QEMU 11.1 with GTK and virtio-gpu-gl (Arch: `qemu-system-x86 qemu-ui-gtk qemu-hw-display-virtio-gpu-gl`), plus `qemu-img`, `gptfdisk`, `zstd`, `gcc`, `android-tools`.
- The GitHub CLI signed in with read access to the private release that holds the images (`gh auth login`).
- About 35 GB free disk space during setup; about 18 GB afterwards (the disk image is sparse).

## Set up

```sh
git clone <this repository> googlebook-emulator
cd googlebook-emulator
./setup.py
```

`setup.py` downloads the disk image, kernel, initramfs and firmware listed in [`assets.lock.json`](assets.lock.json), checking each chunk and file by SHA-256. It then:

- creates a fresh `session.qcow2` with a 16 GiB larger Android data partition;
- copies the installed QEMU into `runtime/`, so later system updates do not change the emulator;
- builds the mouse bridge;
- adds **Googlebook Emulator** to the application menu.

If you already have the release assets, run `./setup.py --assets-from <folder>` to skip downloading them.

## Use

```sh
./googlebook-emulator              # full screen
./googlebook-emulator --windowed   # in a window
./googlebook-emulator --throwaway  # discard all changes on exit
```

Close the window to stop Android. Your data stays in `session.qcow2`; back it up only while the emulator is closed.

`emulator.conf` sets the guest RAM, the number of CPUs and full-screen mode.

At startup the launcher prints the ADB address, normally `127.0.0.1:5555` or `vsock:3:5555`. If another VM already uses that port or vsock CID, the launcher picks the next free one. Once Android has booted, the mouse bridge starts automatically.

## Layout

| Path | Contents |
|---|---|
| `googlebook-emulator` | Launcher |
| `vm.json` | QEMU command line (`{HERE}` is this folder) |
| `assets.lock.json` | Release assets and their hashes |
| `setup.py` | Fetch, verify, create the session, pin QEMU, build the bridge |
| `src/abs-pointer-bridge.c`, `share/start-mouse-bridge.sh` | Cursor alignment inside Android |
| `share/icon.svg` | Menu icon |

The images themselves are not in this repository. The disk holds proprietary Ruby system partitions, and the files exceed Git's size limits.
