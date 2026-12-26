"""Verify and repair the UEFI boot entry of a freshly installed disk.

bootctl forces --graceful inside the nixos-install chroot, so a firmware error
while writing NVRAM is only logged. ASRock D1800B-ITX (AMI, P1.30) returns EIO
for the first write after boot and accepts the following ones.
"""
from dataclasses import dataclass
import re
import struct
from time import sleep
import uuid

GLOBAL_GUID = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
LABEL = "Linux Boot Manager"
LOADER = "\\EFI\\systemd\\systemd-bootx64.efi"
# First partition of modules/disk.nix: 512 MiB at sector 2048.
ESP_LAYOUT = (1, 2048, 1048576)
RETRY_DELAYS = (1, 2, 5, 10)
ACTIVE, HIDDEN = 0x1, 0x8

READ_VARIABLES = (
    "cd /sys/firmware/efi/efivars && "
    "for f in Boot[0-9A-F][0-9A-F][0-9A-F][0-9A-F]-" + GLOBAL_GUID + " BootOrder-" + GLOBAL_GUID + "; do "
    "test -e \"$f\" || continue; "
    "printf '%s ' \"${f%%-*}\"; od -An -v -tx1 \"$f\" | tr -d ' \\n'; echo; done"
)


class BootEntryError(Exception):
    pass


@dataclass(frozen=True)
class BootEntry:
    number: str
    attributes: int
    label: str
    partition: str = ""
    layout: tuple = ()
    loader: str = ""
    direct: bool = False  # The path starts at the partition, without a firmware prefix.

    def boots(self, partition):
        return (self.direct and bool(self.attributes & ACTIVE) and not self.attributes & HIDDEN
                and self.partition == partition and self.loader.lower() == LOADER.lower())


def parse_entry(number, data):
    """Decode an efivarfs Boot#### value, including paths behind an AMI VenHw prefix."""
    attributes, path_length = struct.unpack_from("<IH", data, 4)
    end = 10
    while data[end:end + 2] != b"\0\0":
        if end + 2 > len(data):
            raise ValueError("unterminated label")
        end += 2
    label = data[10:end].decode("utf-16-le", "replace")
    path = data[end + 2:end + 2 + path_length]
    partition, layout, loader, direct = "", (), "", False
    offset = 0
    while offset + 4 <= len(path):
        kind, subtype, length = struct.unpack_from("<BBH", path, offset)
        if length < 4 or offset + length > len(path):
            break
        node = path[offset + 4:offset + length]
        if (kind, subtype) == (4, 1) and length == 42 and node[36:38] == b"\x02\x02":
            layout = struct.unpack_from("<IQQ", node)
            partition = str(uuid.UUID(bytes_le=node[20:36]))
            direct = offset == 0
        elif (kind, subtype) == (4, 4):
            loader = node.decode("utf-16-le", "replace").rstrip("\0")
        # AMI keeps the original path after an end node, so read the whole list.
        offset += length
    return BootEntry(number, attributes, label, partition, layout, loader, direct)


def parse_variables(text):
    entries, order = {}, []
    for line in text.splitlines():
        name, _, value = line.partition(" ")
        try:
            data = bytes.fromhex(value)
            if name == "BootOrder":
                order = [f"{item:04X}" for (item,) in struct.iter_unpack("<H", data[4:])]
            elif re.fullmatch("Boot[0-9A-F]{4}", name):
                entries[name[4:]] = parse_entry(name[4:], data)
        except (ValueError, struct.error):
            continue  # An entry this code cannot read is never changed.
    return entries, order


def stale_entries(entries, partitions):
    """Entries of earlier Nix2office installs whose EFI partition no longer exists."""
    return [entry for entry in entries.values()
            if entry.label.startswith(LABEL) and entry.loader.lower() == LOADER.lower()
            and entry.layout == ESP_LAYOUT and entry.partition not in partitions]


def ensure_boot_entry(remote, report, wait=sleep):
    """Make the ESP mounted at /mnt/boot the first UEFI boot choice, or raise.

    remote(command) returns (exit status, combined output).
    """
    def read(command):
        status, output = remote(command)
        if status:
            raise BootEntryError("UEFI записите не могат да се прочетат: " + output.strip())
        return output

    source = read("findmnt -rn -o SOURCE --mountpoint /mnt/boot").strip()
    if not re.fullmatch(r"/dev/[A-Za-z0-9]+", source):
        raise BootEntryError("EFI дялът на /mnt/boot не е разпознат.")
    fields = read(f"lsblk -dn -r -o PKNAME,PARTN,PARTUUID {source}").split()
    if len(fields) != 3:
        raise BootEntryError("EFI дялът на /mnt/boot не е разпознат.")
    disk, number, partition = fields[0], fields[1], fields[2].lower()

    error = ""
    for delay in (0, *RETRY_DELAYS):
        if delay:
            report(f"Firmware отказа UEFI записа · нов опит след {delay} s…")
            wait(delay)
        entries, order = parse_variables(read(READ_VARIABLES))
        valid = [item for item in entries.values() if item.boots(partition)]
        if not valid:
            status, output = remote(f"sudo -n efibootmgr --create --disk /dev/{disk} --part {number} "
                                    f"--label '{LABEL}' --loader '{LOADER}' 2>&1")
        elif order[:1] != [valid[0].number]:
            first = valid[0].number
            wanted = ",".join([first, *(item for item in order if item != first)])
            status, output = remote(f"sudo -n efibootmgr --bootorder {wanted} 2>&1")
        else:
            break
        if status:
            error = output.strip()
        entries, order = parse_variables(read(READ_VARIABLES))
        if order and order[0] in entries and entries[order[0]].boots(partition):
            break
    else:
        raise BootEntryError(
            "Системата е записана на диска, но firmware не прие UEFI запис за него. "
            "След рестарт компютърът може да не зареди от SSD.\n" + error)

    present = read("lsblk -nr -o PARTUUID").lower().split()
    for entry in stale_entries(entries, present):
        if remote(f"sudo -n efibootmgr --quiet --bootnum {entry.number} --delete-bootnum 2>&1")[0]:
            report(f"Старият UEFI запис Boot{entry.number} остава. Той не пречи на зареждането.")
    report("UEFI записът за вътрешния SSD е проверен и е първи по ред.")
