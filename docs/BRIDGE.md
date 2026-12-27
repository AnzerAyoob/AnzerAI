# Public bridge for a private Core

The public client repository ships a small gateway, the bridge. Your workflow calls one public HTTPS address. The bridge forwards accepted requests to Core, which stays on loopback or a private network. The Core address is never public.

~~~text
your repo workflow -> HTTPS bridge (public) -> private Core (loopback) -> worker
~~~

## What the bridge does

- It checks a per-repository API key in the `AnzerAI-API-Key` header. A request without a valid key gets `401 unauthorized`. The key is not the provider key.
- It forwards only the documented v2 to v6 routes, status reads, and cancellations. Other paths return 404.
- It forwards the GitHub OIDC `Authorization` bearer and, on enqueue routes only, `AnzerAI-Provider-Key`. It drops the bridge key.
- It adds the shared `AnzerAI-Bridge` header when `ANZERAI_BRIDGE_TOKEN` is set. Core rejects requests without it.
- It limits request size, rejects chunked uploads, limits each repository key with a fixed request window, does not follow redirects, and logs fixed codes with a repository name only. It never logs keys or bodies. A limited key gets `429 rate_limited` with a `Retry-After` header.

## What the bridge does not do

- It does not replace GitHub authorization. Core still verifies OIDC, the actor, the workflow, and the target.
- It does not choose or run model calls, apply patches, or store data.
- It does not protect against a compromised bridge host. The host sees forwarded provider keys while a job is submitted. Keep the host and its secrets under the owner's control.

## Operator setup

1. Generate one API key per repository. Keep the key secret and give only the digest to the bridge.

   ~~~sh
   python3 -c "import hashlib, secrets; k = secrets.token_urlsafe(32); print(k); print(hashlib.sha256(k.encode()).hexdigest())"
   ~~~

2. Run the bridge on the same private host as Core, bound to loopback.

   ~~~sh
   export ANZERAI_CORE_URL=http://127.0.0.1:8765
   export ANZERAI_BRIDGE_KEYS='{"example/project":"REPLACE_WITH_SHA256_HEX_DIGEST"}'
   export ANZERAI_BRIDGE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
   export ANZERAI_BRIDGE_PORT=8787
   python3.12 -m anzerai_client.bridge
   ~~~

   `ANZERAI_CORE_URL` must be HTTPS, or HTTP on a loopback address. `ANZERAI_BRIDGE_KEYS` maps each repository to the SHA-256 hex digest of its API key. `ANZERAI_BRIDGE_MAX_BYTES` sets the body limit from 1024 to 4194304 bytes; the default is 2 MiB. `ANZERAI_BRIDGE_RATE_LIMIT` sets requests per key per window (1 to 100000; default 120) and `ANZERAI_BRIDGE_RATE_WINDOW` sets the window in seconds (1 to 3600; default 60). Counters live in bridge memory and reset on restart. Status polling counts toward the limit.

3. Set the same `ANZERAI_BRIDGE_TOKEN` in the Core environment. Core then requires the `AnzerAI-Bridge` header on every route except `/healthz`.

4. Publish the bridge with an HTTPS front. For example, a Cloudflare Tunnel points a public hostname to `http://127.0.0.1:8787`. The tunnel adds TLS; the bridge and Core stay on loopback. Set that public hostname as `ANZERAI_API_URL` in workflows.

## Repository setup

Store the bridge key as a GitHub Actions secret, for example `ANZERAI_API_KEY`, and expose it to the pinned client step only. The [example workflow](../examples/anzerai.yml) reads it. Keep the provider key in `ANZERAI_PROVIDER_API_KEY` as described in [BYOK](BYOK.md).

~~~yaml
- name: Submit the dispatched reference
  env:
    ANZERAI_API_URL: https://anzerai-bridge.example.com
    ANZERAI_API_KEY: ${{ secrets.ANZERAI_API_KEY }}
    ANZERAI_CLIENT_SHA: REPLACE_WITH_REVIEWED_PUBLIC_CLIENT_COMMIT
~~~

The client sends `AnzerAI-API-Key` only in GitHub mode and only when `ANZERAI_API_KEY` is set. Without the variable it behaves as before and calls Core directly.

## Cost and limits

The model usage is billed to each developer's own provider key. The Hosting cost is the machine that runs Core, its worker, and the bridge. A loopback tunnel client is free, but the host still costs time or money. The model provider always sees the selected snapshot text.

Core queue limits still apply per repository. Rotate a bridge key by replacing its digest in `ANZERAI_BRIDGE_KEYS` and the repository secret.

See [security](SECURITY.md) and [setup](SETUP.md).
