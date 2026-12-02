import httpx
from fastapi.testclient import TestClient

from field_erasure import ControlPlane, FieldStore, create_service


def seed(store):
    with store.connect() as db:
        db.execute("INSERT INTO technicians VALUES ('tech-7', 'issued-key-7', 'active')")
        db.execute("INSERT INTO work_orders VALUES ('repair-42', 'tech-7', 'assigned', ?, 'Call customer')",
                   ('["private-photo-bytes"]',))


def test_erasure_clears_dispatch_before_revoking_every_session(tmp_path, monkeypatch):
    monkeypatch.setenv("INFRAI_API_KEY", "test-only-credential")
    monkeypatch.setenv("INFRAI_ACTIVE_KEY_ID", "service-key")
    store = FieldStore(str(tmp_path / "dispatch.sqlite"))
    seed(store)
    calls = []

    def handle(request):
        calls.append(request)
        with store.connect() as db:
            order = db.execute("SELECT * FROM work_orders").fetchone()
            assert order["dispatch_status"] == "needs_dispatch"
            assert order["photos"] == "[]"
            assert order["follow_up"] is None
            assert order["user_id"] is None
        data = [{"session_id": "phone"}, {"session_id": "tablet"}] if request.method == "GET" else {}
        return httpx.Response(200, json={"ok": True, "data": data, "error": None, "metadata": {}})

    control = ControlPlane()
    control.http.close()
    control.http = httpx.Client(base_url="https://api.infrai.cc/v1", transport=httpx.MockTransport(handle))
    client = TestClient(create_service(store, control))
    payload = {"request_id": "erase-7", "reason": "gdpr"}
    result = client.post("/technicians/tech-7/deletion", json=payload)
    assert result.json() == {"state": "deleted", "request_id": "erase-7"}
    assert [r.method for r in calls] == ["GET", "POST", "POST", "DELETE"]
    assert calls[1].read() == b'{"session_id":"phone"}'
    assert calls[-1].url.path == "/v1/account/keys/revoke/issued-key-7"
    assert calls[-1].read() == b""
    assert client.post("/technicians/tech-7/deletion", json=payload).json() == result.json()
    assert len(calls) == 4


def test_business_rejection_preserves_pending_job(tmp_path):
    store = FieldStore(str(tmp_path / "dispatch.sqlite"))
    seed(store)

    class RejectingControl:
        active_key_id = "service-key"

        def revoke_access(self, user_id, key_id, request_id):
            from field_erasure import InfraiError
            raise InfraiError({"message": "Request rejected"}, 400)

    client = TestClient(create_service(store, RejectingControl()))
    response = client.post("/technicians/tech-7/deletion", json={"request_id": "erase-7", "reason": "gdpr"})
    assert response.status_code == 400
    with store.connect() as db:
        assert db.execute("SELECT state FROM erasures").fetchone()[0] == "pending"
        assert db.execute("SELECT state FROM technicians").fetchone()[0] == "deleting"
