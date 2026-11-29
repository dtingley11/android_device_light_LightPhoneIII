#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare the staged GKI with Lineage's FCM 6 / Linux 5.10 requirements."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from paths import OUTPUT, SOURCE as ROOT


def parse_config(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('CONFIG_') and '=' in line:
            key, value = line.split('=', 1)
            result[key] = value
        elif line.startswith('# CONFIG_') and line.endswith(' is not set'):
            result[line.split()[1]] = 'n'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kernel', type=Path,
                        default=ROOT / 'vendor/light/LightPhoneIII/gki/Image')
    parser.add_argument('--configs', type=Path, default=ROOT / 'kernel/configs')
    parser.add_argument('--output', type=Path, default=OUTPUT / 'lp3/kernel-compatibility.json')
    args = parser.parse_args()
    kernel = args.kernel.read_bytes()
    manifest = json.loads((ROOT / 'vendor/light/LightPhoneIII/gki/manifest.json').read_text())
    if hashlib.sha256(kernel).hexdigest() != manifest['files']['Image']:
        parser.error('Kernel does not match the staged source-built GKI')
    start, end = kernel.find(b'IKCFG_ST'), kernel.find(b'IKCFG_ED')
    if start < 0 or end < start:
        parser.error('No embedded kernel configuration found')
    config_text = gzip.decompress(kernel[start + 8:end]).decode()
    actual = parse_config(config_text)
    base = args.configs / 's/android-5.10'
    required = parse_config((base / 'android-base.config').read_text())
    # The upstream metadata has multiple top-level elements.
    meta = ET.fromstring('<requirements>' + (base / 'android-base-conditional.xml').read_text()
                         + '</requirements>')
    groups = 0
    for group in meta.findall('group'):
        conditions = group.findall('conditions/config')
        if all(actual.get(item.findtext('key'), 'n') == item.findtext('value')
               for item in conditions):
            groups += 1
            for item in group.findall('config'):
                value = item.find('value')
                if value.get('type') != 'bool':
                    parser.error('Unsupported conditional value type; use upstream checkvintf')
                required[item.findtext('key')] = value.text
    mismatch = [{'name': key, 'required': value, 'observed': actual.get(key, 'n')}
                for key, value in required.items() if actual.get(key, 'n') != value]
    # Match the release string, not compiler version strings embedded elsewhere.
    match = re.search(rb'Linux version (5\.10\.\d+)[^\x00\n]*', kernel)
    if not match:
        parser.error('Linux 5.10 version string not found')
    version = match.group(1).decode()
    minimum = meta.find('kernel').get('minlts')
    version_ok = tuple(map(int, version.split('.'))) >= tuple(map(int, minimum.split('.')))
    result = {'kernel_sha256': hashlib.sha256(kernel).hexdigest(), 'kernel_version': version,
              'fcm_level': 6, 'minimum_lts': minimum, 'version_satisfied': version_ok,
              'requirements_checked': len(required), 'conditional_groups_applied': groups,
              'mismatches': mismatch, 'full_checkvintf_performed': False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(f'Kernel {version}: {len(required)} config requirements, {len(mismatch)} mismatches; '
          f'minimum {minimum}: {"PASS" if version_ok else "FAIL"}')
    if mismatch or not version_ok:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
