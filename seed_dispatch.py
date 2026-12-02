"""Seed a dedicated demonstration technician using its issued credential ID."""
import argparse
import os

from field_erasure import FieldStore

parser = argparse.ArgumentParser()
parser.add_argument("--user-id", required=True)
parser.add_argument("--credential-id", required=True)
args = parser.parse_args()
if args.credential_id == os.environ["INFRAI_ACTIVE_KEY_ID"]:
    parser.error("Use a separate disposable account credential")
store = FieldStore(os.environ.get("FIELD_DB", "field-service.sqlite"))
with store.connect() as db:
    db.execute("INSERT INTO technicians VALUES (?, ?, 'active')", (args.user_id, args.credential_id))
    db.execute("INSERT INTO work_orders VALUES ('repair-42', ?, 'assigned', ?, 'Arrange return visit')",
               (args.user_id, '["demo inline photo"]'))
print("Technician assigned to repair-42; ready for deletion request.")
