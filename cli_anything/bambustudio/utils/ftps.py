"""Upload to a Bambu printer: implicit FTPS (port 990), user ``bblp``, access code as password.

The access code is read from where the user keeps it, handed to the server and nothing
else: it is never printed, logged, stored, or put in an error message or a process argument.
"""

from __future__ import annotations

import contextlib
import ftplib  # nosec B402 - used only as FTPS (implicit TLS, protected data channel)
import os
import shlex
import socket
import ssl
import stat
import subprocess  # nosec B404 - only runs argv lists, never a shell
from typing import Any

PORT = 990
USER = "bblp"
ENV_CODE = "BAMBU_ACCESS_CODE"


class PrinterFTPError(RuntimeError):
    pass


class AccessCode:
    """Holds the code; its ``repr``/``str`` never show it."""

    def __init__(self, value: str, source: str):
        self._value = value
        self.source = source

    def reveal(self) -> str:
        return self._value

    def scrub(self, text: str) -> str:
        return text.replace(self._value, "[access code]")

    def __repr__(self) -> str:
        return f"<access code from {self.source}>"

    __str__ = __repr__


def _clean(raw: str, source: str) -> AccessCode:
    lines = raw.strip().splitlines()
    if len(lines) != 1 or not lines[0].strip():
        raise PrinterFTPError(f"{source} must give exactly one line holding the access code")
    return AccessCode(lines[0].strip(), source)


def _from_file(path: str, source: str) -> AccessCode:
    full = os.path.expanduser(path)
    try:
        mode = os.stat(full).st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise PrinterFTPError(f"{path} can be read by other users; run: chmod 600 {path}")
        with open(full, encoding="utf-8") as fh:
            return _clean(fh.read(), source)
    except OSError as exc:
        raise PrinterFTPError(f"cannot read the access code file {path}: {exc.strerror}") from None


def _from_command(command: str, source: str) -> AccessCode:
    try:
        out = subprocess.run(  # nosec B603 - the user's own configured command, no shell  # noqa: S603
            shlex.split(os.path.expanduser(command)),
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # The exception text can hold the command's output, so only its type is shown.
        raise PrinterFTPError(f"{source} could not run ({type(exc).__name__})") from None
    if out.returncode != 0:
        raise PrinterFTPError(f"{source} failed with exit code {out.returncode}")
    return _clean(out.stdout, source)


def find_access_code(cfg: dict[str, Any], file_flag: str | None = None) -> AccessCode | None:
    """--access-code-file > $BAMBU_ACCESS_CODE > configured file > configured command."""
    if file_flag:
        return _from_file(file_flag, "--access-code-file")
    env = os.environ.get(ENV_CODE, "")
    if env.strip():
        return _clean(env, f"${ENV_CODE}")
    if cfg.get("printer_access_code_file"):
        return _from_file(cfg["printer_access_code_file"], "config printer_access_code_file")
    if cfg.get("printer_access_code_command"):
        return _from_command(
            cfg["printer_access_code_command"], "config printer_access_code_command"
        )
    return None


NO_CODE_HELP = (
    "no printer access code. Give one of: --access-code-file PATH, "
    f"${ENV_CODE}, `config set printer_access_code_file PATH`, or "
    "`config set printer_access_code_command 'COMMAND'` (a command that prints it)"
)


class _ImplicitFTPS(ftplib.FTP_TLS):
    """FTP_TLS that starts TLS on connect and reuses the session for data connections."""

    def connect(self, host="", port=0, timeout=-999, source_address=None):  # noqa: ARG002
        self.host, self.port = host, port
        if timeout != -999:
            self.timeout = timeout
        raw = socket.create_connection((host, port), self.timeout)
        self.af = raw.family
        try:
            self.sock = self.context.wrap_socket(raw)
        except BaseException:
            raw.close()
            raise
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        # the plain-FTP parent only opens the socket; TLS is added on the next line
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)  # noqa: S321  # nosec B321
        try:
            conn = self.context.wrap_socket(conn, session=self.sock.session)
        except BaseException:
            conn.close()
            raise
        return conn, size

    def send_file(self, name: str, fh, blocksize: int = 256 * 1024) -> str:
        self.voidcmd("TYPE I")
        with self.transfercmd(f"STOR {name}") as conn:
            while chunk := fh.read(blocksize):
                conn.sendall(chunk)
            # Printers do not all answer the TLS close, so do not wait long for it.
            conn.settimeout(3)
            with contextlib.suppress(OSError, ValueError):
                conn.unwrap()
        return self.voidresp()


def tls_context(ca_file: str | None, verify: bool) -> ssl.SSLContext:
    """TLS for a printer. Its certificate names a serial number, not a host, so the chain is
    checked here and the name in :func:`_connect`."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    if not verify:
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if not ca_file or not os.path.isfile(ca_file):
        raise PrinterFTPError(
            "no CA file to check the printer's certificate with; set `config set printer_ca_file "
            "PATH` (Bambu Studio ships resources/cert/printer.cer) or pass --no-verify-tls"
        )
    ctx.load_verify_locations(ca_file)
    return ctx


@contextlib.contextmanager
def _connect(host, code: AccessCode, ctx, serial, port, timeout):
    ftp = _ImplicitFTPS(context=ctx, timeout=timeout)
    try:
        ftp.connect(host, port, timeout)
        if ctx.verify_mode == ssl.CERT_REQUIRED and serial:
            subject = dict(x[0] for x in (ftp.sock.getpeercert() or {}).get("subject", ()))
            if subject.get("commonName", "").upper() != serial.upper():
                raise PrinterFTPError(
                    "the server's certificate is for a different printer; nothing was sent"
                )
        ftp.login(USER, code.reveal())
        ftp.prot_p()
        yield ftp
        with contextlib.suppress(OSError, EOFError, ftplib.Error):
            ftp.quit()
    except ssl.SSLCertVerificationError as exc:
        raise PrinterFTPError(
            f"the printer's certificate could not be verified ({exc.verify_message}); nothing was "
            "sent. Set printer_ca_file, or pass --no-verify-tls if you trust this network"
        ) from None
    except ftplib.error_perm as exc:
        text = code.scrub(str(exc))
        if text.startswith("530"):
            text = "login refused: wrong access code, or LAN access is off on the printer"
        raise PrinterFTPError(text) from None
    except (OSError, EOFError, ftplib.Error) as exc:
        raise PrinterFTPError(
            f"FTPS to the printer failed: {type(exc).__name__}: {code.scrub(str(exc))}"
        ) from None
    finally:
        ftp.close()


def _size(ftp, name: str) -> int | None:
    try:
        ftp.voidcmd("TYPE I")
        return ftp.size(name)
    except ftplib.error_perm:
        return None


def upload(
    local: str, remote: str, host: str, code: AccessCode, ctx: ssl.SSLContext,
    serial: str | None = None, port: int = PORT, timeout: float = 60,
) -> dict[str, Any]:  # fmt: skip
    """Send ``local`` to ``remote`` and check the size the printer then reports."""
    want = os.path.getsize(local)
    with _connect(host, code, ctx, serial, port, timeout) as ftp:
        before = _size(ftp, remote)
        with open(local, "rb") as fh:
            ftp.send_file(remote, fh)
        got = _size(ftp, remote)
    if got is not None and got != want:
        raise PrinterFTPError(
            f"upload is incomplete: the printer holds {got} of {want} bytes of {remote}"
        )
    return {
        "remote": remote,
        "bytes": want,
        "size_verified": got == want,
        "replaced": before is not None,
        "tls_verified": ctx.verify_mode == ssl.CERT_REQUIRED,
    }


def remote_size(
    remote: str, host: str, code: AccessCode, ctx: ssl.SSLContext,
    serial: str | None = None, port: int = PORT, timeout: float = 30,
) -> int | None:  # fmt: skip
    with _connect(host, code, ctx, serial, port, timeout) as ftp:
        return _size(ftp, remote)
