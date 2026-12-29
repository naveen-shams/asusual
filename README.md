# asusual

**Exit code 0 means the command finished. It doesn't mean it did its job.**

Put `asusual` in front of a command you run often. It learns what that command normally prints, and tells you when a run was different: a line that is new, a line that never came, or a number far from its usual range.

![pytest ends green with "22 passed" and exit code 0. asusual points out that tests/test_login.py did not run, and that 22 tests is not the usual 33 to 34.](https://raw.githubusercontent.com/naveen-shams/asusual/main/docs/screenshot.png)

The login tests are gone, and pytest is happy. Nothing failed, because nothing ran.

## Install

You need Python 3.9 or newer. There is nothing else to install.

```
pip install asusual
```

`pipx install asusual` works too. Or copy the single file [`asusual.py`](https://github.com/naveen-shams/asusual/blob/main/asusual.py) anywhere and use `python asusual.py` in place of `asusual`.

## Use it

```
asusual npm test
asusual ./backup.sh
asusual "make && make deploy"        # quotes, if the shell should run it
journalctl -u myapp --since today | asusual --name myapp
```

The output and the exit code stay the same, so you can add it to anything. The first 5 good runs are for learning. After that, each run ends with `as usual` or with a short list of what was not.

| | |
|---|---|
| **NEW** | A kind of line that no earlier run printed |
| **CHANGED** | A line that opens the same way but goes on differently |
| **MISSING** | A line that every earlier run printed, but not this one |
| **NUMBER** | A count, size or percentage far from its usual range |
| **TIME** | The whole run took far longer, or was over suspiciously fast |

If the change is fine, run `asusual --ok`. If you do nothing, it is reported three times and then counts as usual.

**When a command fails**, you get the lines that no good run ever printed. In a long build log, that is usually the part you were going to search for. This works from the second run on.

### Scheduled jobs

With `-q`, a normal run prints nothing at all. Cron sends mail only when there is output, so you get mail only when something is off:

```
0 3 * * *  asusual -q /home/me/backup.sh
```

### CI

`--strict` turns an unusual success into exit code 3. Set `ASUSUAL_HOME` to a folder that your CI keeps between runs, and give the job a name so that it doesn't depend on the folder it runs in:

```
ASUSUAL_HOME=.asusual asusual --strict --name tests npm test
```

### AI coding agents

Agents trust a green result, and they pay for every line they read. Add this to your `CLAUDE.md` or `AGENTS.md`:

> Run tests and builds as `asusual -q <command>`. No output means it went as usual. If it reports something missing or a number that dropped, find out why before you say the work is done.

### All options

| | |
|---|---|
| `-q`, `--quiet` | Hide the output and print only what was not as usual. The full output of the last run is kept in a file |
| `-s`, `--strict` | Exit with 3 if a successful run was not as usual |
| `-n`, `--name NAME` | Remember under this name, in any folder. Needed when reading from a pipe |
| `--json` | Hide the output and print the result as JSON |
| `--ok` | Count what was reported last time as usual. After a failed run, this accepts its exit code too |
| `--show` | Show the last report again |
| `--list` | List the commands that are remembered |
| `--forget COMMAND` | Forget a command |

Without `--name`, a command is remembered for the folder you run it in.

## Does it work?

I broke 14 real commands in ways that still end with exit code 0: a backup of a database that was down, a typo in `go test -run`, `apt-get update` without a reachable mirror, and so on. asusual reported **all 14**. Before that, it stayed quiet in **278 of 280** healthy runs, in which files, rows and tests were added along the way.

These are examples, not a benchmark, and some of them shaped the rules. The [measurements](https://github.com/naveen-shams/asusual/blob/main/docs/measurements.md) say which, and how to repeat them.

## How it works

Most tools look for bad words in the output. That can't work here: a backup that copied nothing contains no bad words. The most telling line is often the one that isn't there.

Research has a name for this approach. [Daikon](https://plse.cs.washington.edu/daikon/) watches a program run and works out what always holds. [Mining Invariants from Console Logs](https://www.usenix.org/conference/usenix-atc-10/mining-invariants-console-logs-system-problem-detection) (2010) did it with the logs of large systems. asusual brings the idea to a single command on your own computer:

1. **Take out what always changes.** Times, ids, hashes, ports and versions are ignored. Numbers and sizes are set aside to be compared.
2. **Keep names apart from sentences.** `PASS cart.test.js` and `PASS login.test.js` are the same kind of line, so a new test file is not news. But a file that was there every time, and isn't now, is.
3. **Learn which words may vary.** After `Building api`, `Building web` and `Building docs`, a line `Building admin` is fine. `Upload done` turning into `Upload failed` is not, because that word never varied.
4. **Judge numbers by their own past.** 214 to 220 tests makes 12 unusual. A number that has always been 0 may not become 3, and one that was never 0 may not become 0.
5. **Don't learn from bad days.** A failed run teaches nothing, and a reported value doesn't widen the usual range until you accept it or it has been reported three times.

No AI, no network, no settings.

## Good to know

- **It can only see what is printed.** If your backup script says nothing about sizes, add an `ls -l` of the result.
- **It learns from what it gets.** If the first 5 runs are already broken, broken is what it calls usual.
- **Some things pass unseen:** a small drop, such as 214 tests to 200, a line that only comes sometimes, a changed version number, or how long a single step took.
- **It is not for full-screen programs** such as `vim` or `top`. The command writes to a pipe, so progress bars may look simpler than usual.
- **What is stored:** the lines of the last 20 good runs, in `~/.local/state/asusual` (Windows: `%LOCALAPPDATA%\asusual`). Values that look like passwords, tokens or keys are blanked first, but no filter knows them all. With `-q` and `--json`, the full output of the last run is stored as it was.
- **Tested** on Windows 11 with Python 3.14, and on Linux with 3.9 and 3.11. The automatic tests also pass on macOS with Python 3.14.

## Similar tools

- [logdelta](https://github.com/anthonymerx/logdelta) and [LogJuicer](https://github.com/logjuicer/logjuicer) compare log files that you give them. They are the better choice for digging into one large log. asusual collects the good runs by itself, and also watches the numbers.
- `chronic`, from moreutils, hides the output of a command unless it fails. `asusual -q` also speaks up when it "succeeds".

## Development

```
python -m unittest discover -s tests
```

Everything is in `asusual.py`, and it uses only Python's standard library. MIT license.
