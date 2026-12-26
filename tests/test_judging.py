"""What is reported over a series of runs."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import asusual


class JudgingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.memory = asusual.Memory(Path(folder.name), "test", "")

    def run_with(self, text, code=0, secs=1.0):
        output = asusual.Output()
        for line in text.splitlines():
            output.add(line)
        run = asusual.settle(self.memory, output, code, secs)
        # Go through the file each time, as real runs do.
        self.memory.save()
        self.memory = asusual.Memory.open(self.memory.path)
        return [(f["kind"], f["text"]) for f in run["found"]]

    def learn(self, text, times=5):
        for i in range(times):
            self.assertEqual(self.run_with(text.replace("{i}", str(i))), [])

    def test_nothing_is_said_while_learning(self):
        for i in range(5):
            self.assertEqual(self.run_with(f"line of its own {'abcde'[i]} {i}"), [])

    def test_the_same_output_is_as_usual(self):
        self.learn("start\ntook {i} ms\ndone", times=30)

    def test_new_line(self):
        self.learn("start\ndone")
        self.assertEqual(self.run_with("start\nwarning: disk is old\ndone"), [("new", "warning: disk is old")])

    def test_missing_line_is_shown_as_it_really_looked(self):
        self.learn("start\nUploaded 41{i} files\ndone")
        self.assertEqual(self.run_with("start\ndone"), [("missing", "Uploaded 410 files")])

    def test_one_missing_name_out_of_many(self):
        self.learn("PASS a.test.js\nPASS b.test.js\nPASS auth.test.js")
        self.assertEqual(self.run_with("PASS a.test.js\nPASS b.test.js"), [("missing", "PASS auth.test.js")])

    def test_many_missing_lines_of_one_kind_are_one_finding(self):
        self.learn("start\n--- PASS: TestA\n--- PASS: TestB\n--- PASS: TestC")
        self.assertEqual(self.run_with("start"), [("missing", "--- PASS: TestA")])
        self.assertEqual(self.memory.last["found"][0]["detail"], "and 2 more like it")

    def test_a_renamed_file_is_not_missing(self):
        self.learn("PASS a.test.js\nPASS b.test.js")
        self.assertEqual(self.run_with("PASS a.test.js\nPASS c.test.js"), [])

    def test_a_line_that_comes_and_goes_is_not_missed(self):
        for i in range(5):
            self.run_with("start\ndone" + "\ncache was cold" * (i % 2))
        self.assertEqual(self.run_with("start\ndone"), [])

    def test_a_line_that_changed_its_form_is_one_finding(self):
        self.learn("Number of files: 203 (reg: 202, dir: 1)\ndone")
        for _ in range(3):
            self.assertEqual(self.run_with("Number of files: 1 (dir: 1)\ndone"), [("changed", "Number of files: 1 (dir: 1)")])
        self.assertEqual(self.run_with("Number of files: 1 (dir: 1)\ndone"), [])

    def test_number_far_from_usual(self):
        self.learn("Tests: 21{i} passed")
        self.assertEqual(self.run_with("Tests: 12 passed"), [("number", "Tests: 12 passed")])
        self.assertEqual(self.memory.last["found"][0]["detail"], "12, usually 210 to 214")

    def test_number_in_a_line_whose_file_name_changes(self):
        self.learn("wrote backup-2026-12-0{i}.gz (1{i}0 MB)")
        self.assertEqual(self.run_with("wrote backup-2026-12-09.gz (20 bytes)")[0][0], "number")

    def test_number_of_lines(self):
        self.learn("\n".join(f"copied photo{i}.jpg" for i in range(1000, 1040)))
        found = self.run_with("copied photo5000.jpg\ncopied photo5001.jpg")
        self.assertEqual([kind for kind, _ in found], ["number"])
        self.assertIn("2 lines like this, usually 40", self.memory.last["found"][0]["detail"])

    def test_no_output_at_all(self):
        self.learn("a\nb")
        self.assertEqual(self.run_with(""), [("missing", "It printed nothing.")])

    def test_time(self):
        for secs in (30, 32, 31, 33, 30):
            self.run_with("done", secs=secs)
        self.assertEqual(self.run_with("done", secs=0.4), [("time", "It took 0.4 s.")])
        self.assertEqual(self.run_with("done", secs=200), [("time", "It took 3 min 20 s.")])
        self.assertEqual(self.run_with("done", secs=45), [])

    def test_a_word_that_varies_may_vary_but_not_into_trouble(self):
        self.learn("Building api ok\nBuilding web ok\nBuilding docs ok")
        self.assertEqual(self.run_with("Building api ok\nBuilding web ok\nBuilding docs ok\nBuilding admin ok"), [])
        found = self.run_with("Building api ok\nBuilding web ok\nBuilding docs ok\nBuilding admin failed")
        self.assertEqual(found, [("new", "Building admin failed")])

    def test_a_change_is_reported_three_times_and_then_usual(self):
        self.learn("start\n200 files\nuploaded\ndone")
        changed = "start\n20 files\nnotice of change\ndone"
        for _ in range(3):
            kinds = [kind for kind, _ in self.run_with(changed)]
            self.assertEqual(kinds, ["new", "missing", "number"])
        self.assertEqual(self.run_with(changed), [])

    def test_ok_makes_it_usual_at_once(self):
        self.learn("start\n200 files\nuploaded")
        changed = "start\n20 files\nnotice of change"
        self.assertEqual(len(self.run_with(changed)), 3)
        asusual.accept(self.memory)
        self.assertEqual(self.run_with(changed), [])

    def test_a_reported_run_does_not_move_what_is_usual(self):
        self.learn("200 files")
        self.run_with("20 files")
        self.assertEqual(self.run_with("30 files"), [("number", "30 files")])

    def test_failed_run_shows_what_no_good_run_printed(self):
        self.learn("start\ncompiling\nlinking\ndone", times=2)
        found = self.run_with("start\ncompiling\nerror: no space left", code=1)
        self.assertEqual(found, [("new", "error: no space left"), ("missing", "linking"), ("missing", "done")])

    def test_failed_runs_are_not_learned_from(self):
        self.learn("start\ndone")
        for _ in range(9):
            self.assertIn(("new", "boom"), self.run_with("start\nboom", code=1))
        self.assertEqual(self.run_with("start\nboom\ndone"), [("new", "boom")])

    def test_ok_after_a_failure_accepts_the_exit_code(self):
        self.learn("start")
        self.run_with("start\n3 style notes", code=1)
        asusual.accept(self.memory)
        self.assertEqual(self.run_with("start\n3 style notes", code=1), [])
        self.assertFalse(self.memory.last["failed"])

    def test_chatty_command_only_reports_trouble(self):
        words = "red green blue white black pink brown grey gold teal navy lime".split()
        for i in range(10):
            self.run_with(f"start\n{words[i]} and then {words[-i]} {'x ' * i}")
        self.assertEqual(self.run_with("start\nsome words of its own"), [])
        self.assertEqual(self.memory.last["left_out"], 1)
        self.assertEqual(self.run_with("start\nfatal: out of paint"), [("new", "fatal: out of paint")])

    def test_huge_output_is_kept_by_shape(self):
        limit, asusual.MAX_LITERALS = asusual.MAX_LITERALS, 10
        self.addCleanup(setattr, asusual, "MAX_LITERALS", limit)
        self.learn("\n".join(f"copied {chr(97 + i)}.txt" for i in range(26)))
        self.assertLess(len(self.memory.past[-1]["lines"]), 12)


if __name__ == "__main__":
    unittest.main()
