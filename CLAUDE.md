# Rules for working in this repo

Personal context and extra rules: @profile/CLAUDE.personal.md

## Hard rules
- The resume source folder named in profile/CLAUDE.personal.md is READ-ONLY.
  Never create, edit, move, rename, delete or chmod anything inside it, by any
  tool or shell command. All derived files go under `profile/` or `data/`.
- Never read or print `.env`, `secrets/`, `.browser-profile/`, or any password,
  App Password, token or cookie. If a secret is needed, ask the owner to type it.
- Never run `python -m job_scout.runner.run` WITHOUT `--dry-run` unless the
  owner explicitly says "go live" in this session.
- Never set RUNNER_AUTO_APPROVE_DISCOVERED=1 or RUNNER_AUTO_APPROVE_TOP>0.
- Never invent resume content. Every fact in any generated resume, essay or
  cover letter must trace to `profile/cv.md` (the master resume).
- Never commit `profile/`, `data/`, `secrets/`, `runs/`, `.env`,
  `.claude/settings.local.json`. This repo is PUBLIC: never put personal
  details (names, paths, visa status, company lists) in committed files,
  tests or commit messages. Check `git status` and `git diff --staged`
  before every commit.

## Security conventions (from the security-hardening commit)
- Decide whether a URL is an ATS ONLY with `job_scout/ats_hosts.py`
  (`ats_for`, `hostname`, `suspicious`). Never use substring host checks.
- Every subprocess / browser launch must pass `env=config.child_env()`.
  Any new secret env var must be added to `config.SECRET_KEYS`.
- Workday credentials are typed only after `_require_host(page, host)`.

## Working style
- Plan first for anything touching more than 2 files. Show the plan, wait.
- Keep changes small and in the repo's existing style (stdlib where the file
  is stdlib-only; no new heavy dependencies without asking).
- Add tests under `tests/` (pytest) for every new module. Run them.
- After a change, run the relevant `--dry-run` command and show the output.
- Commit after each completed prompt with a clear message.
