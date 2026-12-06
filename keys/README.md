# Official registry and revocation keys

`official-registry-public.pem` verifies the official registry index and every child registry.
`official-revocation-public.pem` verifies `revocations.json`. The matching private keys are held
outside this repository; they are distinct from the launcher update and module keys.

Registry public SHA-256:

```text
f65aea61b6f1f772811a6b1766f0f3ec73e01d98f9007e5d9cd6e03dfb5a074f
```

Revocation public SHA-256:

```text
510f1198f126f43580e2077a1b09242e563329baaf84c099c941a1961df83407
```

The launcher embeds both public keys. Rotating a key requires publishing a new signed launcher with
the replacement anchor; clients cannot switch anchors from a registry document alone. Never commit
a private key.
