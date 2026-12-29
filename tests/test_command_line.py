"""The program as it is really used: started from a shell, around real commands."""

import gzip
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import asusual

PROGRAM = asusual.__file__


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.memory = self.folder / "memory"
        self.env = dict(os.environ, ASUSUAL_HOME=str(self.memory))
        self.script = self.folder / "job.py"

    def start(self, *args, **options):
        settings = dict(cwd=self.folder, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return subprocess.Popen([sys.executable, PROGRAM, *args], **{**settings, **options})

    def asusual(self, *args, stdin=None):
        process = self.start(*args, stdin=subprocess.PIPE)
        out, err = process.communicate(stdin, timeout=60)
        return process.returncode, out, err.decode()

    def job(self, code, *options):
        self.script.write_text(code, encoding="utf-8")
        return self.asusual(*options, sys.executable, "job.py")

    def learn(self, code="print('start'); print('200 files')", *options):
        """One real run, counted five times. Starting Python ten times per test is slow."""
        self.job(code, *options)
        memory = asusual.Memory.open(next(self.memory.glob("*.json.gz")))
        memory.past *= 5
        memory.save()

    def test_output_errors_and_exit_code_pass_through_unchanged(self):
        body = "import sys; sys.stdout.buffer.write(b'a\\xff\\r\\nb'); sys.stderr.write('oops'); sys.exit(7)"
        code, out, err = self.job(body)
        self.assertEqual((code, out), (7, b"a\xff\r\nb"))
        self.assertTrue(err.startswith("oops"))

    def test_reports_after_five_good_runs(self):
        self.learn()
        code, _, err = self.job("print('start'); print('0 files')")
        self.assertEqual(code, 0)
        self.assertIn("1 thing was not as usual", err)
        self.assertIn("0, usually 200", err)

    def test_quiet_says_nothing_when_as_usual(self):
        self.learn()
        self.assertEqual(self.job("print('start'); print('200 files')", "-q"), (0, b"", ""))

    def test_quiet_failure_shows_the_new_lines_and_where_the_rest_is(self):
        self.learn()
        code, out, err = self.job("print('start'); raise SystemExit('disk full')", "-q")
        self.assertEqual((code, out), (1, b""))
        self.assertIn("disk full", err)
        log = Path(err.strip().splitlines()[-1].split("Full output: ")[1])
        self.assertIn("disk full", log.read_text())

    def test_quiet_first_failure_shows_the_last_lines(self):
        _, _, err = self.job("print('connecting'); raise SystemExit(2)", "-q")
        self.assertIn("connecting", err)

    def test_strict_changes_the_exit_code_only_when_something_is_unusual(self):
        self.learn()
        self.assertEqual(self.job("print('start'); print('200 files')", "--strict")[0], 0)
        self.assertEqual(self.job("print('start'); print('0 files')", "--strict")[0], 3)
        self.assertEqual(self.job("raise SystemExit(9)", "--strict")[0], 9)

    def test_json(self):
        self.learn()
        code, out, _ = self.job("print('start'); print('0 files')", "--json")
        result = json.loads(out)
        self.assertEqual((code, result["exit_code"], result["as_usual"], result["learning"]), (0, 0, False, False))
        self.assertEqual(result["findings"], [{"kind": "number", "text": "0 files", "detail": "0, usually 200"}])

    def test_ok_show_list_and_forget(self):
        self.learn()
        self.job("print('start'); print('0 files')")
        self.assertIn("0, usually 200", self.asusual("--show")[2])
        self.assertIn("now counts as usual", self.asusual("--ok")[2])
        self.assertIn("as usual (", self.job("print('start'); print('0 files')")[2])
        self.assertIn("job.py", self.asusual("--list")[1].decode())
        self.assertEqual(self.asusual("--forget", sys.executable, "job.py")[0], 0)
        self.assertEqual(self.asusual("--list")[1], b"")
        self.assertEqual(self.asusual("--ok")[0], 1)

    def test_reading_from_a_pipe(self):
        for _ in range(5):
            self.asusual("--name", "nightly", stdin=b"start\n200 files\n")
        code, out, err = self.asusual("--name", "nightly", stdin=b"start\n")
        self.assertEqual((code, out), (0, b"start\n"))
        self.assertIn("MISSING  200 files", err)
        self.assertEqual(self.asusual(stdin=b"x")[0], 2)

    def test_a_name_is_the_same_command_in_every_folder(self):
        self.learn("print('200 files')", "--name", "job")
        other = self.folder / "other"
        other.mkdir()
        (other / "job.py").write_text("print('0 files')")
        process = self.start("--name", "job", sys.executable, "job.py", cwd=other)
        self.assertIn(b"usually 200", process.communicate(timeout=60)[1])

    def test_one_argument_with_spaces_is_run_by_the_shell(self):
        code, out, _ = self.asusual("echo one&& echo two")
        self.assertEqual((code, out.split()), (0, [b"one", b"two"]))

    def test_options_after_the_command_belong_to_the_command(self):
        code, out, _ = self.asusual("--", sys.executable, "-c", "import sys; print(sys.argv[1:])", "--quiet", "--ok")
        self.assertEqual((code, out.strip()), (0, b"['--quiet', '--ok']"))

    def test_unknown_command(self):
        code, _, err = self.asusual("no-such-command-here")
        self.assertEqual(code, 127)
        self.assertIn("command not found", err)
        self.assertEqual(self.asusual("--list")[1], b"")

    def test_output_appears_while_the_command_runs(self):
        self.script.write_text("import time; print('first'); time.sleep(2)")
        process = self.start(sys.executable, "job.py")
        self.assertEqual(process.stdout.readline().strip(), b"first")
        self.assertIsNone(process.poll())
        process.communicate(timeout=60)

    def test_a_background_process_does_not_keep_it_waiting(self):
        began = time.monotonic()
        self.job(
            "import subprocess, sys; print('started');"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], cwd=sys.prefix)"
        )
        self.assertLess(time.monotonic() - began, 12)

    def test_a_reader_that_stops_early(self):
        self.script.write_text("for i in range(100000): print('line', i)")
        process = self.start(sys.executable, "job.py")
        process.stdout.readline()
        process.stdout.close()
        err = process.stderr.read().decode()
        process.stderr.close()
        self.assertEqual(process.wait(60), 0)
        self.assertNotIn("Traceback", err)

    def test_damaged_history_is_set_aside(self):
        self.learn()
        path = next(self.memory.glob("*.json.gz"))
        path.write_bytes(b"not gzip")
        code, _, err = self.job("print('start')")
        self.assertEqual(code, 0)
        self.assertIn("damaged", err)
        self.assertEqual(len(list(self.memory.glob("*.damaged"))), 1)

    def test_history_that_cannot_be_written_does_not_stop_the_command(self):
        self.memory.write_text("a file where the folder should be")
        code, out, err = self.job("print('start'); raise SystemExit(4)")
        self.assertEqual((code, out.strip()), (4, b"start"))
        self.assertNotIn("Traceback", err)

    def test_runs_at_the_same_time_are_all_remembered(self):
        self.script.write_text("print('start')")
        running = [self.start(sys.executable, "job.py") for _ in range(8)]
        for process in running:
            process.communicate(timeout=60)
        self.assertIn("8 good runs", self.asusual("--list")[1].decode())

    def test_secrets_are_not_stored(self):
        self.asusual(sys.executable, "-c", "print('login token=hunter2 ok')", "--password=hunter2")
        self.assertNotIn(b"hunter2", gzip.decompress(next(self.memory.glob("*.json.gz")).read_bytes()))
        self.assertIn("nothing to accept", self.asusual("--ok")[2])
        self.assertEqual(len(list(self.memory.glob("*.json.gz"))), 1)

    def test_a_change_in_a_group_of_lines_is_reported_three_times(self):
        # Names of groups must not depend on Python's random hash order, which differs in every process.
        body = "for name in 'api web docs site shop blog'.split(): print('Building', name, 'ok')"
        self.learn(body)
        for _ in range(3):
            self.assertIn("MISSING", self.job("print('start')")[2])
        self.assertIn("as usual (", self.job("print('start')")[2])

    @unittest.skipIf(os.name == "nt", "signals work differently on Windows")
    def test_ctrl_c_reaches_the_command_and_is_not_remembered(self):
        self.script.write_text(
            "import time\nprint('ready')\ntry: time.sleep(30)\nexcept KeyboardInterrupt: print('tidied up')"
        )
        process = self.start(sys.executable, "job.py", start_new_session=True)
        process.stdout.readline()
        os.killpg(process.pid, signal.SIGINT)
        out, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, out), (130, b"tidied up\n"))
        self.assertIn(b"interrupted", err)
        self.assertEqual(self.asusual("--list")[1], b"")

    @unittest.skipIf(os.name == "nt", "signals work differently on Windows")
    def test_a_command_ended_by_a_signal(self):
        self.assertEqual(self.job("import os; os.kill(os.getpid(), 9)")[0], 137)

    def test_help_and_reports_are_plain_text(self):
        self.env["FORCE_COLOR"] = "1"
        self.assertNotIn(b"\x1b", self.asusual("--help")[1])
        found = [{"kind": kind, "text": "a line", "detail": "0, usually 9"} for kind in asusual.LABELS]
        screen = io.StringIO()
        screen.isatty = lambda: True
        with mock.patch("sys.stderr", screen):
            for failed in (False, True):
                asusual.report({"found": found, "compared": 5, "left_out": 0, "failed": failed, "code": 1})
        self.assertIn("MISSING  a line", screen.getvalue())
        self.assertNotIn("\x1b", screen.getvalue())


if __name__ == "__main__":
    unittest.main()
