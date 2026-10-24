# xeet — Agent Context

xeet is a YAML/JSON-driven **test orchestrator**: it reads a declarative
config describing tests, builds a tree of tests -> phases -> steps,
executes them, and reports results. It is not a test framework for one
language — it orchestrates arbitrary external commands (and its own step
types) as "tests".

Packaged as `xeet` (PyPI), entry point `xeet.__main__:xrun`
(`pyproject.toml`). Python >=3.11. Linux is the only supported platform
(other POSIX based systems might work, but aren't supported). Key deps:
`pydantic>=2.9` (all models/validation/schema generation), `pyyaml`,
`jsonpath-ng` (config references), `rich` (console output), `argcomplete`.

CLI surface (`src/xeet/args.py`): `run`, `list`, `groups`, `info`,
`dump {test,schema,config}`.

## Architecture

Layers, dependencies flow one way:

```
args.py -> cli.py -> core/api.py -> core/driver.py -> core/test.py -> core/step.py
(argparse)  (actions)  (thin facade)   (_XeetDriver)     (Test/Phase)    (Step ABC)
                                             |                                ^
   pr.py / log.py (output + logging)        |                          steps/{exec,dummy}
   reporters/ (EventReporter impls) <--------+---- core/events.py (EventNotifier)
   common.py (XeetVars, validators, filters)
```

| Module | Role |
|---|---|
| `core/conf.py` | YAML/JSON load, `XeetConfModel`, recursive `include` merge with loop detection |
| `core/driver.py` | `_XeetDriver` — builds all `Test`s, resolves test inheritance, filters by criteria, drives iterations (distributing tests to `_TestRunner` worker threads via `_TestsPool`, synchronizing on shared resource pools). `xeet_driver()` is `@cache`d on `XeetSettings.__hash__` (= config file path) — clear/bypass the cache if a config is rewritten and re-driven within the same process |
| `core/test.py` | `TestModel` (pydantic) + `Test` runtime + `Phase`; phase status logic |
| `core/step.py` | `StepModel` + `Step` base class — the step plugin contract |
| `core/result.py` | Result tree: `RunResult -> IterationResult -> MtrxResult -> TestResult -> PhaseResult -> StepResult`, all `MeasuredResult` (timed via the `@time_result` decorator). `MtrxResult.fixture_results` holds `FixtureResult`s (setup/teardown `PhaseResult`s, fixture referenced by name) |
| `core/events.py` | Observer pattern — `EventNotifier` fans out to `EventReporter`s |
| `core/__init__.py` | `RuntimeInfo` — holds cwd/dirs/xvars/notifier/iteration state; `TestsCriteria` (test selection filter) |
| `core/resource.py` | `ResourceModel`, `Resource`, `ResourcePool` — in-memory resource allocation pool (FIFO or by name) |
| `core/matrix.py` | `Matrix`, `MatrixModel`, `MatrixPermutation` — cartesian product permutation generator |
| `core/fixture.py` | `FixtureModel`, `Fixture` — named setup/teardown step lists defined under `settings.fixtures`, run by the driver around each permutation's tests |
| `core/condition.py` | `Conditions` — a test's `run_if` list: commands (exec steps) whose return codes tell whether it runs; `ConditionsVerdict`; `ConditionModel` (schema only) |
| `core/step.py` (`StepOwner`) | Protocol for whatever owns and runs steps (`Test`, `Fixture`, `Conditions`): steps, phases and reporters may only use `step.owner`/`phase.owner` through it |
| `core/watchdog.py` | `Watchdog` — keeps a time limit for a phase or a step: when the limit is up it stops its target with a `StopSequence`; `StepTarget` adapts one step to a stop target |
| `core/stopper.py` | `StopSequence` — two-phase (soft, then hard) stop of the running steps of tests, fixtures and conditions |
| `steps/exec_step.py`, `steps/dummy_step.py` | The two built-in step types |
| `reporters/` | `ConsolePrinter` (normal run output), `ConsoleDebugPrinter` (`--debug`), `JunitReporter` (`--junit FILE`) |

### Execution flow

`xrun` -> `run_tests` -> `xeet_driver(settings)` -> validate required
fixtures -> for each iteration -> for each global matrix permutation ->
conditions pass -> fixtures setup pass -> for each test -> dependencies ended
-> obtain resources (defer if busy) -> `Test.run()` -> `setup()` -> three phases
(`pre`/`main`/`post`) -> per step `Step.run()` -> release resources ->
fixtures teardown pass.

Fixtures (`_XeetDriver._setup_fixtures`/`_teardown_fixtures`, driver
thread, sequential): only fixtures required by tests that will run (not
skipped); set up in `settings.fixtures` definition order,
torn down in reverse. Setup phase (output dir
`@fixtures/<name>/su0`) stops on error; failure => requiring tests
`NotRun/FixtureErr` (via `_TestsPool.blocked`). A fixture whose requiring
tests are all blocked is skipped. Every activated fixture is torn down
(`td0`, **not** stop-on-error); teardown failure is a warning only.
Undefined/invalid required fixtures raise before the run starts.
`--no-fixtures` (`XeetRunSettings.fixtures`) skips both passes.

Conditions (`_XeetDriver._check_conditions`, driver thread, sequential, before
the fixtures pass, once per matrix permutation): a test with `run_if` gets a
`Conditions` object (built on first use, cached in `test_conditions`) that runs
each condition as an exec step of a `condition` phase (output dir `cnd<N>`, in
the test's output dir), in the test's variables scope. Return code `0` = holds,
`1` = doesn't (`Skipped` with the `reason`), anything else or a step that
didn't complete = `NotRun/TestErr`; a condition that can't be built or set up
is `NotRun/InitErr`. The first one that doesn't hold decides. The result is a
`ConditionsVerdict` in `_TestsPool.conditions`, which the runner turns into
the test's result (`TestResult.cond_res` has the condition steps' results). A
test whose conditions didn't hold doesn't count as a user of its fixtures
(`_setup_fixtures`), and doesn't obtain resources (`_TestsPool._next_test`).
`skip` wins (its conditions aren't checked) and so does a test's own `error`.
`ConditionModel` exists for the schema only: descriptors are validated as exec
steps, with the `reason` taken out first and `REJECTED_FIELDS` refused.

Time limits (`core/watchdog.py`): one mechanism for phases and steps. A
`Watchdog` is a thread that waits for the limit, then runs
`StopSequence([target]).finish()`; its owner must `cancel()` it once the target
is idle (cancel joins the thread, which can be inside the stop sequence: call
`Step._idle.set()` first, as `Step.run()` does, or it waits for the escalation).
`cancel()` returns whether the limit was up, and a timeout only counts if the
target did not complete (a late firing is harmless). Steps: `StepModel.timeout`
(any step type, resolved in `Step.setup()` by `common.timeout_value()`);
`Step.run()` arms the watchdog and sets `StepResult.timeout_period`. Phases:
`TestModel.pre_run_timeout`/`run_timeout`/`post_run_timeout` (inherited through
`TestModel.timeout_setting`, where an explicit null is "no limit"), resolved in
`Test.setup_steps()` (`_phase_timeout`: the test chain, then
`settings.xeet.default_<name>`, then the built-in, only 300 s for post) into
`Phase.timeout`; `Test._run_phase` arms `Phase.start_watchdog()` and sets
`PhaseResult.timeout_period`. `PhaseResult.timed_out` covers both. Results:
pre => `NotRun/PreTestTimeout`, main => `Failed/Timeout` (so `expected_failure`
excuses it), post => notice only (`post_run_status`); a stop request
(`Test.stop_requested`) wins over a timeout. `Phase.stop()` flags every step
of the phase, so the steps that didn't start don't start. Fixture and condition
steps get the step timeout through the same `Step.run()`.

Dependencies (`TestModel.depends_on`, a list of names or `DependencyModel`
with `require` passed|completed; inherited as a whole list, `[]` clears):
`_XeetDriver._resolve_dependencies` runs once, after all the tests are built,
and fills `Test.dependencies` (`Dependency(target, require)`) with the tests
that the names stand for: a test with a matrix stands for all its permutation
tests, `name:N` for one. A bad dependency (unknown, abstract, a matrix without
permutations, self, a cycle: `_mark_dependency_cycles`, iterative DFS, the
error names the cycle) is a `Test.error`, so `NotRun/InitErr`; what depends on
such a test is not an error, it just doesn't run. `_XeetDriver.run` adds the
dependencies of the selected tests (`_with_dependencies`; 'allowed' is
`fetch_tests` with names, fuzzy names and include groups cleared, so exclusions
keep working) unless `XeetRunSettings.deps` is false (`--no-deps`).
`_TestsPool` schedules by them: `_dependencies_ended` is checked in
`_next_test` before the resources, and once all the dependencies in the run
ended it decides a `_DependencyVerdict`, kept in `dep_verdicts` for the runner
(`_TestRunner._test_result`): a dependency that isn't `Passed` => `NotRun/
DependencyFailed` (a failing one wins over an excluded one, which wins over a
skipped one); a skipped one => `Skipped`; `completed` ones only order. A
dependency that isn't in the run is 'excluded' (NotRun), or ignored with
`pool.ignore_missing_deps`. Tests that won't run anyway (`_wont_run`, `skip`)
don't wait. The runner reports every handed out test with
`pool.test_ended(name, status)` on every exit path (`running` counts the tests
handed out, and `finished` holds their statuses), after `on_failure`, so that a
failure that aborts the run is seen before its dependents are handed out.
Safety net: when nothing can be handed out and `running == 0`,
`_give_up_on_dependencies` gives the waiting tests a `NotRun/DependencyFailed`
verdict instead of letting the runners wait for ever. `_failed()` ignores
`DependencyFailed` (a consequence), so it can't trigger `--fail-fast` or
`abort_on_failure`.

Phase semantics (`core/test.py`, `Test._exec_phase`):
- `pre` (output dir `pre0`, stop-on-error) — failure => test
  `NotRun/PreTestErr`
- `main` (output dir `stp0`, stop-on-error) — failure => `Failed`;
  incomplete => `NotRun/TestErr`; honors `expected_failure`
- `post` (output dir `pst0`, **not** stop-on-error) — failure only sets
  `post_run_status` plus a warning, it does not fail the test

A stop request (`Test.stop()`, e.g. Ctrl-C) applies to `pre` and `main`
only: their steps are stopped and the test ends `NotRun/Stopped`. `post`
(`Phase.stoppable` is false) still runs, as it is a cleanup. `Step.run()`
refuses to start a step of a stoppable phase once its owner was stopped,
so every step type honors a stop, even one that arrived before the steps
were built.

Exit code contract (`cli.py:run_tests`): `0` ok, `+1` if any test failed,
`+2` if any test didn't run (an aborted run reports the tests it never
started as `NotRun/Aborted`) => `3` means both happened.

Run control (`core/driver.py`):
- One `_RunAbort` per run (an event plus the reason of the first request),
  shared by `_XeetDriver`, `_TestsPool` and the `_TestRunner` threads.
  `_XeetDriver._request_abort(reason)` sets it, wakes runners waiting for
  resources and asks the tests in progress to stop. Once set, no new test,
  matrix permutation or iteration is started. The SIGINT and SIGTERM
  handlers (`_stop_runners`, `_term_runners`) call it through `_interrupt`:
  only the first interrupt requests the abort, the next ones skip the
  teardowns. `--deadline` is a `Timer` that calls it, without the
  skipping; the run cancels and joins it on the way out, so a late
  callback can't abort the next run. Anything else that must end a run
  early should request the same abort (with a reason), not add another
  flag.
- A failed test can end the run early (`_XeetDriver._on_test_failure`, called
  by the runners): `--fail-fast` requests the abort without stopping the
  tests in progress, which end on their own, unless an interrupt stops them
  (`_stop_running` asks them once per matrix permutation). A test's
  `abort_on_failure` aborts only its matrix permutation: `pool.prmttn_abort`,
  a `_RunAbort` that `pool.reset()` recreates for every permutation, stops
  the handing out and the tests in progress, and
  `_add_prmttn_aborted_results` reports the rest as `NotRun/Aborted`, with
  the reason also in `MtrxResult.abort_reason`.
- `Test` and `Step` objects are reused by every permutation and iteration,
  so a runner resets a test's stop (`Test.reset_stop`) when it takes it, and
  drops its reference to it when it ends, so no stop reaches a test that
  isn't running.
- Stopping is two-phase (`core/stopper.py:StopSequence`): all the running
  steps are asked to stop at once (a soft stop, which never waits, so it is
  fine in a signal handler; the targets are the tests in progress, the fixture
  in progress, and the conditions being checked); then a coordinator thread
  (not the handler: a fixture's step runs on the very thread the handler
  interrupts) forces the steps still running after their `stop_grace`. The
  grace periods overlap, so stopping N tests takes as long as the slowest, not
  the sum. Any caller that must stop running tests (deadline, timeout) should
  use it.
- `_XeetDriver.run` always restores the previous SIGINT and SIGTERM
  handlers and fires `on_run_end` once, also when a runner raised. The
  error propagates afterwards; a reporter failing in `on_run_end` is only
  logged then, so it can't hide that error.
- Selected tests that never started in an aborted run (in the current
  permutation, and in permutations and iterations not started, honoring
  `-p/-P`) are added to the results by `_add_aborted_results` as
  `NotRun/Aborted`, with the abort reason as their status reason. They
  exist in the result tree only, with no per-test events.
  `RunResult.abort_reason` is set, and the console summary shows a notice.

## Domain model — two inheritance systems (don't conflate them)

**Test inheritance** — `TestModel.base` names another *test*. Resolved in
`_XeetDriver._test_model` with loop detection. `TestModel.set_parent()`
stores a parent link; values are computed lazily via `variables()` and
`pre_run_steps()/run_steps()/post_run_steps()`, merged per
`*_inheritance: prepend|append|replace` (default `replace`).
`short_desc`/`long_desc`/`skip`/`expected_failure` are deliberately **not**
inherited.

**Step inheritance** — `StepModel.base` is a **JSONPath into the config
document** (e.g. `settings.common_steps.hello`, `tests[0].run[2]`),
resolved via `RuntimeInfo.config_ref()` -> `json_value()`.
`StepModel.set_parent()` eagerly copies unset attributes from the parent. A
step's `type` must match its base's type if both specify one. The one
exception to plain overriding is an exec step with `env_inheritance: merge`:
its `env` is merged over the parent chain's at setup time
(`ExecStep._expand_env`), since a base `env` may be a `$ref://` string.

## Variable system (`common.py:XeetVars`)

Two syntaxes, resolved through a scoped parent chain (`RuntimeInfo.xvars`
-> `Test.xvars` -> per-step `XeetVars`):
- `{name}` — string interpolation, recursive, `\{` escapes a literal
  brace, `{$ENV}` reads an OS environment variable (empty if unset;
  `{$ENV:r}` raises unless it is set and not empty)
- `$ref://name.path` — whole-value reference (preserves dict/list types,
  unlike `{}` which always stringifies)

System variables (prefix `XEET_`; user variables using this prefix are
rejected at validation time): `XEET_CWD`, `XEET_ROOT`, `XEET_OUT_DIR`,
`XEET_EXPECTED_DIR`, `XEET_TEST_NAME`, `XEET_TEST_BASE_NAME`,
`XEET_TEST_OUT_DIR`, `XEET_STEP_OUT_DIR`, `XEET_STEP_INDEX`,
`XEET_ITERATIONS`, `XEET_DEBUG`, `XEET_MATRIX_INDEX`, `XEET_MATRIX_COUNT`,
`XEET_MATRIX_PERMUTATION`, `XEET_FIXTURES_DIR`, and in
fixture steps only `XEET_FIXTURE_NAME`, `XEET_FIXTURE_DIR`. Fixture steps
resolve variables from `RuntimeInfo.xvars` (no test scope), so test
variables are unavailable to them by construction.

## Extension points

- **New step type**: subclass `Step` + `StepModel` (`core/step.py`);
  override `model_class()`, `result_class()`, `setup()`, `_run()`, and the
  details-reporting hooks (`_details_keys`, `_field_details_order`,
  `_detail_value`, `_printable_field_name`); register the pair in
  `steps/__init__.py:_XSTEP_CLASSES`. Step code can't be trusted: calls
  into it are guarded, so an unexpected exception ends the step as
  incomplete instead of killing the runner thread. `Step.run()` itself
  refuses to start after a stop request, and enforces the step's `timeout`
  (a base step field), which only needs the step to stop when asked. A step
  that runs something long
  overrides `_stop(hard_stop)`: called with `False` to ask it to stop, and
  again with `True` if it is still running after `stop_grace` (`ExecStep`:
  SIGTERM, then SIGKILL, to the command's whole process group, which it
  leads; the step ends only when the group is empty, and kills what is left
  after `stop_process_wait`, which is the grace). Both calls must
  return promptly (xeet does the waiting), be safe from another thread, and
  be a no-op on an idle step.
- **New reporter**: subclass `EventReporter` (`core/events.py`); append an
  instance to `XeetSettings.reporters` before driving a run. A reporter that
  needs the results should walk `run_res` in `on_run_end` (once per run, also
  an aborted one, where the tests that never started are `NotRun/Aborted`
  results with no events), as `reporters/junit.py` does. `Test` and `Step`
  objects are reused by every iteration and matrix permutation, so read what
  belongs to a run from its results (`StepResult.output_dir`,
  `ExecStepResult.stdout_file`), not from them. As a dataclass subclass,
  construct it with keyword arguments (the first positional one is `rti`).
- Only `exec` and `dummy` steps exist today. `dummy` has no side effects
  and exists purely so core logic (inheritance, phases, statuses) can be
  unit-tested without spawning subprocesses.

## Conventions

- pycodestyle, `max-line-length = 100`. There is no repo-local config file
  for this — it comes from `~/.config/pycodestyle`.
- Type hints throughout; guard-clause / early-return style; prevailing
  comment style is `#`, not docstrings.
- Commit subjects: `<topic>: <lower-case description>` — topics seen so
  far include `xeet`, `core`, `ut`, `test`, `cli`, `common`, `build`.

## Testing

### Unit tests (`ut/`)

pytest-based, run via `cd ut && ./utxeet` (auto-activates `.venv`, runs
with `pytest-xdist` at `nproc/2` workers; pass args through, e.g.
`./utxeet -x test_core.py -k test_step_details`).

Infrastructure lives in `ut/__init__.py` and `conftest.py`:
- `conftest.py`'s `xeet_dir_setup` (session-scoped, autouse) creates one
  shared temp dir per process; the `xut` fixture hands back a
  process-cached `XeetUnittest("main.yaml")`, reset before each test.
- `ConfigTestWrapper` builds an in-memory config via `add_test()`,
  `add_var()`, `add_setting()`, `add_fixture()`, `add_resource()`, `add_matrix()`, `add_include()` (each accepts
  `reset=`, `save=`, `show=` kwargs) and writes it to disk with `.save()`.
- `XeetUnittest` (extends `ConfigTestWrapper`) drives it: `run_test(name)`,
  `run_tests(iterations=, jobs=, randomize=, fixtures=, **TestsCriteria kwargs)`,
  `get_test(name)`, `driver()`. Any
  time the config is rewritten, `.save()`/`.reset()` call
  `xeet_driver.cache_clear()` — required because `xeet_driver()` is
  `@cache`d on the config file path (see Architecture table above).
- `gen_test_result()` / `assert_test_results_equal()` build and compare
  expected `TestResult` trees. Adding a new step type requires a sibling
  `ut_<type>_defs.py` with `gen_*_desc()`/`gen_*_result()` and a call to
  `register_res_comparison(YourStepResult, fn)` — otherwise result
  comparison raises `ValueError`.
- `scripts/testing/*.py` (`echo.py`, `rc.py`, `pwd.py`, `sleep.py`,
  `showenv.py`, `output.py`, `output_stream.py`, `emit.py`, `sigterm.py`)
  are small dependency-free Python scripts used as deterministic exec-step
  targets by `ut_exec_defs.py` (and later by the E2E testbed). Steps run with
  an empty environment, so a bare `python` is found only if the system has
  one in its default path, which isn't always the case: the unit tests run
  the scripts with `PYTHON_CMD` (the interpreter running the tests, by
  path), and the testbed, whose inner xeet has no such path to give, with
  `python3`.
- `test_run_control.py` shows how to test aborts deterministically: dummy
  steps plus an `EventReporter` hook that calls `driver._stop_runners()`
  (the SIGINT handler), with no real signals or sleeps.
- `test_dependencies.py` tests the dependencies through the results and the
  order of the `on_test_start`/`on_test_end` events (`_Order`), with dummy
  steps. A run that could hang is aborted by a timer, so that it fails the test
  instead of hanging it, and the pool is also tested alone, with fake tests.
- `test_timeouts.py` tests the time limits with a controllable probe step (it
  runs for a given time, or until it is stopped), a fake stop target for the
  `Watchdog`, and real processes for the graceful stop;
  `test_process_group.py` tests that stopping a step takes its whole process
  group down, through pid files and `/proc`.
- `test_stop_sequence.py` tests steps stopped while they run: a probe step
  (put in `_XSTEP_CLASSES` by a fixture) that runs until stopped and records
  its `_stop(hard_stop)` calls.
- `test_schema.py` checks that `schemas/xeet_schema.json` is exactly what
  `xeet dump schema -t unified` prints, and that the configurations in
  `tests/` validate against it. A change to a model changes the schema, so
  regenerate the file with `xeet dump schema -t unified >
  schemas/xeet_schema.json` and commit it with the change. The generator
  is `core/schema.py`.

### End-to-end / self-hosting tests (`tests/`)

xeet testing itself: an **outer** xeet run drives `tests/xeet.yaml`, whose
steps invoke an **inner** xeet against `tests/testbed/*.yaml`, then diff
the (filtered) captured output against golden files.

- Run via `cd tests && ./runtests [-z NNN]` — it **refuses to run inside a
  virtualenv**: the outer xeet must be a stable system install (`xeet` on
  `PATH`), while the inner xeet is the dev tree, reached through the
  repo-root `./xeet` launcher, which activates `.venv` (or
  `$XEET_PKG_VENV_PATH`, set by `tests/run_pkg_tests` when smoke-testing a
  PyPI build instead of the working tree). Steps run with an empty
  environment, so `settings.base_test_step` hands `XEET_PKG_VENV_PATH` to the
  launcher, which runs under the system `python3` and so finds the venv's
  `site-packages` by glob, not by its own Python version.
- `tests/testbed/xeet_base.yaml` — shared variables + a `settings.
  common_steps.*` step library; `inheritance.yaml` — abstract base tests
  for exercising `*_inheritance` modes; `xeet.yaml` — the ~31 inner tests
  covering pass/fail/skip/phases/inheritance; `xeet_debug.yaml` — tests for
  `--debug` live output tailing; `xeet_fixtures.yaml` — fixtures setup,
  teardown and failure scenarios (outer tests `4xx_*`); `xeet_junit.yaml` — a
  mix of results for the JUnit report (`408_*`, `409_*`);
  `xeet_not_run_rcs.yaml` — return codes that mean a step wasn't run (`413_*`);
  `xeet_conditions.yaml` — what each outcome of a condition looks like, also
  with fixtures (`414_*`, `415_*`), and `xeet_conditions_deadline.yaml` — a
  deadline that ends a condition that is being checked (`416_*`);
  `xeet_timeouts.yaml` — the time limits of phases and steps, where they come
  from, and what they end in (`417_*`, `418_*`). The tests that have to time
  out have short limits and the others long ones, so a slow machine can't
  change an outcome;
  `xeet_dependencies.yaml` — tests that depend on others: a failed, a skipped
  and an invalid prerequisite, run with one job so that the order is the same
  every time, and what a run adds or leaves out (`419_*`–`421_*`).
- Golden files live in `tests/xeet.expected/` (tracked); actual runs land
  in `tests/xeet.out/` (gitignored). `output_filters` on the outer steps
  scrub `{XEET_ROOT}` -> `__XEET_ROOT__` and durations -> `X.XXXs` for
  hermetic, machine-independent comparison; the filtered actual output is
  a side effect written as `<file>.filtered` next to the raw output.
  Baseline workflow: `./diff_test_output.sh NNN`, `./update_test_output.sh
  NNN` (accept), `./create_new_test.sh NNN` (bootstrap); all fuzzy-match a
  numeric prefix to a full test directory name.
- Each outer test also asserts the inner xeet's **exit code** via
  `allowed_rc`, tying back to the `0/1/2/3` contract above.

### CI (GitHub Actions, `.github/`)

- `workflows/test.yml` runs on push to `master`: Python 3.11-3.15 on
  `ubuntu-26.04`, through `scripts/setup.sh`, `scripts/run_ut.sh` and
  `scripts/run_e2e.sh`. A failing job doesn't cancel the rest of the matrix,
  and a new push to the branch cancels its run in progress. `setup.sh`
  installs a released xeet (`OUTER_XEET`) as the stable outer xeet that
  `tests/runtests` needs outside a virtualenv, and the working tree with the
  `devel` extra into `./.venv`, which is the inner xeet. Raise `OUTER_XEET`
  only when `tests/xeet.yaml` starts using something the outer xeet doesn't
  know. The E2E step runs even if the unit tests failed, to show both
  failures at once, and the output of a failed E2E step is kept as an
  artifact.
- `workflows/test-with-package.yml` is triggered manually, or called by other
  workflows (`workflow_call`), and runs `tests/run_pkg_tests`. Its `ref`
  input selects the code to take the tests from (use the release tag
  matching the published package), `index` selects PyPI or TestPyPI, and the
  optional `version` becomes `XEET_VERSION`, which `run_pkg_tests` installs,
  retrying for a few minutes until the index shows it.
- Release: push a version tag, `vX.Y[.Z][-B]`, where `Z` and `B` are optional:
  `vX.Y` and `vX.Y.Z` publish that version, and `-B` marks a retry, published as
  `X.Y[.Z].postB` when a version must be published again (an index never accepts
  the same version twice). `workflows/release.yml` builds the package once,
  verifies its version matches the tag, publishes it to TestPyPI, tests it from
  there (calling `test-with-package.yml`), and only then publishes the same
  files to PyPI and tests them again. The tag must be on a commit of `master`'s
  history that contains the workflow (GitHub runs the tagged commit's copy, and
  setuptools-scm derives the version from the tag).
- One-time setup, in the GitHub repository and on both indexes: create the
  `testpypi` and `pypi` environments, and add `release.yml` as a trusted
  publisher of the `xeet` project on test.pypi.org and pypi.org, with the
  environment of the same name. No tokens are stored.

## Verification checklist before finishing a change

1. `pycodestyle --max-line-length=100 <changed files>` — must be clean.
2. `cd ut && ./utxeet` — unit suite must pass.
3. `cd tests && ./runtests` — E2E suite must pass (run outside a venv).
