import hashlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location(
    'export_ota_manifest', Path(__file__).with_name('export-ota-manifest.py'))
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


class MirrorReply(io.BytesIO):
    status = 200
    headers = {'Content-Encoding': 'identity'}


class SignedImportTests(unittest.TestCase):
    source = '1' * 40
    destination = '2' * 40
    workflow = '3' * 40
    hosts = ('roms.project.test', 'mirror.project.test')

    def package(self):
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, 'w') as archive:
            archive.writestr(exporter.RECOVERY_DESCRIPTOR, json.dumps({
                'schema': 2, 'device': 'r8s', 'model': 'SM-G780F',
                'sourceBuild': self.source, 'targetBuild': self.destination,
            }))
            archive.writestr('META-INF/com/android/metadata', 'pre-device=r8s\nota-type=BLOCK\n')
            archive.writestr('META-INF/com/android/metadata.pb', b'metadata')
            archive.writestr('META-INF/com/google/android/update-binary', b'binary')
            archive.writestr('META-INF/com/google/android/updater-script', b'script')
            archive.comment = b'fixture' + struct.pack('<H2sH', 13, b'\xff\xff', 13)
        return archive_buffer.getvalue()

    def descriptor(self, package):
        return {
            'format': 'recovery', 'package': 'release.zip', 'source': self.destination,
            'version': '1.0.1', 'sequence': 1, 'date': '2026-12-02',
            'size': len(package), 'sha256': hashlib.sha256(package).hexdigest(),
            'changelog': ['Build fixture'],
            'mirrors': [
                {'url': f'https://{host}/rom.zip', 'signature': f'https://{host}/rom.zip.minisig'}
                for host in self.hosts
            ],
        }

    def import_package(self, directory, package, info, hosts):
        path = directory / 'release.json'
        path.write_text(json.dumps(info))
        output = directory / 'sleepyhead-ota-manifest.json'
        with patch.object(exporter, 'build_opener') as opener:
            opener.return_value.open.return_value = MirrorReply(package)
            exporter.export(directory, 'r8s', self.destination, output, 101, 2, self.workflow,
                            signed_descriptor=path, allowed_hosts=hosts)
        return json.loads(output.read_text())

    def test_import_binds_exact_zip_to_workflow(self):
        package = self.package()
        info = self.descriptor(package)
        with tempfile.TemporaryDirectory() as temporary:
            manifest = self.import_package(Path(temporary), package, info, self.hosts)
        self.assertEqual(manifest['workflowCommit'], self.workflow)
        self.assertEqual((manifest['run'], manifest['attempt']), (101, 2))
        self.assertEqual(manifest['release']['source'], self.destination)
        self.assertEqual(manifest['release']['sha256'], info['sha256'])

    def test_import_rejects_wrong_source_host_and_bytes(self):
        package = self.package()
        info = self.descriptor(package)
        invalid = (
            (package, info | {'source': self.source}, self.hosts, 'requested ROM commit'),
            (package, info, self.hosts[:1], 'outside SLEEPYHEAD_OTA_MIRROR_HOSTS'),
            (package[:-1] + b'X', info, self.hosts, 'SHA-256'),
            (package + b'X', info, self.hosts, 'exceeds the signed package size'),
            (package[:-1], info, self.hosts, 'byte size'),
        )
        for data, descriptor, hosts, error in invalid:
            with (
                self.subTest(error=error),
                tempfile.TemporaryDirectory() as temporary,
                self.assertRaisesRegex(ValueError, error),
            ):
                directory = Path(temporary)
                try:
                    self.import_package(directory, data, descriptor, hosts)
                finally:
                    self.assertFalse((directory / 'sleepyhead-ota-manifest.json').exists())

    def test_rejects_gofile_landing_page(self):
        with self.assertRaisesRegex(ValueError, 'direct HTTPS'):
            exporter.approved_url('https://gofile.io/d/fixture')
