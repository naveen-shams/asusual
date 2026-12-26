"""How single lines are read."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import asusual


def read(line):
    return asusual.read_line(asusual.clean(line))


def literal(line):
    return read(line)[0]


def shape(line):
    return asusual.shape_of(literal(line))


class ReadingTest(unittest.TestCase):
    def test_numbers_are_taken_out_and_kept(self):
        self.assertEqual(read("Tests: 1,214 passed, 3 skipped (99.5%)"), ("Tests: <n> passed, <n> skipped (<n>%)", [1214, 3, 99.5]))

    def test_sizes_are_compared_in_bytes(self):
        for text, size in (("900 kB", 9e5), ("1.5 MiB", 1.5 * 1024**2), ("12 bytes", 12), ("4.0K", 4000), ("2 GB", 2e9)):
            with self.subTest(text):
                self.assertEqual(read(f"wrote {text} today"), ("wrote <size> today", [size]))

    def test_things_that_change_every_time_are_not_numbers(self):
        for line, expected in {
            "2026-12-26T14:00:01.123Z ready": "<time> ready",
            "[Sun Dec 04 04:47:44 2005] ready": "[<time>] ready",
            "Fri Dec 26 14:00:01 GST 2026 ready": "<time> ready",
            "04/Dec/2005:04:47:44 +0000 ready": "<time> ready",
            "26 Dec 2026 ready": "<time> ready",
            "[14:00:01] ready": "[<time>] ready",
            "ready in 1m 23.4s": "ready in <time>",
            "ready in 350 ms": "ready in <time>",
            "at 1766750000 ready": "at <time> ready",
            "commit 3f6959b ready": "commit <id> ready",
            "id 550e8400-e29b-41d4-a716-446655440000": "id <id>",
            "from 142.250.1.1:443 ready": "from <id> ready",
            "port 3000 (pid 4123)": "port <id> (pid <id>)",
            "sshd[991]: ready": "sshd[<id>]: ready",
            "33.2 MB/s": "<rate>",
            "test_a.py ........ [ 42%]": "test_a.py ... [%]",
            "node v20.1.0 ready": "node <version> ready",
        }.items():
            with self.subTest(line):
                self.assertEqual(read(line), (expected, []))

    def test_a_file_size_before_a_date_is_not_part_of_the_date(self):
        self.assertEqual(read("root 20 Dec 26 12:52 a.gz"), ("root <n> <time> a.gz", [20]))

    def test_words_that_look_like_dates_stay(self):
        self.assertEqual(literal("May the build Marshal Sunday"), "May the build Marshal Sunday")

    def test_names_differ_in_the_literal_but_not_in_the_shape(self):
        self.assertNotEqual(literal("PASS src/a.test.js"), literal("PASS src/b.test.js"))
        self.assertEqual(shape("PASS src/a.test.js"), shape("PASS src/b.test.js"))
        self.assertEqual(shape("cannot open 'a b'"), shape("cannot open 'c'"))

    def test_a_longer_list_of_names_is_the_same_shape(self):
        self.assertEqual(shape("ar rcs lib.a f1.o f2.o"), shape("ar rcs lib.a f1.o f2.o g10.o g5.o"))

    def test_build_hashes_and_line_numbers_are_not_part_of_a_name(self):
        for name in ("index-DiwrgTda.js", "index-B2xk_9aQ.js", "index-B5Qt9EMX.js", "index-DW-cJ_xY.js", "index.3f2a9c1be0.js"):
            self.assertEqual(literal("dist/" + name).replace(".#", "-#"), "dist/index-#.js")
        self.assertEqual(literal("src/user-TestComponent.js"), "src/user-TestComponent.js")
        self.assertEqual(literal("a.ts:12:34 unused"), literal("a.ts:15:2 unused"))

    def test_error_codes_are_the_message(self):
        self.assertNotEqual(shape("error TS2304: x"), shape("error TS2322: x"))

    def test_json_lines_keep_their_words(self):
        good = '{"level":"info","msg":"saved","ts":1766750000}'
        bad = '{"level":"error","msg":"refused","ts":1766750001}'
        self.assertEqual(literal(good), "level=info msg=saved")
        self.assertNotEqual(shape(good), shape(bad))

    def test_long_json_lines_keep_their_words(self):
        line = '{"level":"%s","context":"%s","msg":"%s"}'
        self.assertNotEqual(shape(line % ("info", "x " * 900, "saved")), shape(line % ("error", "x " * 900, "refused")))

    def test_very_long_numbers_are_names(self):
        self.assertEqual(read("order " + "7" * 390), ("order <id>", []))

    def test_colour_and_progress_are_removed(self):
        self.assertEqual(asusual.clean("\x1b[32m 10%\r 50%\r\x1b[1m100% done\x1b[0m\r"), "100% done")
        self.assertEqual(asusual.clean("\x1b]8;;http://x\x07link\x1b]8;;\x07"), "link")

    def test_secrets_are_hidden(self):
        for line in ("token=abc123", "DB_PASSWORD: abc123", '"api_key": "abc123"', "Authorization: Bearer abc123",
                     "postgres://app:abc123@db/shop", "key is ghp_abc123abc123abc123abc123"):
            with self.subTest(line):
                self.assertNotIn("abc123", asusual.clean(line))
        self.assertEqual(asusual.clean("tokens: 1200 used"), "tokens: 1200 used")

    def test_lines_that_say_nothing_are_skipped(self):
        self.assertIsNone(read("-----"))

    def test_long_lines_do_not_hang(self):
        for line in ("a" * 100_000, "1" * 100_000, "a-1" * 30_000, "1.1" * 30_000, "/" * 100_000, "Jan 1 " * 20_000):
            read(line)


class OddNumberTest(unittest.TestCase):
    def test_inside_or_near_the_range_is_fine(self):
        for value, seen in ((215, [214] * 5), (230, [214, 218, 220]), (4, [3] * 5), (90, [100, 104]), (117, [1, 52, 28])):
            self.assertFalse(asusual.is_odd(value, seen), (value, seen))

    def test_far_outside_is_odd(self):
        for value, seen in ((12, [214] * 5), (0, [3, 4]), (1, [0, 0]), (900, [100, 104, 99]), (1e6, [2, 50, 9]), (20, [37_000, 160_000])):
            self.assertTrue(asusual.is_odd(value, seen), (value, seen))

    def test_a_counter_may_go_up_but_not_down(self):
        self.assertFalse(asusual.is_odd(500, [1, 2, 3, 4, 5]))
        self.assertTrue(asusual.is_odd(2, [101, 102, 103, 104, 105]))


if __name__ == "__main__":
    unittest.main()
