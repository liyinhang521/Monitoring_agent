"""机器人发布包与安装器清单白名单的一致性契约测试。

Build-RobotPackage.ps1 会往包内放入说明文档，而 Install-Robot.ps1 只接受有限的根级文件名。
两者一旦不一致，用户解压发布包后全新安装会直接失败（0.5.1 曾出现该缺陷）。
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = ROOT / 'scripts' / 'Build-RobotPackage.ps1'
INSTALL_SCRIPT = ROOT / 'scripts' / 'Install-Robot.ps1'

STAGED_SCRIPT_PATTERN = re.compile(r"foreach \(\$scriptName in @\(([^)]*)\)\)")
STAGED_COPY_PATTERN = re.compile(r"Copy-Item .*?-Destination \(Join-Path \$stage '([^']+)'\)")
ALLOWLIST_PATTERN = re.compile(r"\$relative -notmatch '\^\((.*)\)\$'")
TRAVERSAL_PATTERN = re.compile(r'\$relative -match \'\(\^\|/\)\\\.\\\.\?\(/\|\$\)\'')


def _staged_root_files() -> list[str]:
    build = BUILD_SCRIPT.read_text(encoding='utf-8')
    names = [name.strip().strip("'") for match in STAGED_SCRIPT_PATTERN.findall(build) for name in match.split(',')]
    names += STAGED_COPY_PATTERN.findall(build)
    return sorted({name for name in names if name})


def _installer_allowlist() -> str:
    install = INSTALL_SCRIPT.read_text(encoding='utf-8')
    match = ALLOWLIST_PATTERN.search(install)
    assert match, '安装器清单白名单正则已变更，需同步更新本契约测试'
    return f'^({match.group(1)})$'


def _reject_traversal() -> bool:
    return bool(TRAVERSAL_PATTERN.search(INSTALL_SCRIPT.read_text(encoding='utf-8')))


def _entry_allowed(path: str) -> bool:
    return bool(re.match(_installer_allowlist(), path)) and not re.search(r'(^|/)\.\.?(/|$)', path)


@pytest.mark.parametrize('staged', _staged_root_files())
def test_every_staged_package_file_passes_installer_allowlist(staged):
    assert _entry_allowed(staged), f'{staged} 被打包脚本写入发布包，但安装器会拒绝该清单条目'


def test_staged_package_contains_installer_and_robot():
    staged = _staged_root_files()
    assert 'app/ManagedRobot.exe' not in staged  # 该文件由 dotnet publish 产出，不来自 Copy-Item
    assert {'Install-Robot.ps1', 'Uninstall-Robot.ps1', 'README.md'}.issubset(staged)


@pytest.mark.parametrize('entry', [
    'app/../evil.dll',
    'app/sub/../../evil.dll',
    'tools/extra.ps1',
    'manifest.p7s',
])
def test_unknown_or_traversing_entries_stay_rejected(entry):
    assert not _entry_allowed(entry)


def test_app_payload_entries_are_allowed():
    assert _entry_allowed('app/ManagedRobot.exe')
    assert _entry_allowed('app/runtimes/win-x64/native/e_sqlite3.dll')


def test_installer_keeps_traversal_guard():
    assert _reject_traversal(), '安装器必须保留对 ../ 越界清单条目的拒绝逻辑'
