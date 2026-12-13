"""One-time desktop login configuration; secrets are separate from public operations."""
import base64
import hashlib
import json
import secrets
from datetime import timedelta

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from .reboot_commands import sync_reboot_card
from .store import stamp, utcnow


def configure_login(platform, actor, id, body):
    if actor['role'] not in ('admin', 'approver'):
        raise HTTPException(403, '需要管理员或审批角色授权')
    with platform.store.tx() as c:
        op = platform.store.get('reboots', id, c)
        if not op:
            raise HTTPException(404, '重启操作不存在')
        robot = platform.robot_for_actor(actor, op['robot_id'], c)
        if not op.get('auto_login_once') or op['status'] != 'AWAITING_CONFIGURATION':
            raise HTTPException(409, '该指令已下发或已结束，不能再次配置')
        if op['expires_at'] <= stamp():
            raise HTTPException(409, '本次登录配置已过期，请重新发起指令')
        capabilities = robot.get('capabilities', {})
        if robot['revoked'] or not capabilities.get('auto_login_once_supported'):
            raise HTTPException(409, capabilities.get('auto_login_reason') or '机器人未上报一次自动登录能力，请更新机器人并检查电脑登录策略')
        force = op.get('force_apps_closed', False) or body.force_apps_closed
        if force and not capabilities.get('reboot_force_supported'):
            raise HTTPException(409, '机器人未上报强制重启能力')
        if not force and not capabilities.get('reboot_unattended_supported'):
            raise HTTPException(409, '当前有用户会话，非强制重启可能等待应用确认；需明确勾选强制关闭应用，或先正常关闭应用并退出会话')
        credentials = json.dumps({'username': body.username.strip(), 'domain': body.domain.strip(), 'password': body.password.get_secret_value()}, ensure_ascii=False)
        platform.store.put('reboot_secrets', id, {'id': id, 'robot_id': op['robot_id'], 'encrypted': platform.secrets.encrypt(credentials)}, c)
        op.update(status='PREPARING', force_apps_closed=force, execute_at=stamp(), expires_at=(utcnow() + timedelta(minutes=5)).isoformat(), login_cleanup='NOT_CONFIGURED', configured_by=actor['id'], auto_login_reason=None)
        platform.store.put('reboots', id, op, c)
        sync_reboot_card(platform, op, c)
        platform.store.audit('reboot_login_configured', {'operation_id': id, 'force_apps_closed': force}, actor['id'], c, robot_id=op['robot_id'], task_id=op.get('task_id'))
        return op


def claim_login_secret(platform, device, id, token):
    with platform.store.tx() as c:
        op = platform.store.get('reboots', id, c)
        if not op or op['robot_id'] != device['id']:
            raise HTTPException(404, '重启操作不存在')
        secret = platform.store.get('reboot_secrets', id, c)
        if op['status'] != 'PREPARING' or not secret or not op.get('last_dispatched_at') or op['expires_at'] <= stamp():
            raise HTTPException(409, '本次登录凭据已领取、过期或未获有效执行授权')
        raw = platform.secrets.decrypt(secret['encrypted']).encode()
        nonce = secrets.token_bytes(12)
        key = hashlib.sha256((token + ':reboot-login-v1').encode()).digest()
        encrypted = nonce + AESGCM(key).encrypt(nonce, raw, id.encode())
        platform.store.delete('reboot_secrets', id, c)
        platform.store.audit('reboot_login_secret_claimed', {'operation_id': id}, conn=c, robot_id=device['id'], task_id=op.get('task_id'))
        return {'ciphertext': base64.b64encode(encrypted).decode()}
