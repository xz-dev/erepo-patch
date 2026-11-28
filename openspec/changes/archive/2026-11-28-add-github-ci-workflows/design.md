## Context

`pyproject.toml` declares Python 3.10+, uses setuptools to build a wheel, exposes the `erepo-patch` console script, and bundles the Portage hook. The existing Gentoo integration smoke test requires a Gentoo host and `bwrap`; normal package installation does not require Portage.

## Goals / Non-Goals

**Goals:** Give pushes and pull requests two independent checks: package installability on each supported CPython minor and consistent Ruff linting and formatting.

**Non-Goals:** Publish wheels, install Portage on Ubuntu, change branch protection, or expand application test behavior.

## Decisions

- Follow `numlockw` with separate install and lint workflows. Use `ubuntu-latest` and Python 3.10 through 3.14, omitting the reference project's unsupported Python 3.9. Use `python -m pip install .` and execute `erepo-patch --help` from the runner temporary directory to exercise the installed console script, not imports from the checkout.
- Run `ruff check` and `ruff format --check --diff` with the same pinned Ruff version. Set the project Python baseline to 3.10 and select the focused `E4`, `E7`, `E9`, and `F` rule set explicitly; the only existing lint fix is an unused import. Normalize formatting once, rather than suppressing the format gate or adding a broad set of lint exemptions.
- Use only `push` and `pull_request`, read-only contents permission, no persisted checkout credentials or secrets, and pin action revisions to commits. No workflow publishes artifacts or touches Gentoo host state.

## Risks / Trade-offs

- A formatting pass touches both production and test code → compare Python ASTs before and after, allowing only the unrelated unused import removal, then rerun unit tests.
- A green install smoke does not verify Portage runtime integration → keep the documented Gentoo smoke test separate. Validate the workflow syntax locally and exercise equivalent installation commands for every matrix entry.
