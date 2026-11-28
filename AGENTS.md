# AGENTS.md — Codex Workspace Rules for This Project

This repository is co-developed by **Antigravity** (scouting, full-stack build, sealed external benchmarks, live browser QA, acceptance, release) and **Codex Desktop / Codex** (independent audit-and-fix, read-only audit, or optional backend build).

## Ownership Boundaries
- **Audit-and-Fix Mode (Default when invoked via `docs/CODEX_AUDIT_PROMPT.md`)**: Inspect the whole repository and directly fix verified bugs, contract mismatches, security gaps, UX/motion defects, and tests; document all verified fixes, commands, and remaining risks in `docs/AUDIT_AND_TEST_REPORT.md`. Remove temporary audit artifacts (such as `.cache/audit/` browser profiles) before hand-back.
- **Backend Build Mode (Optional Parallel Mode)**: Only create or modify files under `backend/` and `tests/backend/`. Do NOT modify `frontend/` unless explicitly instructed.
- **Read-Only Audit Mode**: When `docs/CODEX_AUDIT_PROMPT.md` specifies read-only review, do NOT edit source code; write findings only to `docs/AUDIT_AND_TEST_REPORT.md`.

## Engineering Standards
1. **Upstream Compatibility & Baseline Immutability**: NEVER modify `backend/upstream_baseline/` (Git blob SHA-1s must remain byte-for-byte identical to the pinned upstream commit, including upstream line endings). Keep 100% backward compatibility with upstream tests, preserve upstream copyright in `LICENSE`, and bundle an unmodified `upstream_baseline` comparison path alongside enhanced modes.
2. **Strict Contract Adherence**: Follow `docs/API_CONTRACT.md` verbatim for routes, schemas, status codes, and error payloads. Export the live schema to `backend/docs/openapi.json` so frontend contract tests stay in sync.
3. **Zero Hardcoded Secrets or PII**: Never embed API keys, tokens, personal emails, phone numbers, local proxy settings, real names, or absolute local drive/user home paths. Use environment variables documented in `.env.example`.
4. **CPU-Only Deterministic Quality**: All backend tests (`pytest`) must run 100% locally on CPU without paid external LLM APIs, and pass `ruff` + `mypy --strict`. Never hardcode benchmark fixtures to pass tests.
5. **Security Baseline**: Validate all inputs, sanitize file paths against traversal, enforce safe CORS defaults, avoid ReDoS-prone regexes, and handle errors without leaking stack traces in production responses.
