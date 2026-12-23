A new project resolves its backend at the dependency cutoff of the Keelstone release, so it gets
the versions the release was tested with, whatever the day; the lock no longer holds later
updates back. Projects generated with Pydantic Deep start again (`pydantic-ai-harness` is kept
below 1.0), and Copier refuses Pydantic Deep with ARQ, whose backend could not be installed.
