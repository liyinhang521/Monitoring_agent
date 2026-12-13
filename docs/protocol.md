# 协议 v1

JSON 字段统一 snake_case，UTC 时间使用 ISO 8601（含 Z 或 +00:00），ID 是 UUID 字符串。HTTP 请求默认 HTTPS，开发环境仅允许 loopback HTTP。所有业务数据来自真实持久化状态，前端不生成演示设备。

## 浏览器

`GET /api/bootstrap` → `{initialized,version,model_configured}`；首次本机 `POST /api/setup {username,password}` 建管理员并登录。`POST /api/login`、`POST /api/logout`、`GET /api/me`。HttpOnly/SameSite=Strict 会话 cookie，API 错误 `{detail:string}`。

`GET /api/overview` → `{robots,tasks,triggers,alerts,pending_approvals,recent_events,model_configured}`（前五个为数量，recent_events 为审计对象数组）。

`GET /api/robots` → 对象数组；设备字段：`id,name,hostname,os_version,agent_version,group_name,last_seen,status,capabilities,revoked`。`POST /api/enrollment-tokens {group_name}` → `{token,expires_at}`；一次性显示凭证。`POST /api/robots/{id}/revoke`。

`GET /api/reboots` → 可访问设备的重启操作数组，包含 `operation_id,robot_id,status,device_control_seq,created_at,reason,last_dispatched_at?`。`POST /api/reboots/{operation_id}/cancel {}` 只取消尚未下发的 PREPARING 操作；已经下发／提交的操作返回 409，不承诺撤销 OS 重启。

`POST /api/robots/{id}/reboot {reason,force_apps_closed:false,request_id?}` → 独立重启操作和关联 `task_id`／`assignment_id`。仅 admin／approver 可授权，强制参数必须是严格布尔值且设备已经上报 `reboot_force_supported`。相同用户和 request_id 的相同请求返回原卡片，内容不同返回 409。新建仅含 `computer.reboot` 的任务也使用单次命令语义，响应 `plan_mode=command`，不创建周期 Trigger；命令卡片不可暂停或恢复。

`GET /api/users`、`POST /api/users {username,password,role,groups}`、`POST /api/users/{id}/disable {}` 只允许管理员，不能禁用当前管理员。密码不少于 12 字符；用户接口不返回密码哈希。

`GET /api/tasks` → 数组，任务字段 `id,title,prompt,plan_mode,template,robot_ids,allowed_tools,allowed_paths,interval_seconds,status,created_at,assignments`。`POST /api/tasks` 输入同字段（无 id/status/created_at/assignments）；输入 plan_mode=`template|model`，template=`cpu|process|service|file|log|reboot`，可选 `force_apps_closed`／`request_id`。首版固定工具：`cpu.sample,process.list,service.status,file.inventory,log.tail,computer.reboot`；允许目录是绝对路径，重启需明确授权。

`POST /api/tasks/{id}/control {action}`，action=`pause|resume|stop`。`GET /api/tasks/{id}/results` → 最新 500 条结果（包含 sample 等真实数据）。

任务支持可选 `depends_on_task_id`：前置任务最近 5 分钟内最新结果为 success 且仍运行时下游允许启动，未就绪时排队。首版只传证据标识，不自动转发文件／日志正文。`POST /api/tasks/{id}/archive {}` 停止并归档任务，保留历史和停止记录。

`GET /api/triggers` → 数组，字段 `id,robot_id,task_id,assignment_id,revision,definition,desired_state,reported_state,control_seq,last_sync,last_fire_at,last_outcome`。`POST /api/triggers/{id}/control {action}`。`PUT /api/triggers/{id} {base_revision,definition}` 乐观更新定义并重新核验，不绕过父任务授权。

`GET /api/events`、`GET /api/alerts`、`GET /api/approvals` → 数组；`POST /api/alerts/{id}/ack`；`POST /api/approvals/{id}/decision {decision}` decision=`approve|reject`，批准受当前角色限制且不自动扩大已确认业务范围。

`GET /api/settings` → `{model_base_url,model_name,model_configured,data_retention_days,lease_seconds}`，不返回密钥。`PUT /api/settings {model_base_url,model_name,model_api_key?,data_retention_days?,lease_seconds?}`；密钥写入加密存储。`POST /api/settings/test-model`。`POST /api/chat {target:"leader"|robot_id,message,conversation_id?}` → `{conversation_id,reply,evidence,model_used}`。返回真实证据，未配置模型则明确说明。

chat 另接收可选 `request_id`。明确重启命令通过确定性解析创建单次卡片，响应增加 `command:{type,task_id,operation_id,force_apps_closed}`；普通问答不执行工具。命令不依赖模型连接。签名心跳内重启 commands 包含 `force_apps_closed`；旧机器人不得通过默认字段推断强制授权。

## 员工注册与通信

`POST /agent/enroll {enrollment_token,name,hostname,os_version,agent_version,capabilities}` → `{robot_id,device_token,signing_public_key,protocol_version}`。凭证哈希存服务器，员工保存到受 ACL 保护的状态目录。员工请求携带 `Authorization: Bearer <device_token>`。不能替换别的员工标识；模型／任务／Trigger 查询仅作用于自身。

`protocol_version` 是 JSON 整数 `1`，不是字符串；登记回执只有保存持久身份并固定签名公钥后才视为成功。

对话工具通过签名心跳中的 `agent_commands` 下发。`POST /agent/commands/{id}/claim {}` 领取后，`POST /agent/commands/{id}/result {outcome,data,error?}` 回传执行结果。0.4.1 支持领取前校验拒绝：`{outcome:"error",data:{},error:"具体原因",failure_stage:"validation"}`，无需领取且禁止携带执行数据。中台校验所属设备、指令阶段与当前任务，记录失败并上报；重复上传返回原回执，已取消任务不会重新启动。正常执行成功仍须先领取。

`POST /agent/heartbeat {boot_id,service_instance_id,capabilities,trigger_states:[{trigger_id,revision,control_seq,reported_state,last_fire_at?,last_outcome?}]}` → 签名信封。信封 `{payload:<base64 UTF8 JSON>,signature:<base64 RSA SHA256 PKCS1>,key_id}`；员工通过首次登记固定的公钥验证字节，拒绝错误签名、目标及过期信封。

payload 为 `{robot_id,issued_at,expires_at,assignments:[...],triggers:[...],commands:[...]}`。assignment：`id,task_id,task_revision,control_seq,desired_state,prompt,plan_mode,template,allowed_tools,allowed_paths,interval_seconds,lease_until,status`。trigger 同中台字段，definition 的格式见下。commands 用于独立设备级受管重启请求。

`POST /agent/plan {assignment_id,capabilities,error?,attempt?}` → `{plan,model_used,reason}`。plan=`{triggers:[definition,...]}`；未配置模型时 model 任务返回 409，template 任务可由员工自己按模板构建。模型输出不直接执行。

`POST /agent/triggers/register {assignment_id,trigger_id,base_revision,definition}` → `{trigger_id,revision,definition,desired_state,control_seq}`，已停用、旧基线、越权或重复定义拒绝／返回原回执。员工只运行随后签名心跳快照确认的版本。签名载荷内包含已校验定义。

`POST /agent/events {event_id,assignment_id?,trigger_id?,occurrence_id?,type,data}` → `{accepted:true,duplicate:bool}`。type=`task_state|trigger_fired|trigger_recovered|trigger_skipped|execution_result|trigger_error|repair_completed|reboot_state|capability`；同 event_id 幂等，关联必须属于自己。条件触发的 fired 数据包含 fired_at/revision/control_seq；恢复包含 collected_at/value/revision/control_seq。服务恢复事件包含 service_name/status/collected_at/revision/control_seq。中台仅将当前版本、当前控制序号且 60 秒内的事件用于实时条件及服务恢复告警，旧事件仅保留历史。

执行结果 data=`{execution_id,revision,control_seq,started_at,finished_at,outcome:"success|error|outcome_unknown",tool_results:[{tool,data}],error?,execution_phase?}`；CPU 结果 data 包含 `value,unit:"%",collected_at,window_seconds,boot_id`。执行结果与本地 occurrence 去重后保存；错误和过期数据不伪装正常。

`repair_completed` 包含当前 revision/control_seq/completed_at。机器人先持久化并上传观察执行结果，再报告修复完成。中台检查当前版本的三条成功只读观察结果，时间跨度至少 30 秒，且属于本轮故障；该事件只解决监控脚本执行异常，不解决 CPU 条件、业务服务或业务验收问题。心跳 capabilities 新增 scheduler_last_tick_at，中台将任务结果健康记录独立保存，不改变签名 assignment 的字段契约。

## Trigger 定义

```
{
  "name":"CPU 定时采集", "type":"interval", "interval_seconds":5,
  "timezone":"Asia/Shanghai", "cooldown_seconds":0,
  "overlap_policy":"skip", "missed_fire_policy":"skip",
  "script":{"version":1,"steps":[{"tool":"cpu.sample","parameters":{"window_seconds":1}}]},
  "reason":"根据父任务采样目标生成"
}
```

type=`interval|daily|condition|file_change|service_state|task_result`。daily：`time_of_day:"HH:mm",timezone`；condition：`metric:"cpu",threshold,duration_seconds,recovery_threshold,cooldown_seconds`，只能使用有效新鲜样本。file_change：`path,filter`（路径授权与非重解析点）；service_state：`service_name,target_status`；task_result：`source_assignment_id,outcome`，本机有界无环依赖。事件重复、重叠、持续异常都必须抑制；状态持久化，停止优先。0.1.0 仅开放 overlap_policy=skip，合并和排队策略未开放。

结果与条件事件的 `data.execution_phase` 区分 `normal` 与 `repair_observation`，缺字段视为 normal。修复观察结果作为真实试验历史保存，不作为下游任务就绪依据，不进入普通 CPU 曲线，也不能激活或恢复实时条件告警；观察完成不等同于真实业务验收。

script 是有限任务 DSL；只允许固定受管工具与规范化参数，不能包含 shell 代码、动态导入、任意程序或新增权限。definition 和脚本摘要由服务端计算；授权范围、版本及租约在每次启动前复核。
