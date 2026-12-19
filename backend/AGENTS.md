### Python Typing

- Write Python code with strict static typing.
- All new Python modules must pass BasedPyright strict checks.
- Explicitly annotate function parameters and return types, excluding self and cls.
- Prefer type inference for local variables when precise.
- Explicitly type complex containers and module boundaries.
- Reuse existing types and data models.
- Prefer object over Any for genuinely unknown inputs.
- Narrow types through appropriate runtime checks.
- Use TypedDict, dataclasses, Protocol, and type aliases where they improve clarity and correctness.
- Avoid Any, Unknown, unnecessary casts, and type-checking suppressions.
- Use modern typing syntax compatible with the project's supported Python versions.
- Preserve runtime behavior when improving annotations.
- Fix type errors at their source.
- Do not weaken type-checking rules or introduce unnecessary runtime checks solely to satisfy the checker.
- Leave modified code better typed than before.
- Resolve all newly introduced type diagnostics.

### Python Verification

After modifying Python code, run the project's formatting, linting, static type checking, and relevant tests.

Resolve newly introduced failures before completing the task.

Run `uv run --locked python verify_local.py --python` from `backend/`. Append pytest paths for targeted runs. The gate checks new and migrated files in full and compares legacy diagnostics against `HEAD` or `PYTHON_CHECK_BASE`. Add completed migrations to `MIGRATED` in `check_python.py`.
