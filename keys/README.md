# Official registry, revocation and module keys

`official-registry-public.pem` verifies the official registry index and every child registry.
`official-revocation-public.pem` verifies `revocations.json`. `official-module-public.pem` is the
module publisher anchor: it verifies module manifest signatures and the detached
`recipe-packs/index.sig` feed signature. The matching private keys are held outside this
repository; they are distinct from the launcher update and registry keys.

Registry public SHA-256:

```text
f65aea61b6f1f772811a6b1766f0f3ec73e01d98f9007e5d9cd6e03dfb5a074f
```

Revocation public SHA-256:

```text
510f1198f126f43580e2077a1b09242e563329baaf84c099c941a1961df83407
```

Module anchor SHA-256 (normalized public PEM):

```text
6d5a2a4fbd0c2f906949a73f08bf959bc15a1f64de37a50506132a61b389fe38
```

The launcher embeds all three public keys. Rotating a key requires publishing a new signed launcher
with the replacement anchor; clients cannot switch anchors from a registry document alone. The
recipe-pack feed is signed with the module key, so no additional secret is required to publish the
registry. Never commit a private key.

