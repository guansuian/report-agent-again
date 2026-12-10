# 前端使用说明

React + Vite。保留公司 SVG Logo 和原页面样式，已经接入后端真实聊天接口。
支持新建对话、流式回复、历史消息、工具结果、运行记录和运行详情，
也支持图表报表、导出文件、推荐问题、Token 用量和用户长期记忆。
AI 回复通过 `react-markdown` 和 `remark-gfm` 渲染，支持表格、标题、列表、引用、链接和代码块。
宽表格与代码块可在消息内部横向滚动；模型消息中的原始 HTML 不执行。

## 用户入口

填写 `user_id`、公司系统提供的 Token，以及可选的设备指纹，再查看该用户的会话。
Token 输入默认隐藏，支持粘贴纯 Token 或带 `Bearer` 前缀的内容。
登录信息保存在当前标签页的 sessionStorage，刷新后继续使用；退出后清除并回到登录页。
旧版本仅保存用户 ID 的登录信息需要重新填写。Token 不写入 localStorage 或聊天消息。
切换用户会卸载旧聊天页面、断开旧流连接，重新加载新用户的数据。

会话列表从后端分页读取，支持按标题查找。新对话在第一次发送消息时登记到服务器，
默认标题取第一条消息的前 24 个字符；改名也保存到服务器。
发送消息（包括追问表单回答）、读取历史、加载更早消息和查询运行记录都会带上 `user_id`。
前端 API 请求同时携带 `Authorization: Bearer <token>`；填写设备指纹时，附加
`X-Device-Fingerprint` 请求头。当前入口仅收集、透传公司凭据，不调用新的登录验证接口。

## 追问卡片

助手需要补充信息时，会显示问题卡片。可以选择一个选项，也可以填写自己的回答，
点击“提交并继续”后，仍在当前会话中继续处理。普通聊天输入框也可以直接回答。
回答会带上问题 ID，刷新后通过后端历史消息恢复“已回答”状态。
通过卡片提交的回答只在原卡片显示，不再新增用户气泡；在普通输入框发送的回答仍显示气泡。

支持单个问题、单选、自由文字和多字段表单。表单提交后保留控件及填写内容，设为不可编辑；
刷新后从回答消息恢复字段值，界面只显示易读摘要，不展示提交内容中的字段 JSON。
这沿用现有后端的做法：回答会交给模型继续判断，再决定是否调用工具。

## 评测中心

顶部“评测中心”可选择“意图与行动决策”下的“基础工具覆盖”、“易混淆意图对照”、“行动决策”或“多轮意图”。
对应产物分别位于项目的 `artifacts/evals/intent/base_cases/`、`artifacts/evals/intent/contrast_cases/`、`artifacts/evals/intent/action_cases/`、`artifacts/evals/intent/context_cases/`。
选择其中一次运行的文件夹，页面本地读取 `results.json`、`graded_results.json`、`metrics.json`，展示指标和用例详情。
所选项目必须与文件中记录的用例集名称一致；文件不会上传到后端。切换项目会清空当前展示，刷新后需要重新选择文件夹。

多轮意图用例展开后，先展示固定的前序对话，再展示本次评测的当前输入及判分依据。历史不重新运行，只评最后一轮的行动和工具选择，不检查参数继承值。

“槽位填充与条件继承”下支持“基础参数提取”和第三层“追问参数合理性”。后者从 `artifacts/evals/slots/clarification_cases/` 中拖入或选择一次运行文件夹，仍只在浏览器本地读取三个结果文件。

追问合理性页面展示得分率、可评题目占比、被测模型和判分模型。左侧选择用例，右侧展示用户问题、应该补问和不应重复询问的信息、AI实际追问、表单字段、必填标记、选项及判分理由。默认选中未通过或无法评估的题目。

如果AI直接请求业务查询，页面展示实际工具及参数，并标明结论来自代码检查、未进入模型判分。发生判分请求错误时仍按保存的 `not_evaluable` 展示；前端不自行重判，也不会调用模型。可以展开查看本次提示词全文及原始输出。此模块读取带 `judge_model`、`judge_prompt` 的模型判分结果，判分文件和指标文件的判分模型必须一致。

## 接入的接口

| 接口 | 页面功能 |
| --- | --- |
| `GET /api/threads?user_id=...` | 加载当前用户的会话列表 |
| `POST /api/threads` | 第一次发送消息前登记会话和用户 |
| `GET /api/threads/{thread_id}` | 打开和同步会话时核对归属 |
| `PATCH /api/threads/{thread_id}` | 保存会话名称 |
| `POST /api/threads/{thread_id}/runs/stream` | 发送消息，逐步接收回复 |
| `GET /api/threads/{thread_id}/messages` | 读取历史消息，每页 50 条，可加载更早的消息 |
| `GET /api/threads/{thread_id}/runs` | 查看当前会话最近 50 次运行 |
| `GET /api/runs/{run_id}` | 查看状态、失败原因和时间 |
| `GET /api/exports/{export_id}` | 导出卡片轮询导出任务状态 |
| `GET /api/exports/{export_id}/download` | 下载状态为 ready 的导出文件 |
| `GET /api/threads/{thread_id}/token-usage` | 当前会话 Token 用量指示器和用量页 |
| `GET /api/suggestions/config` | 读取推荐问题的开关和条数 |
| `POST /api/threads/{thread_id}/suggestions` | 成功运行结束后生成推荐问题 |
| `GET /api/memories?user_id=...` | 用户管理页的长期记忆列表 |
| `GET /api/regions` | 输入框的地区快捷选择 |

流结束后会查询运行详情，确认成功或失败，再读取已保存的消息。
运行成功结束后，会根据最近的几条对话生成推荐问题，点击填入输入框；
后端关闭推荐功能时不显示。
刷新页面时，如果任务还在运行，会每隔 2 秒同步历史消息和运行状态。
网络断开不会自动重发问题，以免执行两次；可以点击“重新同步”确认结果。

点击“会话 ID”复制，再通过“通过 ID 打开会话”可打开属于当前用户的已有会话。
“移出本机列表”只按当前用户保存本机隐藏偏好，不删除服务器记录。
旧版本没有用户归属的浏览器会话列表不自动导入；消息和会话仍以服务器数据为准。
当前用户 ID 只是后端的归属标签与筛选条件，服务端尚未接入登录鉴权。

后端已提供推荐问题接口（见上表）；取消、附件上传、重新生成等接口尚未提供，页面不会模拟这些能力。

## 第一次安装

需要 Node.js 20.19+ 或 22.12+（建议使用当前 LTS 版本）。在项目根目录执行：

```bash
cd frontend
npm install
```

后续启动不需要重复安装。更换依赖后再执行 `npm install`。

## 方式一：开发时使用 5173

在项目根目录开两个终端：

```bash
# 终端一：后端
./scripts/start-backend.sh --reload
```

```bash
# 终端二：前端
./scripts/start-frontend.sh
```

打开 http://127.0.0.1:5173 。修改 React 代码后，页面自动更新。

前端接口地址统一写成 `/api/...`。开发时 Vite 把这些请求转到
`http://127.0.0.1:8000`，无需额外配置跨域。后端更换端口时，修改
`vite.config.js` 中的 `server.proxy['/api'].target`。

## 方式二：构建后通过后端访问

在项目根目录执行：

```bash
./scripts/build-frontend.sh
./scripts/start-backend.sh
```

打开 http://127.0.0.1:8000 。接口文档仍为 http://127.0.0.1:8000/docs 。
此时只需要后端服务，不需要启动 5173。

`build` 会自动生成 `backend/static/index.html` 和 `backend/static/assets/`，
不需要手动复制。该目录只放构建产物，每次构建会清空并重新生成。
修改前端后要重新构建；第一次构建前已启动后端的，需要重启后端。
`backend/static` 已纳入版本管理，同事拉取代码后启动后端，即可通过后端端口访问页面，
无需先安装前端依赖或构建。修改前端后，重新执行 `npm run build`，将源码与更新后的静态文件一起提交。

开发和构建方式的浏览器地址不同，需要各自填写登录信息；相同用户能读取同一后端的会话。

## 文件位置

| 文件 | 作用 |
| --- | --- |
| `src/App.jsx` | 聊天页面和会话管理 |
| `src/components/MarkdownMessage.jsx` | AI 回复的 Markdown 渲染，含 GFM 表格 |
| `src/hooks/useChat.js` | 聊天请求、历史同步和运行状态 |
| `src/api/client.js` | 携带用户 ID 的会话、消息、运行接口及 SSE 读取 |
| `src/lib/messages.js` | 消息格式转换和增量合并 |
| `src/components/RunHistory.jsx` | 运行记录和详情弹窗 |
| `src/components/ClarificationCard.jsx` | 问题卡片、选择和填写回答 |
| `src/components/ReportPanel.jsx` | 图表报表面板（含 ReportCard、ReportChart） |
| `src/components/ExportCard.jsx` | 导出任务卡片，轮询状态并下载 |
| `src/components/FollowupSuggestions.jsx` | 推荐问题 |
| `src/components/QuickInputCapsules.jsx` | 快捷输入（地区等） |
| `src/components/TokenUsageIndicator.jsx` | 当前会话 Token 用量指示器 |
| `src/components/RunUsagePage.jsx` | 按运行查看 Token 用量的页面 |
| `src/components/UserManagementPage.jsx` | 用户长期记忆页 |
| `src/hooks/useSuggestions.js` | 推荐问题的配置读取与生成 |
| `src/hooks/useRegions.js` | 地区数据加载 |
| `src/lib/humanInput.js` | 追问协议和历史回答状态 |
| `src/Icons.jsx` | 页面小图标 |
| `src/styles.css` | 页面样式 |
| `src/components/Login.jsx` | 用户 ID、Token 和设备指纹输入 |
| `src/storage.js` | 当前用户、按用户区分的本机偏好，不保存消息内容 |
| `src/assets/company-logo.svg` | 公司原始 SVG Logo |
| `vite.config.js` | 开发端口、接口代理和构建位置 |

`index.html` 现在是 React 的入口，请通过上述服务访问，不再直接双击打开。

## 验证

```bash
cd frontend
npm test
npm run build
```

测试覆盖 SSE 分块、中文解码、消息去重、追问表单历史、报表产物解析、用户 ID 传递、会话归属核对和接口错误处理。
如需连接其他端口，可运行 `REPORT_AGENT_BACKEND_URL=http://127.0.0.1:8001 npm run dev`。
