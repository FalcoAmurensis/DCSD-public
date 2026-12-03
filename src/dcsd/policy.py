"""Load the separately supplied, versioned DCSD runtime next to the application."""
import ctypes
import hashlib
import importlib
import json
import sys
from functools import lru_cache
from pathlib import Path


def application_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


class PolicyError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def runtime_directory():
    folder = application_root() / "private_policy"
    manifest = folder / "manifest.json"
    try:
        with manifest.open(encoding="utf-8") as stream:
            package = json.load(stream)
        if not isinstance(package, dict) or type(package.get("format_version")) is not int or package["format_version"] != 1:
            raise ValueError
        files = package.get("files")
        if not isinstance(files, dict) or "runtime/provider.py" not in files:
            raise ValueError
        for relative, checksum in files.items():
            path = (folder / relative).resolve()
            if not path.is_relative_to(folder.resolve()) or not isinstance(checksum, str):
                raise ValueError
            if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
                raise ValueError
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        raise PolicyError(
            f"DCSD 운영 파일이 없거나 버전 또는 내용이 맞지 않습니다.\n"
            f"배포자에게 받은 private_policy 폴더 전체를 다음 위치에 설치하세요.\n{folder}"
        ) from None
    return folder / "runtime"


def start(*, desktop=False):
    """The installed provider supplies start_browser() and start_desktop()."""
    try:
        runtime_directory()
        provider = importlib.import_module(".provider", "dcsd")
        entry = provider.start_desktop if desktop else provider.start_browser
        if not callable(entry):
            raise AttributeError
    except (PolicyError, ImportError, AttributeError, SyntaxError) as exc:
        message = str(exc) if isinstance(exc, PolicyError) else (
            f"DCSD 운영 파일을 불러올 수 없습니다. 설치 위치를 확인하세요.\n"
            f"{application_root() / 'private_policy'}"
        )
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        if desktop and sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, message, "DCSD", 0x10 | 0x10000)
        return 1
    return entry()
