from fastapi import HTTPException
import pytest

from platform_api.config import Settings
from platform_api.platform import Platform


def test_deployment_file_approves_only_listed_model_host(tmp_path, monkeypatch):
    hosts = tmp_path / 'approved.txt'
    hosts.write_text('# Approved by deployment owner\nD2GO.API.SIEMENS.COM.CN\n', encoding='utf-8')
    monkeypatch.delenv('PLATFORM_MODEL_ALLOWED_HOSTS', raising=False)
    monkeypatch.setenv('PLATFORM_MODEL_ALLOWED_HOSTS_FILE', str(hosts))
    platform = Platform(Settings(data_dir=tmp_path / 'state'))
    platform.validate_model_url('https://d2go.api.siemens.com.cn:443/v1')
    with pytest.raises(HTTPException) as rejected:
        platform.validate_model_url('https://unapproved.example/v1')
    assert rejected.value.status_code == 400


def test_environment_override_restricts_deployment_file(tmp_path, monkeypatch):
    hosts = tmp_path / 'approved.txt'
    hosts.write_text('d2go.api.siemens.com.cn\n', encoding='utf-8')
    monkeypatch.setenv('PLATFORM_MODEL_ALLOWED_HOSTS_FILE', str(hosts))
    monkeypatch.setenv('PLATFORM_MODEL_ALLOWED_HOSTS', ' OTHER.EXAMPLE ')
    platform = Platform(Settings(data_dir=tmp_path / 'state'))
    platform.validate_model_url('https://other.example/v1')
    with pytest.raises(HTTPException):
        platform.validate_model_url('https://d2go.api.siemens.com.cn/v1')
