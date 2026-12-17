"""Run with python -m pytest -q deploy/studio/check_origin.py from repository root."""

from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


def test_browser_origin_through_studio_proxy(tmp_path, monkeypatch):
    # Avoid the default database and real providers even for app.main module initialization.
    monkeypatch.setenv("RENOVATION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MODEL_PROVIDER", "codex")
    monkeypatch.setenv("RENOVATION_MCP_SECRET", "a" * 64)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from app.main import create_app

    host = "studio.example.org"
    app = create_app(data_dir=tmp_path, model=object(), images=object(), allowed_hosts=[host])
    wrapped = ProxyHeadersMiddleware(app, trusted_hosts="172.30.197.2")
    headers = {
        "Host": host + ":9443",
        "Origin": "https://" + host + ":9443",
        "X-Forwarded-Proto": "https",
        "X-Studio-User": "teacher",
        "X-Service-Key": "a" * 64,
    }
    with TestClient(wrapped, client=("172.30.197.2", 5050)) as client:
        assert client.get("/studio/api", headers=headers).status_code == 200
        # A schema error proves the same-origin request reached the handler's validation.
        assert client.post("/studio/api/rooms", headers=headers, json={}).status_code == 422
        for origin in ["https://" + host, "https://" + host + ":8443"]:
            other = dict(headers, Origin=origin)
            assert client.post("/studio/api/rooms", headers=other, json={}).status_code == 403
    with TestClient(wrapped, client=("172.30.197.3", 5050)) as client:
        assert client.post("/studio/api/rooms", headers=headers, json={}).status_code == 403
