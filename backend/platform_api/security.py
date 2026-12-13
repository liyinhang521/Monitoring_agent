import base64
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .store import stamp, utcnow


def digest(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def password_hash(password):
    salt = secrets.token_bytes(16)
    result = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return base64.b64encode(salt + result).decode()


def password_ok(password, encoded):
    try:
        raw = base64.b64decode(encoded)
        return secrets.compare_digest(raw[16:], hashlib.scrypt(password.encode(), salt=raw[:16], n=16384, r=8, p=1))
    except (ValueError, TypeError):
        return False


class Secrets:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        key_path = directory / 'signing-private.pem'
        if not key_path.exists():
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            with key_path.open('xb') as stream:
                stream.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            if os.name != 'nt':
                key_path.chmod(0o600)
        self.key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        self.public = self.key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        self.key_id = digest(self.public)[:24]
        self.aes = AESGCM(hashlib.sha256(self.key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + b'model-credentials-v1').digest())

    def sign(self, payload):
        raw = canonical(payload).encode()
        signature = self.key.sign(raw, padding.PKCS1v15(), hashes.SHA256())
        return {'payload': base64.b64encode(raw).decode(), 'signature': base64.b64encode(signature).decode(), 'key_id': self.key_id}

    def encrypt(self, text):
        nonce = secrets.token_bytes(12)
        return base64.b64encode(nonce + self.aes.encrypt(nonce, text.encode(), b'model-key')).decode()

    def decrypt(self, text):
        raw = base64.b64decode(text)
        return self.aes.decrypt(raw[:12], raw[12:], b'model-key').decode()
