"""LibreOffice 无头转换：把 Office 文档高保真转成 PDF。

为什么直接拉 ``soffice`` 子进程，而不是用 Python 包：

- ``unoserver`` / ``unoconv`` 都依赖一个能 ``import uno`` 的 Python；镜像里是 uv 管理的
  3.12，与发行版自带的系统 Python（bookworm 为 3.11）不是同一解释器，桥接层反而更脆；
- 直接调用与 pcm_parent 的 JODConverter 拉起参数完全一致，老/新格式由 LibreOffice
  按文件内容自动选择加载过滤器，业务侧只需给 PDF 导出过滤器。

并发正确性靠「一次调用一个独立 profile」：LibreOffice 默认 profile 带单实例锁，
多线程共享会互相连到对方进程甚至直接失败。进程级信号量再兜住内存峰值
（单实例约 200–600MB），默认只允许 1 个 soffice 同时存活。
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config.setting import settings
from app.core.document.errors import (
    OfficeConversionError,
    OfficeTimeoutError,
    OfficeUnavailableError,
    PasswordProtectedError,
)
from app.core.logger import logger

# PDF 导出过滤器：只有它需要按家族显式指定，加载侧由 LibreOffice 自己嗅探
_FAMILY_FILTERS: dict[str, str] = {
    "writer": "writer_pdf_Export",
    "calc": "calc_pdf_Export",
    "impress": "impress_pdf_Export",
}

# Excel 单页工作表：忽略打印区域/分页符，按完整行列缩放到一页，保证宽高一致（LO 7.2+）
_SINGLE_PAGE_FILTER_DATA = '{"SinglePageSheets":{"type":"boolean","value":"true"}}'

_COMMON_BINARIES: tuple[str, ...] = (
    "/usr/bin/soffice",
    "/usr/bin/libreoffice",
    "/usr/lib/libreoffice/program/soffice",
    "/usr/local/bin/soffice",
    "/snap/bin/libreoffice",
    "/opt/libreoffice*/program/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
)

_SEMAPHORE_LOCK = threading.Lock()
_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}


@lru_cache(maxsize=1)
def _windows_candidates() -> tuple[str, ...]:
    """Windows 自动发现：注册表记录的真实安装位置（可装在 D: 等非系统盘）。

    ``App Paths\\soffice.exe`` 是安装器写入的标准入口；``UNO\\InstallPath`` 保存
    program 目录，用它拼 ``soffice.com``（控制台包装器，版本探测能拿到输出）。
    """
    if os.name != "nt":
        return ()
    try:
        import winreg
    except ImportError:  # 极少数非 Windows 的 Python 构建
        return ()

    found: list[str] = []

    def _default_value(key: str) -> str | None:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "")
        except OSError:
            return None
        return str(value).strip() or None

    app_path = _default_value(r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.exe")
    if app_path:
        found.append(app_path)
    for key in (
        r"SOFTWARE\LibreOffice\UNO\InstallPath",
        r"SOFTWARE\WOW6432Node\LibreOffice\UNO\InstallPath",
    ):
        install_dir = _default_value(key)
        if install_dir:
            found.append(str(Path(install_dir) / "soffice.com"))
    for env_name in ("PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)"):
        base = os.environ.get(env_name)
        if base:
            found.append(str(Path(base) / "LibreOffice" / "program" / "soffice.com"))
    return tuple(found)


@dataclass(frozen=True)
class OfficeConversion:
    """一次成功转换的结果：PDF 字节 + 引擎信息（台账与启动自检共用）。"""

    pdf: bytes
    binary: str
    version: str | None
    elapsed_ms: int


def _shared_semaphore(limit: int) -> threading.BoundedSemaphore:
    """进程级共享信号量：不同实例按同一上限拿到同一把锁，避免并发越配。"""
    size = max(1, int(limit))
    with _SEMAPHORE_LOCK:
        semaphore = _SEMAPHORES.get(size)
        if semaphore is None:
            semaphore = threading.BoundedSemaphore(size)
            _SEMAPHORES[size] = semaphore
        return semaphore


@lru_cache(maxsize=8)
def _probe_version(binary: str) -> str | None:
    """``soffice --version`` 的首行；探测失败返回 None（不影响转换，只影响台账展示）。

    Windows 的 ``soffice.exe`` 属于 GUI 子系统，stdout 不接控制台，``--version``
    拿不到任何输出；同目录的 ``soffice.com`` 是控制台包装器，能正常打印，优先用它探测。
    """
    candidates = [binary]
    if os.name == "nt" and Path(binary).suffix.lower() == ".exe":
        console = Path(binary).with_suffix(".com")
        if console.is_file():
            candidates.insert(0, str(console))
    for candidate in candidates:
        try:
            result = subprocess.run(
                [candidate, "--version"],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("LibreOffice 版本探测失败（{}）：{}", candidate, exc)
            continue
        text = (result.stdout or result.stderr or b"").decode("utf-8", "replace").strip()
        if text:
            return text.splitlines()[0].strip()
    return None


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """超时杀进程树：soffice 会派生子进程，只杀父进程会留下孤儿占住 profile。"""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        import signal

        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _looks_password(stderr: str, stdout: str) -> bool:
    """LibreOffice 在 ``LC_ALL=C.UTF-8`` 下用英文报密码/加密错误。"""
    text = f"{stderr}\n{stdout}".lower()
    return "password" in text or "encrypted" in text


class LibreOfficeConverter:
    """Office → PDF 转换器（同步阻塞；异步链路请用 ``asyncio.to_thread`` 包一层）。"""

    def __init__(
        self,
        *,
        soffice_bin: str | None = None,
        timeout: float | None = None,
        max_concurrency: int | None = None,
    ) -> None:
        self._configured = (soffice_bin or "").strip()
        self._timeout = float(timeout if timeout is not None else settings.PREPROCESS_TIMEOUT_SECONDS)
        # 显式传并发数时用实例私有锁（测试/独立池）；否则与其它实例共享进程级锁
        self._semaphore = (
            threading.BoundedSemaphore(max(1, max_concurrency))
            if max_concurrency is not None
            else _shared_semaphore(settings.PREPROCESS_MAX_CONCURRENCY)
        )

    def detect(self) -> str | None:
        """可执行文件探测：配置项 → PATH 上的 soffice/libreoffice → 常见安装路径。

        配置了但解析不到（路径写错、文件被移动、少了扩展名）时继续自动探测，
        不能因为一条坏配置就把整条预处理链路判死。
        """
        configured = self._configured or (settings.PREPROCESS_SOFFICE_BIN or "").strip()
        if configured:
            resolved = self._resolve(configured)
            if resolved:
                return resolved
            logger.warning("PREPROCESS_SOFFICE_BIN 不可用（{}），改为自动探测。", configured)
        for name in ("soffice", "libreoffice"):
            found = shutil.which(name)
            if found:
                return found
        for candidate in _COMMON_BINARIES + _windows_candidates():
            resolved = self._resolve(candidate)
            if resolved:
                return resolved
        return None

    @property
    def available(self) -> bool:
        return self.detect() is not None

    def version(self) -> str | None:
        """当前可执行文件的版本串；找不到可执行文件返回 None。"""
        binary = self.detect()
        return _probe_version(binary) if binary else None

    def to_pdf(self, data: bytes, *, source_suffix: str, family: str) -> OfficeConversion:
        """把 ``data`` 转成 PDF；``family`` 取 writer / calc / impress。

        失败语义：找不到 soffice → :class:`OfficeUnavailableError`，超时 →
        :class:`OfficeTimeoutError`，加密 → :class:`PasswordProtectedError`，
        其余（输出为空/非 PDF/进程非零退出）→ :class:`OfficeConversionError`。
        """
        if not data:
            raise OfficeConversionError("文档内容为空，无法转换。")
        if family not in _FAMILY_FILTERS:
            raise OfficeConversionError(f"不支持的转换家族：{family}。")
        suffix = source_suffix if source_suffix.startswith(".") else f".{source_suffix}"

        binary = self.detect()
        if binary is None:
            raise OfficeUnavailableError()

        started = time.monotonic()
        with self._semaphore:
            pdf = self._run(binary, data, suffix=suffix, family=family)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        version = _probe_version(binary)
        logger.info(
            "LibreOffice 转换完成：family={} suffix={} input={}B output={}B elapsed={}ms version={}",
            family,
            suffix,
            len(data),
            len(pdf),
            elapsed_ms,
            version or "unknown",
        )
        return OfficeConversion(pdf=pdf, binary=binary, version=version, elapsed_ms=elapsed_ms)

    @staticmethod
    def build_command(
        binary: str,
        *,
        input_path: Path,
        output_dir: Path,
        profile_dir: Path,
        family: str,
        single_page: bool | None = None,
    ) -> list[str]:
        """拼装 soffice 命令行（参数与 pcm_parent 的 JODConverter 保持一致）。"""
        filter_name = _FAMILY_FILTERS[family]
        target = f"pdf:{filter_name}"
        if family == "calc" and single_page:
            target = f"{target}:{_SINGLE_PAGE_FILTER_DATA}"
        return [
            binary,
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--headless",
            "--invisible",
            "--nodefault",
            "--nolockcheck",
            "--nologo",
            "--norestore",
            "--nofirststartwizard",
            "--convert-to",
            target,
            "--outdir",
            str(output_dir),
            str(input_path),
        ]

    def _run(self, binary: str, data: bytes, *, suffix: str, family: str) -> bytes:
        timeout = self._timeout
        profile_root = self._profile_root()
        with tempfile.TemporaryDirectory(prefix="sbp_lo_", ignore_cleanup_errors=True) as tmp:
            workspace = Path(tmp)
            source = workspace / f"source{suffix}"
            source.write_bytes(data)
            output_dir = workspace / "out"
            output_dir.mkdir()
            profile_dir = self._make_profile_dir(workspace, profile_root)
            try:
                command = self.build_command(
                    binary,
                    input_path=source,
                    output_dir=output_dir,
                    profile_dir=profile_dir,
                    family=family,
                    single_page=settings.PREPROCESS_EXCEL_SINGLE_PAGE,
                )
                process = self._spawn(binary, command, workspace)
                try:
                    stdout, stderr = process.communicate(timeout=timeout)
                except subprocess.TimeoutExpired:
                    _terminate(process)
                    logger.warning(
                        "LibreOffice 转换超时：timeout={}s binary={}", timeout, binary
                    )
                    raise OfficeTimeoutError(
                        "文档转换超时，请拆分文档或稍后重试。"
                    ) from None
            finally:
                if profile_root is not None:
                    shutil.rmtree(profile_dir, ignore_errors=True)

            return self._collect(process, output_dir / f"{source.stem}.pdf", stdout, stderr)

    @staticmethod
    def _spawn(binary: str, command: list[str], workspace: Path) -> subprocess.Popen[bytes]:
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(workspace),
                "LC_ALL": "C.UTF-8",
                "LANG": "C.UTF-8",
                # 无 X11 时用 svp（headless 虚拟插件），避免 soffice 尝试连 DISPLAY
                "SAL_USE_VCLPLUGIN": "svp",
            }
        )
        try:
            return subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            logger.warning("无法启动 LibreOffice：binary={} error={}", binary, exc)
            raise OfficeUnavailableError() from exc

    @staticmethod
    def _collect(
        process: subprocess.Popen[bytes],
        pdf_path: Path,
        stdout: bytes,
        stderr: bytes,
    ) -> bytes:
        out_text = (stdout or b"").decode("utf-8", "replace")
        err_text = (stderr or b"").decode("utf-8", "replace")
        if process.returncode != 0 or not pdf_path.is_file():
            if _looks_password(err_text, out_text):
                raise PasswordProtectedError()
            logger.warning(
                "LibreOffice 转换失败：rc={} stdout={} stderr={}",
                process.returncode,
                out_text[-1000:],
                err_text[-2000:],
            )
            raise OfficeConversionError()
        pdf = pdf_path.read_bytes()
        if not pdf:
            raise OfficeConversionError("转换结果为空文件。")
        if not pdf.startswith(b"%PDF-"):
            raise OfficeConversionError("转换结果不是合法的 PDF。")
        return pdf

    def _profile_root(self) -> Path | None:
        raw = (settings.PREPROCESS_PROFILE_DIR or "").strip()
        if not raw:
            return None
        root = Path(raw).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _make_profile_dir(workspace: Path, root: Path | None) -> Path:
        if root is None:
            profile = workspace / "profile"
            profile.mkdir()
            return profile
        return Path(tempfile.mkdtemp(prefix="sbp_lo_profile_", dir=str(root)))

    @staticmethod
    def _resolve(raw: str) -> str | None:
        """把配置/候选路径解析成真实文件；支持通配（如 ``/opt/libreoffice*/...``）。

        Windows 上 ``shutil.which`` 会按 ``PATHEXT`` 补全 ``.exe/.com``：
        配置写成 ``...\\program\\soffice`` 也能命中，不再因少写扩展名而判为不可用。
        """
        text = raw.strip()
        if not text:
            return None
        if not any(ch in text for ch in "*?["):
            found = shutil.which(text)
            if found:
                return found
        matches = glob.glob(text) if any(ch in text for ch in "*?[") else [text]
        for match in matches:
            path = Path(match)
            if path.is_file():
                return str(path)
        return None
