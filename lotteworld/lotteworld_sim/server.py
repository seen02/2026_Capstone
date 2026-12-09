"""매직아일랜드 연속 시연과 QR 실시간 추천 서버."""
import argparse
from functools import partial
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import sys
import threading
import uuid
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from urllib.parse import quote, urlparse
from .layout_experiment import layout_spec, run_layout
from .live_adoption import LiveAdoption, PRESENTATION_START_SECONDS
from .scenario import load_continuous, load_inputs, RIDE_OPERATIONS_PATH, ROOT
from .devserver import signatures, supervise
from .recommendation import VERSION, RecommendationError, check_version, fields, identifier, require
from .reward_catalog import REWARD_IDS
from .sign_camera import load_sign_cameras
from .user_sessions import (EXTENDED_ITINERARY_PHASES, ITINERARY_SESSION_TIMEOUT, SESSION_IDLE_TIMEOUT,
                            UserSessions, sign_position_metadata)
from .visitor_routes import VisitorRoutes

WEB = Path(__file__).resolve().parents[1] / "web"
DEFAULT_PORT = 3000
BACKGROUND_RUNNING = "배경 방문객의 유입·체류·퇴장과 놀이시설 순환 운행이 실행 중입니다."
RECOMMENDATION_ERRORS = {
    "context_mismatch": 409, "session_expired": 409, "session_not_ready": 409,
    "snapshot_stale": 409, "position_stale": 409, "run_ended": 409,
    "body_too_large": 413, "unsupported_media_type": 415,
    "session_required": 401, "unknown_sign": 404, "session_mismatch": 409, "revision_mismatch": 409,
    "placement_full": 503, "sign_unavailable": 503,
    "recommendation_expired": 409, "recommendation_invalidated": 409,
    "idempotency_conflict": 409, "session_conflict": 409, "route_unavailable": 409,
    "engine_unavailable": 503, "experiment_busy": 503, "operator_local_only": 403,
}
SESSION_COOKIE = "magic_island_session"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/operator": ("index.html", "text/html"),
    "/adoption.css": ("adoption.css", "text/css"),
    "/magic-pass.css": ("magic-pass.css", "text/css"),
    "/workspace.css": ("workspace.css", "text/css"),
    "/operator.css": ("operator.css", "text/css"),
    "/user": ("user.html", "text/html"),
    "/user.css": ("user.css", "text/css"),
    "/map.css": ("map.css", "text/css"),
    "/map-viewport.css": ("map-viewport.css", "text/css"),
    "/sign-camera-preview.png": ("sign-camera-preview.png", "image/png"),
    **{f"/{name}": (name, "text/javascript") for name in (
        "map.js", "operator.js", "operator-visuals.js", "map3d.js", "geometry.mjs", "rides.mjs", "navigation.mjs", "queue.mjs",
        "user.js", "live-state.mjs", "reward-views.js", "operator-crowd.js", "operator-layout.js",
        "adoption-density.mjs", "adoption-camera.mjs", "adoption-trend.mjs",
        "vendor/three/three.module.js", "vendor/three/three.core.js", "vendor/three/OrbitControls.js")},
    **{f"/rewards/{key}.webp": (f"rewards/{key}.webp", "image/webp") for key in REWARD_IDS},
    "/vendor/three/LICENSE": ("vendor/three/LICENSE", "text/plain"),
    **{f"/vendor/fonts/{name}.woff2": (f"vendor/fonts/{name}.woff2", "font/woff2")
       for name in ("great-vibes", "noto-serif-kr")},
}


class ScenarioStore:
    def __init__(self,root=ROOT,config_path=None):
        self.root=Path(root)
        self.lock=threading.RLock();self.signature=None;self.error=None
        self.instance=uuid.uuid4().hex
        self.continuous = load_continuous(self.root, config_path)
        self.metadata()

    def metadata(self):
        with self.lock:
            paths = [self.root / 'configs/map.json',
                     self.root / 'configs/preferences.json', self.root / RIDE_OPERATIONS_PATH]
            current=signatures(paths)
            if current!=self.signature:
                self.signature=current
                try:
                    scenario = load_inputs(root=self.root, continuous=self.continuous)
                    metadata = dict(scenario.metadata(), status="continuous_running",
                                    runnable=True, message=BACKGROUND_RUNNING)
                    metadata["signs"] = [
                        {**sign_position_metadata(scenario.map, metadata["hashes"]["map"], sign_id),
                         "name": sign["name"], "facility_ids": sign["facility_ids"]}
                        for sign_id, sign in scenario.map["geometry"]["signposts"].items()
                    ]
                    if not hasattr(self, 'value') or self.value['hashes']['map'] != metadata['hashes']['map']:
                        self.routes = VisitorRoutes(scenario.map, metadata['queue_report'])
                    self.value = metadata
                    self.error = None
                except ValueError as error:
                    self.error=str(error)
            if self.error:raise ValueError(self.error)
            return self.value

    def version(self):
        metadata=self.metadata()
        files=[p for p in (self.root/'web').rglob('*') if p.is_file()]
        stamp=repr((self.instance,metadata['hashes'],signatures(files)))
        return sha256(stamp.encode()).hexdigest()


class ContinuousServer(ThreadingHTTPServer):
    # 비교 계산으로 서버가 바쁠 때도 화면의 초기 파일 요청을 함께 받는다.
    request_queue_size = 32

    def __init__(self, address, handler, user_sessions, live_adoption, sign_cameras):
        self.user_sessions = user_sessions
        self.background = user_sessions.background
        self.live_adoption = live_adoption
        self.sign_cameras = sign_cameras
        self.crowd_preparation = None
        self.crowd_preparation_lock = threading.Lock()
        super().__init__(address, handler)

    def prepare_crowd_comparison(self):
        with self.crowd_preparation_lock:
            if self.crowd_preparation is None:
                self.crowd_preparation = "preparing"
                threading.Thread(target=self._prepare_crowd_comparison, daemon=True).start()
            return self.crowd_preparation

    def _prepare_crowd_comparison(self):
        try:
            self.live_adoption.advance()
            self.user_sessions.crowd_comparison()
        except Exception:
            logging.getLogger(__name__).exception("군중 분산 비교의 시작 계산에 실패했습니다.")
            status = "failed"
        else:
            status = "ready"
        with self.crowd_preparation_lock:
            self.crowd_preparation = status

    def service_actions(self):
        self.live_adoption.advance()
        self.user_sessions.retire_expired()

    def server_close(self):
        for camera in self.sign_cameras.values():
            camera.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, store, web_root, user_sessions, **kwargs):
        self.store=store;self.web_root=Path(web_root)
        self.user_sessions = user_sessions
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass

    def respond(self, data, status=200, html=False, content_type=None, cookie=None):
        if isinstance(data, bytes):
            body = data
        else:
            body = (data if html else json.dumps(data, ensure_ascii=False, allow_nan=False)).encode("utf-8")
            content_type = (content_type or ("text/html" if html else "application/json")) + "; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def api_response(self, action):
        try:
            return action()
        except RecommendationError as error:
            return self.respond({"contract_version": VERSION, "error": {"code": error.code, "message": str(error)}},
                                RECOMMENDATION_ERRORS.get(error.code, 400))

    def request_json(self):
        require(self.headers.get_content_type() == "application/json", "요청 형식은 application/json이어야 합니다.", "unsupported_media_type")
        lengths = self.headers.get_all("Content-Length", [])
        require(not self.headers.get_all("Transfer-Encoding") and len(lengths) == 1
                and lengths[0].isascii() and lengths[0].isdigit() and len(lengths[0]) <= 10,
                "요청 본문의 Content-Length가 올바르지 않습니다.")
        length = int(lengths[0])
        require(0 < length, "요청 본문이 비어 있습니다.")
        require(length <= 64 * 1024, "요청 본문은 64KiB까지 허용됩니다.", "body_too_large")

        def reject_constant(_):
            raise ValueError

        def finite_float(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError
            return parsed

        def unique_keys(pairs):
            value = dict(pairs)
            if len(value) != len(pairs):
                raise ValueError
            return value

        try:
            body = self.rfile.read(length)
            require(len(body) == length, "요청 본문이 중간에 끊겼습니다.")
            data = json.loads(body.decode("utf-8"), parse_constant=reject_constant,
                              parse_float=finite_float, object_pairs_hook=unique_keys)
        except (ValueError, RecursionError) as error:
            raise RecommendationError("invalid_input", "요청 본문은 올바른 UTF-8 JSON이어야 합니다.") from error
        return data

    def session_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        return cookie[SESSION_COOKIE].value if SESSION_COOKIE in cookie else None

    def enter_user(self):
        result, token = self.user_sessions.enter(self.session_token(), self.request_json())
        return self.respond(result, cookie=self.user_session_cookie(token))

    @staticmethod
    def user_session_cookie(token, duration=SESSION_IDLE_TIMEOUT):
        max_age = int(duration.total_seconds())
        return f"{SESSION_COOKIE}={token}; Path=/api/user/; Max-Age={max_age}; HttpOnly; SameSite=Strict"

    def get_user(self):
        token = self.session_token()
        result = self.user_sessions.get(token)
        return self.respond(result, cookie=self.user_session_cookie(token))

    def user_itinerary(self, action=None):
        token = self.session_token()
        data = self.user_sessions.itinerary(token, action, self.request_json() if action else None)
        route = data["itinerary"]
        duration = ITINERARY_SESSION_TIMEOUT if route and route["phase"] in EXTENDED_ITINERARY_PHASES else SESSION_IDLE_TIMEOUT
        return self.respond(data, cookie=self.user_session_cookie(token, duration))

    def is_local_operator(self):
        port = self.server.server_port
        host = self.headers.get("Host", "").lower()
        local_hosts = {f"{name}:{port}" for name in ("127.0.0.1", "localhost")}
        if port == 80:
            local_hosts.update(("127.0.0.1", "localhost"))
        return (ip_address(self.client_address[0]).is_loopback and host in local_hosts
                and not any(self.headers.get(name) for name in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host"))
                and self.headers.get("Origin") in (None, f"http://{host}"))

    def operator_metadata(self):
        metadata = self.store.metadata()
        if self.is_local_operator():
            metadata = dict(metadata, can_end_qr_sessions=True)
        if not self.server.sign_cameras or not ip_address(self.client_address[0]).is_loopback:
            return metadata
        signs = []
        for sign in metadata["signs"]:
            camera_url = sign_camera_path(sign["sign_id"])
            signs.append(dict(sign, camera_url=camera_url) if camera_url in self.server.sign_cameras else sign)
        return dict(metadata, signs=signs)

    def sign_camera_frame(self, camera):
        if not ip_address(self.client_address[0]).is_loopback:
            return self.respond({"error": "안내판 영상은 서버 PC에서 열 수 있습니다."}, 403)
        jpeg, error = camera.snapshot()
        try:
            if jpeg is None:
                return self.respond({"error": error}, 503)
            return self.respond(jpeg, content_type="image/jpeg")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 화면을 전환하면 브라우저가 진행 중인 영상 요청을 취소할 수 있다.
            pass

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        if path.startswith('/api/user/'):
            self.server.live_adoption.advance()
        if path in ASSETS:
            filename, mime = ASSETS[path]
            try:
                asset = self.web_root / filename
                content = asset.read_bytes() if (mime == "font/woff2" or mime.startswith("image/")) else asset.read_text(encoding="utf-8-sig")
                return self.respond(content, html=True, content_type=mime)
            except OSError:
                return self.respond({'error':'화면 파일을 읽을 수 없습니다.'},503)
        if path == "/api/meta":
            try:return self.respond(self.operator_metadata())
            except ValueError as error:return self.respond({'error':str(error)},422)
        if path in self.server.sign_cameras:
            return self.sign_camera_frame(self.server.sign_cameras[path])
        if path == '/api/dev-version':
            try:return self.respond({'version':self.store.version(),'instance':self.store.instance})
            except ValueError as error:return self.respond({'error':str(error)},422)
        if path == "/api/operator/layout":
            return self.respond(layout_spec(self.store.continuous["seed"]))
        if path == "/api/operator/crowd":
            return self.api_response(lambda: self.crowd_comparison(url.query == "refresh=1"))
        if path == "/api/operator/adoption":
            return self.api_response(lambda: self.respond(self.user_sessions.adoption_comparison()))
        if path in ("/api/adoption/0/state", "/api/adoption/100/state"):
            percent = 100 if path == "/api/adoption/100/state" else 0
            read_state = self.user_sessions.engine_state if percent == 100 else None
            return self.respond(self.server.live_adoption.snapshot(percent, read_state))
        if path == "/api/adoption/view":
            return self.respond(self.server.live_adoption.camera_view())
        if path == "/api/user/itinerary":
            return self.api_response(self.user_itinerary)
        if path == "/api/user/session":
            return self.api_response(self.get_user)
        if path == "/api/user/recommendation":
            return self.api_response(lambda: self.respond(self.user_sessions.recommend(self.session_token())))
        if path == "/api/state":
            return self.respond(self.server.live_adoption.snapshot(100, self.user_sessions.engine_state))
        self.respond({"error": "없는 경로입니다."}, 404)

    def crowd_comparison(self, refresh):
        if refresh:
            self.server.live_adoption.advance()
            return self.respond(self.user_sessions.crowd_comparison(refresh=True))
        status = self.server.prepare_crowd_comparison()
        if cached := self.user_sessions.cached_crowd_comparison():
            return self.respond(cached)
        require(status != "failed", "초기 비교 결과를 만들지 못했습니다. 현재 상태로 다시 비교해 주세요.", "engine_unavailable")
        return self.respond({"status": "preparing"}, 202)

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith('/api/user/'):
            self.server.live_adoption.advance()
        if path == "/api/adoption/view":
            return self.api_response(self.set_adoption_view)
        if path == "/api/operator/layout":
            return self.api_response(lambda: self.respond(run_layout(self.request_json(), self.store.continuous["seed"])))
        if path == "/api/operator/qr/session/end":
            return self.api_response(self.end_qr_session)
        if path == "/api/user/session":
            return self.api_response(self.enter_user)
        prefix = "/api/user/itinerary/"
        if path.startswith(prefix):
            action = path.removeprefix(prefix)
            if action in ("plan", "alternative", "start", "cancel", "continue", "end", "reset"):
                return self.api_response(lambda: self.user_itinerary(action))
        if path == "/api/user/recommendation/accept":
            return self.api_response(lambda: self.respond(
                self.user_sessions.accept(self.session_token(), self.request_json())))
        self.respond({"error": "없는 API입니다."}, 404)

    def end_qr_session(self):
        require(self.is_local_operator(), "QR 세션 종료는 시연 서버 PC에서만 할 수 있습니다.", "operator_local_only")
        request = fields(self.request_json(), "request", "contract_version", "character_id")
        check_version(request["contract_version"])
        character_id = request["character_id"]
        identifier(character_id, "request.character_id")
        self.server.live_adoption.advance()
        ended = self.user_sessions.end_for_character(character_id)
        return self.respond({"ended": ended})

    def set_adoption_view(self):
        request = self.request_json()
        require(isinstance(request, dict) and request.keys() == {'facility_id', 'camera'},
                "비교 지도에 선택 시설과 카메라가 필요합니다.")
        facility = request['facility_id']
        require(facility is None or isinstance(facility, str) and facility in self.server.live_adoption.routes.facilities,
                "비교 지도에 없는 시설입니다.")
        camera = request['camera']
        require(isinstance(camera, dict) and camera.keys() == {'position', 'target', 'zoom'},
                "카메라 위치·중심·배율이 필요합니다.")
        for point in (camera['position'], camera['target']):
            require(isinstance(point, list) and len(point) == 3 and
                    all(type(value) in (int, float) and -100_000 <= value <= 100_000 for value in point),
                    "카메라 좌표는 유효한 3차원 좌표여야 합니다.")
        zoom = camera['zoom']
        require(type(zoom) in (int, float) and 0 < zoom <= 100 and camera['position'] != camera['target'],
                "카메라 배율이나 시선 방향이 올바르지 않습니다.")
        return self.respond(self.server.live_adoption.set_camera_view(facility, camera))

    def do_PUT(self):
        if urlparse(self.path).path == "/api/user/preferences":
            return self.api_response(lambda: self.respond(
                self.user_sessions.save_preferences(self.session_token(), self.request_json())))
        self.respond({"error": "없는 API입니다."}, 404)

    def do_DELETE(self):
        self.respond({"error": "없는 API입니다."}, 404)


def sign_camera_path(sign_id):
    return f"/api/sign-cameras/{quote(sign_id, safe='')}/frame"


def make_server(port=DEFAULT_PORT, config_path=None, root=ROOT, web_root=None, *, host="127.0.0.1", clock=monotonic,
                sign_cameras=None):
    store=ScenarioStore(root,config_path)
    cameras = {sign_camera_path(sign_id): camera for sign_id, camera in load_sign_cameras(
        sign_cameras, {sign["sign_id"] for sign in store.value["signs"]}).items()}
    options = dict(map_hash=store.value['hashes']['map'],
                   ride_operations=store.value['ride_operations']['facilities'],
                   ride_operations_hash=store.value['hashes']['ride_operations'],
                   preferences=store.value['preferences'], preferences_hash=store.value['hashes']['preferences'])
    live_adoption = LiveAdoption(store.continuous, store.routes, options, clock, start_sim_s=PRESENTATION_START_SECONDS)
    user_sessions = UserSessions(store.value, live_adoption.runs[1], lock=live_adoption.lock)
    handler = partial(Handler, store=store, web_root=web_root or Path(root) / "web",
                      user_sessions=user_sessions)
    return ContinuousServer((host, port), handler, user_sessions, live_adoption, cameras)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="매직아일랜드 연속 시연과 QR 실시간 추천 서버")
    parser.add_argument("--host", default="127.0.0.1", help="서버가 요청을 받을 주소")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--config", type=Path, help="매직아일랜드 연속 시연 설정 JSON")
    parser.add_argument("--sign-cameras", type=Path, help="안내판별 영상 입력 및 YOLOX-Nano 모델 설정 JSON")
    parser.add_argument("--validate-only", action="store_true", help="설정만 검증하고 종료")
    parser.add_argument('--no-reload',action='store_true',help='Python 자동 재시작 없이 실행')
    args = parser.parse_args()
    try:
        if args.validate_only:
            metadata = load_inputs(config_path=args.config).metadata()
            VisitorRoutes(metadata['map'], metadata['queue_report'])
            load_sign_cameras(args.sign_cameras, metadata['map']['geometry']['signposts'])
            print(json.dumps(metadata, ensure_ascii=False))
            return
        if not args.no_reload:
            load_inputs(config_path=args.config)
            raise SystemExit(supervise(ROOT, args.port, args.config, host=args.host, sign_cameras=args.sign_cameras))
        server = make_server(args.port, args.config, host=args.host, sign_cameras=args.sign_cameras)
        server.live_adoption.advance()
        server.prepare_crowd_comparison()
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"매직아일랜드 지도·QR 사용자 진입·실시간 추천: http://{args.host}:{server.server_port}", flush=True)
    print(BACKGROUND_RUNNING, flush=True)
    print("종료하려면 Ctrl+C를 누르세요.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
