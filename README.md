# T3 Code · Codex 弱网恢复

这是基于 [T3 Code v0.1.13](https://github.com/pingdotgg/t3code/releases/tag/v0.1.13) 的个人 fork。T3 Code 用桌面、网页和移动客户端连接 Codex、Claude Code 等编程代理。本分支修复了弱网下 T3 错误拒绝 Codex 子任务的问题，并提供 macOS 原位安装脚本。

## 改了什么

- Codex 的 `account/read` 返回 `workspace routing discovery timed out` 时，T3 将这一次预检记为警告，让真实任务有机会建立连接。
- 按 `driverKind=codex` 委派时，如果可用实例只因一次失败而被标成「认证未知」，T3 会立即复查符合条件的实例一次，然后重新选择目标。明确未登录、项目禁用和持续失败仍由原有规则处理。

## 从源码构建并原位安装

适用于 Apple Silicon Mac 上已安装在 `/Applications/T3 Code (Beta).app` 的官方 **v0.1.13 arm64**。需要 Git、Python 3.9 或更新版本和 [Vite+](https://viteplus.dev/guide/)。Node 和包管理器的版本由仓库配置指定。

```sh
git clone --branch codex-routing-recovery https://github.com/EdgarZhong/t3code.git
cd t3code
vp install --filter 't3...' --frozen-lockfile
vp run --filter t3 build:bundle
python3 scripts/install-codex-routing-macos.py
```

安装器从官方应用包制作暂存副本，只用本分支的构建结果更新其中两个后端模块。签名校验通过后，它会等 T3 正常退出，再换回原路径并重新打开。历史会话、登录记录、设备配对、配置和环境 ID 沿用原数据，原版 sidecar 和 Relay 沿用现有文件。请等当前任务和工作流结束再安装。

只构建并检查暂存包时，可以使用以下命令。暂存位置需要是尚未存在的目录。

```sh
python3 scripts/install-codex-routing-macos.py --stage-only ./release/codex-routing
```

应用主体采用本机签名。依赖 Apple 官方团队权限的 macOS 原生通行密钥功能无法由本机签名提供。原版更新器仍在，安装官方更新后会回到官方构建。

## 项目入口

| 内容                         | 路径                                                                                           |
| ---------------------------- | ---------------------------------------------------------------------------------------------- |
| Codex 预检                   | [apps/server/src/provider/CodexProvider.ts](apps/server/src/provider/CodexProvider.ts)         |
| T3 子任务委派                | [apps/server/src/mcp/OrchestratorMcpService.ts](apps/server/src/mcp/OrchestratorMcpService.ts) |
| macOS 原位安装               | [scripts/install-codex-routing-macos.py](scripts/install-codex-routing-macos.py)               |
| 上游开发、测试及完整桌面构建 | [docs/operations/00_development.md](docs/operations/00_development.md)                         |
| 上游架构与工作区说明         | [docs/internals/01_architecture.md](docs/internals/01_architecture.md)                         |

本 fork 沿用上游的 [MIT 许可证](LICENSE)。T3 Code 名称和标志遵循上游的 [商标条款](TRADEMARK.md)。
