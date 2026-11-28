## 1. Install workflow

- [x] 1.1 Add the push and pull-request installation workflow with Python 3.10–3.14 and a smoke check of the installed console script outside the checkout. Run the install and help commands in an isolated environment for every matrix version.

## 2. Ruff workflow and baseline

- [x] 2.1 Configure Ruff for Python 3.10, remove the unused import and normalize the source and test files. Compare ASTs against the baseline with only that import removed; run the unit tests.
- [x] 2.2 Add the push and pull-request Ruff workflow, using one pinned Ruff version for lint and format. Document the equivalent local commands and verify both checks pass from the repository root.

## 3. Workflow validation

- [x] 3.1 Validate both workflow files with `actionlint` and the change with `openspec validate add-github-ci-workflows --strict`. Verify permissions are read-only and there are no publishing steps.
