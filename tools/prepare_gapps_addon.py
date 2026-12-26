#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage images for a separate, signed LP3 MindTheGapps recovery OTA."""

import argparse
from pathlib import Path, PurePosixPath
import shutil
import stat
import zipfile


PARTITIONS = ('product', 'system_ext')
REBUILD_IMAGES = {
    'product.img', 'product.map', 'system_ext.img', 'system_ext.map',
    'vbmeta.img', 'vbmeta_system.img', 'super_empty.img',
}
REQUIRED_APKS = {
    'system/product/priv-app/GmsCore/GmsCore.apk',
    'system/product/priv-app/Phonesky/Phonesky.apk',
    'system/system_ext/priv-app/GoogleServicesFramework/GoogleServicesFramework.apk',
}


def properties(text):
    return dict(line.split('=', 1) for line in text.splitlines()
                if '=' in line and not line.startswith('#'))


def stage_target_files(base, output):
    output.mkdir(parents=True)
    for entry in base.iterdir():
        destination = output / entry.name
        if entry.name in {'META', 'PRODUCT', 'SYSTEM_EXT'}:
            shutil.copytree(entry, destination, symlinks=True)
        elif entry.name == 'IMAGES':
            destination.mkdir()
            for image in entry.iterdir():
                if image.name not in REBUILD_IMAGES and not image.name.startswith('unsparse_'):
                    (destination / image.name).symlink_to(image.resolve())
        else:
            destination.symlink_to(entry.resolve(), target_is_directory=entry.is_dir())


def stage_apps(package, output):
    added_paths = {partition: {} for partition in PARTITIONS}
    for entry in package.infolist():
        path = PurePosixPath(entry.filename)
        if len(path.parts) < 3 or path.parts[:2] not in {
                ('system', 'product'), ('system', 'system_ext')}:
            continue
        if '..' in path.parts or path.is_absolute():
            raise ValueError(f'Invalid archive path: {entry.filename}')
        if entry.is_dir() or path.parts[:4] == ('system', 'product', 'priv-app', 'VelvetTitan'):
            continue
        if stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
            raise ValueError(f'Expected a regular file: {entry.filename}')
        partition = path.parts[1]
        partition_root = output / partition.upper()
        relative = PurePosixPath(*path.parts[2:])
        destination = partition_root / relative
        if not destination.parent.resolve().is_relative_to(partition_root):
            raise ValueError(f'Archive path crosses a symlink: {entry.filename}')
        for parent in reversed(relative.parents):
            if parent != PurePosixPath('.') and not (partition_root / parent).exists():
                (partition_root / parent).mkdir(mode=0o755)
                added_paths[partition][f'{partition}/{parent}'] = '755'
        with package.open(entry) as source, destination.open('xb') as target:
            shutil.copyfileobj(source, target)
        destination.chmod(0o644)
        added_paths[partition][f'{partition}/{relative}'] = '644'

    for partition, paths in added_paths.items():
        config = output / 'META' / f'{partition}_filesystem_config.txt'
        with config.open('a') as stream:
            for path, mode in sorted(paths.items()):
                stream.write(f'{path} 0 0 {mode} capabilities=0x0\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path, help='Target files directory for the verified base OTA')
    parser.add_argument('gapps', type=Path, help='ARM64 MindTheGapps ZIP for Android 16')
    parser.add_argument('output', type=Path, help='New target files directory for the add-on')
    args = parser.parse_args()
    base = args.base.resolve()
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(base) or base.is_relative_to(output):
        parser.error('Choose a new output directory separate from the base')
    system = properties((base / 'SYSTEM/build.prop').read_text())
    misc = base / 'META/misc_info.txt'
    metadata = properties(misc.read_text())
    if system.get('ro.product.system.device') != 'LightPhoneIII':
        parser.error('Expected LP3 target files')
    if system.get('ro.build.version.sdk') != '36':
        parser.error('Expected Android 16 target files')
    if any(metadata.get(f'avb_{partition}_hashtree_enable') != 'true'
           for partition in PARTITIONS):
        parser.error('Expected Verified Boot hashtrees for product and system_ext')
    with zipfile.ZipFile(args.gapps) as package:
        build = properties(package.read('build.prop').decode())
        if build.get('arch') != 'arm64' or build.get('version') != '36':
            parser.error('Expected an ARM64 MindTheGapps package for Android 16')
        if not REQUIRED_APKS.issubset(package.namelist()):
            parser.error('The package is missing the Play Store or its dependencies')
        stage_target_files(base, output)
        stage_apps(package, output)
    (output / 'META/misc_info.txt').write_text(''.join(
        line for line in misc.read_text().splitlines(keepends=True)
        if not line.startswith('vbmeta_digest=')
    ))
    print(f'Staged an optional LP3 GApps update for {system["ro.build.version.incremental"]}')


if __name__ == '__main__':
    main()
