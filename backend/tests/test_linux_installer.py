import hashlib
import importlib.util
import json
from pathlib import Path
import pytest

source = Path(__file__).resolve().parents[2] / 'scripts/linux/install.py'
spec = importlib.util.spec_from_file_location('linux_installer', source)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@pytest.fixture
def package(tmp_path):
    (tmp_path / 'app').mkdir()
    binary = bytearray(64); binary[:5] = b'\x7fELF\x02'; binary[18:20] = b'\x3e\x00'
    (tmp_path / 'app/ManagedRobot').write_bytes(binary)
    manifest = {'product': 'MultiAgentRobot', 'format': 1, 'runtime': 'linux-x64', 'version': '0.5.0', 'files': [{'path': 'app/ManagedRobot', 'bytes': len(binary), 'sha256': hashlib.sha256(binary).hexdigest()}]}
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    return tmp_path


def test_linux_installer_verifies_exact_package(package):
    assert installer.verify_package(package)['version'] == '0.5.0'
    (package / 'unexpected').write_text('extra')
    with pytest.raises(ValueError, match='inventory'):
        installer.verify_package(package)


def test_linux_installer_rejects_modified_binary(package):
    (package / 'app/ManagedRobot').write_bytes(b'changed')
    with pytest.raises(ValueError, match='checksum'):
        installer.verify_package(package)


def test_linux_installer_rejects_manifest_traversal(package):
    path = package / 'manifest.json'
    manifest = json.loads(path.read_text()); manifest['files'][0]['path'] = '../outside'
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='Unsafe'):
        installer.verify_package(package)
