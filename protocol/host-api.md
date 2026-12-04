# Host API（Wails 服务 ↔ React 宿主）

> 状态：v1 冻结 · 2026-12-01
> 适用范围：`backend/biz/extension/service_*.go`、`backend/app/extension_uihost.go`、`frontend/src/api/extension/*`、`frontend/src/components/extension/*`
> 说明：本文件定义宿主内部契约，不属于扩展作者协议；扩展作者只依赖 `as-ext-v1.md`。

## 1. 服务与方法

Wails 服务名 `extension`，Go 类型 `*extensionbiz.Service`。

| 方法 | 参数 | 返回 |
| --- | --- | --- |
| `List` | — | `[]ExtensionView` |
| `Get` | `id string` | `ExtensionView` |
| `InstallZip` | `path string` | `ExtensionView` |
| `InstallRemote` | `source string` | `ExtensionView` |
| `InstallDev` | `path string` | `ExtensionView` |
| `Uninstall` | `id string, purgeData bool` | `bool` |
| `Enable` | `id string` | `ExtensionView` |
| `Disable` | `id string` | `ExtensionView` |
| `Update` | `path string` | `ExtensionView` |
| `Reorder` | `ids []string` | `bool` |
| `StartDevWatch` | — | `bool` |
| `ProcessStates` | — | `[]ProcessStateView` |
| `StartProcess` | `id string` | `bool` |
| `StopProcess` | `id string` | `bool` |
| `ProcessLogs` | `id string` | `ProcessLogsView` |
| `OpenBridge` | `id, mode, instanceID, locale, theme string` | `BridgeView` |
| `MarkUIReady` | `id, instanceID string` | `bool` |
| `CloseBridge` | `id, instanceID string` | `bool` |
| `BridgeCall` | `id, instanceID, method, paramsJSON string` | `string`（JSON 文本） |
| `AuthorizeHostMethod` | `id, method string` | `bool` |
| `HostCall` | `id, instanceID, method, paramsJSON string` | `string`（JSON 文本） |
| `ToolCatalog` | — | `[]tools.Tool` |
| `InvokeTool` | `id, tool, argsJSON string` | `string`（JSON 文本） |
| `Settings` | `id string` | `[]SettingValueView` |
| `SaveSettings` | `id string, values map[string]string` | `bool` |
| `LLMGrant` | `id string` | `LLMGrantView` |
| `SaveLLMGrant` | `param LLMGrantParam` | `LLMGrantView` |
| `UIToolResult` | `param UIToolResultParam` | `bool` |

约定：

- 每个方法都必须有 `context.Context` 首参（无参方法除外），返回 `error` 由 `extensionbiz.MarshalError`（`backend/biz/extension/errors.go`）映射错误码。
- `HostCall` 只实现后端能力：`host/storage.*`、`host/settings.get`、`host/window.state.get|set`、`host/llm.models|chat`；其余已授权方法由前端本地执行，误路由返回 `-32601`。
- 进程也可以发起 `host/llm.models|chat`，但只限于 `initialize.params.capabilities.hostRequests` 中声明的方法；处理逻辑与 UI 共用，按扩展 ID 重新校验权限和授权。
- `BridgeCall` 走 `extensionbiz.UIBridge.Call`，服务端再次校验 `process.bridge.methods`。
- `BridgeCall` 的进程错误以**错误信封**返回而不是 Go error：
  `{"error":{"code":-32012,"message":"...","data":{...}}}`，前端 `hostResultResponse` 还原成
  带原始业务码的 JSON-RPC 错误。宿主自身错误（桥不存在、方法未授权、参数非法）仍走 `error`。
- 前端把非 `host/*` 的 UI 请求转到 `BridgeCall`；`$/`、`ext/`、`ui/`、`host/` 前缀是宿主保留，
  UI 直接调用一律 `-32601`。

## 2. 视图类型

```go
type ExtensionView struct {
    ID            string
    Name          string
    Version       string
    Description   string
    Icon          string
    Type          string   // remote | bundled | served
    Load          string   // server | inline
    Runtime       string   // python | node | binary | system | ""
    Enabled       bool
    Source        string   // zip | dev | remote
    State         string
    LastError     string
    SidebarGroup  string
    SidebarOrder  int
    SidebarHidden bool
    SortOrder     int
    DefaultMode   string
    Background    bool
    DevPath       string
    InstalledAt   string
    UpdatedAt     string
    Permissions   manifest.Permissions
    Settings      []manifest.Setting
    Tools         []tools.Tool
}

type ProcessStateView struct {
    ExtensionID string
    State       string
    PID         int
    LastError   string
    StartedAt   string
    LastUsedAt  string
    LeaseCount  int
    RSSBytes    int64
}

type ProcessLogsView struct { Logs string; Available bool }

type BridgeView struct {
    InstanceID   string
    ExtensionID  string
    Mode         string          // embedded | window
    UI           extension.UIView
    Context      uibridge.InitContext
    WindowState  *registry.WindowState
    HostMethods  []string        // 已授权 host/* 方法
    Permissions  manifest.Permissions // 打开实例时的权限快照
}

type SettingValueView struct {
    Key    string
    Value  string // secret 类型恒为空
    Secret bool
}

type LLMGrantModelView struct {
    ID            string
    Name          string
    Provider      string
    Model         string
    ContextWindow int
    Tags          []string
    Health        string
    Granted       bool
}

type LLMGrantView struct {
    ExtensionID string
    Allowed     bool          // manifest 是否声明 permissions.llm
    Models      []LLMGrantModelView // 宿主全部已启用模型
    Granted     []string      // 当前授权
    Default     string
    UpdatedAt   string
}

type LLMGrantParam struct {
    ExtensionID string   `json:"extensionId"`
    ModelIDs    []string `json:"modelIds"`
    Default     string   `json:"default"`
}

type UIToolResultParam struct {
    CallID string `json:"callId"`
    OK     bool   `json:"ok"`
    Result string `json:"result,omitempty"` // JSON 文本
    Error  string `json:"error,omitempty"`
}
```

## 3. 事件（后端 → 前端）

| 事件 | 负载 |
| --- | --- |
| `extension:changed` | `{extensionId, kind, version}` |
| `extension:state` | `ProcessStateView` |
| `extension:event` | `{extensionId, method, params}` |
| `extension:tool` | `{extensionId, tool, globalName, phase, durationMs?, progress?, error?}` |
| `extension:uiCall` | `{callId, extensionId, instanceID, method, target, args, timeoutMs}` |
| `extension:openUI` | `{extensionId, mode, instanceID}` |

## 4. `host/*` 载荷（v1）

请求与响应都是 JSON 对象；缺字段或类型错误返回 `-32602`。

| 方法 | 请求 | 成功响应 |
| --- | --- | --- |
| `host/storage.get` | `{key:string}` | `{value:string\|null}` |
| `host/storage.set` | `{key:string,value:string}` | `{ok:true}` |
| `host/storage.delete` | `{key:string}` | `{ok:true}` |
| `host/openExternal` | `{url:string}` | `{ok:true}` |
| `host/notifications.show` | `{title:string,body?:string}` | `{ok:true}` |
| `host/window.popout` | `{}` | `{mode:"window"}` |
| `host/window.dock` | `{}` | `{mode:"embedded"}` |
| `host/settings.get` | `{key?:string}` | `{values:object}` |
| `host/window.state.get` | `{}` | `{state:object\|null}` |
| `host/window.state.set` | `{state:object}` | `{ok:true}` |
| `host/llm.models` | `{}` | `LLMModelsView` |
| `host/llm.chat` | `LLMChatParam` | `LLMChatView` |

`host/llm.*` 的请求/响应形状与 `as-ext-v1.md` §4.1 完全一致；错误信封额外带
`error.data.reason`。宿主在每次调用时重新读取 manifest 权限与授权表，因此用户在
运行中撤销模型会立即生效。

### 4.1 设备能力委托（camera）

摄像头不是 `host/*` 能力，而是浏览器能力，由宿主按 manifest 委托：

| manifest | 宿主行为 |
| --- | --- |
| `permissions.camera: true` | 创建 iframe 时加 `allow="camera"`；窗口级 `Permissions` 保持平台默认（Windows/macOS 由系统或 WebView 弹窗询问） |
| 未声明（默认） | 不设置 `allow`，iframe 内的 `getUserMedia` 被 Permissions Policy 拒绝 |

- `BridgeView.permissions` 是打开实例时的权限快照，前端据此计算 `allow`。
- 窗口级权限在所有窗口统一为 `PermissionDefault`，宿主不静默 Allow。
- 安装/启用时前端必须列出该权限（“访问摄像头”），不得静默启用。

### 4.2 AI 模型授权

- `LLMGrant(id)` 返回宿主全部已启用模型，并标记当前扩展已授权的子集。
- `SaveLLMGrant(param)` 校验扩展存在、声明了 `permissions.llm`、模型 ID 存在且启用、
  `default` 在授权列表内；`modelIds` 为空表示撤销全部。
- 保存后写审计 `llm.grant`；扩展无需重启，下一次 `host/llm.models` 即可看到新授权。
- 扩展只能看到已授权模型；API Key、BaseURL 与密文永不下发。

## 5. 时序

### 5.1 打开 UI

```text
前端 OpenBridge(id, mode, instanceID)
→ 后端 biz.OpenUI + OpenUIBridge（UI 租约、host/init 上下文、已授权方法表）
→ 前端创建 iframe，执行 ext/hello / host/init / ext/ready 握手
→ 前端 MarkUIReady(id, instanceID)
→ 后端标记实例 ready；UIInvoker 可路由
退出：前端 CloseBridge(id, instanceID) → 释放租约
```

### 5.2 UI 工具调用（Agent / 调试）

```text
Agent → extension.ToolSource → biz.CallTool → extension.Module.InvokeUITool
→ app extensionUIHost.InvokeUITool：选 ready 实例，发 extension:uiCall
→ 前端 useExtensionTools 收到，通过 MessagePort 发 ui/tool.call
→ 扩展 SDK 返回 {result}
→ 前端 Extensions.UIToolResult({callId, ok, result})
→ 后端唤醒等待者，Enforce 1MiB 限制
```

### 5.3 弹窗/收回

`host/window.popout` 由前端打开窗口 `ext-<id>` 并路由到 `#/extensions/<id>?mode=window&instance=<instanceID>`；`host/window.dock` 关闭该窗口。两端都以 `AuthorizeHostMethod` 的返回为准。
