"""The site's normal HTTP login and observed manager requests; no browser automation."""
import ipaddress
import json
import re
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from http.client import IncompleteRead, RemoteDisconnected
from http.cookiejar import CookieJar
from http.cookies import SimpleCookie
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, Request, build_opener, getproxies, proxy_bypass
from . import __version__
from .content import Document, ListParser, media_role
from .image_transport import ImagePool

BASE = "https://gall.dcinside.com"
LOGIN_ACTION = "https://sign.dcinside.com/login/member_check"
DELETE = BASE + "/ajax/minor_manager_board_ajax/delete_list"
USER_AGENT = f"DCSD/{__version__} (+local moderation client)"
BOARD_PREFIXES = {"regular": "/board", "minor": "/mgallery/board", "mini": "/mini/board"}


def parse_post_time(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})?", value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True)
class Gallery:
    kind: str
    id: str

    @classmethod
    def parse(cls, address, mobile_kind=None):
        if not isinstance(address, str):
            raise ValueError("갤러리 주소를 입력하세요.")
        url = urlsplit(address.strip())
        if (url.scheme != "https" or url.hostname not in {"gall.dcinside.com", "m.dcinside.com"}
                or url.username is not None or url.password is not None or url.port not in (None, 443)):
            raise ValueError("HTTPS 디시인사이드 갤러리 주소를 입력하세요.")
        path = url.path.rstrip("/")
        if url.hostname == "m.dcinside.com":
            match = re.fullmatch(r"/(board|mgallery|mini)/([a-z0-9_]{1,50})(?:/[0-9]+)?", path)
            if match and match[1] != "board":
                return cls({"mgallery": "minor", "mini": "mini"}[match[1]], match[2])
            if match:
                if mobile_kind in BOARD_PREFIXES:
                    return cls(mobile_kind, match[2])
                raise ValueError("모바일 통합 주소는 갤러리 유형도 선택하거나 PC 주소를 입력하세요.")
        ids = parse_qs(url.query, keep_blank_values=True).get("id", [])
        for kind, prefix in BOARD_PREFIXES.items():
            if path in {f"{prefix}/lists", f"{prefix}/view"} and len(ids) == 1 and re.fullmatch(r"[a-z0-9_]{1,50}", ids[0]):
                return cls(kind, ids[0])
        raise ValueError("지원하는 갤러리 목록 또는 게시물 주소를 입력하세요.")

    @property
    def url(self):
        return BASE + BOARD_PREFIXES[self.kind] + "/lists/?" + urlencode({"id": self.id})

    @property
    def login_url(self):
        return "https://sign.dcinside.com/login?" + urlencode({"s_url": self.url})

    @property
    def supports_delete(self):
        return self.kind == "minor"

    def post_url(self, post_id):
        if not re.fullmatch(r"[0-9]+", str(post_id)):
            raise ValueError("게시물 ID 형식이 잘못됐습니다.")
        return BASE + BOARD_PREFIXES[self.kind] + "/view/?" + urlencode({"id": self.id, "no": str(post_id)})

    def matches_post(self, address, post_id):
        canonical = urlsplit(address)
        query = parse_qs(canonical.query, keep_blank_values=True)
        return (canonical.scheme == "https" and canonical.netloc == "gall.dcinside.com"
                and canonical.path == BOARD_PREFIXES[self.kind] + "/view/"
                and query.get("id") == [self.id] and query.get("no") == [str(post_id)])


class AuthenticationError(RuntimeError):
    pass


class MissingPost(RuntimeError):
    pass


def transient_network_error(error):
    if isinstance(error, HTTPError):
        return error.code == 429 or 500 <= error.code < 600
    return isinstance(error, (URLError, TimeoutError, ConnectionError))


def allowed_url(url, image_only=False):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    image = bool(re.fullmatch(r"dcimg\d+\.dcinside\.(?:co\.kr|com)", host))
    # The sign-in page performs a 307 round trip through the site's SSO endpoint,
    # including before credentials are submitted. Keep this separate from image hosts.
    site = host in {"gall.dcinside.com", "sign.dcinside.com"} or (host == "sso.dcinside.com" and parsed.path == "/auth/")
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not (image or (not image_only and site))):
        raise ValueError("허용되지 않은 다운로드 주소입니다.")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("비공개 네트워크 주소로 연결할 수 없습니다.")


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        allowed_url(newurl)
        if req.get_method() == "POST" and req.full_url != LOGIN_ACTION:
            raise RuntimeError("삭제 응답이 이동되었습니다. 결과 확인이 필요합니다.")
        if req.get_method() == "POST" and code in {307, 308}:
            raise AuthenticationError("로그인 요청 본문을 다른 주소로 전송할 수 없습니다.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_bytes(response, maximum):
    size = response.headers.get("Content-Length")
    if size and int(size) > maximum:
        raise ValueError("다운로드 크기 제한을 초과했습니다.")
    data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("다운로드 크기 제한을 초과했습니다.")
    return data


class LoginForm(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside, self.captcha, self.action, self.fields = False, False, None, {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "form" and attrs.get("name") == "login":
            self.inside, self.action = True, attrs.get("action")
        if self.inside and tag == "input" and attrs.get("name"):
            self.captcha |= "captcha" in attrs["name"].lower()
            if attrs.get("type", "").lower() not in {"checkbox", "button", "submit"}:
                self.fields[attrs["name"]] = attrs.get("value", "")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False


class Site:
    def __init__(self, gallery=None):
        self.gallery = gallery
        self.cookies = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookies), Redirects())
        self.opener.addheaders = [("User-Agent", USER_AGENT)]
        self.public = build_opener(Redirects())
        self.public.addheaders = [("User-Agent", USER_AGENT)]
        self.lock = threading.RLock()
        self.image_pool = ImagePool()
        self.logged_in = False
        self.user_id = ""
        self.last_request = 0

    def csrf(self, destination):
        request = Request(destination)
        self.cookies.add_cookie_header(request)
        values = SimpleCookie()
        values.load(request.get_header("Cookie", ""))
        if "ci_c" not in values:
            raise AuthenticationError("인증 토큰이 없습니다. 다시 로그인하세요.")
        return values["ci_c"].value

    def _dispatch(self, send, *args, **kwargs):
        with self.lock:
            time.sleep(max(0, .35 - (time.perf_counter() - self.last_request)))
            try:
                return send(*args, **kwargs)
            finally:
                self.last_request = time.perf_counter()

    def _request(self, url, *, data=None, public=False, maximum=4_000_000, headers=None):
        allowed_url(url)
        if data is not None and url not in {LOGIN_ACTION, DELETE}:
            raise ValueError("허용되지 않은 사이트 조치입니다.")
        with self.lock:
            request = Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
            opener = self.public if public else self.opener
            with self._dispatch(opener.open, request, timeout=20) as response:
                return response.status, read_bytes(response, maximum)

    def login(self, user_id, password):
        self.logged_in = False
        self.cookies.clear()
        if self.gallery is None:
            raise ValueError("갤러리 주소를 먼저 설정하세요.")
        login_url = self.gallery.login_url
        _, raw = self._request(login_url)
        form = LoginForm()
        form.feed(raw.decode("utf-8"))
        if form.action not in {LOGIN_ACTION, "/login/member_check"}:
            raise AuthenticationError("로그인 페이지 구조가 변경되었습니다.")
        if form.captcha or any(c.name in {"login_fail", "login_too_much"} and c.value == "Y" for c in self.cookies):
            raise AuthenticationError("추가 인증이 필요합니다. 정상 브라우저에서 계정 상태를 확인하세요.")
        form.fields.update(user_id=user_id, pw=password, ci_t=self.csrf(LOGIN_ACTION))
        self._request(LOGIN_ACTION, data=urlencode(form.fields).encode(), headers={"Referer": login_url, "Content-Type": "application/x-www-form-urlencoded"})
        records = self.fetch_list(1)
        self.logged_in, self.user_id = True, user_id
        return records

    def fetch_list(self, page=1):
        _, raw = self._request(self.gallery.url + "&page=" + str(int(page)))
        html = raw.decode("utf-8")
        if not ("chk_article[]" in html and "sign.dcinside.com/logout" in html and
                (not self.gallery.supports_delete or "minor_gall_manager.js" in html)):
            self.logged_in = False
            raise AuthenticationError("로그인이 만료됐거나 선택한 갤러리의 관리자 목록을 확인할 수 없습니다.")
        parser = ListParser(self.gallery)
        parser.feed(html)
        if not parser.records:
            raise RuntimeError("목록 구조를 확인할 수 없습니다.")
        return parser.records

    def post_url(self, post_id):
        return self.gallery.post_url(post_id)

    def fetch_post(self, post_id):
        try:
            _, raw = self._request(self.post_url(post_id), public=True)
        except HTTPError as error:
            raw = read_bytes(error, 4_000_000)
            path = f"/derror/deleted/{self.gallery.id}/minor/gallery/{post_id}"
            if self.gallery.supports_delete and error.code == 404 and re.search(r'''location\.replace\(\s*["']''' + re.escape(path) + r'''["']\s*\)''', raw.decode("utf-8")):
                raise MissingPost("이미 삭제된 게시물입니다.") from None
            raise RuntimeError(f"본문 HTTP 오류: {error.code}") from None
        return Document(raw.decode("utf-8"), post_id, self.gallery)

    def image(self, url, referer, maximum):
        allowed_url(url, image_only=True)
        request = Request(url, headers={"Referer": referer, "User-Agent": USER_AGENT})
        host = urlsplit(url).hostname
        with self.image_pool.slots:
            if self.image_pool.closed:
                raise RuntimeError("이미지 연결 풀이 종료되었습니다.")
            if getproxies().get("https") and not proxy_bypass(host):
                return self._public_image(request, maximum)
            conn, response = self._open_image(host, request)
            reusable = False
            try:
                with response:
                    if 200 <= response.status < 300:
                        body = self._read_image(response, maximum)
                        reusable = not response.will_close and response.isclosed()
                        return body
                    location = response.getheader("Location") or response.getheader("URI")
                    if response.status not in (301, 302, 303, 307, 308) or not location:
                        raise HTTPError(url, response.status, response.reason, response.headers, None)
                    dest = urljoin(url, quote(location, encoding="iso-8859-1", safe="%/:=&?~#+!$,;'@()*[]"))
                    redirect = Redirects().redirect_request(request, response, response.status,
                                                            response.reason, response.headers, dest)
                    redirect.redirect_dict = {dest: 1}
            finally:
                self.image_pool.release(conn, reusable)
            return self._public_image(redirect, maximum)

    def _open_image(self, host, request):
        fresh = False
        while True:
            conn, reused = self.image_pool.acquire(host, fresh=fresh)
            try:
                return conn, self._dispatch(self._image_headers, conn, request)
            except BaseException as error:
                self.image_pool.release(conn, False)
                reason = error.reason if isinstance(error, URLError) else error
                if not reused or not isinstance(reason, (RemoteDisconnected, ConnectionResetError, BrokenPipeError)):
                    raise
                fresh = True

    @staticmethod
    def _read_image(response, maximum):
        body = read_bytes(response, maximum)
        if response.length not in (0, None):
            raise IncompleteRead(body, response.length)
        return body

    @staticmethod
    def _image_headers(conn, request):
        # Headers acknowledge that the previous request reached the server.
        # The large response body is read after releasing the shared pacing lock.
        try:
            conn.request("GET", request.selector, headers=dict(request.header_items()))
        except OSError as error:
            raise URLError(error) from error
        return conn.getresponse()

    def _public_image(self, request, maximum):
        with self._dispatch(self.public.open, request, timeout=20) as response:
            return self._read_image(response, maximum)

    def close(self):
        self.image_pool.close()

    def delete(self, post_id):
        if self.gallery is None or not self.gallery.supports_delete:
            raise ValueError("이 갤러리 유형은 Dry Run만 지원합니다.")
        if not self.logged_in:
            raise AuthenticationError("로그인이 필요합니다.")
        fields = [("ci_t", self.csrf(DELETE)), ("id", self.gallery.id), ("nos[]", str(post_id)), ("_GALLTYPE_", "M")]
        # No retry. Only one post ID is serialized; no comments, blocking, or writing endpoints exist.
        self.post_url(post_id)
        status, raw = self._request(DELETE, data=urlencode(fields).encode(), headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "Referer": self.gallery.url,
            "Origin": BASE, "X-Requested-With": "XMLHttpRequest"})
        result = json.loads(raw.decode("utf-8"))
        if status != 200 or not isinstance(result, dict):
            raise RuntimeError("삭제 응답 형식이 다릅니다. 결과를 확인하세요.")
        return result.get("result") == "success", str(result.get("msg") or "")[:300]
