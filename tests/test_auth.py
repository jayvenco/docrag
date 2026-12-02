from app.database import SessionLocal
from app.models import User
from app.security import hash_password, login_limiter
from tests.conftest import ORIGIN


def _reset_admin():
    with SessionLocal() as db:
        u = db.query(User).filter(User.username == "admin").first()
        u.password_hash, u.must_change_password = hash_password("admin"), True
        db.commit()
    login_limiter.reset("testclient")


def test_health_and_ready(app_client):
    assert app_client.get("/health").json()["status"] == "ok"
    assert app_client.get("/ready").json()["database"] == "ok"


def test_pages_require_login(app_client):
    r = app_client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert app_client.get("/api/v1/projects").status_code == 401


def test_default_login_forces_password_change(app_client):
    _reset_admin()
    r = app_client.post("/login", data={"username": "admin", "password": "admin"}, headers=ORIGIN,
                        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account/password"
    assert app_client.get("/", follow_redirects=False).headers["location"] == "/account/password"
    assert app_client.get("/api/v1/projects").status_code == 403
    weak = app_client.post("/account/password", headers=ORIGIN,
                           data={"current": "admin", "new": "short", "confirm": "short"})
    assert weak.status_code == 400
    ok = app_client.post("/account/password", headers=ORIGIN, follow_redirects=False,
                         data={"current": "admin", "new": "A-much-better-pw", "confirm": "A-much-better-pw"})
    assert ok.status_code == 303
    assert app_client.get("/api/v1/projects").status_code == 200
    _reset_admin()


def test_login_rate_limited(app_client):
    _reset_admin()
    codes = [app_client.post("/login", data={"username": "admin", "password": "wrong"}, headers=ORIGIN).status_code
             for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    login_limiter.reset("testclient")


def test_csrf_origin_check(client):
    bad = client.post("/api/v1/projects", json={"name": "x"}, headers={"origin": "http://evil.example"})
    assert bad.status_code == 403


def test_security_headers(app_client):
    h = app_client.get("/login").headers
    assert "default-src 'self'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY"


def test_theme_and_font_persist(client):
    assert client.patch("/api/v1/me/preferences", json={"theme": "nord", "font": "roboto"}).status_code == 200
    html = client.get("/").text
    assert 'data-theme="nord"' in html and 'data-font="roboto"' in html
    assert client.patch("/api/v1/me/preferences", json={"theme": "pink"}).status_code == 422
    client.patch("/api/v1/me/preferences", json={"theme": "light", "font": "inter"})
