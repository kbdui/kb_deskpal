"""Manage Deskpal's shortcut in the current user's Windows Startup folder."""

from pathlib import Path
from subprocess import list2cmdline
import sys
from tempfile import TemporaryDirectory

from .branding import APP_ICON

BACKGROUND_ARGUMENT = "--background"


def _startup_shortcut() -> Path:
    from pywintypes import com_error
    from win32com.shell import shell, shellcon

    try:
        folder = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, 0, 0))
    except com_error as error:
        raise OSError("无法读取 Windows 启动文件夹。") from error
    if not folder.is_absolute():
        raise OSError("Windows 启动文件夹不可用。")
    return folder / "Deskpal.lnk"


def _shell_link():
    import pythoncom
    from win32com.shell import shell

    return pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)


def _save_shortcut(path: Path, shortcut) -> None:
    import pythoncom

    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / path.name
        shortcut.QueryInterface(pythoncom.IID_IPersistFile).Save(str(staged), 0)
        staged.replace(path)


def _write_shortcut(path: Path, executable: Path, arguments: str, working_directory: Path) -> None:
    from pywintypes import com_error

    try:
        shortcut = _shell_link()
        shortcut.SetPath(str(executable))
        shortcut.SetArguments(arguments)
        shortcut.SetWorkingDirectory(str(working_directory))
        shortcut.SetDescription("Deskpal")
        shortcut.SetIconLocation(str(APP_ICON), 0)
        _save_shortcut(path, shortcut)
    except com_error as error:
        raise OSError("无法保存 Windows 启动快捷方式。") from error


class StartupRegistration:
    def __init__(self, config_path: Path, *, offline: bool = False) -> None:
        self.config_path = config_path.absolute()
        self.working_directory = Path.cwd()
        self.offline = offline

    def enabled(self) -> bool:
        try:
            _startup_shortcut().lstat()
        except FileNotFoundError:
            return False
        return True

    def upgrade(self) -> None:
        """Update the old generated shortcut while preserving its launch target."""
        import pythoncom
        from pywintypes import com_error

        path = _startup_shortcut()
        if not path.is_file():
            return
        try:
            shortcut = _shell_link()
            shortcut.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
            prefix = "-m deskpal.gui "
            arguments = shortcut.GetArguments()
            if arguments.startswith(prefix + "--config "):
                shortcut.SetArguments(prefix + BACKGROUND_ARGUMENT + " " + arguments[len(prefix):])
                _save_shortcut(path, shortcut)
        except com_error as error:
            raise OSError("无法更新 Windows 启动快捷方式。") from error

    def set_enabled(self, enabled: bool) -> None:
        path = _startup_shortcut()
        if not enabled:
            path.unlink(missing_ok=True)
            return

        python = Path(sys.executable)
        executable = python.with_name("pythonw.exe")
        if not executable.is_file():
            executable = python
        if not executable.is_file():
            raise OSError("当前 Python 环境不可用。")
        args = ["-m", "deskpal.gui", BACKGROUND_ARGUMENT, "--config", str(self.config_path)]
        if self.offline:
            args.append("--offline")
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_shortcut(path, executable, list2cmdline(args), self.working_directory)
