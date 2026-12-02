"""Field-service account erasure with a durable, resumable local boundary."""
import os
import sqlite3
import time
from contextlib import closing
from typing import Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


class DeleteRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    reason: Literal["gdpr"]


class InfraiError(Exception):
    def __init__(self, error: object, status: int):
        self.error = error
        self.status = status
        super().__init__(str(error))


class ControlPlane:
    def __init__(self):
        self.active_key_id = os.environ["INFRAI_ACTIVE_KEY_ID"]
        self.http = httpx.Client(
            base_url="https://api.infrai.cc/v1",
            headers={"Authorization": f"Bearer {os.environ['INFRAI_API_KEY']}"},
            timeout=20,
        )

    def call(self, method: str, path: str, operation: str, body=None):
        for attempt in range(4):
            response = self.http.request(
                method, path, json=body,
                headers={"Idempotency-Key": operation},
            ) if body is not None else self.http.request(
                method, path, headers={"Idempotency-Key": operation},
            )
            try:
                envelope = response.json()
            except ValueError:
                raise InfraiError({"message": "Invalid upstream response"}, 502)
            if response.status_code == 429 and attempt < 3:
                retry = response.headers.get("Retry-After", "")
                try:
                    delay = max(0, float(retry))
                except ValueError:
                    from email.utils import parsedate_to_datetime
                    try:
                        delay = max(0, parsedate_to_datetime(retry).timestamp() - time.time())
                    except (ValueError, TypeError):
                        delay = 2 ** attempt
                time.sleep(delay)
                continue
            if not envelope.get("ok"):
                raise InfraiError(envelope.get("error"), response.status_code)
            if response.is_error:
                raise InfraiError({"message": "Unexpected upstream status"}, response.status_code)
            return envelope.get("data")
        raise AssertionError("Retry loop exhausted")

    def revoke_access(self, user_id: str, key_id: str, request_id: str):
        if key_id == self.active_key_id:
            raise ValueError("The account credential must differ from the service credential")
        user = quote(user_id, safe="")
        data = self.call("GET", f"/auth/session/list_for_user/{user}", request_id)
        sessions = data if isinstance(data, list) else data["sessions"]
        for session in sessions:
            session_id = session["session_id"]
            self.call("POST", f"/auth/session/revoke/{quote(session_id, safe='')}",
                      f"{request_id}:session:{session_id}", {"session_id": session_id})
        self.call("DELETE", f"/account/keys/revoke/{quote(key_id, safe='')}",
                  f"{request_id}:credential:{key_id}")


class FieldStore:
    def __init__(self, path: str):
        self.path = path
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS technicians (
                    user_id TEXT PRIMARY KEY, key_id TEXT NOT NULL, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS work_orders (
                    id TEXT PRIMARY KEY, user_id TEXT, dispatch_status TEXT NOT NULL,
                    photos TEXT NOT NULL, follow_up TEXT);
                CREATE TABLE IF NOT EXISTS erasures (
                    user_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, key_id TEXT,
                    state TEXT NOT NULL);
            """)
            db.commit()

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def erase(self, user_id: str, request: DeleteRequest, control):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT * FROM erasures WHERE user_id=?", (user_id,)).fetchone()
            if job and job["request_id"] != request.request_id:
                raise HTTPException(409, "Reuse the original deletion request_id")
            if job and job["state"] == "deleted":
                return {"state": "deleted", "request_id": request.request_id}
            if not job:
                technician = db.execute("SELECT * FROM technicians WHERE user_id=?", (user_id,)).fetchone()
                if not technician:
                    raise HTTPException(404, "Technician not found")
                if technician["key_id"] == control.active_key_id:
                    raise HTTPException(409, "Bind an account credential distinct from the service credential")
                db.execute("INSERT INTO erasures VALUES (?, ?, ?, 'pending')",
                           (user_id, request.request_id, technician["key_id"]))
                db.execute("UPDATE technicians SET state='deleting' WHERE user_id=?", (user_id,))
                db.execute("""UPDATE work_orders SET user_id=NULL, dispatch_status='needs_dispatch',
                              photos='[]', follow_up=NULL WHERE user_id=?""", (user_id,))
                db.commit()
                job = db.execute("SELECT * FROM erasures WHERE user_id=?", (user_id,)).fetchone()
            control.revoke_access(user_id, job["key_id"], request.request_id)
            db.execute("DELETE FROM technicians WHERE user_id=?", (user_id,))
            db.execute("UPDATE erasures SET state='deleted', key_id=NULL WHERE user_id=?", (user_id,))
            db.commit()
        return {"state": "deleted", "request_id": request.request_id}


def create_service(store: FieldStore, control) -> FastAPI:
    service = FastAPI(title="Technician erasure desk")

    @service.post("/technicians/{user_id}/deletion")
    def delete_technician(user_id: str, request: DeleteRequest):
        try:
            return store.erase(user_id, request, control)
        except InfraiError as exc:
            status = exc.status if 400 <= exc.status < 500 else 502
            raise HTTPException(status, detail=exc.error) from exc
        except httpx.RequestError as exc:
            raise HTTPException(502, "Access revocation could not be completed") from exc

    return service


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_service(FieldStore(os.environ.get("FIELD_DB", "field-service.sqlite")),
                               ControlPlane()), host="127.0.0.1", port=8000)
