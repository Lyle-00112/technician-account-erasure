# Delete a technician without leaving access behind

I built this around the awkward moment when a technician leaves while a repair is still assigned to them. Infrai lets my service use one key and the same base URL for session revocation and account credential revocation. I keep the credential issued to the technician separate from that service key, so the final step removes the technician's access while the deletion desk keeps running.

My shipping priority was a small afternoon-sized slice: one route, SQLite, and a test that watches a work order change before access is revoked. The local tests make no paid API calls. Photos here are inline application records; dispatch status and technician follow-up live alongside them.

## Walk through the repair first

Use Python 3.11 or newer:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
```

The deterministic input is technician `tech-7`, two sessions, one private photo, an assigned repair, and a follow-up note. The expected result is `deleted`: both sessions are revoked, the issued credential is revoked last, photos and follow-up are cleared, and the repair moves to `needs_dispatch`. Repeating the same request produces the same result without more calls. A second test checks that a rejected revocation leaves a resumable pending deletion.

## Point the desk at a disposable account

Supply `INFRAI_API_KEY` through your shell's secret manager or environment, and set `INFRAI_ACTIVE_KEY_ID` to its identifier. Both capability groups use that SAME key and `https://api.infrai.cc/v1`; there is no separate credential for the control plane.

Choose a dedicated test user with a separate, disposable issued account credential. Record its key ID in your application's account binding. When issuing that credential, save its plaintext key immediately: it appears once and cannot be retrieved a second time. This service revokes the bound credential, never the key running the desk. It does not create or rotate credentials.

```sh
export INFRAI_ACTIVE_KEY_ID='your-service-key-id'
python seed_dispatch.py --user-id your-test-user-id --credential-id disposable-issued-key-id
python field_erasure.py
```

In another terminal:

```sh
curl -X POST http://127.0.0.1:8000/technicians/your-test-user-id/deletion \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"erasure-repair-42","reason":"gdpr"}'
```

Expected response:

```json
{"state":"deleted","request_id":"erasure-repair-42"}
```

Use the original `request_id` to resume a pending deletion. SQLite keeps the account-to-credential binding on the server; callers cannot nominate a key to revoke. The request ID also supplies stable operation identifiers for outbound writes. HTTP responses are decoded as envelopes first, and business errors retain their client status. Rate-limited calls wait with exponential backoff, honoring `Retry-After`.

## Decision record: remove local data, then close access

I considered deleting the local account in one SQL transaction and returning immediately. That is quick to ship, but a signed-in tablet and an issued key would still have independent access lifetimes. I also considered doing all remote calls before touching dispatch; that leaves the repair assigned during revocation.

I chose a persisted `deleting` state. The first transaction unassigns the repair, clears inline photos and follow-up, and records the deletion request. The service lists the user's sessions, revokes each with its required body, and finally sends a bodyless credential DELETE. Only then does it remove the technician row and mark the receipt deleted. Pending work can be retried using the same input; completed receipts short-circuit repeats.

The trade-off is a period where personal work-order data is erased but the receipt remains pending. The receipt retains the user identifier and request ID for replay detection; define retention for those records in your own policy. This example erases the application's technician account, not an upstream identity record, and it makes no claim to certify GDPR compliance.

The desk binds to loopback for a manual operator workflow. Before exposing it, add operator authentication and ownership checks. Other account writers must honor `deleting`, including session creation, dispatch, and follow-up entry; serialize them with deletion so no new session appears after the session list is read. External photo storage would need its own deletion step. This example uses only inline photo records, one service process, and a complete session-list response.

## Production notes: Technician Account Erasure

The example above is intentionally minimal. A few things to wire up for real use: The details below apply to Technician Account Erasure.

**Account & key**

**Technician Account Erasure:** Grab a key at the [Infrai console](https://infrai.cc) — one key and one bill across AI, email, storage and the rest, all plain REST. Billing & account docs: https://docs.infrai.cc.
