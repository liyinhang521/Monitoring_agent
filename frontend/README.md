# 中台前端

React、TypeScript 与 Vite 实现的中文管理工作台。机器人、任务、警告、批复、对话与设置全部读取真实 API，不包含演示数据或种子设备。

## 本地运行

```powershell
npm ci --ignore-scripts
npm run dev      # http://127.0.0.1:5173，/api 代理到 http://127.0.0.1:8765
npm run build    # 产物 dist 由中台同源托管
```

会话通过 HttpOnly Cookie 管理，前端不保存凭证。

## 交互约定

- 页面可见时每 2 秒读取状态，请求最多等待 15 秒且不并发重叠；页面隐藏时暂停读取。
- API 失败时展示最后一次成功快照与明确错误，不使用乐观成功；操作提示以真实服务端响应为准。
- 暂停与停止在全部设备确认后才显示完成；期望已停止但设备未确认时显示"停止待确认"。
- CPU 趋势与工具汇总只统计 `execution_phase: normal` 的结果；修复观察结果单独标注，不混入业务曲线。
- 图表自适应容器宽度，窄屏表格通过内部横向滚动保留列宽。

## 测试

```powershell
npm test          # 单元测试（CPU 证据归一化、状态呈现等）
npm run test:e2e  # Playwright 端到端，需要隔离数据的真实后端
```

端到端测试可通过 `E2E_USERNAME`、`E2E_PASSWORD`、`E2E_BASE_URL` 指定环境，`E2E_BROWSER_CHANNEL` 选择本机浏览器；不要针对生产数据运行。
