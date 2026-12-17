"""Stage an Android-signed Recovery OTA as a draft GitHub Release."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import zipfile

PART_BYTES = 1900 * 1024 * 1024
BUFFER = 1024 * 1024
REPOSITORY = 'edugrepo1-jpg/get_out'


def gh_json(*args):
    return json.loads(subprocess.check_output(['gh', 'api', *args]))


def release_parts(package, directory, identity, part_bytes=PART_BYTES):
    digest = hashlib.sha256()
    total = 0
    number = 0
    with package.open('rb') as source:
        while chunk := source.read(min(part_bytes, BUFFER)):
            number += 1
            path = directory / f'ota.zip.part-{number:03d}'
            part_hash = hashlib.sha256()
            size = 0
            try:
                with path.open('xb') as output:
                    while chunk:
                        output.write(chunk)
                        digest.update(chunk)
                        part_hash.update(chunk)
                        size += len(chunk)
                        if size == part_bytes:
                            break
                        chunk = source.read(min(part_bytes - size, BUFFER))
                total += size
                if total > identity['size']:
                    raise ValueError('The package grew during staging')
                yield path, size, part_hash.hexdigest()
            finally:
                path.unlink(missing_ok=True)
    if (total, digest.hexdigest()) != (identity['size'], identity['sha256']):
        raise ValueError('The package changed during staging')


def verify_identity(package, identity, model):
    with zipfile.ZipFile(package) as archive:
        for entry in ('META-INF/com/android/metadata', 'META-INF/com/android/sleepyhead-recovery.json'):
            if archive.namelist().count(entry) != 1 or archive.getinfo(entry).file_size > 65536:
                raise ValueError('Missing or ambiguous OTA metadata')
        facts = dict(line.split('=', 1) for line in archive.read('META-INF/com/android/metadata').decode().splitlines())
        descriptor = json.loads(archive.read('META-INF/com/android/sleepyhead-recovery.json'))
    with package.open('rb') as binary:
        binary.seek(-6, os.SEEK_END)
        signature_start, marker, comment_size = struct.unpack('<H2sH', binary.read(6))
    if marker != b'\xff\xff' or not 6 < signature_start <= comment_size:
        raise ValueError('Android whole-file signature footer missing')
    if (facts.get('pre-device'), facts.get('ota-type')) != (identity['codename'], 'BLOCK'):
        raise ValueError('ZIP targets another device or uses a different OTA format')
    if (descriptor.get('device'), descriptor.get('model'), descriptor.get('targetBuild')) != (
        identity['codename'], model, identity['source']
    ):
        raise ValueError('Build target, stock model and OTA ZIP disagree')


def draft_for(tag, commit, title):
    for batch in gh_json(f'repos/{REPOSITORY}/releases?per_page=100', '--paginate', '--slurp'):
        for release in batch:
            if release['tag_name'] == tag:
                if not release['draft'] or release['target_commitish'] != commit:
                    raise ValueError('This sequence already exists with a published or different release')
                return release
    return gh_json(
        f'repos/{REPOSITORY}/releases', '--method', 'POST',
        '-f', f'tag_name={tag}', '-f', f'name={title}', '-f', f'target_commitish={commit}',
        '-F', 'draft=true', '-F', 'prerelease=false', '-f', 'make_latest=false',
    )


def stage(package, target, input_manifest, registry_path, output):
    manifest = json.loads(input_manifest.read_text())
    identity = manifest['release']
    workflow = manifest['workflowCommit']
    identities = {row['codename']: row['models'] for row in json.loads(registry_path.read_text())}
    if (os.environ['GITHUB_REPOSITORY'] != REPOSITORY or os.environ['GITHUB_REF'] != 'refs/heads/main'
            or manifest['schema'] != 1 or manifest['run'] != int(os.environ['GITHUB_RUN_ID'])
            or manifest['attempt'] != int(os.environ['GITHUB_RUN_ATTEMPT']) or workflow != os.environ['GITHUB_SHA']
            or target not in identities or target != identity['codename']
            or identity['format'] != 'recovery' or not re.fullmatch('[0-9a-f]{40}', workflow)
            or type(identity['sequence']) is not int or not 0 < identity['sequence'] <= 9007199254740991
            or not 0 < package.stat().st_size <= 16 * 1024**3):
        raise ValueError('Build is outside the trusted Recovery OTA workflow')
    with zipfile.ZipFile(package) as archive:
        descriptor = archive.getinfo('META-INF/com/android/sleepyhead-recovery.json')
        if descriptor.file_size > 65536:
            raise ValueError('Recovery descriptor too large')
        model = json.loads(archive.read(descriptor)).get('model')
    if model not in identities[target]:
        raise ValueError('The ZIP hardware model is not registered for this device')
    verify_identity(package, identity, model)
    stage_release(package, identity, model, workflow)
    output.write_text(json.dumps(manifest, ensure_ascii=False) + '\n', encoding='utf-8')


def stage_release(package, identity, model, workflow):
    target = identity['codename']
    tag = f'sleepyhead-ota-{target}-{identity["sequence"]}-{identity["sha256"]}'
    with package.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        size = os.fstat(stream.fileno()).st_size
    if (size, digest) != (identity['size'], identity['sha256']):
        raise ValueError('The package differs from the build manifest')
    release = draft_for(tag, workflow, f'{target} · {identity["version"]}')
    endpoint = f'repos/{REPOSITORY}/releases/{release["id"]}/assets'
    assets = {asset['name']: asset for asset in gh_json(endpoint)}
    official = []
    with tempfile.TemporaryDirectory(prefix='sleepyhead-ota-parts-') as temporary:
        for path, part_size, part_hash in release_parts(package, Path(temporary), identity):
            if path.name not in assets:
                url = f'https://uploads.github.com/repos/{REPOSITORY}/releases/{release["id"]}/assets?name={path.name}'
                headers = 'Authorization: Bearer ' + os.environ['GH_TOKEN'] + '\nContent-Type: application/octet-stream\n'
                subprocess.run(
                    ['curl', '--fail', '--silent', '--show-error', '--connect-timeout', '20', '--max-time', '900',
                     '--request', 'POST', '--header', '@-', '--upload-file', str(path), '--output', os.devnull, url],
                    input=headers, text=True, check=True,
                )
            now = {asset['name']: asset for asset in gh_json(endpoint)}
            asset = now[path.name]
            if asset['state'] != 'uploaded' or asset['size'] != part_size or asset['digest'] != 'sha256:' + part_hash:
                raise ValueError('GitHub did not confirm the original part bytes')
            official.append({'asset': asset['id'], 'size': part_size, 'sha256': part_hash})
            print(f'Verified {path.name} ({part_size} bytes) on the private GitHub draft.', flush=True)
    identity['mirrors'] = []
    identity['github'] = {'model': model, 'releaseId': release['id'], 'parts': official}
    return release['id']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--target', required=True)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--registry', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    stage(args.package, args.target, args.manifest, args.registry, args.output)
