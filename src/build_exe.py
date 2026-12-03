"""Build DCSD.exe (one file, no console) with PyInstaller.

Usage (project root):  .venv\Scripts\python.exe src\build_exe.py
Output: DCSD.exe in the project root, so it uses the existing config/, data/ and model folders.
"""
import argparse
import os
import re
import runpy
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from importlib import metadata
from pathlib import Path

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
PUBLIC_MODULES = ("__init__", "backup", "desktop", "diagnostics", "gallery_data", "icon", "image_transport", "policy", "site")


def build(staging, work, destination, gpu):
    # Only these sources may be analyzed, even in a populated development checkout.
    package = staging / "dcsd"
    package.mkdir()
    for name in PUBLIC_MODULES:
        shutil.copyfile(SRC / "dcsd" / (name + ".py"), package / (name + ".py"))
    entry = staging / "desktop.py"
    shutil.copyfile(SRC / "desktop.py", entry)
    icon = staging / "dcsd.ico"
    draw_icon = runpy.run_path(str(package / "icon.py"))["icon_image"]
    draw_icon(256).save(icon, sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)])
    separator = os.pathsep
    data = [(SRC / filename, "licenses") for filename in
            ("THIRD_PARTY.md", "requirements.txt", "requirements-gpu.txt", "requirements-desktop.txt")]
    name = "DCSD-GPU" if gpu else "DCSD"
    layout = ["--onedir", "--contents-directory", "DCSD-GPU-runtime"] if gpu else ["--onefile"]
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", *layout, "--windowed",
        "--name", name, "--icon", str(icon), "--paths", str(staging),
        "--distpath", str(destination), "--workpath", str(work), "--specpath", str(work),
        "--exclude-module", "tkinter",
    ]
    # External components are loaded at run time, outside PyInstaller's import graph.
    hidden = ["dcsd." + mod for mod in PUBLIC_MODULES if mod != "__init__"]
    hidden.extend(("hmac", "http.server", "importlib.metadata", "mimetypes", "platform", "secrets", "sqlite3", "uuid",
                   "numpy", "onnxruntime", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont", "tokenizers",
                   "pystray._win32", "webview"))
    for module in hidden:
        command += ["--hidden-import", module]
    runtime = "onnxruntime-gpu" if gpu else "onnxruntime"
    for distribution in ("Pillow", "numpy", "tokenizers", runtime, "pywebview", "pystray", "pyinstaller"):
        command += ["--recursive-copy-metadata", distribution]
    third_party = Path(sysconfig.get_path("purelib"))
    for filename in ("LICENSE", "ThirdPartyNotices.txt"):
        data.append((third_party / "onnxruntime" / filename, "licenses/onnxruntime"))
    if os.name == "nt":
        data.append((Path(sys.base_prefix) / "LICENSE.txt", "licenses/python"))

    if gpu:
        import onnxruntime as ort
        if "CUDAExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("GPU 가상환경에서 빌드하세요.")
        libraries = sorted((third_party / "nvidia").rglob("*.dll"))
        if not any(dll.name.startswith("cudnn64") for dll in libraries):
            raise RuntimeError("GPU 배포에 필요한 NVIDIA 런타임 DLL이 없습니다.")
        data.extend((dll, ".") for dll in libraries)
        for distribution in metadata.distributions(path=[str(third_party)]):
            if distribution.metadata["Name"].lower().startswith("nvidia-"):
                command += ["--copy-metadata", distribution.metadata["Name"]]
        command += ["--exclude-module", "matplotlib"]
    for source, target in data:
        command += ["--add-data", f"{source}{separator}{target}"]
    if os.name == "nt":
        version_source = (package / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r'''^__version__\s*=\s*["'](\d+\.\d+\.\d+)["']\s*$''', version_source, re.MULTILINE)
        if not match:
            raise ValueError("DCSD 버전 번호를 확인할 수 없습니다.")
        version_string = match.group(1)
        version = tuple(map(int, version_string.split("."))) + (0,)
        resource = work / "version.txt"
        resource.write_text(f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={version}, prodvers={version}, mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('FileDescription', 'DCSD'), StringStruct('FileVersion', '{version_string}'),
        StringStruct('ProductName', 'DCSD'), StringStruct('ProductVersion', '{version_string}')
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])
""", encoding="utf-8")
        command += ["--version-file", str(resource)]
    subprocess.run([*command, str(entry)], cwd=staging, check=True)
    print("빌드 완료:", destination / name / (name + ".exe") if gpu else destination / "DCSD.exe")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--output-dir", type=Path, help="실행 파일을 저장할 폴더")
    args = parser.parse_args()
    destination = args.output_dir or (ROOT / "build/gpu" if args.gpu else ROOT)
    work = ROOT / "build" / ("pyinstaller-gpu" if args.gpu else "pyinstaller")
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="public-source-", dir=work) as staging:
        build(Path(staging), work, destination.resolve(), args.gpu)


if __name__ == "__main__":
    main()
