"""Windows desktop shell for DCSD.exe.

Runs the existing local HTTP UI inside an embedded WebView2 window and adds:
- a tray icon, so closing the window can keep monitoring in the background;
- a configurable close action (ask / background / exit) stored in config/settings.json;
- Windows notifications for issues: unexpected monitor stop, stalled polling,
  processing errors, and backup / model-install failures.
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .config import Paths, ROOT, PREFERENCES_LOCK, local_directory, read_json, write_json
from .diagnostics import RuntimeLog, capture_process
from .engine import Engine
from .icon import icon_image
from .server import InstanceLock, build_server, remove_instance, write_instance

TITLE = "DCSD"
CLOSE_ACTIONS = ("ask", "background", "exit")
NOTIFY_KEYS = ("enabled", "stopped", "stalled", "errors", "maintenance")
DEFAULTS = {"close_action": "ask", "notify": {key: True for key in NOTIFY_KEYS}}
STALL_SECONDS = 180
# Minimum seconds between two toasts of one category; repeats in between are counted and merged.
COALESCE_SECONDS = {"stopped": 0, "stalled": 0, "errors": 60, "maintenance": 30}
CATEGORY_TITLES = {"stopped": "감시 중단", "stalled": "감시 응답 없음", "errors": "처리 오류", "maintenance": "백업·모델 문제"}

MB_YESNO, MB_YESNOCANCEL = 0x4, 0x3
MB_ICONERROR, MB_ICONQUESTION, MB_ICONWARNING, MB_ICONINFORMATION = 0x10, 0x20, 0x30, 0x40
MB_TOPMOST, MB_SETFOREGROUND = 0x40000, 0x10000
IDYES, IDNO = 6, 7


def message_box(text, style=MB_ICONINFORMATION, owner=None):
    try:
        return ctypes.windll.user32.MessageBoxW(owner, text, TITLE, style | MB_TOPMOST | MB_SETFOREGROUND)
    except (AttributeError, OSError):
        return 0


def normalize(value, strict=False):
    """Validate desktop settings; strict=True rejects bad input instead of falling back."""
    result = {"close_action": DEFAULTS["close_action"], "notify": dict(DEFAULTS["notify"])}

    def reject(message):
        if strict:
            raise ValueError(message)

    if not isinstance(value, dict):
        reject("데스크톱 설정 형식이 올바르지 않습니다.")
        return result
    if strict and set(value) - {"close_action", "notify"}:
        raise ValueError("알 수 없는 데스크톱 설정입니다.")
    if value.get("close_action", result["close_action"]) in CLOSE_ACTIONS:
        result["close_action"] = value.get("close_action", result["close_action"])
    else:
        reject("창 닫기 동작이 올바르지 않습니다.")
    notify = value.get("notify", {})
    if not isinstance(notify, dict) or (strict and set(notify) - set(NOTIFY_KEYS)):
        reject("알림 설정이 올바르지 않습니다.")
        notify = {}
    for key in NOTIFY_KEYS:
        if key in notify:
            if isinstance(notify[key], bool):
                result["notify"][key] = notify[key]
            else:
                reject("알림 설정 값은 true/false여야 합니다.")
    return result


class DesktopSettings:
    def __init__(self, root):
        self.path = root / "config/settings.json"

    def load(self):
        try:
            with PREFERENCES_LOCK:
                return normalize(read_json(self.path).get("desktop", {}))
        except (OSError, ValueError):
            return normalize({})

    def save(self, changes):
        merged = self.load()
        if isinstance(changes, dict) and isinstance(changes.get("notify"), dict):
            changes = {**changes, "notify": {**merged["notify"], **changes["notify"]}}
        value = normalize({**merged, **changes} if isinstance(changes, dict) else changes, strict=True)
        with PREFERENCES_LOCK:
            settings = read_json(self.path)
            settings["desktop"] = value
            write_json(self.path, settings)
        return value


class IssueNotifier:
    """Collects engine issue events, coalesces bursts per category and shows tray toasts."""

    def __init__(self, shell):
        self.shell = shell
        self.lock = threading.Lock()
        self.pending = {}
        self.sent_at = {}

    def add(self, category, title, message):
        notify = self.shell.settings["notify"]
        if not (notify["enabled"] and notify.get(category)):
            return
        with self.lock:
            entry = self.pending.setdefault(category, {"count": 0, "title": title})
            if entry["title"] != title:  # mixed issues in one burst: use the category's name
                title = CATEGORY_TITLES[category]
            entry.update(title=title, message=message, count=entry["count"] + 1)

    def flush(self):
        now = time.monotonic()
        ready = []
        with self.lock:
            for category, entry in list(self.pending.items()):
                if now - self.sent_at.get(category, -1e9) >= COALESCE_SECONDS.get(category, 60):
                    ready.append(entry)
                    del self.pending[category]
                    self.sent_at[category] = now
        for entry in ready:
            title = entry["title"] + (f" ({entry['count']}건)" if entry["count"] > 1 else "")
            self.shell.toast(title, entry["message"], alert=True)


class DesktopShell:
    def __init__(self, engine, root):
        self.engine = engine
        self.store = DesktopSettings(root)
        self.settings = self.store.load()
        self.notifier = IssueNotifier(self)
        self.window = None
        self.icon = None
        self.server = None
        self.url = ""
        self.webview_ok = False
        self.quitting = threading.Event()
        self.closed = threading.Event()
        self.background_hint_shown = False
        self.hidden = False
        self.status = ""
        engine.subscribe(self.on_engine_event)

    # ── HTTP API used by /api/desktop ──────────────────────────
    def state(self):
        return {"available": True, "settings": self.settings, "tray": self.icon is not None, "url": self.url}

    def configure(self, payload):
        self.settings = self.store.save(payload)
        return {"message": "데스크톱 설정을 저장했습니다.", "settings": self.settings}

    def test(self):
        if self.icon is None:
            raise ValueError("트레이 아이콘을 사용할 수 없어 Windows 알림을 표시할 수 없습니다.")
        self.toast("DCSD 테스트 알림", "데스크톱 알림이 정상적으로 표시됩니다.")
        return {"message": "테스트 알림을 보냈습니다. 화면 오른쪽 아래를 확인하세요."}

    # ── issue events ──────────────────────────────────────────
    def on_engine_event(self, kind, message):
        if kind == "monitor_stopped":
            self.notifier.add("stopped", "감시 중단", message + " · 앱에서 원인을 확인하고 다시 시작하세요.")
        elif kind == "model_error":
            self.notifier.add("maintenance", "모델 설치 실패", message)
        elif message.startswith("백업 실패"):
            self.notifier.add("maintenance", "백업 실패", message)
        elif kind in ("error", "warning"):
            self.notifier.add("errors", "처리 오류", message)

    def toast(self, title, message, alert=False):
        if self.icon is None:
            return
        try:
            # Windows limits balloon title/body to 63/255 characters.
            self.icon.notify(message[:200], title[:60])
            if alert and (self.hidden or not self.webview_ok):
                self.icon.icon = icon_image(64, alert=True)
        except Exception as error:
            self.engine.diagnostics.record("desktop_notify_failed", error)

    def _status_text(self):
        engine = self.engine
        if engine.shutdown_event.is_set():
            return "종료 중…"
        if engine.running:
            state = "중지 중" if engine.stop_event.is_set() else ("Dry Run 실행 중" if engine.mode == "dry_run" else "모니터링 실행 중")
        else:
            state = "중지됨"
        gallery = engine.gallery.id if engine.gallery else "갤러리 미선택"
        return f"{state} · {gallery}"

    def watch(self):
        """Background checks: coalesced toasts, stalled polling, tray status text."""
        running_since = None
        stall_alerted = False
        tick = 0
        while not self.closed.wait(1):
            tick += 1
            try:
                self.notifier.flush()
                if tick % 5:
                    continue
                engine = self.engine
                active = engine.running and not engine.stop_event.is_set()
                if active:
                    running_since = running_since or time.time()
                    reference = running_since
                    if engine.last_attempt:
                        try:
                            reference = max(reference, datetime.fromisoformat(engine.last_attempt).timestamp())
                        except ValueError:
                            pass
                    idle = time.time() - reference
                    if idle > STALL_SECONDS and not stall_alerted:
                        stall_alerted = True
                        self.notifier.add("stalled", "감시 응답 없음",
                                          f"{int(idle // 60)}분 넘게 게시글 목록을 새로고침하지 못했습니다. 네트워크와 사이트 상태를 확인하세요.")
                    elif idle <= STALL_SECONDS:
                        stall_alerted = False
                else:
                    running_since, stall_alerted = None, False
                status = self._status_text()
                if status != self.status and self.icon is not None:
                    self.status = status
                    self.icon.title = ("DCSD · " + status)[:120]
                    self.icon.update_menu()
            except Exception as error:
                self.engine.diagnostics.record("desktop_watch_failed", error)

    # ── tray ──────────────────────────────────────────────────
    def start_tray(self):
        try:
            import pystray
            item = pystray.MenuItem
            menu = pystray.Menu(
                item("DCSD 열기", lambda: self.show_window(), default=True),
                item("브라우저에서 열기", lambda: webbrowser.open(self.url)),
                pystray.Menu.SEPARATOR,
                item(lambda _: self._status_text(), None, enabled=False),
                pystray.Menu.SEPARATOR,
                item("종료", lambda: self.tray_quit()),
            )
            self.icon = pystray.Icon("DCSD", icon_image(64), "DCSD", menu)
            threading.Thread(target=self.icon.run, name="dcsd-tray", daemon=True).start()
        except Exception as error:
            self.icon = None
            self.engine.diagnostics.record("tray_unavailable", error)

    def tray_quit(self):
        if self.engine.running and message_box("모니터링이 실행 중입니다. 종료하면 감시가 중지됩니다.\n종료할까요?",
                                               MB_YESNO | MB_ICONWARNING) != IDYES:
            return
        self.quit()

    # ── window ────────────────────────────────────────────────
    def _owner(self):
        try:
            return int(self.window.native.Handle.ToInt64())
        except Exception:
            return None

    def show_window(self):
        if self.icon is not None:
            self.icon.icon = icon_image(64)
        if not self.webview_ok or self.window is None:
            webbrowser.open(self.url)
            return
        self.hidden = False
        self.window.show()
        self.window.restore()
        self.window.on_top = True
        self.window.on_top = False

    def hide_window(self):
        self.hidden = True
        self.window.hide()
        if not self.background_hint_shown:
            self.background_hint_shown = True
            self.toast("DCSD가 백그라운드에서 실행 중입니다",
                       "감시는 계속됩니다. 작업 표시줄의 DCSD 아이콘(안 보이면 숨겨진 아이콘 ^)을 눌러 창을 다시 열 수 있습니다.")

    def on_closing(self):
        # Runs synchronously on the GUI thread; returning False cancels the close.
        if self.quitting.is_set():
            return True
        action = self.settings["close_action"]
        confirmed = False
        if action == "ask":
            running = "\n\n현재 모니터링이 실행 중입니다." if self.engine.running else ""
            answer = message_box(
                "창을 닫은 뒤에도 DCSD를 백그라운드에서 계속 실행할까요?" + running +
                "\n\n예: 트레이에서 계속 실행 (감시 유지)\n아니요: 앱 종료\n취소: 돌아가기"
                "\n\n설정 > 앱에서 기본 동작을 지정할 수 있습니다.",
                MB_YESNOCANCEL | MB_ICONQUESTION, self._owner())
            if answer not in (IDYES, IDNO):
                return False
            action, confirmed = ("background", False) if answer == IDYES else ("exit", True)
        if action == "background":
            if self.icon is not None:
                threading.Thread(target=self.hide_window, daemon=True).start()
            else:
                threading.Thread(target=self.window.minimize, daemon=True).start()
            return False
        if not confirmed and self.engine.running and message_box(
                "모니터링이 실행 중입니다. 종료하면 감시가 중지됩니다.\n종료할까요?",
                MB_YESNO | MB_ICONWARNING, self._owner()) != IDYES:
            return False
        self.quit()
        return False

    # ── lifecycle ─────────────────────────────────────────────
    def quit(self):
        """Same path as the web UI's 앱 종료: stop work, then stop the HTTP server."""
        if self.quitting.is_set():
            return
        self.quitting.set()
        with self.engine.lock:
            self.engine.shutdown_event.set()
            self.engine._signal_stop()
        threading.Thread(target=self.server.shutdown, name="dcsd-shutdown", daemon=True).start()

    def _serve(self):
        try:
            self.server.serve_forever(poll_interval=0.5)
        except Exception as error:
            self.engine.diagnostics.record("http_server_failed", error)
            message_box("DCSD 화면 서버가 예기치 않게 중지되었습니다.\n로그: data/app/logs", MB_ICONERROR)
        finally:
            # Reached for tray/window exit, the web UI's 앱 종료·재시작, or a server failure.
            self.quitting.set()
            self.closed.set()
            if self.window is not None and self.webview_ok:
                try:
                    self.window.destroy()
                except Exception:
                    pass

    def run(self, server):
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=self._serve, name="dcsd-http", daemon=True).start()
        self.start_tray()
        threading.Thread(target=self.watch, name="dcsd-desktop-watch", daemon=True).start()
        try:
            import webview
            self.window = webview.create_window(TITLE, self.url, width=1380, height=900, min_size=(980, 640),
                                                background_color="#0b1017", text_select=True)
            self.window.events.closing += self.on_closing
            self.hidden = False
            self.webview_ok = True
            webview.start(gui="edgechromium", private_mode=True)
        except Exception as error:
            # No WebView2 runtime: keep running from the tray and use the default browser.
            self.webview_ok = False
            self.engine.diagnostics.record("webview_unavailable", error)
            webbrowser.open(self.url)
            self.toast("DCSD", "내장 화면을 열 수 없어 기본 브라우저로 열었습니다. 트레이 아이콘에서 종료할 수 있습니다.")
        if not self.webview_ok:
            self.closed.wait()  # browser fallback: run until tray 종료 or the web UI's 앱 종료
        elif not self.quitting.is_set():
            self.quit()  # window went away without quit() (e.g. WebView2 process ended)
        self.closed.wait(30)
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass


def _acquire_lock(folder, wait):
    deadline = time.monotonic() + (45 if wait else 0)
    while True:
        try:
            return InstanceLock(folder)
        except RuntimeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def _probe(url):
    """Return (token, is_desktop) when a DCSD UI answers at url, else None."""
    url = _local_base_url(url)
    if url is None:
        return None
    try:
        # _local_base_url restricts this to the exact HTTP IPv4 loopback origin.
        html = urlopen(url + "/", timeout=3).read(500_000).decode("utf-8", "replace")  # nosec B310
    except Exception:
        return None
    marker = 'name="dcsd-token" content="'
    if marker not in html:
        return None
    token = html.split(marker, 1)[1].split('"', 1)[0]
    try:
        info = json.load(urlopen(Request(url + "/api/desktop", headers={"X-DCSD-Token": token}),  # nosec B310
                                 timeout=3))
        return token, info.get("available") is True
    except Exception:
        return token, False  # browser mode, including builds that predate /api/desktop


def _post(url, path, token):
    url = _local_base_url(url)
    if url is None or path not in {"/api/desktop/show", "/api/app/stop"}:
        raise ValueError("허용되지 않은 로컬 앱 요청입니다.")
    request = Request(url + path, data=b"{}", headers={"X-DCSD-Token": token, "Content-Type": "application/json"})
    # The origin and path are both restricted above before urllib receives the request.
    return json.load(urlopen(request, timeout=10))  # nosec B310


def _local_base_url(value):
    """Accept only the exact loopback origin format written by write_instance()."""
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or
            parsed.username is not None or parsed.password is not None or
            port is None or not 1 <= port <= 65535 or
            parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return None
    return f"http://127.0.0.1:{port}"


def _existing_instance(data_dir, port):
    candidates = []
    try:
        candidates.append(json.loads((data_dir / ".instance.json").read_text(encoding="utf-8"))["url"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    candidates.append(f"http://127.0.0.1:{port}")  # instances started before .instance.json existed
    for candidate in dict.fromkeys(candidates):
        url = _local_base_url(candidate)
        if url is not None:
            found = _probe(url)
            if found:
                return (url, *found)
    return None


def _handle_running_instance(data_dir, port):
    """The data folder is locked by another DCSD. Returns a lock if it was handed over, else None."""
    found = _existing_instance(data_dir, port)
    if found is None:
        message_box("같은 데이터 폴더를 사용하는 DCSD가 이미 실행 중이지만 화면에 연결할 수 없습니다.\n\n"
                    "· 작업 표시줄 오른쪽의 숨겨진 아이콘(^)에서 DCSD 아이콘을 확인하세요.\n"
                    "· 없다면 작업 관리자에서 DCSD.exe 또는 python 프로세스를 종료한 뒤 다시 실행하세요.", MB_ICONWARNING)
        return None
    url, token, is_desktop = found
    if is_desktop:
        try:
            _post(url, "/api/desktop/show", token)
        except Exception:
            webbrowser.open(url)
        return None
    answer = message_box("브라우저 모드로 실행 중인 DCSD가 있어 데스크톱 앱을 시작할 수 없습니다.\n" + url +
                         "\n\n예: 기존 실행을 종료하고 데스크톱 앱으로 시작 (진행 중인 감시는 중지됩니다)"
                         "\n아니요: 기존 화면을 브라우저로 열기\n취소: 닫기", MB_YESNOCANCEL | MB_ICONQUESTION)
    if answer == IDNO:
        webbrowser.open(url)
    if answer != IDYES:
        return None
    try:
        _post(url, "/api/app/stop", token)
    except Exception:
        message_box("기존 실행을 종료하지 못했습니다.\n작업 관리자에서 python 프로세스를 종료한 뒤 다시 실행하세요.", MB_ICONERROR)
        return None
    try:
        return _acquire_lock(data_dir, True)
    except RuntimeError:
        message_box("기존 실행이 아직 종료되지 않았습니다. 잠시 후 다시 실행하세요.", MB_ICONWARNING)
        return None


def _relaunch(arguments):
    arguments = [value for value in arguments if value != "--restarted"] + ["--restarted"]
    command = [sys.executable, *arguments] if getattr(sys, "frozen", False) else [sys.executable, sys.argv[0], *arguments]
    # A one-file build must unpack itself again instead of reusing this process's temp folder.
    environment = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen(command, env=environment, close_fds=True,
                     creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def main():
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:  # windowed builds have no console streams
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    parser = argparse.ArgumentParser(description="DCSD 데스크톱 앱")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/app")
    parser.add_argument("--restarted", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        data_dir = local_directory(args.data_dir.absolute())
    except Exception as error:
        message_box("데이터 폴더를 사용할 수 없습니다.\n" + str(error), MB_ICONERROR)
        return 1
    restart = False
    with capture_process(RuntimeLog(data_dir)):
        try:
            lock = _acquire_lock(data_dir, args.restarted)
        except RuntimeError:
            lock = _handle_running_instance(data_dir, args.port)
            if lock is None:
                return 0
        engine = server = None
        try:
            engine = Engine(Paths(root=ROOT, data=data_dir.resolve()))
            shell = DesktopShell(engine, ROOT)
            try:
                server = build_server(engine, args.port, desktop=shell)
            except OSError:
                server = build_server(engine, 0, desktop=shell)  # port busy: any free local port
            write_instance(data_dir, f"http://127.0.0.1:{server.server_address[1]}", desktop=True)
            engine.install_models()
            shell.run(server)
            restart = server.restart_requested
        except Exception as error:
            RuntimeLog(data_dir).record("desktop_fatal", error)
            message_box("DCSD 실행 중 오류가 발생해 종료합니다. (" + type(error).__name__ + ")\n로그: " +
                        str(data_dir / "logs"), MB_ICONERROR)
            raise
        finally:
            try:
                if server:
                    server.server_close()
                if engine:
                    engine.close()
            finally:
                remove_instance(data_dir)
                lock.close()
    if restart:
        _relaunch(sys.argv[1:])
    return 0
