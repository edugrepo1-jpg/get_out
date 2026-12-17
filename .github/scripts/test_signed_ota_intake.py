"""Check the Android signature and the transport handoff without contacting GitHub."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location('ota_intake', Path(__file__).with_name('signed-ota-intake.py'))
intake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(intake)


class IntakeTest(unittest.TestCase):
    def test_actions_archive_and_release_asset_use_distinct_accept_headers(self):
        payload = b'fixture'
        asset = {'size': len(payload), 'size_in_bytes': len(payload),
                 'digest': 'sha256:' + hashlib.sha256(payload).hexdigest()}
        cases = (
            ('actions/artifacts/5/zip', True, 'application/vnd.github+json'),
            ('releases/assets/9', False, 'application/octet-stream'),
        )
        for path, zipped, media_type in cases:
            with self.subTest(path=path), patch.object(intake.subprocess, 'check_output', return_value=payload) as request:
                self.assertEqual(intake.fetch_small(path, asset, zipped=zipped), payload)
                request.assert_called_once_with(['gh', 'api', path, '-H', f'Accept: {media_type}'], timeout=30)

    def test_signature_binds_exact_unsigned_package_and_certificate(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            key, public = (path / name for name in ('fixture.key', 'fixture.crt'))
            subprocess.run([
                'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-passout', 'pass:fixture', '-subj', '/CN=OTA fixture',
                '-keyout', str(key), '-out', str(public), '-days', '1',
            ], check=True, capture_output=True)
            cert = subprocess.check_output(['openssl', 'x509', '-in', str(public), '-outform', 'DER'])
            package = path / 'candidate_UNSIGNED.zip'
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr(intake.DESCRIPTOR, json.dumps({
                    'schema': 2, 'device': 'r8s', 'model': 'SM-G780F',
                    'sourceBuild': '1' * 40, 'targetBuild': '2' * 40,
                }))
                archive.writestr(intake.METADATA,
                                 'pre-device=r8s\nota-type=BLOCK\npost-timestamp=1796994000\n'
                                 'post-security-patch-level=2026-12-01\n'
                                 'post-build=fixture/fixture/fixture:17/1/1:user/release-keys\n')
                archive.writestr('system.img', b'fixture data')
            unsigned = package.read_bytes()
            facts = {**intake.zip_identity(package),
                     'unsignedSha256': hashlib.sha256(unsigned).hexdigest(), 'unsignedSize': len(unsigned)}
            pinned = hashlib.sha256(cert).hexdigest()
            (path / 'ota').mkdir()
            anchors = path / 'ota/recovery-cert-sha256.json'
            anchors.write_text(json.dumps({'r8s': pinned}))
            password = path / 'fixture-password'
            password.write_text('fixture\n')
            output = path / 'signed.zip'
            with patch.object(intake, '__file__', str(path / 'scripts/signed-ota-intake.py')):
                (path / 'scripts').mkdir()
                with password.open('rb') as secret:
                    intake.sign_candidate(package, output, facts, public, key, secret.fileno())
                with self.assertRaisesRegex(ValueError, 'contents differ'), password.open('rb') as secret:
                    intake.sign_candidate(package, path / 'rejected.zip', {**facts, 'unsignedSha256': 'f' * 64},
                                          public, key, secret.fileno())
                self.assertFalse((path / 'rejected.zip').exists())
            package = output
            signed = package.read_bytes()
            self.assertEqual(intake.verify_package(package, facts, pinned), (len(signed), hashlib.sha256(signed).hexdigest()))
            with self.assertRaisesRegex(ValueError, 'different Android certificate'):
                intake.verify_package(package, facts, 'b' * 64)
            with self.assertRaisesRegex(ValueError, 'exact authenticated build'):
                intake.verify_package(package, {**facts, 'unsignedSha256': 'a' * 64}, pinned)
            with self.assertRaisesRegex(ValueError, 'base differs'):
                intake.verify_package(package, {**facts, 'base': '9' * 40}, pinned)

    def test_split_cleans_each_part_before_writing_the_next(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work) / 'parts'
            directory.mkdir()
            package = Path(work) / 'fixture.zip'
            payload = b'ABCDEFGHI'
            package.write_bytes(payload)
            identity = {'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
            pieces = []
            for path, size, digest in intake.github.release_parts(package, directory, identity, 4):
                self.assertEqual(list(directory.iterdir()), [path])
                content = path.read_bytes()
                self.assertEqual((len(content), hashlib.sha256(content).hexdigest()), (size, digest))
                pieces.append(content)
            self.assertEqual(b''.join(pieces), payload)
            self.assertEqual(list(directory.iterdir()), [])

    def test_relay_checks_the_original_run_and_each_release_part(self):
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / 'response.json'
            facts = {'schema': 1, 'device': 'r8s', 'model': 'SM-G780F', 'timestamp': 1796994000,
                     'source': '2' * 40, 'base': '1' * 40, 'run': 21, 'attempt': 2, 'workflowCommit': '3' * 40,
                     'metadata': {'device': 'r8s', 'otaType': 'BLOCK', 'virtualAB': None,
                                  'postTimestamp': 1796994000, 'securityPatch': '2026-12-01',
                                  'postBuild': 'fixture/fixture/fixture:17/1/1:user/release-keys',
                                  'preBuild': None, 'version': ''}}
            release = {'codename': 'r8s', 'source': '2' * 40, 'date': '2026-12-11',
                       'channel': 'stable', 'format': 'recovery', 'version': '17.1', 'sequence': 999,
                       'size': 4096, 'sha256': '4' * 64, 'changelog': ['Updated'],
                       'mirrors': [], 'github': {'model': 'SM-G780F', 'releaseId': 8,
                                                 'parts': [{'asset': 10, 'size': 4096, 'sha256': '5' * 64}]}}
            remote = {'id': 8, 'draft': True, 'target_commitish': '3' * 40,
                      'tag_name': 'sleepyhead-ota-r8s-999-' + '4' * 64,
                      'assets': [{'id': 9, 'name': intake.INTAKE_FILE},
                                 {'id': 10, 'name': 'ota.zip.part-001', 'state': 'uploaded',
                                  'size': 4096, 'digest': 'sha256:' + '5' * 64}]}
            body = json.dumps({'schema': 1, 'candidate': facts, 'release': release})
            with patch.object(intake.github, 'gh_json', return_value=remote), \
                 patch.object(intake, 'fetch_small', return_value=body), \
                 patch.object(intake, 'facts_for', return_value=facts), \
                 patch.dict(os.environ, GITHUB_RUN_ID='22', GITHUB_RUN_ATTEMPT='1', GITHUB_SHA='6'*40,
                            GITHUB_REPOSITORY=intake.REPO, GITHUB_REF='refs/heads/main'):
                intake.relay(8, 'r8s', output)
                manifest = json.loads(output.read_text())
                self.assertEqual(manifest['run'], 22)
                self.assertEqual(manifest['metadata'], facts['metadata'])
                self.assertEqual(manifest['candidate'], {'run': 21, 'attempt': 2, 'workflowCommit': '3' * 40, 'base': '1' * 40})
                remote['target_commitish'] = 'main'
                with self.assertRaisesRegex(ValueError, 'authenticated build'):
                    intake.relay(8, 'r8s', output)
                with patch.object(intake, 'fetch_small', return_value=json.dumps(json.loads(body) | {'releaseRef': 'main'})):
                    intake.relay(8, 'r8s', output)
                    self.assertEqual(json.loads(output.read_text()), manifest)
                remote['target_commitish'] = facts['workflowCommit']
                remote['assets'][1]['digest'] = 'sha256:' + 'd' * 64
                with self.assertRaisesRegex(ValueError, 'asset changed'):
                    intake.relay(8, 'r8s', output)


if __name__ == '__main__':
    unittest.main()
