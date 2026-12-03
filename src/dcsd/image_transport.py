"""Small, exclusively leased HTTPS connection pool for public image GETs."""
import ipaddress
import threading
import time
from http.client import HTTPSConnection


class ImageConnection(HTTPSConnection):
    def connect(self):
        super().connect()
        if not ipaddress.ip_address(self.sock.getpeername()[0]).is_global:
            self.close()
            raise ValueError("비공개 네트워크 주소로 연결할 수 없습니다.")


class ImagePool:
    capacity = 2
    idle_seconds = 60

    def __init__(self):
        self.slots = threading.BoundedSemaphore(self.capacity)
        self.lock = threading.Lock()
        self.idle = []
        self.closed = False

    def acquire(self, host, *, fresh=False):
        with self.lock:
            if self.closed:
                raise RuntimeError("이미지 연결 풀이 종료되었습니다.")
            now = time.monotonic()
            while self.idle and now - self.idle[0][0] >= self.idle_seconds:
                self.idle.pop(0)[1].close()
            if not fresh:
                for index in reversed(range(len(self.idle))):
                    conn = self.idle[index][1]
                    if conn.host == host:
                        self.idle.pop(index)
                        return conn, True
        return ImageConnection(host, timeout=20), False

    def release(self, conn, reusable):
        with self.lock:
            if reusable and not self.closed and conn.sock is not None:
                if len(self.idle) == self.capacity:
                    self.idle.pop(0)[1].close()
                self.idle.append((time.monotonic(), conn))
            else:
                conn.close()

    def close(self):
        with self.lock:
            self.closed = True
            for _, conn in self.idle:
                conn.close()
            self.idle.clear()
