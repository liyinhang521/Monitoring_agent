import { useState, type FormEvent } from 'react';
import { Copy, KeyRound } from 'lucide-react';
import { post } from './api';
import { dateText } from './format';
import { ActionButton, ErrorNotice, Field, Modal, Notice, Saved } from './ui';

export function EnrollmentModal({ onClose }: { onClose: () => void }) {
  const [group, setGroup] = useState('default');
  const [name, setName] = useState('');
  const [system, setSystem] = useState('windows');
  const [centralUrl, setCentralUrl] = useState(() => import.meta.env.DEV ? 'http://127.0.0.1:8765' : window.location.origin);
  const [token, setToken] = useState<{ token: string; expires_at: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState('');
  let normalizedUrl = '';
  let loopback = false;
  try {
    const url = new URL(centralUrl);
    loopback = url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    if ((url.protocol === 'https:' || loopback) && !url.username && !url.password && url.pathname === '/' && !url.search && !url.hash) normalizedUrl = url.origin;
  } catch { /* Invalid input is explained beside the field. */ }
  const valid = !!normalizedUrl && !!group.trim();
  const config = token ? JSON.stringify({ CentralUrl: normalizedUrl, EnrollmentToken: token.token, ...(name.trim() ? { Name: name.trim() } : {}) }, null, 2) : '';
  const quote = (value: string) => `'${value.replaceAll("'", "'\\''")}'`;
  const linuxCommand = `sudo bash install.sh --instance office01 --central-url ${quote(normalizedUrl)} --enrollment-token-file /root/robot-enrollment.txt${name.trim() ? ` --name ${quote(name.trim())}` : ''}${loopback ? ' --allow-loopback-http' : ''}`;

  async function generate(e: FormEvent) {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true); setError('');
    try { setToken(await post<{ token: string; expires_at: string }>('/enrollment-tokens', { group_name: group.trim() })); }
    catch (e) { setError(e instanceof Error ? e.message : '密钥生成失败，请重试'); }
    finally { setBusy(false); }
  }
  async function copy(value: string, kind: string) {
    setError(''); setCopied('');
    try { await navigator.clipboard.writeText(value); setCopied(kind); }
    catch { setError('复制失败，请手动选择并复制窗口中的内容。'); }
  }

  return <Modal title="机器人密钥配置" onClose={onClose}>
    <form className="form-stack" onSubmit={generate}>
      {token ? <Saved>一次性注册密钥已生成，设备组：{group.trim()}。</Saved> : <p className="muted">设置机器人接入信息，生成一次性注册密钥。机器人完成登记后会自动出现在列表中。</p>}
      <Field label="中台地址" hint="填写机器人可以访问的 HTTPS 根地址。本机开发可使用 loopback HTTP。">
        <input type="url" required value={centralUrl} disabled={busy} onChange={e => { setCentralUrl(e.target.value); setCopied(''); }} placeholder="https://agents.company.example" />
        {centralUrl && !normalizedUrl && <span className="field-error">请输入 HTTPS 根地址，不包含账号、路径、查询参数或片段。</span>}
      </Field>
      {loopback && <Notice>此地址仅供同一台电脑开发使用；其他电脑接入时请填写可访问的 HTTPS 中台地址。</Notice>}
      <Field label="机器人系统"><select value={system} onChange={e => { setSystem(e.target.value); setCopied(''); }} disabled={busy}><option value="windows">Windows x64</option><option value="linux">Ubuntu / Debian x64 · systemd</option></select></Field>
      <Field label="机器人名称（可选）" hint="留空时使用目标电脑的主机名。">
        <input maxLength={128} value={name} disabled={busy} onChange={e => { setName(e.target.value); setCopied(''); }} placeholder="例如 OFFICE-PC-001" />
      </Field>
      <Field label="设备组">
        <input required maxLength={100} value={group} disabled={busy || !!token} onChange={e => setGroup(e.target.value)} />
      </Field>
      {token && <>
        <Field label="一次性注册密钥"><div className="token-box mono">{token.token}</div></Field>
        <p className="muted">到期时间：{dateText(token.expires_at)} · 登记成功后密钥失效</p>
        {system === 'windows' ? <><Field label="接入配置 JSON"><pre className="token-box mono enrollment-config">{config}</pre></Field><p className="muted">将 JSON 保存为受保护的注册文件，在机器人安装器中使用 -JSONEnrollmentFile 参数。文件访问权限仅授予 SYSTEM 和 Administrators。</p></> : <><Field label="Linux 安装命令"><pre className="token-box mono enrollment-config">{linuxCommand}</pre></Field><p className="muted">解压 Linux 安装包后，将注册密钥单独保存到 /root/robot-enrollment.txt，文件由 root 所有且权限为 0600，再运行以上命令。注册密钥不放进命令行。</p></>}
        <Notice>密钥仅在本窗口显示。关闭后无法重新查看；过期后请重新生成。设备长期通信凭证由登记过程自动配置。</Notice>
      </>}
      <ErrorNotice message={error} />
      {copied && <Saved>{copied}已复制。</Saved>}
      <div className="modal-actions">
        <button className="button" type="button" onClick={onClose}>{token ? '关闭' : '取消'}</button>
        {token ? <>
          <button className="button" type="button" onClick={() => void copy(token.token, '密钥')}><Copy size={16} />复制密钥</button>
          <button className="button primary" type="button" disabled={!valid} onClick={() => void copy(system === 'windows' ? config : linuxCommand, system === 'windows' ? '接入配置' : '安装命令')}><Copy size={16} />{system === 'windows' ? '复制接入配置' : '复制安装命令'}</button>
        </> : <ActionButton className="button primary" type="submit" disabled={!valid} busy={busy}><KeyRound size={16} />生成一次性密钥</ActionButton>}
      </div>
    </form>
  </Modal>;
}
