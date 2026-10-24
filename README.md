# xeet

> Declarative, language-agnostic test orchestrator driven by YAML and JSON.

**xeet** is an end-to-end testing framework and test runner. Instead of embedding test logic inside a specific programming language, xeet defines test suites declaratively in configuration files, orchestrating arbitrary commands, scripts, and processes across structured execution phases with automated verification.

---

## Key Features

- **Language-Agnostic**: Orchestrate CLI binaries, test scripts, APIs, or shell commands across any stack.
- **Declarative Configuration**: Define suites in YAML or JSON with support for modular `include` files.
- **Phased Test Execution**:
  - `pre_run` — Setup steps that stop on failure.
  - `run` — Main test execution with expected exit codes, timeouts, and output verification.
  - `post_run` — Cleanup and tear-down steps that execute even if main steps fail or the test is stopped.
- **Dual Inheritance Model**:
  - **Test Inheritance**: Re-use and extend base test definitions (`prepend`, `append`, or `replace` steps).
  - **Step Inheritance**: Reference reusable step definitions via JSONPath (`settings.common_steps.*`).
- **Flexible Verification**: Match standard output and standard error against strings or expected files, with regex/string scrubbing filters for hermetic diffs.
- **Scoped Variable System**: Recursive string interpolation (`{var}`), environment variable access (`{$ENV_VAR}`), object references (`$ref://...`), and built-in runtime variables (`{XEET_ROOT}`, `{XEET_OUT_DIR}`, etc.).
- **Parallel Execution**: Execute tests concurrently across worker threads with `-j/--jobs` (defaults to auto-detecting core count).
- **Resource Pools & Concurrency Control**: Define shared resource pools (ports, database instances, accounts) and allocate them to tests to prevent contention or serialize specific tests during parallel execution.
- **Fixtures**: Define named setup and teardown steps once, and have them run once per iteration for the tests that require them.
- **Conditional Tests**: Decide whether a test runs with commands of your own (`run_if`), e.g. skip a test that doesn't fit the environment of the run.
- **Test Dependencies**: Make a test run after the tests it depends on, and only if they passed, however many threads run the tests.
- **Time Limits**: Bound every phase of a test (`pre_run_timeout`, `run_timeout`, `post_run_timeout`) and every step (`timeout`), with a graceful stop that also takes down the processes a command started.
- **Parameter Matrix**: Define global matrix variables (lists of values) to automatically execute test suites across the full cartesian product of permutations.
- **CI Results**: Write the results as JUnit XML with `--junit FILE`, for Jenkins, Bazel and other CI systems.
- **Test Randomization**: Shuffle test execution order per iteration with `--randomize` to expose hidden inter-test dependencies.
- **Fine-Grained Filtering**: Select tests by exact name, fuzzy match, or tag groups with include/exclude rules.
- **Rich Terminal UI**: Live progress display with customizable output detail, timing breakdowns, and `--debug` live process tailing.

---

## Installation

Requires **Linux** and **Python >= 3.11**. Linux is the only supported platform. Other POSIX based
systems might work, but aren't supported.

```bash
pip install xeet
```

Or install from source:

```bash
git clone https://github.com/omercsp/xeet.git
cd xeet
pip install .
```

---

## Quick Start

Create a configuration file named `xeet.yaml`:

```yaml
variables:
  greeting: "Hello, World!"

settings:
  xeet:
    default_step_type: exec

tests:
  - name: hello_world
    short_desc: Verify basic echo command
    groups: [smoke, sanity]
    run:
      - cmd: echo "{greeting}"
        expected_stdout: "Hello, World!\n"

  - name: check_system
    short_desc: Run a system check with environment variables
    groups: [sanity]
    pre_run:
      - cmd: mkdir -p "{XEET_TEST_OUT_DIR}/data"
    run:
      - cmd: python -c "import os; print(os.environ['APP_ENV'])"
        env:
          APP_ENV: "testing"
        expected_stdout: "testing\n"
    post_run:
      - cmd: rm -rf "{XEET_TEST_OUT_DIR}/data"
```

Run the suite:

```bash
xeet run
```

---

## Configuration Guide

A xeet configuration file (`xeet.yaml`, `xeet.yml`, or `xeet.json`) consists of four primary sections:

### 1. `include`
Modularize configurations by including other YAML/JSON files. Includes are merged recursively with loop detection:

```yaml
include:
  - shared_variables.yaml
  - step_library.yaml
```

### 2. `variables`
Define scoped variables for string interpolation (`{var_name}`) or object references (`$ref://var_name`):

```yaml
variables:
  api_host: "http://localhost:8080"
  timeout_sec: 5
  db_config:
    user: "admin"
    port: 5432
```

- **Environment variables**: Access system environment via `{$ENV_VAR_NAME}`, which is an empty string if the variable isn't set. A *required* variable, `{$ENV_VAR_NAME:r}`, must be set and not empty: a test that uses it, directly or through another variable, doesn't run (initialization error, exit code `2`) if it isn't, and the error names the variable. Tests that don't use it are not affected.
- **Escaping**: Use `\{` to escape literal braces.
- **Expansion time**: The variables of a step are expanded when its test is set up, before any step of the test runs, so a step can't pass a value to the steps after it through a variable.
- **Built-in System Variables** (their `XEET_` prefix is reserved, so variables and matrix axes of the configuration can't use it):
  - `{XEET_CWD}` — Current working directory at launch.
  - `{XEET_ROOT}` — Directory containing the active configuration file.
  - `{XEET_OUT_DIR}` — Output directory root for test runs.
  - `{XEET_EXPECTED_DIR}` — Expected baselines directory root.
  - `{XEET_TEST_NAME}` — Name of the currently executing test.
  - `{XEET_TEST_OUT_DIR}` — Output directory dedicated to the current test.
  - `{XEET_STEP_OUT_DIR}` — Output directory for the current step.
  - `{XEET_STEP_INDEX}` — Zero-based index of the step within its phase.
  - `{XEET_ITERATIONS}` — Total iteration count (`-r` flag).
  - `{XEET_DEBUG}` — Set to `1` when `--debug` is active, otherwise `0`.
  - `{XEET_MATRIX_INDEX}` — Zero-based index of the current matrix permutation.
  - `{XEET_MATRIX_COUNT}` — Total number of matrix permutations.
  - `{XEET_MATRIX_PERMUTATION}` — Current permutation mapping of variable names to values.

### 3. `settings`
Define configuration-wide defaults or reusable step templates:

```yaml
settings:
  xeet:
    default_step_type: exec
  common_steps:
    ping_server:
      type: exec
      cmd: "curl -s {api_host}/health"
      allowed_rc: [0]
      expected_stdout: "OK\n"
```

Fixtures are also defined under `settings` (see [Fixtures](#fixtures-setup--teardown)).

The `xeet` settings set defaults for the whole configuration:

| Setting | Type | Description |
|---|---|---|
| `default_step_type` | `string` | Type of the steps that set none and have no base step with one. |
| `default_pre_run_timeout`, `default_run_timeout`, `default_post_run_timeout` | `number \| string \| null` | Time limit of a phase, for the tests that don't set it (see [Time Limits](#time-limits)). |

The `exec_step` settings set defaults for the `exec` steps:

| Setting | Type | Description |
|---|---|---|
| `use_os_env` | `boolean` | Default of the `use_os_env` field of the steps (`false` if not set). A step that sets the field, to `true` or `false`, uses its own value. |
| `default_shell_path` | `string` | Shell executable of the steps that set `use_shell` and don't set `shell_path`. |

### 4. `tests`
A list of test descriptors.

#### Test Model Fields
| Field | Type | Description |
|---|---|---|
| `name` | `string` | Unique identifier for the test (`^[a-zA-Z0-9_-]+$`). |
| `base` | `string` | Name of another test to inherit from. |
| `abstract` | `boolean` | If `true`, the test cannot be run directly; only inherited by others. |
| `short_desc` | `string` | One-line description (displayed in listings). |
| `long_desc` | `string` | Detailed multi-line description (displayed in `info`). |
| `groups` | `list[string]` | Categorical tags used for filtering (`-g`, `-G`, `-X`). |
| `variables` | `dict` | Test-scoped variables overriding global variables. |
| `matrix` | `dict` | Test-scoped parameter matrix generating permutation variants. |
| `resources` | `list[resource_req]` | Shared resources required by this test before execution. |
| `fixtures` | `list[string]` | Names of the fixtures (defined under `settings.fixtures`) the test requires. |
| `depends_on` | `list[string \| dependency]` | The tests that this one depends on (see [Test Dependencies](#test-dependencies)). Inherited from the base test if not set. |
| `run_if` | `list[condition]` | Commands that decide whether the test runs (see [Conditional Tests](#conditional-tests)). Inherited from the base test if not set. |
| `pre_run` | `list[step]` | Setup steps executed before the main phase. |
| `run` | `list[step]` | Main test steps. |
| `post_run` | `list[step]` | Tear-down steps executed after the main phase, also if the test failed or was stopped. |
| `skip` | `boolean` | If `true`, marks the test to be skipped. |
| `skip_reason` | `string` | Reason displayed when skipped. |
| `expected_failure` | `boolean` | Inverts result (passes if execution fails, fails if it passes). |
| `pre_run_timeout`, `run_timeout`, `post_run_timeout` | `number \| string \| null` | Seconds each phase may take (see [Time Limits](#time-limits)). Inherited from the base test if not set. `post_run_timeout` is 300 if nothing sets it. |
| `abort_on_failure` | `boolean` | If the test fails, its matrix permutation is aborted (see [Stopping on Failure](#stopping-on-failure)). Inherited from the base test if not set. |
| `inherit_matrix` | `boolean` | `true` | If `false`, do not inherit matrix from base test. |
| `pre_run_inheritance` | `prepend \| append \| replace` | How inherited `pre_run` steps are combined (default: `replace`). |
| `run_inheritance` | `prepend \| append \| replace` | How inherited `run` steps are combined (default: `replace`). |
| `post_run_inheritance` | `prepend \| append \| replace` | How inherited `post_run` steps are combined (default: `replace`). |

#### `exec` Step Fields
| Field | Type | Default | Description |
|---|---|---|---|
| `cmd` | `string` | (required) | Shell or process command to execute. |
| `base` | `string` | `""` | JSONPath reference to a base step (e.g. `settings.common_steps.ping_server`). |
| `cwd` | `string` | `null` | Working directory for the process. |
| `env` | `dict` | `{}` | Environment variables to inject into the process. |
| `env_inheritance` | `replace \| merge` | `replace` | How `env` is combined with the base step's `env` (see [Step Inheritance](#2-step-inheritance)). |
| `env_file` | `string` | `null` | Path to a JSON file holding an object of environment variable names and string values. |
| `use_os_env` | `boolean` | `false` | Pass through the host operating system's environment. If not set, `settings.exec_step.use_os_env` applies. |
| `use_shell` | `boolean` | `false` | Execute command via shell (alias: `shell`). |
| `shell_path` | `string` | `null` | Custom shell executable path. |
| `timeout` | `number \| string` | `null` | Seconds the step may run, before it is stopped (see [Time Limits](#time-limits)). Every step type has it. |
| `stop_process_wait` | `float` | `3` | Seconds to wait for the process, and the processes it started, to end after they were asked to stop, before they are killed. |
| `allowed_rc` | `list[int] \| "*"` | `[0]` | Acceptable return codes (use `"*"` to accept any exit code). |
| `not_run_rcs` | `list[int]` | `[]` | Return codes that mean that the step was not run, rather than that it failed: the step doesn't complete, and the test is `Not run` / `Test error`. Takes precedence over `allowed_rc: "*"`, and can't share a code with an `allowed_rc` list. |
| `output_behavior` | `unify \| split` | `unify` | Combine stdout/stderr into one stream, or split them. |
| `stdout_file` | `string` | `"stdout"` | Output capture filename for stdout. |
| `stderr_file` | `string` | `"stderr"` | Output capture filename for stderr (when split). |
| `expected_stdout` | `string` | `null` | Literal string to match against stdout. |
| `expected_stdout_file` | `string` | `null` | File path containing expected stdout. |
| `expected_stderr` | `string` | `null` | Literal string to match against stderr (requires `split` output). |
| `expected_stderr_file` | `string` | `null` | File path containing expected stderr (requires `split` output). |
| `output_filters` | `list[filter]` | `[]` | Text scrubbers applied to output before comparison. |

**Stopping a step**: a command runs as the leader of a process group of its own, which includes what it starts. When a step is stopped (`Ctrl-C`, a deadline, a timeout), the whole group gets `SIGTERM`, and `SIGKILL` if it is still running after `stop_process_wait` seconds. The step ends only when no process is left in the group, so nothing is left running, holding ports or devices for the next test. A process that moves to a session of its own is out of reach.

#### Verifying the Output with Another Command
Comparing the output with an expected text (`expected_stdout`, after `output_filters`) can't tell everything: the output may have to be parsed, or a number may have to be in a range. A command that inspects the output, and gives its verdict with the return code, can. `not_run_rcs` lets it tell a check that found a problem from a check that couldn't be done, as `grep` and `diff` do: `0` means that the output is right, `1` that it isn't, and `2` that the checker itself failed. The first fails the step, as `1` isn't an allowed return code. The second doesn't complete it, so the test is reported as `Not run`, and not as a failure. Any command can use `not_run_rcs` for a return code that says that it couldn't do its job, not only checkers.

Two ways to do it, as fits:

**A second step** checks the output files of the step before it. It runs only if that step passed, has a `timeout` of its own, and the first step keeps its own return code, output files and comparisons:

```yaml
run:
  - cmd: "mos-runner run test.elf"
  - cmd: "python check_events.py {XEET_TEST_OUT_DIR}/stp0/stdout"
    not_run_rcs: [2]
```

The output files of a step are in `{XEET_TEST_OUT_DIR}/stp<index>`, so the path depends on the place of the step. The checker doesn't know the return code of the first step.

**A wrapper** is the command of the step. It runs the tool, checks its output, and ends with the return code of its verdict:

```yaml
run:
  - cmd: "run_and_check.sh mos-runner run test.elf"
    not_run_rcs: [2]
```

xeet only knows the wrapper: its return code and its output, with a single `timeout` for both the tool and the check. To stop a step, it signals the whole process group of the wrapper, so the tool stops with it, and the wrapper doesn't have to pass the signal on. A `timeout` stops it the same way.

A Python script ends with `1` on an uncaught exception, which says that the output isn't right. A checker written in Python should catch exceptions, and end with a not run return code.

### 5. `resources`
Define pools of shared resources that tests can acquire:

```yaml
resources:
  # Named resources (accessible by specific name or FIFO)
  app_ports:
    - name: primary
      value: 8080
    - name: secondary
      value: 8081

  # Anonymous pool of interchangeable resources
  db_connections:
    - value: "postgres://localhost:5432/test1"
    - value: "postgres://localhost:5432/test2"
```

### 6. `matrix`
Define global matrix variables to execute tests across parameter combinations. Each variable defines a list of values, and `xeet` runs iterations across the full cartesian product of permutations:

```yaml
matrix:
  browser: ["chrome", "firefox"]
  env_tier: ["staging", "prod"]
```

Matrix variables are available in test scopes like regular variables (`{browser}`, `{env_tier}`).

---

## Inheritance Guide

`xeet` provides two distinct inheritance mechanisms: **Test-level inheritance** (for reusing setup phases, steps, and variables across tests) and **Step-level inheritance** (for sharing step definitions from a library or between tests).

### 1. Test Inheritance

A test can inherit from another test by specifying `base: <parent_test_name>`.

- **Variables**: Inherited by default (`inherit_variables: true`). A child test's `variables` override the parent's.
- **Matrix**: Inherited by default (`inherit_matrix: true`). A child test's `matrix` merges with the parent's, with child entries overriding parent entries.
- **Resources**: Inherited as a whole list if unset on the child. A child test can override its base's resource requirements, or explicitly set `resources: []` to clear an inherited restriction.
- **Phase Steps (`pre_run`, `run`, `post_run`)**: Combined according to the phase inheritance policy:
  - `replace` *(default)*: The child phase steps replace the parent's phase steps.
  - `append`: Parent steps execute first, followed by child steps.
  - `prepend`: Child steps execute first, followed by parent steps.
- **Abstract Tests**: Marked with `abstract: true`. Abstract tests cannot be run directly; they serve as templates for child tests and appear in `xeet list -a`.
- **Non-Inherited Attributes**: `short_desc`, `long_desc`, `skip`, and `expected_failure` are strictly test-specific and are deliberately never inherited.

#### Example: Abstract Base Test with Overrides and Appending

```yaml
tests:
  - name: base_api_test
    abstract: true
    variables:
      endpoint: "/health"
    pre_run:
      - cmd: "curl -s -X POST http://localhost:8080/setup"
    run:
      - cmd: "curl -s http://localhost:8080{endpoint}"
        expected_stdout: "{\"status\": \"ok\"}\n"
    post_run:
      - cmd: "curl -s -X POST http://localhost:8080/teardown"

  # Inherits setup, teardown, and overrides the endpoint variable
  - name: test_user_profile
    base: base_api_test
    short_desc: Verify user profile endpoint
    groups: [api, smoke]
    variables:
      endpoint: "/api/v1/profile"

  # Inherits base and appends an additional verification step
  - name: test_with_metrics
    base: base_api_test
    short_desc: Verify endpoint and check metrics
    run_inheritance: append
    run:
      - cmd: "curl -s http://localhost:8080/metrics"
        expected_stdout: "metrics_collected: true\n"
```

---

### 2. Step Inheritance

Individual steps can inherit from reusable step templates defined in `settings.common_steps` or from steps in other tests using **JSONPath** via `base: <jsonpath>`.

The derived step automatically inherits all attributes from the base step (command, working directory, environment, timeouts, expected outputs) while overriding any explicitly specified fields.

#### Example: Reusing Common Steps with Overrides

```yaml
settings:
  xeet:
    default_step_type: exec
  common_steps:
    # Base step template in the settings library
    run_python_script:
      type: exec
      cwd: "{XEET_ROOT}/scripts"
      env:
        PYTHONUNBUFFERED: "1"
      allowed_rc: [0]

tests:
  - name: data_processing
    run:
      # Inherits cwd, env, allowed_rc; specifies only cmd and expected output
      - base: "settings.common_steps.run_python_script"
        cmd: "python process.py --input data.csv"
        expected_stdout: "Processing complete.\n"

      # Re-uses the same template with custom environment override and timeout
      - base: "settings.common_steps.run_python_script"
        cmd: "python analyze.py"
        timeout: 10
        env:
          PYTHONUNBUFFERED: "1"
          ANALYSIS_MODE: "deep"
```

#### Merging Environment Variables

By default, a derived step that sets `env` replaces the base step's `env` entirely. Set `env_inheritance: merge` to add to the base step's environment instead; on conflicting names, the derived step's values win. Like any other attribute, `env_inheritance` is itself inherited, so setting it on a base step makes every step derived from it merge:

```yaml
settings:
  common_steps:
    run_python_script:
      type: exec
      env:
        PYTHONUNBUFFERED: "1"
      env_inheritance: merge

tests:
  - name: deep_analysis
    run:
      # Runs with both PYTHONUNBUFFERED and ANALYSIS_MODE set
      - base: "settings.common_steps.run_python_script"
        cmd: "python analyze.py"
        env:
          ANALYSIS_MODE: "deep"
```

---

## Output Filtering

For hermetic testing, `output_filters` allow scrubbing machine-specific details (such as absolute paths or timestamps) before diffing against expected baselines:

```yaml
run:
  - cmd: "my_tool --report"
    expected_stdout_file: "baselines/report.txt"
    output_filters:
      - from_str: "{XEET_ROOT}"
        to_str: "__ROOT__"
      - from_str: "[0-9]+\\.[0-9]{3}s"
        to_str: "X.XXXs"
        regex: true
```

---

## Resource Pools & Concurrency Control

When running tests in parallel (`-j`), tests may contend for shared physical or virtual resources (such as server ports, test accounts, database instances, or hardware devices). `xeet` provides resource pools to synchronize access and prevent conflicts without manually orchestrating execution order.

### 1. Declaring Resource Pools

Define one or more resource pools under the top-level `resources` section. Resources can be anonymous (defined by value) or named:

```yaml
resources:
  # Named resources (accessible by specific name or FIFO)
  app_ports:
    - name: primary
      value: 8080
    - name: secondary
      value: 8081

  # Anonymous pool of interchangeable resources
  db_connections:
    - value: "postgres://localhost:5432/db1"
    - value: "postgres://localhost:5432/db2"
```

### 2. Requesting Resources in Tests

Tests declare resource requirements under the `resources` field. A test will only be scheduled when all requested resources are available:

- **By Count**: Request a number of interchangeable resources from a pool:
  ```yaml
  tests:
    - name: test_db_migration
      resources:
        - pool: db_connections
          count: 1
          as_var: db_url
      run:
        - cmd: "migrate --database {db_url}"
  ```

- **By Specific Names**: Request specific named resources from a pool:
  ```yaml
  tests:
    - name: test_primary_endpoint
      resources:
        - pool: app_ports
          names: [primary]
          as_var: port
      run:
        - cmd: "curl http://localhost:{port.primary}/status"
  ```

### 3. How Synchronization Works

- **Automatic Deferral**: If a test's required resources are currently in use by another thread, the runner automatically defers that test and executes other runnable tests, retrying the deferred test as soon as resources are released.
- **Resource Variables (`as_var`)**: Acquired resources are injected as scoped test variables (`{as_var_name}`) accessible in step commands, environment variables, and working directories.
- **Automatic Cleanup**: Resources are automatically freed and their variables cleanly cleared when the test finishes (or fails), making them available for subsequent tests or iterations.

---

## Parameter Matrix

The top-level `matrix` section defines variables with multiple candidate values. `xeet` computes the cartesian product of all matrix variables and executes the test suite across every permutation:

```yaml
matrix:
  os_arch: ["x86_64", "arm64"]
  build_type: ["debug", "release"]

tests:
  - name: compile_and_test
    run:
      - cmd: "build --arch {os_arch} --mode {build_type}"
```

### Permutation Selection & Filtering

Filter specific permutations directly on the command line:

```bash
# Run only permutation 0
xeet run -p 0

# Run permutations 0, 1, and 2
xeet run -p 0,1,2

# Exclude permutation 3
xeet run -P 3
```

### Test-Level Matrix

Individual tests can also define their own `matrix`. When a test defines a matrix, it becomes an abstract template, and `xeet` automatically generates permutation variants using `:` notation (e.g. `my_test:0`, `my_test:1`):

```yaml
tests:
  - name: db_stress_test
    matrix:
      connections: [10, 50, 100]
    run:
      - cmd: "stress_tool --conns {connections}"
```

Specific permutations can be queried or executed directly:

```bash
# Inspect a specific permutation
xeet info -t db_stress_test:0

# Run a specific permutation directly
xeet run -t db_stress_test:0
```

---

## Fixtures (Setup & Teardown)

Fixtures prepare shared environments (servers, databases, devices) for the tests that require them. Each fixture is defined once, by name, under `settings.fixtures`, with optional `setup` and `teardown` step lists:

```yaml
settings:
  fixtures:
    db:
      short_desc: Test database
      setup:
        - cmd: "start_db.sh --pid-file {XEET_FIXTURE_DIR}/pid &"
          use_shell: true
          timeout: 30
      teardown:
        - cmd: "stop_db.sh --pid-file {XEET_FIXTURE_DIR}/pid"
    logs:
      teardown:                         # A teardown only fixture
        - cmd: "collect_logs.sh"

tests:
  - name: test_query
    fixtures: [db, logs]
    run:
      - cmd: "query.sh"
```

A fixture definition accepts `setup`, `teardown` (at least one of them) and `short_desc`. Fixture steps support everything test steps do, including step inheritance with `base`.

### 1. When Fixtures Run

- **Once per run unit**: Each required fixture is set up once before the tests of every iteration (and every global matrix permutation), and torn down once after all of them ended, no matter how many tests require it. Fixtures run one at a time, never concurrently with tests or with each other.
- **Only when needed**: Only fixtures required by the tests that are going to run are set up. Skipped tests don't require their fixtures, and neither do tests that their conditions keep from running (see [Conditional Tests](#conditional-tests)).
- **Order**: Fixtures are set up in their definition order, and torn down in reverse order. The order in which a test lists its fixtures doesn't matter. With `include`, fixtures of included files come first, and a fixture overridden by the including file keeps its original position.
- **Inheritance**: A test that doesn't set `fixtures` inherits them from its base test.

### 2. Failures

- **Validation**: Before any test runs, the required fixtures must be defined and valid. Otherwise the run stops with an error. Errors in fixtures that no running test requires don't affect the run (`xeet info` shows them).
- **Setup failure**: Setup steps stop on the first failure. Tests that require a failed fixture are not run (`Not run` / `Fixture error`); other tests run normally. A fixture whose requiring tests were all blocked by other failed fixtures is skipped.
- **Teardown**: Every fixture whose setup was attempted is torn down, even if its setup failed or the run was interrupted. All teardown steps run, even if one of them fails. Teardown failures are reported as warnings, and don't change test results or the exit code.
- **Interrupts**: The first `Ctrl-C` stops the tests and the fixture setup in progress, then tears the fixtures down. Another `Ctrl-C` during the teardowns stops the current one and skips the rest. Setting a `timeout` on fixture steps is recommended.

### 3. Variables & Shared Files

Fixtures aren't tied to any specific test, so their steps can't use test variables (such as `{XEET_TEST_NAME}` or a test's `variables`). They can use global variables, global matrix variables and the run wide system variables, plus:

- `{XEET_FIXTURE_NAME}` — The fixture name.
- `{XEET_FIXTURE_DIR}` — The fixture directory, `{XEET_OUT_DIR}/@fixtures/<name>`, shared by its setup and teardown. Use it to keep runtime data such as PID files or allocated ports.

Tests can locate fixtures data using `{XEET_FIXTURES_DIR}` (`{XEET_OUT_DIR}/@fixtures`), e.g. `{XEET_FIXTURES_DIR}/db/port`.

A fixture's setup can write a value it picked at boot time, such as a port, into the fixture directory, and the tests that require the fixture read it when they run. Each matrix permutation has its own fixtures directory, so it has its own values. Such data can't be used as a `{variable}` in the strings of a step, but a process can get it in two ways. As **environment variables**: the setup writes a JSON file of names and string values, and the step of the test loads it with `env_file`:

```yaml
settings:
  fixtures:
    db:
      setup:
        # start_db.sh picks a free port, and writes {"DB_PORT": "5432"} to the given file
        - cmd: "start_db.sh --env-file {XEET_FIXTURE_DIR}/env.json"

tests:
  - name: test_query
    fixtures: [db]
    run:
      - cmd: "query.sh"                   # reads $DB_PORT
        env_file: "{XEET_FIXTURES_DIR}/db/env.json"
```

Or **on the command line**: with `use_shell`, the shell reads a file the setup wrote, e.g. `cmd: "query.sh --port $(cat {XEET_FIXTURES_DIR}/db/port)"`.

To run tests against an environment that's already set up, use `xeet run --no-fixtures`.

---

## Conditional Tests

`run_if` is a list of conditions that must hold for a test to run. A condition is a command, and its return code tells whether it holds. `xeet` knows nothing about what is checked, your commands do. That can be `test` or `grep` from your system, or scripts of your own, which make the same check easy to share between tests:

```yaml
tests:
  - name: roce_only
    fixtures: [sim]
    run_if:
      - cmd: 'test "{$E2_TRANSPORT}" = roce'
        reason: "needs roce, this run uses '{$E2_TRANSPORT}'"
      - cmd: "{XEET_ROOT}/scripts/variable_eq {$ML_RUNTIME} mcma_e2mlamp"   # a script of yours
    run:
      - cmd: "run_roce_checks.sh"
```

| Return code | Meaning |
|---|---|
| `0` | The condition holds. |
| `1` | It doesn't hold. The test is `Skipped`, with the `reason`. |
| Anything else | The condition couldn't be checked: another return code, a command that can't start, or a timeout. The test is `Not run` / `Test error`, and the message names the condition and shows the end of its output. |

### 1. Conditions

- **Fields**: A condition is an `exec` step (`cmd`, `cwd`, `env`, `env_file`, `use_os_env`, `use_shell`, `timeout`, `base`, ...) with an optional `reason`. Its return code is all that matters, so `allowed_rc`, `not_run_rcs` and the `expected_*` fields can't be set, also through `base`. The `reason` is set on the condition itself, not on a base step.
- **Variables**: `{variables}` and `{$ENV}` are expanded in the command and in the `reason`, as in any `exec` step. Without a `reason`, the message names the condition.
- **Order**: The conditions of a test are checked in order, until one doesn't hold. The rest aren't run.
- **Output**: The output of a condition is kept in the test's output directory, in `cnd0`, `cnd1`, and so on.
- **Timeout**: A condition has no timeout unless it sets `timeout`. Setting one is recommended.
- **Inheritance**: A test that doesn't set `run_if` inherits it from its base test. A test that does replaces it, and `run_if: []` clears it.
- **Precedence**: The conditions of a test marked with `skip` aren't checked. A test with an error in its configuration is reported with it, whatever its conditions say.

### 2. When Conditions Run

- **Before the fixtures**: The conditions of all the tests are checked before the fixtures are set up, once for every iteration and every global matrix permutation, one at a time. A condition can use the global variables, the matrix variables and the variables of its test, but not the variables of the resources the test obtains (`as_var`), nor what the fixtures create. A check that needs them belongs in `pre_run`.
- **Skipped tests take nothing**: A test that its conditions keep from running doesn't require its fixtures nor obtain its resources. A fixture that only such tests require isn't set up, and a fixture that fails to set up can't turn their `Skipped` into `Fixture error`. Fixtures are still validated first, so a skipped test that requires an undefined fixture is an error.
- **Interrupts**: `Ctrl-C`, `SIGTERM` and `--deadline` stop the condition that is running, and the run ends as usual.

### 3. Results

- **Skipped**: A test whose condition doesn't hold is `Skipped` with its reason, which doesn't affect the exit code. It is a `<skipped>` in the JUnit report.
- **Not run**: A test whose condition couldn't be checked is `Not run` / `Test error` (or `Initialization error`, if the condition is invalid or its variables can't be resolved). Like any test that couldn't run, it sets exit code `2`, and ends a run with `--fail-fast`.
- **Inspecting**: `xeet info` lists the conditions of a test, and `xeet info -x` resolves their variables.

---

## Test Dependencies

A test can depend on other tests, so that it runs after them, and only if they passed. That is for a test that makes sense only after another one succeeded, such as a canary that checks that the environment booted, or a test that registers what others use. Without it, a test that fails because of its prerequisite buries the cause in noise.

```yaml
tests:
  - name: boot
    run: [{cmd: "check_boot.sh"}]
  - name: job_a
    depends_on: [boot]
    run: [{cmd: "run_job.sh a"}]
  - name: job_b
    depends_on:
      - boot
      - {test: job_a, require: completed}
    run: [{cmd: "run_job.sh b"}]
```

A dependency is the name of a test, which has to pass, or a mapping with its `test` and what it `require`s of it:

| Requirement | The test runs |
|---|---|
| `passed` (the default) | After the other test ended, and only if it passed. A failure that was expected is a pass. |
| `completed` | After the other test ended, however it ended. It is about the order only. |

### 1. What Happens

- **Order**: A test is started only after the tests it depends on ended, whatever `-j` and `--randomize` say. Other tests don't wait for it, so independent tests still run in parallel. The tests declared in the file need not be in their order.
- **A test that didn't pass**: A test that requires a pass, of a test that failed, or that didn't run for any reason, doesn't run. It is `Not run` / `Dependency failed`, and its reason names the dependency and its status, e.g. `dependency 'boot' didn't pass (Failed)`. A test that depends on that one doesn't run either, so a failure doesn't leave a trail of failing tests behind it, but of tests that didn't run. As it is a consequence, it doesn't stop a run with `--fail-fast`, nor a matrix permutation with `abort_on_failure`.
- **A skipped test**: A test that requires a pass of a test that was skipped, by `skip` or by its `run_if` conditions, is skipped too, with the reason `dependency 'boot' was skipped`, and so are the tests that depend on it. A prerequisite that is switched off switches its tests off, and the run still ends with exit code `0`. A dependency that only has to be completed doesn't keep a test from running.
- **Resources**: A test that doesn't run, because of what it depends on, doesn't take its resources.
- **Fixtures and conditions**: They are decided before any test runs. A test that doesn't run for a dependency still counts as a user of its fixtures, which are set up, and its conditions can't use the results of its dependencies.
- **Inheritance**: A test that doesn't set `depends_on` inherits it from its base test. A test that does replaces it, and `depends_on: []` clears it.
- **Matrix and iterations**: Every iteration, and every global matrix permutation, runs its tests with their dependencies on their own, so a test that fails in one permutation doesn't hold back the others. A dependency on a test that has a `matrix` is a dependency on all of its permutations, which all have to pass. `depends_on: [test:1]` names the permutation of index `1`, and only it. The permutations of a test that depends on another test all depend on it.

### 2. Selection

- **Dependencies are added**: Running a test also runs the tests it depends on, and the tests they depend on, so `xeet run -t job_a` runs `boot` too. This doesn't change `list` and `info`, which show what was selected.
- **Excluded tests**: A test that is excluded, with `-T`, `-X` or the other filters that leave it out, is not added. A test that requires a pass of it doesn't run, with the reason `dependency 'boot' is excluded`, and a test that requires it to be completed does.
- **`--no-deps`**: Nothing is added, and a dependency on a test that isn't run is ignored. `xeet run -t job_a --no-deps` runs `job_a` alone. The dependencies among the tests that are run still count, so a failing `boot` still keeps `job_a` from running if both are selected.

### 3. Invalid Dependencies

- **Errors**: A dependency on a test that doesn't exist, that is abstract, that has a matrix without permutations, or on the test itself, even through inheritance, makes the test `Not run` / `Initialization error`. So does a cycle, and every test in it, naming it: `Dependency cycle: a -> b -> a`. The tests that depend on them just don't run.
- **Inspecting**: `xeet info` shows the dependencies of a test.

---

## Time Limits

A phase of a test, or a single step, can be given a time limit. When it is up, what runs is stopped, so that a hung test, or a hung cleanup, can't hang the run:

```yaml
settings:
  xeet:
    default_run_timeout: 600        # for the tests that don't set one
tests:
  - name: sim_boot
    pre_run_timeout: 120
    run_timeout: "{run_limit}"
    pre_run:
      - cmd: "start_sim.sh"
    run:
      - cmd: "run_job.sh"
      - cmd: "check_health.sh"
        timeout: 5                  # this step alone
```

| Limit | What it bounds | When it is up |
|---|---|---|
| `pre_run_timeout` | The `pre_run` phase | `Not run` / `Pre-test timed out` |
| `run_timeout` | The `run` phase | `Failed` / `Timed out` |
| `post_run_timeout` | The `post_run` phase | A notice and a warning. The status of the test doesn't change. |
| `timeout` of a step | That step, of any type | As the phase the step is in: a step in `pre_run` that takes too long is a `Not run` test, in `run` a `Failed` one, and in `post_run` a notice. |

### 1. Setting Limits

- **Where**: A phase limit is a field of the test, inherited from its base test like `abort_on_failure`. A default for the tests that don't set one is `default_pre_run_timeout`, `default_run_timeout` or `default_post_run_timeout` under `settings.xeet`. The test wins over the settings, and the settings win over the built-in default.
- **Defaults**: `pre_run` and `run` have no limit unless one is set. `post_run` has 300 seconds, so that a cleanup that hangs can't hang the run. `null` is no limit, for a test or for the settings, and also turns the `post_run` default off.
- **Values**: A number of seconds above 0, or a variable that resolves to one: `{limit}` or `$ref://limit`. It is resolved when the test is set up, so a limit that isn't valid ends the test as `Not run` / `Initialization error`. A string that can't be a variable, such as `soon`, is refused.
- **Counted from**: The start of the phase. Waiting for resources, fixtures and conditions, and setting the test up, aren't counted.

### 2. When a Limit Is Up

- **The stop**: What is running is stopped the way `Ctrl-C` stops it: its process group gets `SIGTERM`, and `SIGKILL` after `stop_process_wait` seconds (see [`exec` Step Fields](#exec-step-fields)). The steps of the phase that didn't start yet don't start. `post_run` still runs after a `pre_run` or a `run` that timed out.
- **Independent cleanup**: A `post_run` step that timed out is the last of its phase that runs, so a cleanup step that may hang should have a `timeout` of its own, which lets the steps after it run.
- **No race**: A phase or a step that completed before the stop reached it is not a timeout.
- **Expected failures**: A `run` that timed out is a failure like any other, so `expected_failure: true` excuses it.
- **Interrupts**: A test that was stopped by `Ctrl-C` is `Not run` / `Stopped`, whether or not its limit was up.
- **Reports**: The message says which limit was up, e.g. `Run phase timed out after 30s (stopped at step #1)`. In the JUnit report, a `run` timeout is a `<failure type="Timed out">` and a `pre_run` timeout is an `<error type="Pre-test timed out">`. Exit codes follow the status: `1` for a failure and `2` for a test that didn't run.
- **Other steps**: Fixture and condition steps have the step `timeout` too. A fixture step that times out fails the setup of its fixture, and a condition that times out couldn't be checked.
- **Inspecting**: `xeet info` shows the limits that a test, or its base tests, set.

---

## JUnit Results

`xeet run --junit FILE` writes the results of the run to `FILE` as JUnit XML, which CI systems such as Jenkins read to show the result of every test. Under Bazel, a wrapper script can pass the file Bazel expects: `xeet run --junit "$XML_OUTPUT_FILE"`.

- **When**: The file is written when the run ends, also if it was interrupted or ended with an error, and replaced as a whole. The directory of the file is created if needed. A path that can't be used (e.g. a directory) stops `xeet` with exit code `255` before the run starts, and a file that can't be written at the end of the run also ends with `255`.
- **Suites**: A `<testsuite>` for every iteration and matrix permutation, named `xeet`, followed by `[iN]` if there is more than one iteration and `[pM]` if there is more than one global matrix permutation (e.g. `xeet[i1][p0]`). The values of the matrix permutation are listed in its properties.
- **Cases**: A `<testcase>` for every test, in the order of the tests. Its `classname` is the name of the configuration file without its extension, followed by the same `[iN][pM]` suffix, so the same test in another iteration or permutation is a different case.

| Test result | In the report |
|---|---|
| Passed, or failed as expected | A plain case |
| Failed (including an unexpected pass and a `run` that timed out) | `<failure>` |
| Not run (including a pre-run error, a dependency that didn't pass, a `pre_run` that timed out, a fixture error, a condition that couldn't be checked, an interrupted test, and the tests an interrupted run didn't get to start) | `<error>`, matching exit code `2` |
| Skipped (marked to be skipped, a condition that doesn't hold, or a skipped dependency) | `<skipped>` with the reason |

- **Details**: The `type` of a failure or an error is the status shown by `xeet` (e.g. `Pre-test error`), its `message` is the first line of the reason, and its text is the whole reason, shortened if it's very long. For a test that failed or didn't run, `<system-out>` and `<system-err>` hold the last lines of the output of the step that failed, and where its files are. A test that passed carries no output. If its post-run steps failed, a notice about it is in `<system-out>`.
- **Fixtures**: A fixture whose setup failed is a case of its own (`fixture:<name>:setup`), telling why the tests that require it didn't run. A failed teardown doesn't change any result, so it's not a case. It is mentioned in the `<system-err>` of the suite.

---

## Command-Line Usage

### Running Tests

```bash
# Run all tests in the default config (xeet.yaml)
xeet run

# Run with a specific configuration file
xeet run -c path/to/config.yaml

# Run specific tests by exact name or fuzzy pattern
xeet run -t test_name
xeet run -z smoke

# Filter by groups
xeet run -g integration              # Include any test in group 'integration'
xeet run -G api -G v2                # Require tests to belong to both 'api' AND 'v2'
xeet run -X slow                     # Exclude tests in group 'slow'

# Repeat execution (multi-iteration testing)
xeet run -r 5

# Parallel execution across worker threads
xeet run -j                          # Auto-detects half of CPU cores
xeet run -j 4                        # Run with 4 concurrent worker threads

# Test order randomization
xeet run --randomize                 # Randomize test execution order per iteration

# Run tests without setting up and tearing down fixtures
xeet run --no-fixtures

# Run tests alone, without the tests they depend on
xeet run -t job_a --no-deps

# Matrix permutation selection
xeet run -p 0,1                      # Run only specific matrix permutations
xeet run -P 2                        # Exclude specific matrix permutations

# Control output verbosity
xeet run --verbose                   # Detailed per-test output, timings, criteria
xeet run --concise                   # Compact single-line output
xeet run --quiet                     # Minimal output
xeet run --debug                     # Live real-time process tailing and event logs

# Custom output directory for test artifacts
xeet run -O /path/to/artifacts

# Write the results as JUnit XML
xeet run --junit results.xml

# Abort the run after 5 minutes, ending it with its results
xeet run --deadline 300

# Don't start tests after a test failed
xeet run -x
```

### Stopping on Failure

A test failed if it ended `Failed`, or `Not run` for a reason of its own, such as a `pre_run` error, an initialization error or a failed fixture. Skipped, stopped and aborted tests didn't fail, and neither did a test that failed as expected (`expected_failure`).

- `-x`, `--fail-fast`: once a test failed, no new test, matrix permutation or iteration is started. Tests that are already running on other threads (`-j`) are left to end, and `Ctrl-C` stops them. The tests that were never started are reported as `Not run` / `Aborted`, as in an interrupted run, and a notice says which test stopped the run.
- `abort_on_failure: true`, on a test that tells that the tests after it can't pass, e.g. one that checks that the environment booted: if it fails, its matrix permutation is aborted. Its tests that haven't started are reported as `Not run` / `Aborted`, the ones in progress are stopped, and a notice says why. Every matrix permutation, and every iteration, has an environment of its own (see [Fixtures](#fixtures-setup--teardown)), so the other ones run as usual, each with its own test. With `-x`, the whole run stops, as it does for any failure.

The exit code is `3` if tests were left unstarted, as a test failed and others were not run, and `1` if there were none (see [Exit Codes](#exit-codes)).

### Interrupting a Run

- The first `Ctrl-C` stops the tests in progress. No new test, matrix permutation or iteration is started, and the run ends normally, with its summary. Pressing `Ctrl-C` again has no further effect on the tests.
- `SIGTERM`, e.g. from a CI system that ends a run that took too long, is handled like the first `Ctrl-C`: the run ends with its summary, its fixtures are torn down and its results are written (see `--junit`), instead of being killed with nothing. A second `SIGINT` or `SIGTERM` during the teardowns acts like the second `Ctrl-C` (see [Fixtures](#fixtures-setup--teardown)).
- `--deadline SECONDS` aborts the run in the same way once SECONDS passed since it started, after the configuration was loaded. Use it to end the run with its results before an outer time limit does it. The deadline covers the whole run, including the fixture teardowns, so set it below the outer limit with a margin for them. The notice at the end of the run says that the deadline was reached.
- A stopped test is reported as `Not run` / `Stopped`. Its `post_run` steps still run, so cleanup isn't skipped. `Ctrl-C` doesn't interrupt a `post_run` step, but the phase has a time limit (see [Time Limits](#time-limits)).
- Tests that were never started are reported as `Not run` / `Aborted`, in the current matrix permutation and in the permutations and iterations that weren't started. The summary lists them, and a notice says the run was aborted. They count as tests that didn't run in the exit code (see [Exit Codes](#exit-codes)).

### Inspecting Suites & Tests

```bash
# List all tests and one-line descriptions
xeet list

# List all tests including abstract base tests
xeet list -a

# List all available test groups
xeet groups

# Show detailed information about a test definition
xeet info -t my_test

# Show test information with resolved variables and full step details
xeet info -t my_test -x -f
```

### Exporting & Schema Generation

```bash
# Dump the resolved JSON schema for IDE validation
xeet dump schema -t config
xeet dump schema -t test
xeet dump schema -t unified

# Dump a specific test descriptor in YAML
xeet dump test -t my_test

# Query and dump configuration sections using JSONPath
xeet dump config -p "settings.common_steps"
```

---

## Exit Codes

`xeet` returns composite exit codes to facilitate CI/CD integration:

- `0` — All selected tests ran and passed.
- `1` — One or more tests failed.
- `2` — One or more tests could not be run (e.g. `pre_run` error or timeout, a dependency that didn't pass, invalid command, a failed fixture setup, or tests that were never started because the run was interrupted, reached its deadline or stopped on a failure).
- `3` — Both test failures and unrunnable tests occurred (`1 + 2`).
- `255` — `xeet` itself failed, e.g. on an invalid configuration, or a JUnit file that can't be written.

---

## License

This project is licensed under the **GNU Affero General Public License v3.0** (AGPL-3.0). See the [LICENSE](LICENSE) file for details.
