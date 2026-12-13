from dataclasses import dataclass, field
from pathlib import Path
import os


def model_allowed_hosts():
    configured = os.environ.get('PLATFORM_MODEL_ALLOWED_HOSTS')
    if configured is not None:
        entries = configured.split(',')
    else:
        path = Path(os.environ.get('PLATFORM_MODEL_ALLOWED_HOSTS_FILE', str(Path(__file__).resolve().parents[2] / 'config/model-allowed-hosts.txt')))
        entries = path.read_text(encoding='utf-8-sig').splitlines() if path.exists() else []
    return tuple(dict.fromkeys(h.strip().lower() for h in entries if h.strip() and not h.strip().startswith('#')))


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get('PLATFORM_DATA_DIR', 'data')))
    allow_loopback_http: bool = os.environ.get('PLATFORM_ALLOW_LOOPBACK_HTTP', 'false').lower() == 'true'
    lease_seconds: int = 300
    version: str = '0.5.1'
    max_triggers_per_robot: int = 128
    max_request_bytes: int = 262144
    model_allowed_hosts: tuple[str, ...] = field(default_factory=model_allowed_hosts)
