"""The pairing token in ``<data>/secret`` (mode 0600) and the cookie derived from it.

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/secret.py``, commit b0ceac0).
"""

import fcntl
import hmac
import os
import re
import secrets
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile


class SecretError(ValueError):
    pass


@contextmanager
def _creation_lock(data_dir: Path):
    # Serialize first creation and rotation.
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _prepared_token(data_dir: Path, token: str):
    with NamedTemporaryFile(mode="w", encoding="ascii", dir=data_dir, prefix=".secret-", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            os.fchmod(temp.fileno(), 0o600)
            temp.write(token + "\n")
            temp.flush()
            os.fsync(temp.fileno())
            yield temp_path
        finally:
            temp_path.unlink(missing_ok=True)


def _validate(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise SecretError(f"secret must be a regular file: move {path} aside and run m17bench token")
    if info.st_uid != os.getuid():
        raise SecretError(f"secret has the wrong owner: run sudo chown {os.getuid()} -- '{path}'")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise SecretError(f"secret must have mode 0600: run chmod 600 '{path}'")


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, info.st_mtime_ns


class TokenSource:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "secret"
        self._cached: tuple[tuple[int, int, int], str] | None = None

    def current(self) -> str:
        try:
            info = os.stat(self.path, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            _validate(self.path, info)
            cached = self._cached
            if cached is not None and cached[0] == _identity(info):
                return cached[1]

        with _creation_lock(self.data_dir):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                fd = os.open(self.path, flags)
            except FileNotFoundError:
                with _prepared_token(self.data_dir, secrets.token_hex(16)) as temp_path:
                    try:
                        os.link(temp_path, self.path)
                    except FileExistsError:
                        pass
                fd = os.open(self.path, flags)

            # Recheck the open descriptor before reading even if the path changed after lstat.
            with os.fdopen(fd, "rb") as secret:
                info = os.fstat(secret.fileno())
                _validate(self.path, info)
                token = secret.read(34)
                if not token:
                    raise SecretError(f"secret is empty: delete {self.path} and run `m17bench token`")
                if re.fullmatch(rb"[0-9a-f]{32}\n", token) is None:
                    raise SecretError(f"secret has invalid contents: move {self.path} aside and run m17bench token")
                result = token[:-1].decode("ascii")
                self._cached = (_identity(info), result)
                return result


def rotate_token(data_dir: Path) -> str:
    token = secrets.token_hex(16)
    with _creation_lock(data_dir):
        path = data_dir / "secret"
        try:
            _validate(path, path.lstat())
        except FileNotFoundError:
            pass
        with _prepared_token(data_dir, token) as temp_path:
            os.replace(temp_path, path)
    return token


def cookie_for(token: str) -> str:
    return hmac.new(token.encode(), b"cookie-v1", sha256).hexdigest()
