# Official release key

`official-registry-public.pem` verifies the official registry index, every child registry and every
official module manifest. The matching private key is held outside this repository.

SHA-256 of this PEM:

```text
f2c4b8bea365d725fddfa185b2466dc55281ebb6a34c23ceefbcb6b819f30f4e
```

The launcher embeds the same public key as its default anchor. Rotating the key requires publishing
a new signed release and shipping a launcher build with the replacement anchor; clients cannot
switch anchors from a registry document alone. Never commit the private key.
