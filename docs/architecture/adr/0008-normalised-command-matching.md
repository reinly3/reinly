# ADR-0008: Deny and approval rules also match normalised shell commands

- **Status:** Proposed (Phase 18, PR for 18.1/18.4/18.5). Needs approval at the security review.
- **Date:** 2026-12-22
- **Deciders:** to be confirmed by the security reviewers
- **Schedule task / related:** 18.4, 7.1.5, ADR-0007, threat T-05, `docs/security/threat-model.md`

## Context

ADR-0007 says a rule's `commands` patterns are RE2 regexes over the command text. The agent writes that text. The prompt-injection resilience tests (18.4) found that the default pack's `deny-destructive-root` rule matched `rm -rf /` but not these equivalent commands:

- `/bin/rm -rf /`;
- `echo hi` followed by a newline and `rm -rf /`;
- `rm -rf "/"`, `rm -rf /.` and `rm -rf //`;
- `$(rm -rf /)` and `` `rm -rf /` ``;
- `sh -c 'rm -rf /'`;
- `env rm -rf /`, `nice -n 10 rm -rf /` and `sudo -u root rm -rf /`;
- `\rm -rf /` and `r''m -rf /`.

None of these was auto-approved, because the risk engine still scored them HIGH. But each one became an approval request instead of a block. An approver in a hurry could approve it (T-09, approval fatigue).

Patching each rule's regex can't solve this: every administrator's own deny rules would have the same gap.

## Decision

1. **The shell parser becomes one shared module.** `actions/shell.py` is used by the risk engine and by the policy engine.
   - It splits a command into simple commands the way a shell would. Newlines, backticks and `$( )` count as separators.
   - It produces a **normalised form** of each simple command:
     - the program's basename, after environment assignments and wrappers, with privilege tools kept as a leading `sudo`;
     - quotes and escapes removed;
     - absolute paths tidied, and `${HOME}` written as `$HOME`;
     - code passed to `sh -c` normalised the same way, up to 2 levels deep.
2. **`deny` and `require_approval` rules** match `commands` against the raw text **or** any normalised command.
3. **`allow` rules** match the raw text only. Normalising can make the rules that restrict an action match more often. It can never widen what an allow rule permits: an allow for `^git status$` does not allow `LD_PRELOAD=evil.so /usr/bin/git status`.
4. The default pack's root-delete pattern also accepts long options (`--no-preserve-root`), `--recursive`, `$HOME/`, and `/` anywhere in the argument list.

## Options considered

| Option | Pros | Cons |
|---|---|---|
| **Normalised forms for deny/approval (chosen)** | Every existing and future deny rule gets the protection; no change to the policy format; allow semantics unchanged | Normalisation is an approximation of a shell, so it can over-match (deny something harmless). That is the safe direction |
| Fix only the default pack's regexes | Smallest change | Admins' own rules keep the gap; regexes become unreadable |
| Structured command matching (`program: rm`, `args_contain: /`) | Precise | A new policy-format feature, a schema change and a Cedar mapping. Possible later; doesn't fix existing regex rules |
| Leave it to risk scoring | No change | Destructive commands reach a human instead of being blocked |

## Consequences

- A deny or approval rule can now match commands that its author's regex alone would not. Policy simulation (`/v1/policies/simulate`) shows this, because it uses the same engine.
- Existing tenants keep their stored default-pack version. **The stronger root-delete pattern only reaches a tenant that re-imports the default pack.** The parser and engine change applies to every tenant immediately.
- `scripts/validate_design.py`'s reference evaluator matches raw text only. Cases that need normalisation are tested in `backend/tests/unit/test_shell_evasion.py`, not in `policy-tests.yaml`.
- `08-policy-language.md` needs a short section on this once the ADR is accepted.
