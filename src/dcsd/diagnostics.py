"""DB-independent lifecycle and traceback logging; never logs exception values/locals."""
import faulthandler
import json
import os
import sys
import threading
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone


class RuntimeLog:
    def __init__(self, data_dir):
        self.folder = data_dir / 'logs'
        self.lock = threading.Lock()

    def record(self, event, error=None, **context):
        value = dict(at=datetime.now(timezone.utc).isoformat(), event=event, **context)
        if error is not None:
            value['exception_type'] = type(error).__name__
            # Omit exception messages, source text and local values (login data/URLs).
            value['stack'] = [dict(file=f.filename, line=f.lineno, function=f.name)
                              for f in traceback.extract_tb(error.__traceback__)]
        line = json.dumps(value, ensure_ascii=True) + '\n'
        try:
            with self.lock:
                self.folder.mkdir(parents=True, exist_ok=True)
                with (self.folder / 'runtime.log').open('a', encoding='utf-8') as stream:
                    stream.write(line)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError:
            # A full/unavailable disk must not cause a second exception during cleanup.
            try:
                sys.stderr.write(line)
                sys.stderr.flush()
            except (OSError, AttributeError):
                pass


@contextmanager
def capture_process(log):
    previous_sys, previous_thread = sys.excepthook, threading.excepthook
    fatal = None
    was_enabled = faulthandler.is_enabled()
    def thread_error(args):
        log.record('unhandled_thread_error', args.exc_value, thread=args.thread.name)
    try:
        log.folder.mkdir(parents=True, exist_ok=True)
        fatal = (log.folder / 'fatal.log').open('a', encoding='utf-8')
        faulthandler.enable(file=fatal, all_threads=True)
        threading.excepthook = thread_error
        log.record('process_start', pid=os.getpid())
        try:
            yield
        except BaseException as error:
            log.record('process_exit_exception', error)
            raise
        else:
            log.record('process_exit_clean', pid=os.getpid())
    finally:
        sys.excepthook, threading.excepthook = previous_sys, previous_thread
        if fatal is not None:
            faulthandler.disable()
            if was_enabled:
                faulthandler.enable()
            fatal.close()
