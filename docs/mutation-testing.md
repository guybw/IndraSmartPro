# Mutation testing

Line coverage shows which code the tests run. Mutation testing shows whether
they would notice it changing: [mutmut](https://github.com/boxed/mutmut)
makes small edits to the code (a `>` becomes `>=`, a string changes, an
argument becomes `None`) and runs the tests against each one. A mutant the
tests still pass on is a change nobody would catch.

It is run by hand, not in CI: a full run takes 20-25 minutes.

## How to run it

mutmut copies the code it mutates, so run it in a throwaway worktree and
never commit its configuration.

```sh
git worktree add --detach ../indra-mutation HEAD
cd ../indra-mutation
# swagger_coverage parses api.py's source, which mutmut rewrites.
rm tests/test_swagger_coverage.py
cat > setup.cfg <<'EOF'
[mutmut]
source_paths =
    custom_components/
only_mutate =
    custom_components/indra/sessions.py
    custom_components/indra/statistics.py
    custom_components/indra/history_services.py
    custom_components/indra/command_services.py
    custom_components/indra/entry_lookup.py
    custom_components/indra/coordinator.py
    custom_components/indra/config_flow.py
    custom_components/indra/api.py
pytest_add_cli_args_test_selection =
    tests/
also_copy =
    pytest.ini
    docs/
    scripts/
EOF
pip install mutmut          # into the same venv as requirements_test.txt
mutmut run --max-children 6
mutmut results              # the mutants that survived
mutmut show <mutant name>   # the edit one of them made
cd - && git worktree remove --force ../indra-mutation
```

`source_paths` is the whole package, so the modules the mutated ones import
are copied too; `only_mutate` limits mutation to the business logic.
mutmut 3 names this `source_paths`; older releases called it
`paths_to_mutate`. `--force` is needed on removal only because of the
deleted test file and `setup.cfg`.

## Latest scores

mutmut 3.10.0, 2026-12-07, 2325 mutants. A mutant counts as caught when a
test failed or the run timed out on it (the stub server waits on a request
the mutant never sends correctly).

| Module | Before | After |
|---|---|---|
| `api.py` | 605 / 872 (69%) | 710 / 872 (81%) |
| `command_services.py` | 156 / 172 (91%) | 171 / 172 (99%) |
| `config_flow.py` | 111 / 166 (67%) | 127 / 166 (77%) |
| `coordinator.py` | 195 / 302 (65%) | 244 / 302 (81%) |
| `entry_lookup.py` | 27 / 29 (93%) | 29 / 29 (100%) |
| `history_services.py` | 43 / 57 (75%) | 57 / 57 (100%) |
| `sessions.py` | 330 / 431 (77%) | 416 / 431 (97%) |
| `statistics.py` | 270 / 296 (91%) | 282 / 296 (95%) |
| **Total** | **1737 / 2325 (75%)** | **2036 / 2325 (88%)** |

## What still survives, and why it is left

The 289 survivors were each read. None is a behaviour a test should pin:

- **Log messages** (most of them). `_LOGGER` text and arguments; changing
  them changes no behaviour.
- **Endpoint labels in error text on paths no test reaches through HTTP.**
  The legacy getters' `name` only appears when a request fails at the
  network level. The read-only endpoints' labels are pinned
  (`test_a_failed_read_names_its_endpoint`).
- **Equivalent mutants.** HTTP methods and header names in another case
  (`requests` and HTTP treat them the same); `date(year, month, 2)` in place
  of day 1 as a validity check; extra base64 padding, which the decoder
  ignores; `astimezone(None)` in place of UTC, identical while the test
  process runs in UTC; `retry + 2` or `retry - 1` in place of `retry + 1`
  (any non-zero retry behaves alike); a placeholder value in a dict used as
  a set; initial values that are overwritten before use; `self.devices`,
  which nothing reads; `_save_token`'s token check, which is only reached
  after a refresh has set a token.
- **Not yet explained: the arguments to `statistics_during_period`** in
  `statistics.py` (the statistic id set and the `"hour"` period). The
  import tests pass with them changed; why the recorder still returns the
  same rows has not been looked into.
- **Home Assistant defaults.** A form's `step_id` (it defaults to the
  current step), an empty form's `data_schema`, and the title of an options
  entry (discarded).
- **Exception messages for `UpdateFailed` and `ConfigEntryAuthFailed`**,
  which only reach the log.
