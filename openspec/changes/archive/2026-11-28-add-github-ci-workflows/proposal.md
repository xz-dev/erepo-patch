## Why

The repository has no GitHub Actions checks, so a change can break installation on a supported Python version or introduce errors that Ruff could catch before review. Adopt the two-workflow pattern used by [`numlockw`](https://github.com/xz-dev/numlockw/tree/master/.github/workflows).

## What Changes

- Run installation smoke checks on pushes and pull requests across Python 3.10–3.14, invoking the installed `erepo-patch` command outside the checkout.
- Run Ruff lint and format checks on pushes and pull requests. Fix the existing unused import and normalize formatting once, without changing behavior.
- Do not add automatic releases, secrets, or Gentoo integration tests on Ubuntu runners.

## Capabilities

No product capability changes. These workflows verify installation and source quality without changing the CLI, package interfaces, or Portage behavior.

## Impact

Adds two workflows under `.github/workflows/`, configures Ruff for the supported Python baseline, and updates contributor verification instructions. Runtime dependencies are unchanged.
