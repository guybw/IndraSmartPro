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

mutmut 3.10.0, 2026-12-07, 2325 mutants, run against the 1.2.0 code
(commit 847c60b) before the setup, switch, translation and report changes
were added, so `reports.py` is not in the table. A mutant counts as caught
when a test failed or the run timed out on it (the stub server waits on a
request the mutant never sends correctly). The two `astimezone(None)`
mutants below were killed after this run and are still counted as
survivors here.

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

The 289 survivors were each read. Two were behaviours a test should pin
and are now killed (see the first item); none of the rest is:

- **`astimezone(None)` in place of `astimezone(UTC)`** in
  `statistics._floor_to_hour` and `sessions._as_time`. Not equivalent: it
  converts to the host's zone, which only matches UTC while the test
  process runs in UTC. In a half-hour zone it floors to the wrong UTC hour
  (25 of the 56 tests in `test_statistics.py` failed with the mutant and
  `TZ=Asia/Kolkata`, none with `TZ=UTC`). Killed by the
  `..._whatever_the_host_time_zone` tests, which run under the
  `host_in_a_half_hour_zone` fixture.
- **Log messages** (most of them). `_LOGGER` text and arguments; changing
  them changes no behaviour.
- **Endpoint labels in error text on paths no test reaches through HTTP.**
  The legacy getters' `name` only appears when a request fails at the
  network level. The read-only endpoints' labels are pinned
  (`test_a_failed_read_names_its_endpoint`).
- **Equivalent mutants.** HTTP methods and header names in another case
  (`requests` and HTTP treat them the same); `date(year, month, 2)` in place
  of day 1 as a validity check; extra base64 padding, which the decoder
  ignores; `retry + 2` or `retry - 1` in place of `retry + 1`
  (any non-zero retry behaves alike); a placeholder value in a dict used as
  a set; initial values that are overwritten before use; `self.devices`,
  which nothing reads; `_save_token`'s token check, which is only reached
  after a refresh has set a token.
- **The arguments to `statistics_during_period`** in `statistics.py`, also
  equivalent. With the statistic id set replaced by `None` the recorder
  returns every statistic, still keyed by id, so `.get(statistic_id)` reads
  the same rows ("If statistic_ids is omitted, returns statistics for all
  statistics ids"). The period only changes the result for `"day"`,
  `"week"`, `"month"`, `"year"` (which realign the range) and `"5minute"`
  (which picks the short-term table); any other string reads the hourly
  table as `"hour"` does. Checked in the recorder source of the Home
  Assistant 2026.8 test harness, not in 2026.12.
- **Home Assistant defaults.** A form's `step_id` (it defaults to the
  current step), an empty form's `data_schema`, and the title of an options
  entry (discarded).
- **Exception messages for `UpdateFailed` and `ConfigEntryAuthFailed`**,
  which only reach the log.
