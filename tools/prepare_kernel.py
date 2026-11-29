#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage the source-built LP3 GKI without replacing extracted OEM firmware."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from check_kernel import parse_config

from paths import DEVICE, SOURCE as ROOT
PROFILE = DEVICE / 'configs/kernel-gki.json'
OUTPUT = ROOT / 'vendor/light/LightPhoneIII/gki'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def embedded_config(data):
    start = data.index(b'IKCFG_ST') + 8
    end = data.index(b'IKCFG_ED', start)
    return parse_config(gzip.decompress(data[start:end]).decode())


def validate(image, symvers):
    profile = json.loads(PROFILE.read_text())
    firmware = ROOT / 'vendor/light/LightPhoneIII'
    stock = firmware / 'proprietary/kernel'
    manifest = json.loads((firmware / 'firmware-manifest.json').read_text())
    if digest(stock) != manifest['files']['proprietary/kernel']:
        raise ValueError('Extracted OEM kernel changed')
    data = image.read_bytes()
    if data[56:60] != b'ARM\x64':
        raise ValueError('Expected an uncompressed ARM64 Image')
    release = re.search(rb'Linux version (5\.10\.[^ \x00\n]+)', data)
    if not release or release[1].decode() != profile['release']:
        raise ValueError('Unsupported GKI release')
    if digest(symvers) != profile['symvers_sha256']:
        raise ValueError('GKI symbol versions differ from the supported LP3 module ABI')
    actual, expected = embedded_config(data), embedded_config(stock.read_bytes())
    # This build-directory path has no effect on the resulting device configuration.
    ignored = {'CONFIG_UNUSED_KSYMS_WHITELIST'}
    differences = [name for name in sorted((actual.keys() | expected.keys()) - ignored)
                   if actual.get(name, 'n') != expected.get(name, 'n')]
    if differences:
        raise ValueError('GKI configuration differs from the supported LP3 configuration: '
                         + ', '.join(differences))
    return profile


def verify():
    manifest = json.loads((OUTPUT / 'manifest.json').read_text())
    profile = validate(OUTPUT / 'Image', OUTPUT / 'vmlinux.symvers')
    if (manifest.get('profile_sha256') != digest(PROFILE)
            or manifest.get('source_revision') != profile['source_revision']):
        raise ValueError('Kernel staging belongs to another source profile')
    for name in ('Image', 'vmlinux.symvers'):
        if digest(OUTPUT / name) != manifest['files'][name]:
            raise ValueError('Staged kernel input changed: ' + name)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, help='Pinned kernel build output containing Image and vmlinux.symvers')
    parser.add_argument('--source', type=Path, help='Matching common-kernel source checkout')
    parser.add_argument('--verify', action='store_true', help='Check the existing staged kernel')
    args = parser.parse_args()
    if args.verify:
        if args.dist or args.source:
            parser.error('--verify cannot be combined with staging inputs')
        verify()
        print('PASS: staged source-built GKI, configuration and module ABI')
        return
    if not args.dist or not args.source:
        parser.error('Use --dist and --source, or --verify')
    image, symvers = args.dist / 'Image', args.dist / 'vmlinux.symvers'
    profile = validate(image, symvers)
    revision = profile['source_revision']
    def git(*command):
        return subprocess.check_output(['git', '-C', str(args.source), *command], text=True).strip()
    allowed = {'README.md', 'Documentation/android-common-kernel.md', 'lp3-manifest.xml'}
    changed = set(git('diff', '--name-only', revision).splitlines())
    if changed - allowed or git('status', '--porcelain', '--untracked-files=no'):
        raise ValueError('Kernel source differs from the pinned GKI revision')
    manifest = {'source_repository': profile['source_repository'], 'source_revision': revision,
                'source_checkout_revision': git('rev-parse', 'HEAD'),
                'release': profile['release'], 'profile_sha256': digest(PROFILE),
                'files': {'Image': digest(image), 'vmlinux.symvers': digest(symvers)}}
    if OUTPUT.exists():
        previous = verify()
        if previous['files'] != manifest['files']:
            raise ValueError('Another kernel is staged; preserve it before preparing a replacement')
        print('Source-built GKI already staged and verified')
        return
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.gki-', dir=OUTPUT.parent) as directory:
        stage = Path(directory) / 'gki'
        stage.mkdir()
        shutil.copy2(image, stage / 'Image')
        shutil.copy2(symvers, stage / 'vmlinux.symvers')
        (stage / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        for name, expected in manifest['files'].items():
            if digest(stage / name) != expected:
                raise ValueError('Kernel changed while staging')
        stage.rename(OUTPUT)
    verify()
    print('Staged source-built GKI: ' + profile['release'])


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit('Kernel preparation failed: ' + str(error)) from None
