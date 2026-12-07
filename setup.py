#!/usr/bin/env python3
"""Set up the Googlebook Emulator in this folder.

1. Downloads the disk image, kernel, initramfs and firmware listed in
   assets.lock.json from the private GitHub release (or copies them from
   --assets-from), verifying every chunk and file by SHA-256.
2. Creates a fresh session.qcow2 on top of the disk image, with Android's
   userdata partition moved to a larger area at the end of the disk.
3. Pins the installed QEMU and its display modules into runtime/.
4. Builds the mouse bridge and adds an application-menu entry.

Steps whose result already exists are skipped, so it is safe to run again.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BLOCK = 1 << 20
SECTOR = 512
REQUIRED = {
    "qemu-system-x86_64": "QEMU (qemu-system-x86, qemu-ui-gtk, qemu-hw-display-virtio-gpu-gl)",
    "qemu-img": "qemu-img", "qemu-io": "qemu-io", "sgdisk": "gptfdisk",
    "zstd": "zstd", "gcc": "gcc", "adb": "android-tools",
}


def log(message: str) -> None:
    print(f"setup: {message}", flush=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(BLOCK), b""):
            digest.update(block)
    return digest.hexdigest()


def check_tools(need_gh: bool) -> None:
    tools = dict(REQUIRED)
    if need_gh:
        tools["gh"] = "GitHub CLI (signed in with access to the private release)"
    missing = [f"{tool} ({package})" for tool, package in tools.items() if not shutil.which(tool)]
    if missing:
        raise SystemExit("Missing tools:\n  " + "\n  ".join(missing))
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise SystemExit("/dev/kvm is not usable by this user: enable KVM first")


def asset_ok(path: Path, chunk: dict) -> bool:
    return (path.is_file() and path.stat().st_size == chunk["asset_size_bytes"]
            and sha256_file(path) == chunk["asset_sha256"])


def fetch_assets(lock: dict, entries: list, downloads: Path, source: Path | None) -> None:
    downloads.mkdir(parents=True, exist_ok=True)
    needed = [c for e in entries for c in e["chunks"]]
    for attempt in range(1, 7):
        missing = [c for c in needed if not asset_ok(downloads / c["asset"], c)]
        if not missing:
            return
        for chunk in missing:
            target = downloads / chunk["asset"]
            target.unlink(missing_ok=True)
            if source:
                shutil.copyfile(source / chunk["asset"], target)
                continue
            log(f"downloading {chunk['asset']} (attempt {attempt})")
            subprocess.run(["gh", "release", "download", lock["release_tag"],
                            "--repo", lock["repository"], "--dir", str(downloads),
                            "--pattern", chunk["asset"], "--clobber"], check=False)
        if source:
            source = None  # anything still wrong is fetched from GitHub
        time.sleep(min(30, 5 * attempt))
    raise SystemExit("Could not fetch every asset with the expected hash")


def restore_entry(entry: dict, downloads: Path) -> None:
    target = HERE / entry["relative_path"]
    staging = target.parent / (target.name + ".restoring")
    target.parent.mkdir(parents=True, exist_ok=True)
    staging.unlink(missing_ok=True)
    digest = hashlib.sha256()
    with staging.open("xb") as out:
        for chunk in entry["chunks"]:
            process = subprocess.Popen(["zstd", "-q", "-d", "-c", str(downloads / chunk["asset"])],
                                       stdout=subprocess.PIPE)
            chunk_digest, size = hashlib.sha256(), 0
            for block in iter(lambda: process.stdout.read(BLOCK), b""):
                if entry["kind"] == "file" and not any(block):
                    out.seek(len(block), os.SEEK_CUR)  # keep the disk image sparse
                else:
                    out.write(block)
                digest.update(block)
                chunk_digest.update(block)
                size += len(block)
            if process.wait() != 0:
                raise SystemExit(f"zstd failed for {chunk['asset']}")
            if size != chunk["uncompressed_size_bytes"] or chunk_digest.hexdigest() != chunk["uncompressed_sha256"]:
                raise SystemExit(f"Chunk content mismatch: {chunk['asset']}")
        out.truncate(sum(c["uncompressed_size_bytes"] for c in entry["chunks"]))
    if digest.hexdigest() != entry["sha256"]:
        staging.unlink()
        raise SystemExit(f"Content hash mismatch: {entry['relative_path']}")
    if entry["kind"] == "directory-tar":
        target.mkdir()
        with tarfile.open(staging) as archive:
            archive.extractall(target, filter="data")
        staging.unlink()
    else:
        staging.rename(target)
        target.chmod(0o444 if target.suffix == ".raw" else 0o644)
    log(f"restored {entry['relative_path']}")


def restore_images(force_source: Path | None, keep_downloads: bool) -> None:
    lock = json.loads((HERE / "assets.lock.json").read_text())
    todo = []
    for entry in lock["entries"]:
        target = HERE / entry["relative_path"]
        if entry["kind"] == "file" and target.is_file():
            if sha256_file(target) != entry["sha256"]:
                raise SystemExit(f"{target} exists but does not match assets.lock.json")
            log(f"{entry['relative_path']} present and verified")
        elif entry["kind"] == "directory-tar" and target.is_dir():
            log(f"{entry['relative_path']} present")
        else:
            todo.append(entry)
    if not todo:
        return
    downloads = HERE / ".downloads"
    fetch_assets(lock, todo, downloads, force_source)
    for entry in todo:
        restore_entry(entry, downloads)
    if not keep_downloads:
        shutil.rmtree(downloads)


def create_session(extra_gib: int) -> None:
    """New overlay on the base image with userdata moved to a larger area.

    Android formats userdata on first boot at the partition's size; the stock
    partition is too small for a desktop session. The overlay is enlarged and
    partition 1 (userdata, same type, GUID and name) is re-created over the
    new space; the base image is never written.
    """
    session = HERE / "session.qcow2"
    if session.exists():
        log("session.qcow2 exists; keeping it")
        return
    raw = HERE / "BOOT28-development.raw"
    base = raw.stat().st_size
    new_size = (base + extra_gib * (1 << 30) + (1 << 20) - 1) // (1 << 20) * (1 << 20)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        edit = work / "gpt.img"
        with raw.open("rb") as source, edit.open("wb") as target:
            target.write(source.read(34 * SECTOR))
            source.seek(base - 33 * SECTOR)
            target.seek(base - 33 * SECTOR)
            target.write(source.read(33 * SECTOR))
            target.truncate(new_size)
        info = subprocess.check_output(["sgdisk", "-i", "1", str(edit)], text=True)
        if "'userdata'" not in info:
            raise SystemExit("Partition 1 of the image is not userdata; refusing to edit")
        type_guid = re.search(r"^Partition GUID code:\s+(\S+)", info, re.M).group(1)
        unique_guid = re.search(r"^Partition unique GUID:\s+(\S+)", info, re.M).group(1)
        start = (base // SECTOR + 2047) // 2048 * 2048
        subprocess.run(["sgdisk", "-e", "-d", "1", "-n", f"1:{start}:0", "-t", f"1:{type_guid}",
                        "-u", f"1:{unique_guid}", "-c", "1:userdata", str(edit)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        verdict = subprocess.run(["sgdisk", "-v", str(edit)], capture_output=True, text=True)
        if verdict.returncode != 0 or "No problems found" not in verdict.stdout:
            raise SystemExit("Edited partition table does not verify:\n" + verdict.stdout)
        with edit.open("rb") as gpt:
            (work / "primary.bin").write_bytes(gpt.read(34 * SECTOR))
            gpt.seek(new_size - 33 * SECTOR)
            (work / "backup.bin").write_bytes(gpt.read(33 * SECTOR))
        staging = HERE / "session.qcow2.creating"
        staging.unlink(missing_ok=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", raw.name, "-F", "raw",
                        str(staging), str(new_size)], check=True, cwd=HERE)
        subprocess.run(["qemu-io", "-f", "qcow2",
                        "-c", f"write -s {work / 'primary.bin'} 0 {34 * SECTOR}",
                        "-c", f"write -s {work / 'backup.bin'} {new_size - 33 * SECTOR} {33 * SECTOR}",
                        str(staging)], check=True, stdout=subprocess.DEVNULL, cwd=HERE)
        staging.chmod(0o600)
        staging.rename(session)
    log(f"created session.qcow2 ({new_size / (1 << 30):.1f} GiB, userdata +{extra_gib} GiB)")


def pin_qemu() -> None:
    runtime = HERE / "runtime"
    system = Path(shutil.which("qemu-system-x86_64")).resolve()
    if (runtime / "bin" / "qemu-system-x86_64").exists():
        log("runtime/ already holds a pinned QEMU; delete it to re-pin")
        return
    (runtime / "bin").mkdir(parents=True)
    shutil.copy2(system, runtime / "bin" / "qemu-system-x86_64")
    modules = runtime / "modules"
    modules.mkdir()
    for directory in (Path("/usr/lib/qemu"), Path("/usr/lib64/qemu"),
                      Path("/usr/lib/x86_64-linux-gnu/qemu")):
        for module in directory.glob("*.so") if directory.is_dir() else ():
            shutil.copy2(module, modules / module.name)
    version = subprocess.check_output([str(runtime / "bin" / "qemu-system-x86_64"), "--version"],
                                      env={**os.environ, "QEMU_MODULE_DIR": str(modules)}, text=True)
    (runtime / "VERSION").write_text(version)
    log(f"pinned {version.splitlines()[0]} into runtime/")


def build_bridge() -> None:
    binary = HERE / "abs-pointer-bridge"
    source = HERE / "src" / "abs-pointer-bridge.c"
    if binary.exists() and binary.stat().st_mtime >= source.stat().st_mtime:
        return
    subprocess.run(["gcc", "-O2", "-static", "-march=btver2", "-o", str(binary), str(source), "-lm"], check=True)
    log("built abs-pointer-bridge")


def install_menu_entry() -> None:
    applications = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    launcher = HERE / "googlebook-emulator"
    (applications / "googlebook-emulator.desktop").write_text(f"""[Desktop Entry]
Type=Application
Name=Googlebook Emulator
Comment=Android 17 Googlebook desktop (BOOT28) in QEMU
Exec={launcher}
Icon={HERE / 'share' / 'icon.svg'}
Terminal=false
Categories=System;Emulator;
Actions=Windowed;

[Desktop Action Windowed]
Name=Start in a window
Exec={launcher} --windowed
""")
    log("added Googlebook Emulator to the application menu")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets-from", type=Path,
                        help="folder that already holds the release assets (skips downloading)")
    parser.add_argument("--userdata-extra-gib", type=int, default=16)
    parser.add_argument("--keep-downloads", action="store_true")
    parser.add_argument("--no-menu-entry", action="store_true")
    args = parser.parse_args()

    check_tools(need_gh=args.assets_from is None)
    restore_images(args.assets_from, args.keep_downloads)
    create_session(args.userdata_extra_gib)
    pin_qemu()
    build_bridge()
    if not args.no_menu_entry:
        install_menu_entry()
    log("done: start it from the menu or with ./googlebook-emulator")
    return 0


if __name__ == "__main__":
    sys.exit(main())
