from xeet import XeetException
from xeet.common import text_file_tail
from xeet.core.events import EventReporter
from xeet.core.result import (TestResult, TestPrimaryStatus, MtrxResult, FixtureResult, StepResult,
                              PhaseResult, RunResult)
from dataclasses import dataclass, field
from datetime import datetime
import xml.etree.ElementTree as ET
import tempfile
import re
import os


_SUITES_NAME = "xeet"
_MAX_TEXT_LEN = 16 * 1024  # Characters, in a single text of the report
_MAX_MESSAGE_LEN = 300
_TAIL_LINES = 30
_TAIL_BYTES = 8 * 1024

#  Color and other control sequences. They only make sense on a terminal.
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
#  Characters that can't appear in an XML 1.0 document, whatever the escaping
_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _clean(text: str) -> str:
    return _ILLEGAL_XML_RE.sub("", _ANSI_RE.sub("", text))


def _bound(text: str, limit: int = _MAX_TEXT_LEN) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[{len(text) - limit} more characters]"


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return _bound(line.strip(), _MAX_MESSAGE_LEN)
    return ""


def _set_text(elem: ET.Element, text: str) -> None:
    elem.text = _bound(_clean(text))


#  Writes the results of a run as a JUnit XML file. The file is created from the results tree when
#  the run ends, which also happens when the run was aborted or ended with an error.
#
#  - A <testsuite> for every iteration and matrix permutation, named 'xeet', followed by the
#    iteration and/or permutation indexes, if there is more than one of them.
#  - A <testcase> for every test (with the same suffix in its classname, so cases of different
#    iterations and permutations don't collide). Tests that failed are <failure>, tests that
#    didn't run (including the ones of an aborted run) are <error>, as in the exit code of xeet.
#  - A fixture whose setup failed also gets a <testcase>, to tell why its tests didn't run.
@dataclass
class JunitReporter(EventReporter):
    path: str = ""
    _timestamps: dict[tuple[int, int], str] = field(default_factory=dict, init=False, repr=False)

    #  Check the file path early, to avoid finding out only when a long run ended
    def __post_init__(self) -> None:
        if not self.path:
            raise XeetException("Empty JUnit file path")
        if os.path.isdir(self.path):
            raise XeetException(f"JUnit file path '{self.path}' is a directory")
        dir_path = self._dir_path()
        try:
            os.makedirs(dir_path, exist_ok=True)
        except OSError as e:
            raise XeetException(f"Can't create the directory of JUnit file '{self.path}' - "
                                f"{e.strerror}")
        if not os.access(dir_path, os.W_OK):
            raise XeetException(f"Can't write JUnit file '{self.path}' - the directory isn't "
                                "writable")

    def _dir_path(self) -> str:
        return os.path.dirname(os.path.abspath(self.path))

    def on_run_start(self) -> None:
        self._timestamps.clear()

    def on_matrix_start(self) -> None:
        self._timestamps[(self.iteration_index, self.mtrx_prmttn_index)] = \
            datetime.now().isoformat(timespec="seconds")

    def on_run_end(self) -> None:
        assert self.run_res is not None
        self._write(self._report(self.run_res))

    def _report(self, run_res: RunResult) -> ET.Element:
        root = ET.Element("testsuites", name=_SUITES_NAME)
        #  The Jenkins schema has no 'skipped' count for the whole report, only for a suite
        totals = {"tests": 0, "failures": 0, "errors": 0}
        total_time = 0.0
        stem = os.path.splitext(os.path.basename(self.rti.xeet_file_path))[0]
        for iter_res in run_res.iter_results:
            for mtrx_res in iter_res.mtrx_results:
                scope = ""
                if run_res.iterations > 1:
                    scope += f"[i{iter_res.iter_n}]"
                if run_res.mtrx_count > 1:
                    scope += f"[p{mtrx_res.mpi}]"
                suite = self._suite(f"{stem}{scope}", f"{_SUITES_NAME}{scope}", mtrx_res,
                                    self._timestamps.get((iter_res.iter_n, mtrx_res.mpi), ""))
                root.append(suite)
                for key in totals:
                    totals[key] += int(suite.get(key, 0))
                total_time += float(suite.get("time", 0))
        for key, value in totals.items():
            root.set(key, str(value))
        root.set("time", f"{total_time:.3f}")
        return root

    def _suite(self, classname: str, name: str, mtrx_res: MtrxResult, timestamp: str
               ) -> ET.Element:
        suite = ET.Element("testsuite", name=name)
        if timestamp:
            suite.set("timestamp", timestamp)
        if mtrx_res.mp:
            props = ET.SubElement(suite, "properties")
            for key, value in mtrx_res.mp.items():
                ET.SubElement(props, "property", name=_clean(f"matrix.{key}"),
                              value=_clean(str(value)))

        cases: list[ET.Element] = []
        for fixture_res in mtrx_res.fixture_results:
            if fixture_res.setup_failed:
                cases.append(self._fixture_setup_case(classname, fixture_res))
        for test_res in sorted(mtrx_res.results.values(), key=lambda r: r.test.index):
            cases.append(self._test_case(classname, test_res))
        suite.extend(cases)

        tallies = {"failures": "failure", "errors": "error", "skipped": "skipped"}
        suite.set("tests", str(len(cases)))
        for attr, tag in tallies.items():
            suite.set(attr, str(sum(1 for case in cases if case.find(tag) is not None)))
        suite.set("time", f"{mtrx_res.duration:.3f}")

        notes = self._teardown_notes(mtrx_res)
        if notes:
            _set_text(ET.SubElement(suite, "system-err"), notes)
        return suite

    @staticmethod
    def _teardown_notes(mtrx_res: MtrxResult) -> str:
        lines = []
        for fixture_res in mtrx_res.fixture_results:
            if fixture_res.teardown_failed:
                lines.append(f"NOTICE: fixture '{fixture_res.name}' teardown failed: "
                             f"{_first_line(fixture_res.teardown_error_summary())}")
            elif fixture_res.teardown_skip_reason:
                lines.append(f"NOTICE: fixture '{fixture_res.name}' teardown skipped: "
                             f"{fixture_res.teardown_skip_reason}")
        return "\n".join(lines)

    def _fixture_setup_case(self, classname: str, fixture_res: FixtureResult) -> ET.Element:
        case = ET.Element("testcase", name=f"fixture:{fixture_res.name}:setup",
                          classname=classname, time=f"{fixture_res.setup_res.duration:.3f}")
        summary = fixture_res.setup_error_summary()
        self._add_verdict(case, "error", "Fixture setup error", summary)
        self._add_output(case, [fixture_res.setup_res])
        return case

    def _test_case(self, classname: str, res: TestResult) -> ET.Element:
        case = ET.Element("testcase", name=res.test.name, classname=classname,
                          time=f"{res.duration:.3f}")
        primary = res.status.primary
        status_text = str(res.status)
        summary = res.status_summary() or res.status_reason
        if primary == TestPrimaryStatus.Failed:
            self._add_verdict(case, "failure", status_text, summary)
        elif primary == TestPrimaryStatus.NotRun:
            self._add_verdict(case, "error", status_text, summary)
        elif primary == TestPrimaryStatus.Skipped:
            ET.SubElement(case, "skipped", message=_clean(_first_line(res.status_reason)))
            return case
        if primary in (TestPrimaryStatus.Failed, TestPrimaryStatus.NotRun):
            self._add_output(case, [res.pre_run_res, res.main_res], res.post_run_notice())
        elif res.post_run_notice():
            _set_text(ET.SubElement(case, "system-out"), res.post_run_notice())
        return case

    @staticmethod
    def _add_verdict(case: ET.Element, tag: str, status_text: str, summary: str) -> None:
        text = summary or status_text
        elem = ET.SubElement(case, tag, type=_clean(status_text),
                             message=_clean(_first_line(text) or status_text))
        _set_text(elem, text)

    #  Adds what the step that failed the test wrote, with the notice about a failed post-run,
    #  if there is one
    @staticmethod
    def _add_output(case: ET.Element, phases: list[PhaseResult], notice: str = "") -> None:
        step_res = JunitReporter._failing_step(phases)
        out = [notice] if notice else []
        err = ""
        if step_res is not None:
            step = step_res.step
            out.append(f"{step_res.phase_res.name} step #{step.step_index} ({step.print_name()})")
            out.append(f"Output directory: {step_res.output_dir}")
            stdout = JunitReporter._tail(getattr(step_res, "stdout_file", ""))
            if stdout:
                out.append(f"--- stdout tail ---\n{stdout}")
            err = JunitReporter._tail(getattr(step_res, "stderr_file", ""))
        if out:
            _set_text(ET.SubElement(case, "system-out"), "\n".join(out))
        if err:
            _set_text(ET.SubElement(case, "system-err"), err)

    @staticmethod
    def _failing_step(phases: list[PhaseResult]) -> StepResult | None:
        for phase_res in phases:
            for step_res in phase_res.steps_results:
                if step_res.failed or not step_res.completed:
                    return step_res
        return None

    @staticmethod
    def _tail(file_path: str) -> str:
        if not file_path:
            return ""
        try:
            return text_file_tail(file_path, _TAIL_LINES, _TAIL_BYTES).strip("\n")
        except OSError:
            return ""

    #  Write to a temporary file first, so a reader never sees a partial report
    def _write(self, root: ET.Element) -> None:
        ET.indent(root)
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(dir=self._dir_path(), prefix=".xeet-junit-",
                                            suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, self.path)
        except OSError as e:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise XeetException(f"Error writing JUnit file '{self.path}' - "
                                f"{e.strerror or e}")
