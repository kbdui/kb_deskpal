# 安装与快速开始

需要 Python 3.11+，在独立环境、仓库根目录安装。Windows CPython 3.12 可用仓库约束：

```powershell
python -m pip install -r requirements-gui.txt -c constraints/windows-py312-gui.txt
python -m deskpal.gui
```

Windows 上可以双击仓库根目录的 `Deskpal.cmd`。它会使用项目 `.venv`、当前已激活环境、已登记的 Conda `deskpal_env` 或 `PATH` 上的 Python。若环境使用其他名称，可将 `DESKPAL_PYTHON` 设为该环境的 `python.exe` 路径。

在「设置 → 桌宠与外观」可开启「开机自启动」，默认关闭。开启后，Windows 用户登录时会以当前 Python 环境和配置文件在后台启动 Deskpal，主窗口可从系统托盘打开。移动项目或更换 Python 环境后，可关闭再重新开启以更新启动目标。

其他环境需要独立验证依赖兼容性。仅后端可装 requirements.txt；截图和本地语义检索是独立可选分组，不要求首次安装就下载模型。

缺配置时进入向导，也可明确指定新的配置位置：

```powershell
python -m deskpal.gui --setup --config E:/Deskpal/config.toml
```

在首次配置页或“设置 → 模型连接”输入 DeepSeek API 密钥并保存。应用使用 `deepseek-flash`，保存后可点击“测试连接”。新克隆没有个人配置、凭据或模型权重。数据目录与外部工作区分别选择，详见[配置](configuration.md)。

在“日常聊天”自然输入问题或任务；涉及需要许可的操作时，在原任务卡核对后确认。完成后模型根据真实结果回复，执行明细在主窗口右侧查看。回车发送，Shift+回车换行。

离线演示不需要 API，但只支持固定命令，不能代替真实模型能力：

```powershell
python -m deskpal.gui --config config.toml --offline
```

应用退出并释放同一数据目录后再运行 CLI 或维护操作。下一步见[桌面与聊天](desktop.md)和[任务与授权](tasks-and-permissions.md)。
