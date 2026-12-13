"""Run the platform locally; production HTTPS is terminated by approved proxy."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'data')
    parser.add_argument('--dev', action='store_true', help='Allow loopback HTTP for local development only')
    args = parser.parse_args()
    from platform_api.config import Settings
    from platform_api.app import create_app
    import uvicorn
    uvicorn.run(create_app(Settings(data_dir=args.data_dir, allow_loopback_http=args.dev)), host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
