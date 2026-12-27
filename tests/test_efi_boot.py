"""UEFI entry repair against a fake firmware, using variables read from an ASRock D1800B-ITX."""
from pathlib import Path
import re
import struct
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from nix2office.efi_boot import (LOADER, BootEntryError, ensure_boot_entry, parse_entry,
                                 parse_variables, stale_entries)

OLD = '46c20d18-5e2c-4cb3-a9fd-7958f5703054'
NEW = 'ed3a859d-b69b-4fa4-8e67-95a945585c95'
HIDDEN_BY_AMI = (
    '07000000090000008c004c0069006e0075007800200042006f006f00740020004d0061006e006100670065007200000001041400'
    'e775e299a075374ba2e6c5385e6c00cb7fff040004012a000100000000080000000000000000100000000000180dc2462c5eb34c'
    'a9fd7958f57030540202040446005c004500460049005c00730079007300740065006d0064005c00730079007300740065006d00'
    '64002d0062006f006f0074007800360034002e0065006600690000007fff0400')
LEGACY_DISK = (
    '07000000010000000d004800610072006400200044007200690076006500200000000501090002000000007fff0400'
    '0000474f00004e4f')


def entry(partition, label='Linux Boot Manager', loader=LOADER, start=2048):
    file_path = (loader + '\0').encode('utf-16-le')
    path = (struct.pack('<BBHIQQ', 4, 1, 42, 1, start, 1048576) + uuid.UUID(partition).bytes_le + b'\x02\x02'
            + struct.pack('<BBH', 4, 4, 4 + len(file_path)) + file_path + b'\x7f\xff\x04\0')
    return (struct.pack('<IIH', 7, 1, len(path)) + (label + '\0').encode('utf-16-le') + path).hex()


class Firmware:
    def __init__(self, entries, order, refused_writes=0):
        self.entries, self.order, self.refused, self.writes = dict(entries), list(order), refused_writes, []

    def __call__(self, command):
        if command.startswith('findmnt'):
            return 0, '/dev/sda1\n'
        if 'PKNAME' in command:
            return 0, f'sda 1 {NEW}\n'
        if command == 'lsblk -nr -o PARTUUID':
            return 0, f'\n{NEW}\n538eba28-02\n'
        if 'efivars' in command:
            lines = [f'Boot{number} {value}' for number, value in self.entries.items()]
            order = '07000000' + ''.join(struct.pack('<H', int(item, 16)).hex() for item in self.order)
            return 0, '\n'.join([*lines, 'BootOrder ' + order]) + '\n'
        assert command.startswith('sudo -n efibootmgr'), command
        self.writes.append(command)
        if self.refused:
            self.refused -= 1
            return 5, 'Could not prepare Boot variable: Input/output error\n'
        if '--create' in command:
            assert '--disk /dev/sda --part 1 ' in command and f"'{LOADER}'" in command
            number = next(f'{i:04X}' for i in range(16) if f'{i:04X}' not in self.entries)
            self.entries[number] = entry(NEW)
            self.order.insert(0, number)
        elif '--delete-bootnum' in command:
            number = re.search('--bootnum ([0-9A-F]{4})', command)[1]
            del self.entries[number]
            self.order.remove(number)
        else:
            self.order = re.search('--bootorder ([0-9A-F,]+)', command)[1].split(',')
        return 0, ''


class BootEntryTests(unittest.TestCase):
    def ensure(self, firmware):
        self.reports, self.waits = [], []
        ensure_boot_entry(firmware, self.reports.append, self.waits.append)

    def test_entry_hidden_by_ami_is_decoded_and_not_accepted(self):
        found = parse_entry('0000', bytes.fromhex(HIDDEN_BY_AMI))
        self.assertEqual((found.label, found.partition, found.loader), ('Linux Boot Manager', OLD, LOADER))
        self.assertEqual(found.attributes, 9)
        self.assertFalse(found.boots(OLD))
        self.assertTrue(parse_entry('0001', bytes.fromhex(entry(NEW))).boots(NEW))

    def test_refused_first_write_is_retried_and_stale_entry_removed(self):
        firmware = Firmware({'0000': HIDDEN_BY_AMI, '0001': LEGACY_DISK}, ['0001', '0000'], refused_writes=1)
        self.ensure(firmware)
        self.assertEqual(firmware.order, ['0002', '0001'])
        self.assertEqual(self.waits, [1])
        self.assertNotIn('0000', firmware.entries)
        self.assertIn('първи по ред', self.reports[-1])

    def test_working_entry_needs_no_write(self):
        firmware = Firmware({'0000': entry(NEW), '0001': LEGACY_DISK}, ['0000', '0001'])
        self.ensure(firmware)
        self.assertEqual(firmware.writes, [])

    def test_existing_entry_is_moved_first_without_a_duplicate(self):
        firmware = Firmware({'0000': entry(NEW), '0001': LEGACY_DISK}, ['0001', '0000'])
        self.ensure(firmware)
        self.assertEqual(firmware.order, ['0000', '0001'])
        self.assertEqual(len(firmware.writes), 1)

    def test_permanent_refusal_is_an_error_and_deletes_nothing(self):
        firmware = Firmware({'0000': HIDDEN_BY_AMI}, ['0000'], refused_writes=99)
        with self.assertRaisesRegex(BootEntryError, 'Input/output error'):
            self.ensure(firmware)
        self.assertEqual(self.waits, [1, 2, 5, 10])
        self.assertFalse(any('delete' in command for command in firmware.writes))

    def test_only_own_entries_of_missing_partitions_are_stale(self):
        values = {'0000': entry(OLD), '0001': entry(NEW), '0002': entry(OLD, label='ubuntu'),
                  '0003': entry(OLD, loader='\\EFI\\ubuntu\\shimx64.efi'), '0004': entry(OLD, start=4096),
                  '0005': LEGACY_DISK, '0006': 'ff'}
        entries, _ = parse_variables('\n'.join(f'Boot{number} {value}' for number, value in values.items()))
        self.assertEqual([item.number for item in stale_entries(entries, [NEW])], ['0000'])


if __name__ == '__main__':
    unittest.main()
