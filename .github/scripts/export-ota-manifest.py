#!/usr/bin/env python3
"""Export a small Studio manifest only when the build produced a signed A/B candidate."""

import argparse
import hashlib
import json
import os
import re
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


def approved_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme != 'https' or parsed.hostname is None or parsed.port is not None
        or parsed.username is not None or parsed.password is not None or parsed.fragment
        or '.' not in parsed.hostname or parsed.hostname.endswith('.example')
    ):
        raise ValueError('Manifest needs direct HTTPS artifact URLs')
    return parsed.hostname


def export(target, device, revision, output, run, attempt, workflow):
    descriptor = target / 'sleepyhead-ota-release.json'
    if not descriptor.is_file():
        return
    if descriptor.stat().st_size > 24000:
        raise ValueError('OTA descriptor exceeds maximum size')
    info = json.loads(descriptor.read_text(encoding='utf-8'))
    name = info['package']
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}\.zip', name):
        raise ValueError('Package must be a ZIP directly in the build output')
    package = target / name
    if not package.is_file() or package.is_symlink():
        raise ValueError('Expected a regular ZIP from this build')
    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) > 4096 or len(set(names)) != len(names):
            raise ValueError('Ambiguous OTA ZIP contents')
        metadata = archive.getinfo('META-INF/com/android/metadata')
        if metadata.file_size > 64 * 1024 or 'payload_properties.txt' not in names:
            raise ValueError('Missing or oversized OTA metadata')
        pairs = [line.split('=', 1) for line in archive.read(metadata).decode().splitlines()]
        facts = dict(pairs)
        if len(pairs) != len(facts) or facts.get('pre-device') != device or facts.get('ota-type') != 'AB':
            raise ValueError('A/B package target does not match this build job')
        with archive.open('payload.bin') as payload:
            if payload.read(4) != b'CrAU':
                raise ValueError('Invalid update_engine payload')
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(r'[0-9a-f]{40}', workflow):
        raise ValueError('Recorded source and workflow must be immutable commits')
    version = info['version']
    sequence = info['sequence']
    changelog = info['changelog']
    mirrors = info['mirrors']
    build_date = date.fromisoformat(info['date'])
    if (
        not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}', version)
        or type(sequence) is not int or not 1 <= sequence <= 9007199254740991
        or info['format'] not in ('ab', 'virtual-ab') or not 1 <= len(changelog) <= 24
        or not all(isinstance(line, str) and 1 <= len(line.strip()) <= 240 for line in changelog)
        or len(mirrors) != 2
        or len({approved_url(mirror['url']) for mirror in mirrors}) != 2
    ):
        raise ValueError('OTA descriptor data is invalid')
    for mirror in mirrors:
        approved_url(mirror['signature'])
    with package.open('rb') as binary:
        digest = hashlib.file_digest(binary, 'sha256').hexdigest()
    manifest = {
        'schema': 1, 'run': run, 'attempt': attempt, 'workflowCommit': workflow,
        'release': {
            'codename': device, 'channel': 'stable', 'format': info['format'],
            'version': version, 'sequence': sequence, 'date': build_date.isoformat(),
            'source': revision, 'size': package.stat().st_size, 'sha256': digest,
            'mirrors': [{'url': mirror['url'], 'signature': mirror['signature']} for mirror in mirrors],
            'changelog': [line.strip() for line in changelog],
        },
    }
    body = json.dumps(manifest, ensure_ascii=False)
    if len(body.encode('utf-8')) > 24000:
        raise ValueError('OTA manifest exceeds maximum size')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(body + '\n', encoding='utf-8')


if __name__ == '__main__':
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument('--target-dir', type=Path, required=True)
    options.add_argument('--device', choices=['c2s', 'c1s', 'x1s', 'y2s', 'z3s', 'r8s'], required=True)
    options.add_argument('--source', required=True)
    options.add_argument('--output', type=Path, required=True)
    options = options.parse_args()
    export(
        options.target_dir, options.device, options.source, options.output,
        int(os.environ['GITHUB_RUN_ID']), int(os.environ['GITHUB_RUN_ATTEMPT']), os.environ['GITHUB_SHA'],
    )
