import hashlib
import json
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from .storage import KST
from .config import local_directory


def create_backup(store, paths, destination):
    destination = local_directory(Path(destination).absolute())
    if destination == paths.data.resolve() or paths.data.resolve() in destination.parents:
        raise ValueError("백업 폴더는 앱 데이터 폴더 밖이어야 합니다.")
    destination.mkdir(parents=True, exist_ok=True)
    name = "dcsd-" + datetime.now(KST).strftime("%Y%m%d-%H%M%S-%f") + ".zip"
    final = destination / name
    temporary = final.with_suffix(".partial")
    with tempfile.TemporaryDirectory(dir=paths.data) as folder:
        snapshot = Path(folder) / "dcsd.sqlite3"
        store.snapshot(snapshot)
        files = [(snapshot, "db/dcsd.sqlite3")]
        files += [(path, path.relative_to(paths.data).as_posix()) for path in sorted(paths.media.rglob("*")) if path.is_file() and not path.is_symlink() and not path.name.endswith(".tmp")]
        total = sum(path.stat().st_size for path, _ in files)
        if shutil.disk_usage(destination).free < total + 64 * 1024 * 1024:
            raise OSError("백업 저장 공간이 부족합니다. 기존 백업은 삭제하지 않습니다.")
        entries = {}
        try:
            with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
                for path, relative in files:
                    digest = hashlib.sha256()
                    with path.open("rb") as source, archive.open(relative, "w", force_zip64=True) as target:
                        while block := source.read(1024 * 1024):
                            digest.update(block)
                            target.write(block)
                    entries[relative] = digest.hexdigest()
                archive.writestr("backup-manifest.json", json.dumps({"version": 1, "sha256": entries}, indent=2))
            with zipfile.ZipFile(temporary) as check:
                if check.testzip() is not None:
                    raise OSError("백업 무결성 검사 실패")
            temporary.replace(final)
        except Exception:
            # A failed, incomplete artifact can be retried; historical completed backups are never removed.
            if temporary.exists():
                temporary.unlink()
            raise
    return str(final)


def restore_backup(archive_path, destination):
    """Offline restore only, to an empty folder. Never overwrites a running or existing database."""
    destination = local_directory(Path(destination).absolute())
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("복원 대상은 비어 있는 새 폴더여야 합니다.")
    with zipfile.ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read("backup-manifest.json"))
        entries = manifest["sha256"]
        if manifest.get("version") != 1 or "db/dcsd.sqlite3" not in entries:
            raise ValueError("지원하지 않는 백업입니다.")
        names = [item.filename for item in archive.infolist()]
        if len(names) != len(set(names)) or set(names) != set(entries) | {"backup-manifest.json"}:
            raise ValueError("백업 파일 목록이 다릅니다.")
        for name in entries:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or (name != "db/dcsd.sqlite3" and not name.startswith("media/")):
                raise ValueError("안전하지 않은 백업 경로입니다.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        total = sum(item.file_size for item in archive.infolist())
        if shutil.disk_usage(destination.parent).free < total + 64 * 1024 * 1024:
            raise OSError("복원 공간이 부족합니다.")
        # Verify all hashes before placing any file in the destination.
        for name, expected in entries.items():
            digest = hashlib.sha256()
            with archive.open(name) as source:
                while block := source.read(1024 * 1024):
                    digest.update(block)
            if digest.hexdigest() != expected:
                raise ValueError("백업 해시 불일치")
        destination.mkdir(parents=True, exist_ok=True)
        for name in entries:
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output)
