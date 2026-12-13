from datetime import datetime
from email.utils import parseaddr
import ntpath
import posixpath
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


TOOLS = {'cpu.sample', 'process.list', 'service.status', 'file.inventory', 'log.tail', 'file.read', 'file.write', 'command.run', 'service.control', 'desktop.launch', 'computer.reboot'}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Credentials(StrictModel):
    username: str = Field(min_length=3, max_length=80, pattern=r'^[A-Za-z0-9_.@-]+$')
    password: str = Field(min_length=12, max_length=256)


class RobotRename(StrictModel):
    name: str = Field(min_length=1, max_length=128)

    @field_validator('name')
    @classmethod
    def display_name(cls, value):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError('机器人名称不能包含换行或控制字符')
        value = value.strip()
        if not value:
            raise ValueError('机器人名称不能为空')
        return value


class TaskCreate(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=12000)
    plan_mode: Literal['template', 'model'] = 'template'
    template: Literal['cpu', 'process', 'service', 'file', 'log', 'reboot'] = 'cpu'
    robot_ids: list[str] = Field(min_length=1, max_length=100)
    allowed_tools: list[str] = Field(min_length=1, max_length=16)
    allowed_paths: list[str] = Field(default_factory=list, max_length=32)
    interval_seconds: int = Field(default=5, ge=5, le=86400)
    valid_until: datetime | None = None
    depends_on_task_id: str | None = None
    force_apps_closed: bool = Field(default=False, strict=True)
    request_id: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode='after')
    def authorized_scope(self):
        if not set(self.allowed_tools) <= TOOLS:
            raise ValueError('包含未受管工具')
        if len(self.robot_ids) != len(set(self.robot_ids)):
            raise ValueError('员工选择重复')
        for path in self.allowed_paths:
            if not local_absolute(path):
                raise ValueError('只支持本机绝对目录，不允许网络共享')
        if self.valid_until is not None and self.valid_until.tzinfo is None:
            raise ValueError('有效期必须包含时区')
        return self


class Step(StrictModel):
    tool: str
    parameters: dict = Field(default_factory=dict)

    @model_validator(mode='after')
    def safe_parameters(self):
        allowed = {
            'cpu.sample': {'window_seconds'}, 'process.list': {'limit', 'name'},
            'service.status': {'service_name'}, 'file.inventory': {'path', 'limit', 'filter'},
            'log.tail': {'path', 'lines', 'max_bytes'}, 'computer.reboot': {'reason'},
            'file.read': {'path', 'max_bytes'}, 'file.write': {'path', 'content', 'expected_sha256'},
            'command.run': {'script', 'working_directory', 'timeout_seconds'},
            'service.control': {'service_name', 'action'},
            'desktop.launch': {'executable', 'arguments', 'working_directory'},
        }
        if self.tool not in allowed or not set(self.parameters) <= allowed[self.tool]:
            raise ValueError('工具或参数不在受管范围')
        limits = {'window_seconds': (1, 30), 'limit': (1, 500), 'lines': (1, 500), 'max_bytes': (1, 65536), 'timeout_seconds': (1, 45)}
        for key, value in self.parameters.items():
            if key in limits and (isinstance(value, bool) or not isinstance(value, int) or not limits[key][0] <= value <= limits[key][1]):
                raise ValueError('参数超出资源范围')
            if key not in limits and (not isinstance(value, str) or len(value) > (32768 if key in ('script', 'content') else 1024 if key == 'arguments' else 512) or '\x00' in value):
                raise ValueError('参数必须为有限文本')
        if self.tool in ('file.inventory', 'log.tail', 'file.read', 'file.write') and not self.parameters.get('path'):
            raise ValueError('文件工具必须指定路径')
        if self.tool == 'file.write' and ('content' not in self.parameters or not re.fullmatch(r'(?:new|[A-Fa-f0-9]{64})', self.parameters.get('expected_sha256', ''))):
            raise ValueError('写文件必须提供内容与原文件 SHA256，新文件使用 new')
        if self.tool == 'command.run' and (not self.parameters.get('script', '').strip() or not self.parameters.get('working_directory')):
            raise ValueError('执行命令必须指定脚本与工作目录')
        if self.tool == 'service.control' and (not self.parameters.get('service_name') or self.parameters.get('action') not in ('start', 'stop', 'restart')):
            raise ValueError('服务操作必须指定服务名与 start/stop/restart')
        if self.tool == 'desktop.launch' and not self.parameters.get('executable', '').strip():
            raise ValueError('桌面启动必须指定可执行文件')
        if self.tool == 'process.list' and 'name' in self.parameters and not self.parameters['name'].strip():
            self.parameters = {key: value for key, value in self.parameters.items() if key != 'name'}
        return self


class Script(StrictModel):
    version: Literal[1] = 1
    steps: list[Step] = Field(min_length=1, max_length=8)


class TriggerDefinition(StrictModel):
    name: str = Field(min_length=1, max_length=160)
    type: Literal['interval', 'daily', 'condition', 'file_change', 'service_state', 'task_result']
    interval_seconds: int = Field(default=5, ge=5, le=86400)
    timezone: str = 'Asia/Shanghai'
    cooldown_seconds: int = Field(default=0, ge=0, le=86400)
    overlap_policy: Literal['skip'] = 'skip'
    missed_fire_policy: Literal['skip'] = 'skip'
    script: Script
    reason: str = Field(default='', max_length=2000)
    time_of_day: str | None = None
    metric: Literal['cpu'] | None = None
    threshold: int | None = Field(default=None, ge=0, le=100)
    duration_seconds: int = Field(default=0, ge=0, le=86400)
    recovery_threshold: int | None = Field(default=None, ge=0, le=100)
    path: str | None = None
    filter: str = '*'
    service_name: str | None = None
    target_status: Literal['running', 'stopped'] | None = None
    source_assignment_id: str | None = None
    outcome: Literal['success', 'error'] | None = None

    @model_validator(mode='after')
    def meaningful(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError:
            raise ValueError('未知时区')
        if self.type == 'daily' and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', self.time_of_day or ''):
            raise ValueError('每日计划需 HH:mm')
        if self.type == 'condition' and (self.metric is None or self.threshold is None or self.recovery_threshold is None or self.recovery_threshold >= self.threshold):
            raise ValueError('条件需指标及有效进入／恢复阈值')
        if self.type == 'file_change' and not self.path:
            raise ValueError('文件事件需指定路径')
        if self.type == 'service_state' and (not self.service_name or not self.target_status):
            raise ValueError('服务事件需服务和目标状态')
        if self.type == 'task_result' and (not self.source_assignment_id or not self.outcome):
            raise ValueError('任务结果触发需来源分配及结果')
        return self


class Control(StrictModel):
    action: Literal['pause', 'resume', 'stop']


class TaskControl(StrictModel):
    action: Literal['pause', 'resume', 'stop', 'start']


class EnrollmentToken(StrictModel):
    group_name: str = Field(default='default', min_length=1, max_length=80)


class Enroll(StrictModel):
    enrollment_token: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=160)
    hostname: str = Field(min_length=1, max_length=160)
    os_version: str = Field(max_length=160)
    agent_version: str = Field(max_length=40)
    capabilities: dict = Field(default_factory=dict)


class Heartbeat(StrictModel):
    boot_id: str = Field(min_length=1, max_length=256)
    service_instance_id: str = Field(min_length=1, max_length=256)
    capabilities: dict = Field(default_factory=dict)
    trigger_states: list[dict] = Field(default_factory=list, max_length=512)


class Register(StrictModel):
    assignment_id: str
    trigger_id: str = Field(min_length=1, max_length=100)
    base_revision: int = Field(ge=0)
    definition: TriggerDefinition


class Event(StrictModel):
    event_id: str = Field(min_length=1, max_length=100)
    assignment_id: str | None = None
    trigger_id: str | None = None
    occurrence_id: str | None = None
    type: Literal['task_state', 'trigger_fired', 'trigger_recovered', 'trigger_skipped', 'execution_result', 'trigger_error', 'repair_completed', 'reboot_state', 'capability']
    data: dict = Field(default_factory=dict)


class ModelSettings(StrictModel):
    model_base_url: str = Field(max_length=2048)
    model_name: str = Field(max_length=160)
    model_api_key: str | None = Field(default=None, max_length=4096)
    data_retention_days: int = Field(default=30, ge=1, le=3650)
    lease_seconds: int = Field(default=300, ge=30, le=3600)
    central_instruction: str = Field(default='遵循中台目标和授权范围。使用真实工具结果完成任务；缺少权限或条件时向中台报告，不得自行扩权。', max_length=8000)
    mail_enabled: bool = False
    smtp_host: str = Field(default='', max_length=253, pattern=r'^[A-Za-z0-9_.:\-]*$')
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal['starttls', 'ssl', 'plain'] = 'starttls'
    smtp_username: str = Field(default='', max_length=254)
    smtp_password: str | None = Field(default=None, max_length=4096)
    mail_from: str = Field(default='', max_length=254)
    mail_recipients: list[str] = Field(default_factory=list, max_length=32)
    heartbeat_timeout_seconds: int = Field(default=90, ge=30, le=3600)
    task_timeout_seconds: int = Field(default=180, ge=60, le=86400)

    @model_validator(mode='after')
    def mail_config(self):
        for address in ([self.mail_from] if self.mail_from else []) + self.mail_recipients:
            if len(address) > 254 or '\r' in address or '\n' in address or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+', address) or parseaddr(address)[1] != address:
                raise ValueError('邮件地址必须是有效的完整地址')
        if self.mail_enabled and (not self.smtp_host or not self.mail_from or not self.mail_recipients):
            raise ValueError('开启邮件提醒需要 SMTP 地址、发件人和收件人')
        if 'mail_recipients' in self.model_fields_set:
            self.mail_recipients = list(dict.fromkeys(self.mail_recipients))
        return self


class PlanRequest(StrictModel):
    assignment_id: str
    capabilities: dict = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=4000)
    attempt: int = Field(default=0, ge=0, le=3)


class ChatRequest(StrictModel):
    target: str
    message: str = Field(min_length=1, max_length=12000)
    conversation_id: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=100)
    agent_mode: bool = False


class RobotProfile(StrictModel):
    alias: str = Field(min_length=1, max_length=32, pattern=r'^[A-Za-z\u4e00-\u9fff][A-Za-z0-9_\-\u4e00-\u9fff]*$')
    role: str = Field(default='通用助手', min_length=1, max_length=160)
    instruction: str = Field(default='理解任务，选择合适工具，根据结果继续处理并给出清晰答复。', max_length=8000)
    allowed_tools: list[str] = Field(default_factory=lambda: ['cpu.sample', 'process.list', 'service.status'], max_length=16)
    allowed_paths: list[str] = Field(default_factory=list, max_length=32)
    max_steps: int = Field(default=8, ge=1, le=16)
    share_model_data: bool = False

    @model_validator(mode='after')
    def safe_scope(self):
        if self.alias.casefold() in ('all', 'leader', '中台'):
            raise ValueError('此 @ 名称由中台保留')
        if not set(self.allowed_tools) <= TOOLS - {'computer.reboot'} or len(set(self.allowed_tools)) != len(self.allowed_tools):
            raise ValueError('只能配置受管工具，重启使用独立中台指令')
        if any(not local_absolute(p) for p in self.allowed_paths):
            raise ValueError('授权目录必须为本机绝对路径')
        return self


class AgentToolResult(StrictModel):
    outcome: Literal['success', 'error', 'outcome_unknown']
    data: dict = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=2000)
    failure_stage: Literal['validation'] | None = None

    @model_validator(mode='after')
    def validation_failure_has_no_execution_data(self):
        if self.failure_stage is not None and (self.outcome != 'error' or self.data or not (self.error or '').strip()):
            raise ValueError('领取前校验失败只能报告错误原因，不能包含执行数据')
        return self


class RebootRequest(StrictModel):
    reason: str = Field(min_length=1, max_length=1000)
    force_apps_closed: bool = Field(default=False, strict=True)
    request_id: str | None = Field(default=None, min_length=1, max_length=100)
    auto_login_once: bool = Field(default=False, strict=True)


class RebootLoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=256, pattern=r'^[^\x00\r\n]+$')
    domain: str = Field(default='.', max_length=256, pattern=r'^[^\x00\r\n]*$')
    password: 'SecretStr' = Field(min_length=1, max_length=1024)
    force_apps_closed: bool = Field(default=False, strict=True)


class RebootConfirmation(StrictModel):
    force_apps_closed: bool = Field(strict=True)

    @field_validator('force_apps_closed')
    @classmethod
    def explicitly_confirmed(cls, value):
        if value is not True:
            raise ValueError('必须明确同意强制关闭应用后重启')
        return value


class TriggerUpdate(StrictModel):
    base_revision: int = Field(ge=1)
    definition: TriggerDefinition


class UserCreate(Credentials):
    role: Literal['admin', 'owner', 'approver', 'viewer'] = 'viewer'
    groups: list[str] = Field(default_factory=list, max_length=100)


def local_absolute(path):
    if not isinstance(path, str) or '\x00' in path or len(path) > 260:
        return False
    if path.startswith('/'):
        return not path.startswith('//') and '\\' not in path
    return bool(re.match(r'^[A-Za-z]:[\\/]', path)) and ntpath.isabs(path)


def path_allowed(path, roots):
    """Server validates lexical scope; worker also validates actual reparse target."""
    if not local_absolute(path):
        return False
    module = posixpath if path.startswith('/') else ntpath
    normalized = module.normcase(module.normpath(path))
    for root in roots:
        if not local_absolute(root) or root.startswith('/') != path.startswith('/'):
            continue
        try:
            if module.commonpath([normalized, module.normcase(module.normpath(root))]) == module.normcase(module.normpath(root)):
                return True
        except ValueError:
            pass
    return False
