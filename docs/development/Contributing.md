# Contributing

## Versioning

Version control (git) only tracks the software is. Versioning here follows
standard [semver](https://semver.org/) practices.

The repository is therefore focusing only on the software part. However, the
hardware changes too and needs to be versioned. Although this is not tracked
with git, different hardware revisions are structured in folders under
`hardware/` instead.

Hardware versioning follows the scheme `RevX.Y`, where `X` is similiar to a
major version bump, i.e. incompatible changes or significant redesigns, and
`Y` is similiar to a minor and patch version bump, i.e. backwards-compatible
changes, small but optional features, fixes, etc. The first version `0.1` may
not have the `Rev` (short for *revision*) prefix.

## Hardware Development

n/a

## Software Development

### 1. Cross-Compilation

The Raspberry Pi Zero 2 W's target triplet is `aarch64-unknown-linux-gnu`, i.e.
64-bit ARM, with the GNU C toolchain.

Obviously, you could cross-compile natively on your host system by adding the
target (`rustup target add ...`) and installing the necessary C toolchain for
your host OS.

But a more convenient and zero-setup way is [`cross`](https://github.com/cross-rs/cross),
which does all of that automatically. It automates this process and removes the
hurdles when dealing with various toolchains, especially on non-Linux machines.
Only prerequisite is having Docker or Podman installed and running.

Simply run

```bash
cross build --target aarch64-unknown-linux-gnu --release
```

to get a binary at `./target/aarch64-unknown-linux-gnu/release/leckerli`.

The `cross` CLI signature is identical to `cargo`, (e.g. `cargo build` and
`cross build`). For more details, refer to the
[`cross` documentation](https://github.com/cross-rs/cross).
