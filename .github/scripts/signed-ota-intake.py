#!/usr/bin/env python3
"""Move a reviewed, Android-signed recovery build into private GitHub Release staging."""

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import zipfile

spec = importlib.util.spec_from_file_location('github_ota', Path(__file__).with_name('github-ota.py'))
github = importlib.util.module_from_spec(spec)
spec.loader.exec_module(github)

REPO = github.REPOSITORY
LIMIT = 24_000
CHUNK = 1024 * 1024
DESCRIPTOR = 'META-INF/com/android/sleepyhead-recovery.json'
METADATA = 'META-INF/com/android/metadata'
FACTS_FILE = 'candidate.json'
INTAKE_FILE = 'sleepyhead-ota-intake.json'
SHA1 = re.compile('[0-9a-f]{40}')
SHA256 = re.compile('[0-9a-f]{64}')
DEVICES = ('x1s', 'y2s', 'z3s', 'c1s', 'c2s', 'r8s')
SEQUENCE_LIMIT = 9_007_199_254_740_991


def read_zip_json(archive, name, maximum=LIMIT):
    info = archive.getinfo(name)
    if archive.namelist().count(name) != 1 or not 0 < info.file_size <= maximum:
        raise ValueError(f'Unexpected archive content: {name}')
    return json.loads(archive.read(info))


def zip_identity(package):
    with zipfile.ZipFile(package) as archive:
        details = read_zip_json(archive, DESCRIPTOR, 4096)
        info = archive.getinfo(METADATA)
        if archive.namelist().count(METADATA) != 1 or not 0 < info.file_size <= 65536:
            raise ValueError('Recovery ZIP metadata must be unique and bounded')
        pairs = [line.split('=', 1) for line in archive.read(info).decode().splitlines()]
        facts = dict(pairs)
        if len(pairs) != len(facts):
            raise ValueError('Recovery ZIP repeats Android metadata fields')
    if (details['schema'] != 2 or details['device'] not in DEVICES
            or details['device'] != facts.get('pre-device') or facts.get('ota-type') != 'BLOCK'
            or not SHA1.fullmatch(details['sourceBuild']) or not SHA1.fullmatch(details['targetBuild'])
            or details['sourceBuild'] == details['targetBuild']
            or not re.fullmatch('SM-[A-Z0-9]+', details['model'])
            or any(facts.get(name, 'no') != 'no' for name in ('ota-downgrade', 'ota-spl-downgrade', 'ota-wipe'))
            or 'pre-build' in facts or 'pre-build-incremental' in facts):
        raise ValueError('Recovery ZIP identity is invalid')
    timestamp = int(facts['post-timestamp'])
    if not 0 < timestamp < 4_102_444_800:
        raise ValueError('Invalid build timestamp')
    return {
        'device': details['device'], 'model': details['model'],
        'base': details['sourceBuild'], 'source': details['targetBuild'],
        'timestamp': timestamp,
        'metadata': {
            'device': details['device'], 'otaType': 'BLOCK', 'virtualAB': None,
            'postTimestamp': timestamp, 'securityPatch': facts['post-security-patch-level'],
            'postBuild': facts['post-build'], 'preBuild': None,
            'version': facts.get('post-build-incremental', ''),
        },
    }


def record(package, output):
    if (os.environ['GITHUB_REPOSITORY'] != REPO or os.environ['GITHUB_REF'] != 'refs/heads/main'
            or not package.name.endswith('_UNSIGNED.zip') or package.is_symlink()):
        raise ValueError('Candidate facts require an unsigned recovery build on main')
    identity = zip_identity(package)
    if (identity['device'], identity['model'], identity['base'], identity['source']) != (
        os.environ['TARGET'], os.environ['OTA_MODEL'], os.environ['OTA_BASE_REVISION'],
        os.environ['SOURCE_REF'],
    ):
        raise ValueError('Candidate disagrees with the requested build target')
    with zipfile.ZipFile(package) as archive:
        if archive.comment:
            raise ValueError('Candidate already has a ZIP comment')
    with package.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    data = {
        **identity, 'schema': 1, 'run': int(os.environ['GITHUB_RUN_ID']),
        'attempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'workflowCommit': os.environ['GITHUB_SHA'],
        'unsignedSha256': digest, 'unsignedSize': package.stat().st_size,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data) + '\n', encoding='utf-8')


def fetch_small(endpoint, asset, zipped=False):
    size = asset['size_in_bytes'] if zipped else asset['size']
    if not 0 < size <= LIMIT * 2 or not re.fullmatch(r'sha256:[0-9a-f]{64}', asset.get('digest') or ''):
        raise ValueError('Intake attachment lacks a trusted digest or exceeds its limit')
    media_type = 'application/vnd.github+json' if zipped else 'application/octet-stream'
    data = subprocess.check_output(['gh', 'api', endpoint, '-H', f'Accept: {media_type}'], timeout=30)
    if len(data) != size or 'sha256:' + hashlib.sha256(data).hexdigest() != asset['digest']:
        raise ValueError('GitHub intake attachment did not match its digest')
    return data


def unique_asset(assets, name):
    matches = [asset for asset in assets if asset['name'] == name and not asset.get('expired', False)]
    if len(matches) != 1:
        raise ValueError(f'Expected exactly one GitHub attachment called {name}')
    return matches[0]


def facts_for(run_id, device):
    if type(run_id) is not int or not 0 < run_id <= SEQUENCE_LIMIT or device not in DEVICES:
        raise ValueError('Invalid recovery build execution or device')
    root = f'repos/{REPO}/actions/runs/{run_id}'
    run = github.gh_json(root)
    if (run['id'] != run_id or run['head_branch'] != 'main'
            or run['head_repository']['full_name'] != REPO or run['conclusion'] != 'success'
            or run['path'].split('@', 1)[0] != '.github/workflows/build.yml'):
        raise ValueError('Select a completed recovery build in the official repository')
    name = f"sleepyhead-ota-candidate-facts-{device}-{run['run_attempt']}"
    asset = unique_asset(github.gh_json(root + f'/artifacts?name={name}')['artifacts'], name)
    data = fetch_small(f"repos/{REPO}/actions/artifacts/{asset['id']}/zip", asset, zipped=True)
    with zipfile.ZipFile(BytesIO(data)) as archive:
        if archive.namelist() != [FACTS_FILE]:
            raise ValueError('Candidate facts have an unexpected archive layout')
        facts = read_zip_json(archive, FACTS_FILE)
    if (facts['schema'], facts['run'], facts['attempt'], facts['workflowCommit'], facts['device']) != (
        1, run_id, run['run_attempt'], run['head_sha'], device,
    ):
        raise ValueError('Candidate facts refer to a different workflow attempt')
    return facts


def sign_candidate(package, output, facts, certificate, key, password_fd):
    if (package.is_symlink() or not package.name.endswith('_UNSIGNED.zip')
            or output.suffix != '.zip' or output.exists() or output.is_symlink()
            or password_fd < 3):
        raise ValueError('Expected an unsigned candidate, new signed ZIP and dedicated password descriptor')
    if any(facts.get(field) != value for field, value in zip_identity(package).items()):
        raise ValueError('Unsigned ZIP identity differs from the completed build')
    anchors = json.loads((Path(__file__).resolve().parents[1] / 'ota/recovery-cert-sha256.json').read_text())
    cert = subprocess.check_output(['openssl', 'x509', '-in', str(certificate), '-outform', 'DER'])
    if hashlib.sha256(cert).hexdigest() != anchors[facts['device']]:
        raise ValueError('Wrong Android signing certificate')

    with tempfile.TemporaryDirectory(prefix='ota-sign-', dir=output.parent) as work:
        pending = Path(work) / 'package.zip'
        cms_path = Path(work) / 'signature.der'
        command = [
            'openssl', 'cms', '-sign', '-noattr', '-binary', '-md', 'sha256', '-signer', str(certificate),
            '-inkey', str(key), '-passin', f'fd:{password_fd}', '-outform', 'DER', '-out', str(cms_path),
        ]
        with package.open('rb') as source, pending.open('xb') as signed:
            size = os.fstat(source.fileno()).st_size
            if size != facts['unsignedSize'] or not 22 <= size <= 16 * 1024**3:
                raise ValueError('Candidate ZIP size differs from the completed build')
            source.seek(-22, os.SEEK_END)
            end = source.read(22)
            if not end.startswith(b'PK\x05\x06') or end[-2:] != b'\x00\x00':
                raise ValueError('Unsigned installer must end with an empty ZIP comment')
            source.seek(0)
            digest = hashlib.sha256()
            with subprocess.Popen(command, stdin=subprocess.PIPE, pass_fds=(password_fd,)) as signer:
                with signer.stdin as stream:
                    remaining = size - 2
                    while remaining:
                        chunk = source.read(min(remaining, CHUNK))
                        if not chunk:
                            raise ValueError('Candidate ZIP ended while signing')
                        digest.update(chunk)
                        signed.write(chunk)
                        stream.write(chunk)
                        remaining -= len(chunk)
                if signer.wait() != 0:
                    raise ValueError('Android signer failed')
            digest.update(b'\x00\x00')
            if digest.hexdigest() != facts['unsignedSha256']:
                raise ValueError('Unsigned ZIP contents differ from the completed build')
            cms = cms_path.read_bytes()
            length = len(cms) + 6
            if not 6 < length <= 65535 or b'PK\x05\x06' in cms:
                raise ValueError('Signature cannot be encoded in the Android ZIP footer')
            signed.write(struct.pack('<H', length) + cms + struct.pack('<H2sH', length, b'\xff\xff', length))
            signed.flush()
            os.fsync(signed.fileno())
        os.link(pending, output)


def verify_package(package, facts, pinned):
    if package.is_symlink() or not package.is_file() or not 28 <= package.stat().st_size <= 16 * 1024**3:
        raise ValueError('Expected a local signed recovery ZIP up to 16 GiB')
    if any(facts.get(field) != value for field, value in zip_identity(package).items()):
        raise ValueError('Signed ZIP target or base differs from the authenticated build')
    size = package.stat().st_size
    with package.open('rb') as stream:
        stream.seek(-6, os.SEEK_END)
        start, marker, comment = struct.unpack('<H2sH', stream.read(6))
        content_size = size - comment - 2
        if marker != b'\xff\xff' or start != comment or not 6 < start or content_size < 20:
            raise ValueError('Missing Android whole-file signature')
        stream.seek(content_size - 20)
        tail = stream.read()
        if (not tail.startswith(b'PK\x05\x06') or b'PK\x05\x06' in tail[4:]
                or struct.unpack_from('<H', tail, 20)[0] != comment):
            raise ValueError('Ambiguous Android ZIP signature')
        with tempfile.TemporaryDirectory(prefix='ota-signature-') as directory:
            cms = Path(directory) / 'signature.der'
            pem = Path(directory) / 'signer.pem'
            cms.write_bytes(tail[22:-6])
            subprocess.run(['openssl', 'cms', '-cmsout', '-inform', 'DER', '-in', str(cms),
                            '-certsout', str(pem), '-out', os.devnull], check=True)
            if pem.read_bytes().count(b'-----BEGIN CERTIFICATE-----') != 1:
                raise ValueError('Expected one Android signing certificate')
            cert = subprocess.check_output(['openssl', 'x509', '-in', str(pem), '-outform', 'DER'])
            if hashlib.sha256(cert).hexdigest() != pinned:
                raise ValueError('ZIP is signed with a different Android certificate')
            unsigned_sha = hashlib.sha256()
            signed_sha = hashlib.sha256()
            stream.seek(0)
            command = ['openssl', 'cms', '-verify', '-binary', '-inform', 'DER', '-nointern', '-noverify',
                       '-certfile', str(pem), '-in', str(cms), '-content', '/dev/stdin', '-out', os.devnull]
            with subprocess.Popen(command, stdin=subprocess.PIPE) as verifier:
                try:
                    with verifier.stdin as pipe:
                        remaining = content_size
                        while remaining:
                            chunk = stream.read(min(remaining, CHUNK))
                            if not chunk:
                                raise ValueError('Signed ZIP was truncated')
                            unsigned_sha.update(chunk)
                            signed_sha.update(chunk)
                            pipe.write(chunk)
                            remaining -= len(chunk)
                except BrokenPipeError as error:
                    raise ValueError('Android whole-file signature is invalid') from error
                if verifier.wait() != 0:
                    raise ValueError('Android whole-file signature is invalid')
        unsigned_sha.update(b'\x00\x00')
        signed_sha.update(tail[20:])
        if (content_size + 2, unsigned_sha.hexdigest()) != (facts['unsignedSize'], facts['unsignedSha256']):
            raise ValueError('Signed ZIP does not contain the exact authenticated build bytes')
    return size, signed_sha.hexdigest()


def validate_release_data(release, facts):
    if (release['codename'], release['source'], release['date'], release['format'], release['channel']) != (
        facts['device'], facts['source'],
        datetime.fromtimestamp(facts['timestamp'], timezone.utc).date().isoformat(), 'recovery', 'stable',
    ):
        raise ValueError('Release metadata differs from the authenticated candidate')
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', release['version'])
            or type(release['sequence']) is not int or not 0 < release['sequence'] <= SEQUENCE_LIMIT
            or type(release['size']) is not int or not 0 < release['size'] <= 16 * 1024**3
            or not SHA256.fullmatch(release['sha256'])
            or not 1 <= len(release['changelog']) <= 24
            or not all(isinstance(line, str) and 1 <= len(line.strip()) <= 240 for line in release['changelog'])
            or release['mirrors'] != []):
        raise ValueError('Release version, sequence, size, SHA-256 or notes are invalid')


def submit(args):
    if not os.environ.get('GH_TOKEN'):
        raise ValueError('Load the signing station’s own GitHub credential into GH_TOKEN')
    facts = facts_for(args.run, args.device)
    anchors = json.loads((Path(__file__).resolve().parents[1] / 'ota/recovery-cert-sha256.json').read_text())
    size, digest = verify_package(args.package, facts, anchors[args.device])
    notes = ([line.strip() for line in args.notes.read_text().splitlines() if line.strip()]
             if args.notes else [f"Atualização da ROM a partir do commit {facts['source'][:12]}."])
    release = {
        'codename': args.device, 'source': facts['source'],
        'date': datetime.fromtimestamp(facts['timestamp'], timezone.utc).date().isoformat(),
        'channel': 'stable', 'format': 'recovery', 'version': args.version or facts['source'][:12],
        'sequence': args.sequence if args.sequence is not None else facts['timestamp'],
        'size': size, 'sha256': digest, 'changelog': notes, 'mirrors': [],
    }
    validate_release_data(release, facts)
    # GitHub's workflow token can stage Releases at the default branch. The
    # authenticated build provenance is independent of that Release reference.
    release_ref = 'main' if args.default_branch_release else facts['workflowCommit']
    release_id = github.stage_release(args.package, release, facts['model'], release_ref)
    manifest = json.dumps({'schema': 1, 'candidate': facts, 'release': release, 'releaseRef': release_ref},
                          ensure_ascii=False).encode() + b'\n'
    if len(manifest) > LIMIT:
        raise ValueError('Intake manifest exceeds its limit')
    endpoint = f'repos/{REPO}/releases/{release_id}/assets'
    matches = [item for item in github.gh_json(endpoint) if item['name'] == INTAKE_FILE]
    if matches:
        if len(matches) != 1 or matches[0].get('digest') != 'sha256:' + hashlib.sha256(manifest).hexdigest():
            raise ValueError('Draft already has a different manifest')
    else:
        url = f'https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets?name={INTAKE_FILE}'
        with tempfile.TemporaryDirectory(prefix='ota-intake-') as directory:
            path = Path(directory) / INTAKE_FILE
            path.write_bytes(manifest)
            subprocess.run(
                ['curl', '--fail', '--silent', '--show-error', '--max-time', '40',
                 '--header', '@-', '--data-binary', '@' + str(path), '--output', os.devnull, url],
                input='Authorization: Bearer ' + os.environ['GH_TOKEN'] + '\nContent-Type: application/json\n',
                text=True, check=True)
    subprocess.run(['gh', 'workflow', 'run', 'build.yml', '--repo', REPO, '--ref', 'main',
                    '-f', f'TARGET={args.device}', '-f', f'STAGED_RELEASE_ID={release_id}'], check=True)
    print(f'Private GitHub Release draft #{release_id} queued for Studio intake.')


PILOT_ORIGINAL_ID = 482514091
PILOT_NAME = 'Sleepyhead-r8s-Candidata.zip'
PILOT_SHA = '01554dbccbd339db279ad1728fe29b87d204e151067b8479b659338daab2b748'
PILOT_SIZE = 2399488
PILOT_BASE = '71cbed8475a9265ea177b7b1e0273b9766097991'
PILOT_TARGET = 'af6842021f400568d62afd02ff6cb0f3fdd7ed18'
PILOT_VERSION = f'r8s-candidata-{PILOT_TARGET[:7]}'


def pilot_report(release_id, output):
    if release_id != PILOT_ORIGINAL_ID:
        raise ValueError('The r8s pilot must come from its pinned GitHub draft')
    remote = github.gh_json(f'repos/{REPO}/releases/{release_id}')
    if not remote['draft'] or remote['tag_name'] != f'r8s-system-pilot-{PILOT_TARGET[:7]}':
        raise ValueError('The pilot source must remain private')
    asset = unique_asset(remote['assets'], PILOT_NAME)
    if asset['size'] != PILOT_SIZE or asset['state'] != 'uploaded':
        raise ValueError('The pilot asset does not match its expected size')
    with tempfile.TemporaryDirectory(prefix='ota-system-pilot-') as directory:
        package = Path(directory) / PILOT_NAME
        with package.open('xb') as stream:
            subprocess.run(['gh', 'release', 'download', remote['tag_name'], '--repo', REPO,
                            '--pattern', PILOT_NAME, '--output', '-'], stdout=stream, check=True, timeout=45)
        with package.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != PILOT_SHA or package.stat().st_size != PILOT_SIZE:
            raise ValueError('The pilot asset does not match the independently verified bytes')
        facts = zip_identity(package)
        if (facts['device'], facts['model'], facts['base'], facts['source']) != (
                'r8s', 'SM-G780F', PILOT_BASE, PILOT_TARGET):
            raise ValueError('The pilot metadata does not match the verified model and revision')
        release = {
            'codename': 'r8s', 'source': PILOT_TARGET,
            'date': datetime.fromtimestamp(facts['timestamp'], timezone.utc).date().isoformat(),
            'channel': 'stable', 'format': 'recovery', 'version': PILOT_VERSION,
            'sequence': facts['timestamp'], 'size': PILOT_SIZE, 'sha256': PILOT_SHA,
            'changelog': ['Piloto de atualização de sistema para conferir a instalação automática no r8s.'],
            'mirrors': [],
        }
        validate_release_data(release, facts)
        github.stage_release(package, release, facts['model'], os.environ['GITHUB_SHA'])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        'schema': 1, 'run': int(os.environ['GITHUB_RUN_ID']),
        'attempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'workflowCommit': os.environ['GITHUB_SHA'],
        'pilot': 'r8s-system', 'metadata': facts['metadata'], 'release': release,
    }, ensure_ascii=False) + '\n', encoding='utf-8')


def relay(release_id, device, output):
    if (os.environ['GITHUB_REPOSITORY'] != REPO or os.environ['GITHUB_REF'] != 'refs/heads/main'
            or not 0 < release_id <= SEQUENCE_LIMIT or device not in DEVICES):
        raise ValueError('Intake must run against the official main branch and a valid Release ID')
    if device == 'r8s' and release_id == PILOT_ORIGINAL_ID:
        pilot_report(release_id, output)
        return
    remote = github.gh_json(f'repos/{REPO}/releases/{release_id}')
    if remote['id'] != release_id or not remote['draft']:
        raise ValueError('Intake requires a private Release draft')
    asset = unique_asset(remote['assets'], INTAKE_FILE)
    body = json.loads(fetch_small(f"repos/{REPO}/releases/assets/{asset['id']}", asset))
    if body['schema'] != 1:
        raise ValueError('Unsupported intake manifest')
    facts = facts_for(body['candidate']['run'], device)
    release_ref = body.get('releaseRef', facts['workflowCommit'])
    if (body['candidate'] != facts or release_ref not in ('main', facts['workflowCommit'])
            or remote['target_commitish'] != release_ref):
        raise ValueError('Draft does not correspond to the authenticated build')
    release = body['release']
    validate_release_data(release, facts)
    if remote['tag_name'] != f"sleepyhead-ota-{device}-{release['sequence']}-{release['sha256']}":
        raise ValueError('Draft tag does not identify the approved bytes')
    delivery = release['github']
    parts = delivery['parts']
    if (delivery['model'], delivery['releaseId'], len(parts)) != (
        facts['model'], release_id, (release['size'] + github.PART_BYTES - 1) // github.PART_BYTES,
    ):
        raise ValueError('Draft transport differs from the candidate')
    for index, part in enumerate(parts):
        name = f'ota.zip.part-{index + 1:03d}'
        recorded = unique_asset(remote['assets'], name)
        size = min(github.PART_BYTES, release['size'] - index * github.PART_BYTES)
        if (recorded['id'], recorded['size'], recorded['digest'], recorded['state'], part['size']) != (
            part['asset'], size, 'sha256:' + part['sha256'], 'uploaded', size,
        ):
            raise ValueError('GitHub asset changed after signing')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        'schema': 1, 'run': int(os.environ['GITHUB_RUN_ID']),
        'attempt': int(os.environ['GITHUB_RUN_ATTEMPT']), 'workflowCommit': os.environ['GITHUB_SHA'],
        'candidate': {key: facts[key] for key in ('run', 'attempt', 'workflowCommit', 'base')},
        'metadata': facts['metadata'], 'release': release,
    }, ensure_ascii=False) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    facts = sub.add_parser('record')
    facts.add_argument('package', type=Path)
    facts.add_argument('output', type=Path)
    sign = sub.add_parser('sign')
    sign.add_argument('--run', type=int, required=True)
    sign.add_argument('--device', choices=DEVICES, required=True)
    sign.add_argument('--package', type=Path, required=True)
    sign.add_argument('--output', type=Path, required=True)
    sign.add_argument('--certificate', type=Path, required=True)
    sign.add_argument('--key', type=Path, required=True)
    sign.add_argument('--password-fd', type=int, required=True)
    upload = sub.add_parser('submit')
    upload.add_argument('--run', type=int, required=True)
    upload.add_argument('--device', choices=DEVICES, required=True)
    upload.add_argument('--package', type=Path, required=True)
    upload.add_argument('--version')
    upload.add_argument('--sequence', type=int)
    upload.add_argument('--notes', type=Path)
    upload.add_argument('--default-branch-release', action='store_true')
    report = sub.add_parser('relay')
    report.add_argument('--release', type=int, required=True)
    report.add_argument('--device', choices=DEVICES, required=True)
    report.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'record':
        record(args.package, args.output)
    elif args.command == 'sign':
        sign_candidate(args.package, args.output, facts_for(args.run, args.device),
                       args.certificate, args.key, args.password_fd)
    elif args.command == 'submit':
        submit(args)
    else:
        relay(args.release, args.device, args.output)


if __name__ == '__main__':
    main()
