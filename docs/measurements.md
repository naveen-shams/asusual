# Measurements

Real tools were run through asusual in a Debian container. Each one had 25 healthy runs, with everyday changes between them: tests were added, rows were inserted, files were copied. The first 5 runs were for learning and the other 20 were judged. Then something was broken in a way that **still ends with exit code 0**.

| Command | What broke | Healthy runs reported | Break reported | What it said, in part |
|---|---|---|---|---|
| `pytest` (click's own 1,300 tests) | A test file was renamed and is no longer collected | 0 of 20 | Yes | `705 passed`, usually 1226 to 1231 |
| `go test -v -run ...` (google/uuid) | A typo in `-run`, so no test matches | 0 of 20 | Yes | `ok ... [no tests to run]` |
| `jest --passWithNoTests` | The file pattern stopped matching | 0 of 20 | Yes | Missing: `Tests: 4 passed, 4 total` |
| `pg_dump \| gzip` | The database is down | 0 of 20 | Yes | `20` bytes, usually 40455 to 163466 |
| `rsync -a --stats` | The source disk is not mounted | 0 of 20 | Yes | `Number of files: 1`, usually `204` |
| `apt-get update` | The mirror cannot be reached | 0 of 20 | Yes | New: `W: Failed to fetch` |
| `curl -s` without `-f` | The server answers with an error page | 0 of 20 | Yes | `13` lines, usually 4001 to 4186 |
| `vite build` | The app's code is no longer included | 0 of 20 | Yes | `0.71 kB`, usually 86 kB |
| `psql -f import.sql` | The table was renamed, and psql goes on after errors | 0 of 20 | Yes | New: `ERROR: relation "orders" does not exist` |
| `python -m unittest discover` | A test file was renamed | 0 of 20 | Yes | `Ran 46 tests`, usually 61 to 66 |
| `make` | A file called `all` appeared, so make does nothing | 0 of 20 | Yes | New: `make: 'all' is up to date.` |
| `npm install` | The list of dependencies was lost | 0 of 20 | Yes | Missing: `added 4 packages` |
| `tar czvhf` | A folder was moved | 0 of 20 | Yes | Missing: `data/photos/38.bin`, and 85 more |
| `git pull` | The remote's branch was turned back | 2 of 20 | Yes | New: `(forced update)` |
| **Total** | | **2 of 280** | **14 of 14** | |

## How to read this

- **These are examples, not a benchmark.** The rules were adjusted while looking at the first eight commands.
- **The last six were written afterwards**, to see how the rules do on output they had not met. On the first try all six breaks were reported, and 11 of 120 healthy runs were too: 10 from `make`, whose link line gets longer with every new file, and 1 from `git pull`. That led to one more rule: a longer list of file names is still the same line.
- **The numbers move a little between runs**, because the everyday changes are random. In earlier rounds jest was reported 3 times, because it sometimes adds "estimated 1 s" to its timing line.
- click's pager tests were left out. One of them fails at random when the computer is busy.

## Speed

On one Windows PC (Python 3.14), asusual read about 10,000 long log lines a second. Judging a run with 6,700 different lines against 20 earlier runs took 0.6 seconds, and saving it took 1.4 seconds. For a command that prints a few hundred lines, starting Python takes longer than the rest.

## Run it yourself

```
cd measure
docker build -t asusual-measure .
docker run --rm -v "$PWD/../asusual.py:/asusual.py:ro" asusual-measure
```

The script is [measure/measure.py](../measure/measure.py). Add numbers from 0 to 13 after `python3 /measure.py` to run only some of the commands.
