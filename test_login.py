"""Offline test of the login page + session cookie (no browser Basic-auth popup). Uses real starlette objects;
fastapi itself is shimmed only when it is not installed, so this runs anywhere."""
import os, sys, tempfile, asyncio, base64, time, types
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"), DASHBOARD_USER="admin", DASHBOARD_PASSWORD="s3cret pass", DASHBOARD_EXTRA_USERS="kapatid:tester1,bad-entry,x:")
try:
    import fastapi  # noqa: F401
except Exception:
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, FileResponse, Response, RedirectResponse
    class _App:
        def __getattr__(self, name): return lambda *a, **k: (lambda f: f)
    fa = types.ModuleType("fastapi"); fa.FastAPI = lambda *a, **k: _App(); fa.Request = Request; fa.Header = lambda *a, **k: None
    mw = types.ModuleType("fastapi.middleware"); gz = types.ModuleType("fastapi.middleware.gzip"); gz.GZipMiddleware = object
    rs = types.ModuleType("fastapi.responses")
    for n, o in dict(HTMLResponse=HTMLResponse, JSONResponse=JSONResponse, FileResponse=FileResponse, Response=Response, RedirectResponse=RedirectResponse).items(): setattr(rs, n, o)
    sys.modules.update({"fastapi": fa, "fastapi.middleware": mw, "fastapi.middleware.gzip": gz, "fastapi.responses": rs})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import Response  # noqa: E402

FAILS = []
def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {extra}"))
    if not cond: FAILS.append(name)

def req(path="/", method="GET", headers=None, body=b"", ip="1.2.3.4"):
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"", "headers": hdrs,
             "scheme": "https", "server": ("x", 443), "client": (ip, 1234)}
    async def receive(): return {"type": "http.request", "body": body, "more_body": False}
    return Request(scope, receive)
async def ok_next(_r): return Response("APP", status_code=200)
run = lambda c: asyncio.get_event_loop_policy().new_event_loop().run_until_complete(c)
HTML = {"accept": "text/html,application/xhtml+xml"}

r = run(app.basic_auth(req("/", headers=HTML), ok_next))
check("signed-out page request -> redirect to /login", r.status_code == 302 and r.headers["location"] == "/login", (r.status_code, r.headers))
check("redirect has NO WWW-Authenticate (no browser popup)", "www-authenticate" not in r.headers)
r = run(app.basic_auth(req("/api/status", headers={"accept": "*/*"}), ok_next))
check("signed-out API call -> 401 JSON + X-Login-Required, no popup header", r.status_code == 401 and r.headers.get("x-login-required") == "1" and "www-authenticate" not in r.headers, r.headers)
for pth in ("/manifest.webmanifest", "/sw.js", "/static/icon-192.png", "/health", "/login"):
    check(f"{pth} is reachable without login", run(app.basic_auth(req(pth, headers=HTML), ok_next)).status_code == 200)
good = "Basic " + base64.b64encode(b"admin:s3cret pass").decode()
check("HTTP Basic header still works for scripts (curl -u)", run(app.basic_auth(req("/api/status", headers={"authorization": good}), ok_next)).status_code == 200)
bad = "Basic " + base64.b64encode(b"admin:nope").decode()
check("wrong Basic header rejected", run(app.basic_auth(req("/api/status", headers={"authorization": bad}), ok_next)).status_code == 401)

page = app.login_get(req("/login", headers=HTML))
body = page.body.decode()
check("login page renders a password form", page.status_code == 200 and 'name="password"' in body and 'action="/login"' in body)

form = lambda u, p: ("username=%s&password=%s" % (u, p)).encode()
r = run(app.login_post(req("/login", "POST", body=form("admin", "wrong"))))
check("wrong password -> 401 page with message", r.status_code == 401 and b"Wrong username or password" in r.body)
r = run(app.login_post(req("/login", "POST", body=form("admin", "s3cret+pass"))))   # '+' = space in form encoding
cookie = r.headers.get("set-cookie", "")
check("right password -> 303 to / with HttpOnly+Secure+SameSite cookie", r.status_code == 303 and r.headers["location"] == "/" and "HttpOnly" in cookie and "Secure" in cookie and "samesite=lax" in cookie.lower(), (r.status_code, cookie))
tok = cookie.split("eey_session=")[1].split(";")[0]
check("session cookie lets the request through", run(app.basic_auth(req("/", headers={**HTML, "cookie": "eey_session=" + tok}), ok_next)).status_code == 200)
check("tampered cookie rejected", not app.valid_session_token(tok[:-2] + "00"))
check("expired token rejected", not app.valid_session_token(app.make_session_token(now=time.time() - 40 * 86400)))
check("empty / garbage token rejected", not app.valid_session_token("") and not app.valid_session_token("abc") and not app.valid_session_token(None))
r = run(app.logout_post())
check("logout clears cookie and returns to /login", r.status_code == 303 and r.headers["location"] == "/login" and "eey_session" in r.headers.get("set-cookie", ""))

for _ in range(5): run(app.login_post(req("/login", "POST", body=form("admin", "x"), ip="9.9.9.9")))
r = run(app.login_post(req("/login", "POST", body=form("admin", "s3cret+pass"), ip="9.9.9.9")))
check("5 wrong passwords lock that IP (429), even with the right password", r.status_code == 429, r.status_code)
r = run(app.login_post(req("/login", "POST", body=form("admin", "s3cret+pass"), ip="5.5.5.5")))
check("other IPs are not locked", r.status_code == 303)
r = run(app.login_post(req("/login", "POST", body=form("kapatid", "tester1"), ip="7.7.7.7")))
ck = r.headers.get("set-cookie", "")
check("extra user can log in", r.status_code == 303 and "eey_session=" in ck, (r.status_code, ck))
tok2 = ck.split("eey_session=")[1].split(";")[0]
check("extra user's session is accepted", run(app.basic_auth(req("/", headers={**HTML, "cookie": "eey_session=" + tok2}), ok_next)).status_code == 200)
check("extra user wrong password rejected", run(app.login_post(req("/login", "POST", body=form("kapatid", "nope"), ip="8.8.8.8"))).status_code == 401)
check("malformed extra entries are ignored", app.EXTRA_USERS == {"kapatid": "tester1"}, app.EXTRA_USERS)
app.EXTRA_USERS.pop("kapatid")
check("removing an extra user kills their session", not app.valid_session_token(tok2))
print("\nALL PASS" if not FAILS else f"\n{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
