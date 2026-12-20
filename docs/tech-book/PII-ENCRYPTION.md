# Personal data encryption keys

| | |
|---|---|
| **Last updated** | 2026-12-20 |
| **Related** | [API-GUIDE.md](API-GUIDE.md) · [ERROR-CODES.md](ERROR-CODES.md) · [`cbpupsis_database/pii.py`](../../packages/database/src/cbpupsis_database/pii.py) |

Birthdates, personal emails, phone numbers, and addresses in `user_profiles` and
`emergency_contacts` are encrypted with AES-256-GCM before they reach the database
(AC-STU-002.14, RA 10173). **If a key is lost, the data it encrypted is lost.** Keep a copy of
every key outside AWS, in the team's password manager.

## Settings

| Setting | Required | Value |
|---|---|---|
| `PII_ENCRYPTION_KEY` | yes | The current key: 32 random bytes in hex or base64. `python -c "import secrets; print(secrets.token_hex(32))"` |
| `PII_ENCRYPTION_KEY_ID` | no, default `k2` | Names the current key. A new key needs a new id. Never `v1` |
| `PII_ENCRYPTION_PREVIOUS_KEYS` | while old rows exist | JSON object of key id to key, read only: `{"v1":"<hex>"}` |

The app refuses to start when a key is missing, malformed, or ambiguous. Every app, worker, and
script that shares a database must have the same three values. In the AWS app secret, every
value is a string, so the previous keys are a JSON string inside the JSON.

## What a stored value looks like

| Stored value | Read with |
|---|---|
| `enc:v2:<key id>:<payload>` | The key with that id |
| `enc:v1:<payload>` | The previous key named `v1` |
| Anything else | Plain text saved before encryption |

A value whose key is not configured raises an error (a 500 that names the key id in the log).
The API never returns ciphertext as data.

## First deploy of this version

Rows from before it are encrypted with a key made from `JWT_SECRET`. That derived key becomes
`v1`. Do this for staging and production separately, **before** the deploy, with the
`JWT_SECRET` those rows were written under:

```bash
umask 077
aws secretsmanager get-secret-value --secret-id cbpupsis/staging/app \
  --query SecretString --output text > app.json
jq -j .JWT_SECRET app.json | uv run python -m scripts.pii_keys derive-v1 v1.key
python -c "import secrets; print(secrets.token_hex(32), end='')" > k2.key
jq --rawfile k2 k2.key --rawfile v1 v1.key '. + {
    PII_ENCRYPTION_KEY: $k2,
    PII_ENCRYPTION_KEY_ID: "k2",
    PII_ENCRYPTION_PREVIOUS_KEYS: ({v1: $v1} | tojson)
  }' app.json > app.new.json
aws secretsmanager put-secret-value --secret-id cbpupsis/staging/app \
  --secret-string file://app.new.json
```

Save both keys in the password manager, then delete `app.json`, `app.new.json`, `v1.key`, and
`k2.key`. The v1 key is the SHA-256 digest, in hex, of the text `cbpupsis:pii-at-rest:v1:`
followed by the old secret.

Then:

1. Deploy. The migrate job runs `python -m scripts.pii_keys check` and stops the release, before
   any function changes, if one stored value cannot be read.
2. When **every** function runs the new version, run the `reencrypt_pii` worker job. It rewrites
   plain text and old-key rows with the current key, in batches, and is safe to run again.
3. Run `check` again. Keep `v1` in the previous keys until it reports no `v1` and no `plain`
   values.

The release before this one cannot read `enc:v2:` values, and shows them as text. Once the new
version has written data, fix forward; do not roll back past it.

## Rotating a key later

Instances of the old and new configuration run side by side for a while, so add the new key
before using it:

1. Add the new key to `PII_ENCRYPTION_PREVIOUS_KEYS` under a new id (`k3`), and restart every
   function. Nothing changes yet, but every instance can now read `k3`.
2. Set `PII_ENCRYPTION_KEY` to the new key, `PII_ENCRYPTION_KEY_ID` to `k3`, and put the old key
   in the previous keys as `k2`. Restart every function.
3. Run the `reencrypt_pii` job, then `check`. Remove `k2` only when `check` no longer lists it,
   and keep its copy for as long as a database backup that uses it exists.

Changing `JWT_SECRET` no longer affects personal data.

## Restoring a backup

A restored database needs the keys that were in use when the backup was made. Add any retired
key back to `PII_ENCRYPTION_PREVIOUS_KEYS`, then run `check` against the restored database.
