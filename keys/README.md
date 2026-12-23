# Official registry, revocation and module keys

`official-registry-public.pem` verifies the official registry index and every child registry. `official-revocation-public.pem` verifies `revocations.json`. `official-module-public.pem` is the module publisher anchor: module manifest signatures and the detached `recipe-packs/index.sig` feed signature. Private keys are held outside this repository and are distinct from launcher update and registry keys.

```text
Registry public SHA-256:   a22393037c961f0c3066d21d07c73ad275f1a38e30c1a3b7bdc5b245454e7f6f
Revocation public SHA-256: 1531b7d1a51d3df8b67071f4dfff87ff09b58015958d49f3fec1e940febda11e
Module anchor SHA-256:     4d441e2f5f99e67aac00bc0c2cc6d7c5573899c7ac80a1c6434cac9a93ee5dca
```

The launcher embeds all three public keys. Rotating a key requires publishing a new signed launcher with the replacement anchor; clients cannot switch anchors from a registry document. The recipe-pack feed uses the module key, so publishing the registry needs no additional secret. Never commit a private key.
