#!/usr/bin/env python3
"""Export a small Studio manifest for an OTA candidate eligible for independent verification."""

import argparse
import hashlib
import json
import os
import re
import struct
import tempfile
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

RECOVERY_DESCRIPTOR = 'META-INF/com/android/sleepyhead-recovery.json'
MAX_DESCRIPTOR = 24000
MAX_PACKAGE = 16 * 1024 ** 3
REGISTRY = Path(__file__).resolve().parents[1] / 'ota' / 'devices.json'
MODELS = {entry['codename']: set(entry['models']) for entry in json.loads(REGISTRY.read_text())}


def check_recovery(package, archive, facts, device, revision):
    descriptor = archive.getinfo(RECOVERY_DESCRIPTOR)
    if not 0 < descriptor.file_size <= 4096 or 'payload.bin' in archive.namelist():
        raise ValueError('Invalid recovery ZIP layout')
    data = json.loads(archive.read(descriptor))
    model = data.get('model')
    source = data.get('sourceBuild')
    target = data.get('targetBuild')
    if (not isinstance(model, str) or model not in MODELS[device]
            or data.get('schema') != 2 or data.get('device') != device
            or not isinstance(source, str) or not re.fullmatch(r'[a-f0-9]{40}', source)
            or target != revision or source == target
            or 'pre-build' in facts or 'pre-build-incremental' in facts
            or facts.get('ota-wipe') == 'yes' or facts.get('ota-downgrade') == 'yes'
            or '_UNSIGNED' in package.name):
        raise ValueError('Recovery candidate lacks exact update identity or is unsigned')
    archive.getinfo('META-INF/com/android/metadata.pb')
    archive.getinfo('META-INF/com/google/android/update-binary')
    archive.getinfo('META-INF/com/google/android/updater-script')
    with package.open('rb') as stream:
        stream.seek(-6, 2)
        start, magic, comment = struct.unpack('<H2sH', stream.read(6))
    if magic != b'\xff\xff' or not 6 < start <= comment or comment + 22 > package.stat().st_size:
        raise ValueError('Recovery OTA requires the Android whole-file signature footer')


def approved_url(value):
    if not isinstance(value, str):
        raise ValueError('Manifest needs direct HTTPS artifact URLs')
    parsed = urlsplit(value)
    if (
        parsed.scheme != 'https' or parsed.hostname is None or parsed.port is not None
        or parsed.username is not None or parsed.password is not None or parsed.fragment
        or '.' not in parsed.hostname or parsed.hostname.endswith('.example')
        or (parsed.hostname == 'gofile.io' and parsed.path.startswith('/d/'))
    ):
        raise ValueError('Manifest needs direct HTTPS artifact URLs')
    return parsed.hostname


def read_descriptor(path):
    with path.open('rb') as stream:
        raw = stream.read(MAX_DESCRIPTOR + 1)
    if len(raw) > MAX_DESCRIPTOR:
        raise ValueError('OTA descriptor exceeds maximum size')
    info = json.loads(raw)
    if not isinstance(info, dict):
        raise ValueError('OTA descriptor must be a JSON object')
    return info


def package_name(info):
    name = info['package']
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,150}\.zip', name):
        raise ValueError('Package must be a ZIP directly in the build output')
    return name


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def import_signed_recovery(target, info, allowed_hosts):
    package = target / package_name(info)
    if info['format'] != 'recovery' or '_UNSIGNED' in package.name:
        raise ValueError('Signed import requires a recovery OTA package')
    size, expected = info['size'], info['sha256']
    if type(size) is not int or not 0 < size <= MAX_PACKAGE or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Signed import requires the final ZIP byte size and SHA-256')
    mirrors = [] if github_stage else info['mirrors']
    if len(mirrors) != 2 or len({approved_url(mirror['url']) for mirror in mirrors}) != 2:
        raise ValueError('Signed import requires two independent mirrors')
    if any(approved_url(mirror[key]) not in allowed_hosts for mirror in mirrors for key in ('url', 'signature')):
        raise ValueError('Signed import contains a host outside SLEEPYHEAD_OTA_MIRROR_HOSTS')
    digest = hashlib.sha256()
    received = 0
    request = Request(mirrors[0]['url'], headers={'Accept-Encoding': 'identity'})
    with tempfile.TemporaryDirectory(dir=target) as staging:
        partial = Path(staging) / 'package.zip'
        with build_opener(RejectRedirects()).open(request, timeout=60) as response, partial.open('wb') as stream:
            if response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                raise ValueError('Mirror did not return the direct, unencoded OTA ZIP')
            while chunk := response.read(min(1024 * 1024, size - received + 1)):
                received += len(chunk)
                if received > size:
                    raise ValueError('Mirror exceeds the signed package size')
                digest.update(chunk)
                stream.write(chunk)
        if received != size or digest.hexdigest() != expected:
            raise ValueError('Mirror package does not match the declared byte size or SHA-256')
        partial.replace(package)


def export(target, device, revision, output, run, attempt, workflow, *, signed_descriptor=None, allowed_hosts=(), github_stage=False):
    descriptor = target / 'sleepyhead-ota-release.json' if signed_descriptor is None else signed_descriptor
    info = read_descriptor(descriptor)
    ota_format = info['format']
    if ota_format not in ('ab', 'virtual-ab', 'recovery'):
        raise ValueError('Unsupported OTA format')
    if not re.fullmatch(r'[0-9a-f]{40}', revision) or not re.fullmatch(r'[0-9a-f]{40}', workflow):
        raise ValueError('Recorded source and workflow must be immutable commits')
    if signed_descriptor is not None:
        if info.get('source') != revision:
            raise ValueError('Signed import source differs from the requested ROM commit')
        import_signed_recovery(target, info, allowed_hosts)
    package = target / package_name(info)
    if not package.is_file() or package.is_symlink():
        raise ValueError('Expected a regular ZIP from this build')
    with zipfile.ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) > 4096 or len(set(names)) != len(names):
            raise ValueError('Ambiguous OTA ZIP contents')
        metadata = archive.getinfo('META-INF/com/android/metadata')
        if metadata.file_size > 64 * 1024:
            raise ValueError('Missing or oversized OTA metadata')
        pairs = [line.split('=', 1) for line in archive.read(metadata).decode().splitlines()]
        facts = dict(pairs)
        ota_type = 'BLOCK' if ota_format == 'recovery' else 'AB'
        if len(pairs) != len(facts) or facts.get('pre-device') != device or facts.get('ota-type') != ota_type:
            raise ValueError('Package target or OTA format does not match this build job')
        if ota_format == 'recovery':
            check_recovery(package, archive, facts, device, revision)
        else:
            archive.getinfo('payload_properties.txt')
            with archive.open('payload.bin') as payload:
                if payload.read(4) != b'CrAU':
                    raise ValueError('Invalid update_engine payload')
    version = info['version']
    sequence = info['sequence']
    changelog = info['changelog']
    mirrors = [] if github_stage else info['mirrors']
    build_date = date.fromisoformat(info['date'])
    if (
        not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}', version)
        or type(sequence) is not int or not 1 <= sequence <= 9007199254740991
        or not 1 <= len(changelog) <= 24
        or not all(isinstance(line, str) and 1 <= len(line.strip()) <= 240 for line in changelog)
        or (not github_stage and (len(mirrors) != 2 or len({approved_url(mirror['url']) for mirror in mirrors}) != 2))
    ):
        raise ValueError('OTA descriptor data is invalid')
    for mirror in mirrors:
        approved_url(mirror['signature'])
    with package.open('rb') as binary:
        digest = hashlib.file_digest(binary, 'sha256').hexdigest()
    manifest = {
        'schema': 1, 'run': run, 'attempt': attempt, 'workflowCommit': workflow,
        'release': {
            'codename': device, 'channel': 'stable', 'format': ota_format,
            'version': version, 'sequence': sequence, 'date': build_date.isoformat(),
            'source': revision, 'size': package.stat().st_size, 'sha256': digest,
            'mirrors': [{'url': mirror['url'], 'signature': mirror['signature']} for mirror in mirrors],
            'changelog': [line.strip() for line in changelog],
        },
    }
    body = json.dumps(manifest, ensure_ascii=False)
    if len(body.encode('utf-8')) > MAX_DESCRIPTOR:
        raise ValueError('OTA manifest exceeds maximum size')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(body + '\n', encoding='utf-8')
    return package


if __name__ == '__main__':
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument('--target-dir', type=Path, required=True)
    options.add_argument('--device', choices=MODELS, required=True)
    options.add_argument('--source', required=True)
    options.add_argument('--output', type=Path, required=True)
    options.add_argument('--signed-descriptor', type=Path)
    options.add_argument('--github-stage', action='store_true')
    options.add_argument('--package-path', type=Path)
    args = options.parse_args()
    try:
        package = export(
            args.target_dir, args.device, args.source, args.output,
            int(os.environ['GITHUB_RUN_ID']), int(os.environ['GITHUB_RUN_ATTEMPT']), os.environ['GITHUB_SHA'],
            signed_descriptor=args.signed_descriptor,
            allowed_hosts=os.environ.get('SLEEPYHEAD_OTA_MIRROR_HOSTS', '').lower().split(),
            github_stage=args.github_stage,
        )
        if args.package_path is not None:
            args.package_path.write_text(str(package), encoding="utf-8")
    except (KeyError, TypeError, ValueError, OSError, struct.error, zipfile.BadZipFile) as error:
        options.exit(1, f'OTA manifest: {error}\n')
