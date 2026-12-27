#!/usr/bin/env python3
"""Install an already built system using an existing verified rescue SSH master."""
import argparse
from contextlib import ExitStack, suppress
from pathlib import Path
import shlex
import subprocess
from time import monotonic
import tomllib

from nix2office.efi_boot import BootEntryError, ensure_boot_entry
from nix2office.tui import INSTALL_PROGRESS_PREFIX, copy_with_progress, transfer_size


def quote(value):
    return shlex.quote(str(value))


p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--target", required=True, help="Rescue user@host")
p.add_argument("--socket", type=Path, required=True)
p.add_argument("--disk", required=True, help="Verified internal whole-disk by-id")
p.add_argument("--deployment", type=Path, default=Path(".deployment"))
p.add_argument("--execute", action="store_true", help="Actually erase and install the selected disk")
p.add_argument("--reboot", action="store_true")
p.add_argument("--resume", action="store_true", help="Reuse the verified disk already mounted at /mnt; never format it")
p.add_argument("--format-marker", type=Path, help=argparse.SUPPRESS)
p.add_argument("--dashboard-progress", action="store_true", help=argparse.SUPPRESS)
args = p.parse_args()
deploy = args.deployment.resolve()
system = (deploy / "result").resolve(strict=True)
disko = (deploy / "result-1").resolve(strict=True)
if not (deploy / "keys/host.age").is_file():
    raise SystemExit("Missing private host age key; stop before changing the disk")
if not args.disk.startswith("/dev/disk/by-id/") or args.disk not in disko.read_text():
    raise SystemExit("Disk must be a by-id path matching the built disko script")
if not (system / "bin/switch-to-configuration").exists():
    raise SystemExit("result is not a built NixOS system")
ssh = ["ssh", "-F", "/dev/null", "-S", str(args.socket), "-o", "StrictHostKeyChecking=yes",
       "-o", "BatchMode=yes", "-o", "IdentityAgent=none", "-o", "IdentityFile=none",
       "-o", "IdentitiesOnly=yes", "-o", "ForwardAgent=no"]
subprocess.run(ssh + ["-O", "check", args.target], check=True)


def remote(command, **kwargs):
    return subprocess.run(ssh + [args.target, command], check=True, **kwargs)


def check_target_mounts():
    remote(
        "set -eu; d=$(readlink -f " + quote(args.disk) + "); "
        "on_target() { "
        "s=$(findmnt -rn -o SOURCE --mountpoint \"$1\") && "
        "test \"$(lsblk -dn -o PARTLABEL \"$s\")\" = \"$2\" && "
        "test \"$(lsblk -dn -o PKNAME \"$s\")\" = \"$(basename \"$d\")\"; }; "
        "if ! on_target /mnt disk-system-root; then "
        "echo 'Mount the selected target root at /mnt before resuming.' >&2; exit 1; fi; "
        "if test -d /sys/firmware/efi && ! on_target /mnt/boot disk-system-ESP; then "
        "echo 'Mount the selected target EFI partition at /mnt/boot before resuming.' >&2; exit 1; fi"
    )


if (deploy / "machine.toml").is_file():
    mode = tomllib.loads((deploy / "machine.toml").read_text())["boot_mode"]
    expected_uefi = mode == "uefi"
    actual_uefi = remote("if test -d /sys/firmware/efi; then echo uefi; else echo bios; fi",
                         capture_output=True, text=True).stdout.strip() == "uefi"
    if actual_uefi != expected_uefi:
        raise SystemExit("Rescue boot mode differs from machine.toml; reboot the USB in the selected BIOS/UEFI mode first.")


remote("set -eu; d=" + quote(args.disk) + "; test -b \"$d\"; "
       "test \"$(lsblk -dn -o TYPE \"$d\")\" = disk; "
       "test \"$(lsblk -dn -o TRAN \"$d\")\" != usb; "
       "if " + ("false" if args.resume else "lsblk -nr -o MOUNTPOINTS \"$d\" | grep -q '[^[:space:]]'") + "; then "
       "echo 'Refusing to format a mounted disk' >&2; exit 1; fi; "
       "lsblk -dn -o NAME,SIZE,MODEL,TRAN \"$d\"")
if args.resume:
    check_target_mounts()
print(f"Selected system: {system}\nSelected disk: {args.disk}", flush=True)
if not args.execute:
    print("Preconditions passed. No changes made; --execute is required to install.")
    raise SystemExit(0)


def report_status(message, kind="stage"):
    prefix = f"{INSTALL_PROGRESS_PREFIX}{kind}\t" if args.dashboard_progress else ""
    print(prefix + message, flush=True)


def transfer(output, target_store, label):
    report_status(f"{label} · проверка за липсващи store paths…")
    paths = subprocess.check_output(["nix-store", "-qR", str(output)], text=True).splitlines()
    # A partial installation or another closure may already supply most paths.
    missing = []
    for start in range(0, len(paths), 128):
        missing.extend(remote("sudo -n nix-store --store " + quote(target_store) +
                              " --check-validity --print-invalid " +
                              " ".join(map(quote, paths[start:start + 128])),
                              capture_output=True, text=True).stdout.splitlines())
    if not missing:
        return "0 B · всички store paths вече са налични."
    progress = f"{label} · {len(missing)} липсващи store paths"
    report_status(progress + "…")
    started = monotonic()
    with ExitStack() as processes:
        def start(command, **kwargs):
            process = processes.enter_context(subprocess.Popen(command, **kwargs))
            processes.callback(lambda: process.terminate() if process.poll() is None else None)
            return process

        exporter = start(["nix-store", "--export", *missing], stdout=subprocess.PIPE)
        compressor = start(["gzip", "-1"], stdin=exporter.stdout, stdout=subprocess.PIPE)
        exporter.stdout.close()
        importer = start(ssh + [args.target, "set -o pipefail; gzip -d | sudo -n nix-store --store "
                                + quote(target_store) + " --import"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        try:
            sent = copy_with_progress(compressor.stdout, importer.stdin,
                                      lambda message: report_status(f"{progress} · {message}"), interval=0.5)
            importer.stdin.close()
        except BrokenPipeError:
            with suppress(BrokenPipeError):
                importer.stdin.close()
            raise SystemExit("SSH прекъсна по време на прехвърлянето.") from None
        report_status(f"{progress} · {transfer_size(sent)} · изчакване на отдалечения import…")
        statuses = [importer.wait(), compressor.wait(), exporter.wait()]
        if any(statuses):
            raise SystemExit(f"Прехвърлянето спря: {statuses}")
    elapsed = monotonic() - started
    duration = f"{elapsed:.1f} s" if elapsed >= 1 else "под 1 s"
    return f"{len(missing)} store paths · {transfer_size(sent)} (gzip) · {duration}."


if not args.resume:
    disk_transfer = transfer(disko, "/", "Прехвърляне на инструмента за диска към rescue")
    report_status(f"Инструментът за диска е готов · {disk_transfer}")
    if args.format_marker:
        args.format_marker.touch()
    report_status("Подготовка на избрания диск и монтиране на /mnt…")
    remote("sudo -n " + quote(disko))
    check_target_mounts()
report_status("Проверка и включване на swap на целевия диск…")
remote("set -eu; s=$(readlink -f /dev/disk/by-partlabel/disk-system-swap); "
       "d=$(readlink -f " + quote(args.disk) + "); "
       "test \"$(lsblk -dn -o PKNAME \"$s\")\" = \"$(basename \"$d\")\"; "
       "swapon --noheadings --raw --show=NAME | grep -qxF \"$s\" || sudo -n swapon \"$s\"")
system_transfer = transfer(system, "/mnt", "Прехвърляне на системата към SSD (/mnt)")
report_status(f"Трансфер на системата · {system_transfer}", kind="transfer")
report_status("Подготовка на конфигурацията и проверка на системата върху SSD…")
remote("sudo -n install -Dm600 /dev/stdin /mnt/var/lib/sops-nix/key.txt",
       input=(deploy / "keys/host.age").read_bytes())
remote("sudo -n nix-store --store /mnt -qR " + quote(system) + " >/dev/null")
report_status("Инсталиране на системата и bootloader-а…")
remote("sudo -n nixos-install --root /mnt --system " + quote(system) +
       " --no-root-password --no-channel-copy --option builders ''")
# Establish the installed host key over the trusted live SSH connection.
report_status("Запис на SSH ключа на инсталираната машина…")
remote("sudo -n mkdir -p /mnt/etc/ssh; "
       "sudo -n test -e /mnt/etc/ssh/ssh_host_ed25519_key || "
       "sudo -n ssh-keygen -q -t ed25519 -N '' -f /mnt/etc/ssh/ssh_host_ed25519_key")
public = remote("sudo -n cat /mnt/etc/ssh/ssh_host_ed25519_key.pub", capture_output=True, text=True).stdout.strip()
host = args.target.rsplit("@", 1)[-1]
known = deploy / "known_hosts"
known.write_text(host + " " + public + "\n")
known.chmod(0o600)
print("Installed. Verified host key saved in private deployment known_hosts.", flush=True)
# Last, so a refused NVRAM write leaves an otherwise complete system for --resume.
if remote("if test -d /sys/firmware/efi; then echo uefi; fi", capture_output=True, text=True).stdout.strip():
    def remote_status(command):
        result = subprocess.run(ssh + [args.target, command], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        return result.returncode, result.stdout

    report_status("Проверка на UEFI записа за зареждане…")
    try:
        ensure_boot_entry(remote_status, report_status)
    except BootEntryError as error:
        raise SystemExit(str(error)) from None
if args.reboot:
    remote("sudo -n sync; sudo -n systemctl reboot --no-block")
