# Explore 实验版与第一期文本沙箱

## 启动和数据

在 `explore` 工作树中双击 `Deskpal.cmd`，窗口标题带有“Explore”。只想查看界面时可在该目录运行 `.\Deskpal.cmd --offline`。日常版仍从原目录启动。两个工作树共享 Git 历史，分别保留源码、依赖和运行数据。

实验版 GUI 固定使用本工作树的 `.venv`。首次启动会创建 `.explore`，其中 `config.toml` 存放配置，`data` 存放档案，`workspace` 存放工作文件，`models` 存放模型缓存，`mobile` 存放手机授权。界面偏好使用单独的 Qt 设置名。实验版不接管开机启动。主动行为和手机访问初始关闭，手机端预设为本机端口 8766。

没有复制日常版的密钥或资料。要使用真实模型，请在实验版中单独配置连接。请使用合成资料，避免把实验工作区手动指向日常目录。独立启动配置只覆盖 GUI 入口，直接调用后端或 CLI 时仍需自行指定隔离配置。

## 从空工作树安装

本次使用 Windows x64、Python 3.12。已经配置好的工作树可跳过此节。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints/windows-py312-gui.txt -e ".[gui]" pytest
.\Deskpal.cmd --offline
```

仓库包含编译好的 `src/deskpal/sandbox/text.wasm`。修改 `scripts/sandbox/text.c` 后才需要重建，并将源码和产物一起提交。

```powershell
.\.venv\Scripts\python.exe -m pip install ziglang==0.17.1
.\.venv\Scripts\python.exe scripts\sandbox\build.py
```

## 文件如何经过沙箱

Windows 应用中的 `read_text` 和 `write_text` 沿用工具授权。宿主检查工作区、路径、链接和大小，只把本次文本数据与分页或搜索参数交给隔离模块。文件上限为 1 MiB，工作区配置更小时采用较小值。

文本模块在独立进程中执行 UTF-8 校验、查找、分页及编码。模块禁止任何导入，未提供 WASI、文件系统、网络、凭据或启动程序的接口。宿主核对返回内容，回收进程后才进入写入步骤，文件提交前再次检查授权及任务状态。启动失败、超时或结果异常时停止操作。取消只影响尚未提交的操作，已经落盘的文件不会自动回滚。

| 限制 | 当前值 |
| --- | --- |
| 同时处理的进程 | 最多 3 个，每个作业只允许一个进程 |
| 单次隔离调用 | 含排队约 6 秒，用户态 CPU 时间上限 3 秒 |
| 内存 | 进程 192 MiB，模块线性内存 10 MiB |
| 模块执行预算 | 2.5 亿单位 Wasmtime fuel |

## 能保护什么

这条路径把文本运算与本机文件权限分开。第一期只运行随包提供的固定模块。宿主、Python 工作进程和 Wasmtime 运行时仍须可信。Windows 作业对象负责进程寿命与资源限制，无法单独阻止本机代码访问网络或磁盘。当前也没有防御同一系统用户下的恶意进程并发替换文件。移动、删除等操作仍由宿主处理。请勿把此版本用于执行任意 Python、Shell、用户提供的模块或第三方插件。

设计依据见 [Wasmtime 安全模型](https://docs.wasmtime.dev/security.html)、[执行预算](https://docs.wasmtime.dev/examples-interrupting-wasm.html) 和 [Windows 作业对象](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)。

## 本期验证

在临时工作区完成 61 项定向测试，覆盖真实 Windows 子进程、模块导入限制、资源上限、文本处理、授权和取消。两项应用链路测试在文件处理期间分别取消任务、关闭服务，均确认原文件未变。另两次离屏启动确认桌面后端就绪并正常退出。未连接真实模型或使用日常档案，未做全量回归。
