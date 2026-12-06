# Optional host checks for tied Builder candidates

Generic smoke scores can tie when several approaches satisfy the same ordinary regression suite. An operator can configure a small public check for one milestone by setting `WORK_CHECKS_DIR` on the host. There is no API for submitting a comparator command or selecting a test path.

Place a root-owned descriptor named `<scope>.json` and a root-owned `test_acceptance_*.py` in that directory. Neither the directory nor the files may be group-writable, world-writable, or symlinks. An example descriptor follows.

```json
{
  "version": 1,
  "project": "agent-harness",
  "work_key": "literal-wire-proof",
  "scope": "<24 hex characters>",
  "base_ref": "<exact pinned Git revision>",
  "test_file": "test_acceptance_observed_status.py"
}
```

The scope is computed by the existing `swarm.evolution.scope_for` function from the exact project, milestone title, and milestone acceptance text. The check must bind the real active campaign work key and pinned parent. Use a minimal public assertion that captures the particular decision the generic smoke gate misses. Keep independent held-out tests separate.

The app runs the same check against the freshly checked out parent and then each tied candidate. The parent must actually fail an assertion. At least one test must execute, with no skipped cases, import errors, or setup errors. A qualifying candidate must pass. If there's no matching contract the old tie-break applies. If a configured contract cannot run or does not distinguish the parent, the run visibly stops on selection infrastructure. If none of the tied candidates pass, the campaign can use its normal bounded repair path. The app records per-candidate execution counts and a digest of the chosen check, never raw output.

Checks require local, unprivileged Bubblewrap namespaces and the service's installed Python and pytest. The candidate and operator test are mounted read-only, with a private environment and network namespace. Checks do not receive service environment variables, access to its home, or host release credentials. They run before the independent Red, medium/full validation, and publication approvals, which are still required. They do not authorize deployment.
