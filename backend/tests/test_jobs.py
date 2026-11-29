import sys
import types

for name, attr in (("faster_whisper", "WhisperModel"), ("gradio_client", "Client"), ("argostranslate", None)):
    if name not in sys.modules:
        module = types.ModuleType(name)
        if attr:
            setattr(module, attr, object)
        sys.modules.setdefault(name, module)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main, wallet


@pytest.fixture
def client(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    wallet.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(wallet, "SessionLocal", Session)
    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(main, "JOB_META_DIR", tmp_path)
    state = {"duration": 125.0, "fail": False}
    monkeypatch.setattr(main, "_media_duration", lambda path: state["duration"])

    def fake_process(video_path, folder, progress):
        if state["fail"]:
            raise RuntimeError("boom")
        out = folder / "out.mp4"
        out.write_bytes(b"x")
        return out, {}

    monkeypatch.setattr(main, "process_video", fake_process)
    main.app.dependency_overrides[wallet.current_user_id] = lambda: "u1"
    main.app.dependency_overrides[wallet.get_db] = lambda: (yield from _db(Session))
    yield TestClient(main.app), state
    main.app.dependency_overrides.clear()


def _db(Session):
    s = Session()
    try:
        yield s
    finally:
        s.close()


def upload(client):
    return client.post("/api/jobs/auto", files={"file": ("a.mp4", b"video", "video/mp4")})


def test_job_charges_rounded_minutes(client):
    c, _ = client
    r = upload(c)
    assert r.status_code == 200, r.text
    assert r.json()["charged_minutes"] == 3
    assert c.get("/api/wallet").json()["free_minutes"] == 7
    assert c.get(f"/api/jobs/{r.json()['id']}").json()["status"] == "completed"


def test_failed_job_is_refunded(client):
    c, state = client
    state["fail"] = True
    r = upload(c)
    job = c.get(f"/api/jobs/{r.json()['id']}").json()
    assert job["status"] == "failed" and job["refunded"] is True
    assert c.get("/api/wallet").json()["free_minutes"] == 10


def test_free_users_limited_to_short_videos(client):
    c, state = client
    state["duration"] = 6 * 60
    assert upload(c).status_code == 402


def test_not_enough_minutes(client):
    c, state = client
    state["duration"] = 4 * 60
    assert upload(c).status_code == 200
    assert upload(c).status_code == 200
    assert upload(c).status_code == 402
    assert c.get("/api/wallet").json()["free_minutes"] == 2
