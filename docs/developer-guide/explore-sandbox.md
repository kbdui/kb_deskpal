# Explore 实验版与沙箱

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

## 第一期 · 工作区文本读写

Windows 应用中的 `read_text` 和 `write_text` 沿用工具授权。宿主检查工作区、路径、链接和大小，只把本次文本数据与分页或搜索参数交给隔离模块。文件上限为 1 MiB，工作区配置更小时采用较小值。

文本模块在独立进程中执行 UTF-8 校验、查找、分页及编码。模块禁止任何导入，未提供 WASI、文件系统、网络、凭据或启动程序的接口。宿主核对返回内容，回收进程后才进入写入步骤，文件提交前再次检查授权及任务状态。启动失败、超时或结果异常时停止操作。取消只影响尚未提交的操作，已经落盘的文件不会自动回滚。

| 限制 | 当前值 |
| --- | --- |
| 同时处理的进程 | 最多 3 个，每个作业只允许一个进程 |
| 单次隔离调用 | 含排队约 6 秒，用户态 CPU 时间上限 3 秒 |
| 内存 | 进程 192 MiB，模块线性内存 10 MiB |
| 模块执行预算 | 2.5 亿单位 Wasmtime fuel |

### 隔离范围

这条路径把文本运算与本机文件权限分开。第一期只运行随包提供的固定模块。宿主、Python 工作进程和 Wasmtime 运行时仍须可信。Windows 作业对象负责进程寿命与资源限制，无法单独阻止本机代码访问网络或磁盘。当前也没有防御同一系统用户下的恶意进程并发替换文件。移动、删除等操作仍由宿主处理。请勿把此版本用于执行任意 Python、Shell、用户提供的模块或第三方插件。

设计依据见 [Wasmtime 安全模型](https://docs.wasmtime.dev/security.html)、[执行预算](https://docs.wasmtime.dev/examples-interrupting-wasm.html) 和 [Windows 作业对象](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)。

### 第一期验证

在临时工作区完成 61 项定向测试，覆盖真实 Windows 子进程、模块导入限制、资源上限、文本处理、授权和取消。两项应用链路测试在文件处理期间分别取消任务、关闭服务，均确认原文件未变。另两次离屏启动确认桌面后端就绪并正常退出。未连接真实模型或使用日常档案，未做全量回归。

## 第二期 · 受限 Python

在实验版工作区中新建 `numbers.txt`，写入 `20 25 28`。配置好模型后，可以在聊天里说“用受限 Python 读取 numbers.txt，计算总和，把结果写成 reports/summary.md”。预期总和为 73。模型可直接生成报告，也可以先做一次只读计算。工具列表和执行记录里能看到实际调用。

| 能力 | 交付方式 | 权限 |
| --- | --- | --- |
| `run_python` | 向模型返回最多 16 KiB 的打印文本 | 自动执行，可读取一份指定的工作区 UTF-8 文件 |
| `python_to_file` | 将最多 256 KiB 的打印文本写入一个新文件，成功后随回复附上文件 | 默认需要确认。工作区开启自动编辑时，桌面请求和允许的主动任务沿用已有授权。手机请求不继承此开关 |

确认卡显示输入文件和新文件名，可以展开查看代码。输出限于 `.txt`、`.md`、`.json`、`.csv`、`.tsv`，不能覆盖文件。文件名和路径由宿主检查，解释器只接收代码与正文。写入前再次检查权限与取消状态，经第一期文本沙箱编码后提交。文件扩展名不保证内容格式正确，打开外部数据生成的表格时仍需注意公式等内容。

### 编写与执行

每次运行都是独立会话。代码通过 `print` 交付结果，未提供 `input_path` 时变量 `input_text` 为空字符串。两次运行之间不共享变量，也不锁定同一份输入文件。以下代码可以完成上面的示例。

```python
values = [int(s) for s in input_text.split()]
print("# 合计", sum(values))
```

代码最多 32 KiB，输入沿用工作区限制且最多 1 MiB。每次计算预算 1.5 秒、解释器内存预算 32 MiB、递归深度 128。Windows 作业容纳一个适配进程和一个 Monty 进程，合计内存上限 256 MiB，用户态 CPU 时间上限 3 秒。隔离调用含排队限时约 6 秒，文件编码另计。超时、出错、输出超限或取消时丢弃未提交的输出。运行环境缺失时直接报错，不在宿主 Python 中执行代码。

本期使用 [Monty 的语言级隔离](https://pydantic.dev/docs/monty/concepts/security/architecture/) 和[资源限制](https://pydantic.dev/docs/monty/concepts/resource-limits/)。不挂载目录，不提供宿主系统调用、网络、外部包或 Shell。脚本不能直接读取本机文件或 API 密钥。仍需信任解释器与宿主，Windows 作业本身无法提供完整的操作系统安全隔离。工具参数和结果会进入应用的执行记录，打印结果也可能随下一轮规划发送给所选模型。请勿在代码和材料中放入密钥。

### 第二期验证

32 项离线定向测试通过。覆盖真实 Monty 进程、运行限制、隔离会话、输入输出边界、权限撤回、取消与关闭、第一期文本路径回归，以及从模拟模型规划到文件附件的完整流程。另用合成参数离屏验证了确认卡片的路径显示和代码展开。未调用真实模型，未进行全量回归。
