"""Usage: measure.py [scenario numbers]. Runs real tools through asusual: 25 healthy runs with everyday changes, then one
silent failure that still ends with exit code 0. See docs/measurements.md."""

import json
import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HEALTHY = 25
DB = "su postgres -c"

# click's pager tests are left out because one of them fails at random when the computer is busy.
# name: (setup, script that is run every time, everyday change before run $i, the break)
SCENARIOS = {
    "pytest: a test file is renamed and no longer collected": (
        "cp -r /src/click .",
        "cd click && /src/venv/bin/pytest -p no:cacheprovider tests -k 'not pager'",
        "[ $((i % 4)) = 0 ] && printf 'def test_extra_%s(): pass\\n' $i >> click/tests/test_utils.py",
        "mv click/tests/test_options.py click/tests/options.py",
    ),
    "go test: -run has a typo and matches nothing": (
        "cp -r /src/uuid . && echo Test > filter",
        "cd uuid && go test -count=1 -v -run $(cat ../filter) ./...",
        "[ $((i % 4)) = 0 ] && printf 'package uuid\\nimport \"testing\"\\nfunc TestExtra%s(t *testing.T) {}\\n' $i > uuid/x${i}_test.go",
        "echo Tset > filter",
    ),
    "jest --passWithNoTests: the pattern stops matching": (
        "cp -r /src/js . && cd js && for n in a b c d; do echo \"test('$n works', () => {})\" > $n.test.js; done",
        "cd js && npx jest --passWithNoTests",
        "[ $((i % 4)) = 0 ] && echo \"test('extra $i', () => {})\" >> js/a.test.js",
        "cd js && for n in a b c d; do mv $n.test.js $n.tests.js; done",
    ),
    "pg_dump | gzip: the database is down": (
        f"service postgresql start && sleep 3 && {DB} 'createdb shop' && {DB} \"psql -q shop -c 'create table orders (id serial, note text)'\"",
        f"{DB} 'pg_dump shop' | gzip > shop.sql.gz; ls -l shop.sql.gz; echo Backup finished",
        f"{DB} \"psql -q shop -c 'insert into orders (note) select md5(random()::text) from generate_series(1, 300)'\"",
        "service postgresql stop",
    ),
    "rsync: the source disk is not mounted": (
        "mkdir photos backup && for n in $(seq 200); do head -c 20000 /dev/urandom > photos/$n.jpg; done",
        "rsync -a --stats photos/ backup/",
        "for n in $(seq $((RANDOM % 9 + 1))); do head -c $((RANDOM + 9000)) /dev/urandom > photos/run$i-$n.jpg; done",
        "rm -r photos && mkdir photos",
    ),
    "apt-get update: the mirror cannot be reached": (
        "true",
        "apt-get update",
        "true",
        "sed -i 's/deb.debian.org/deb.debian.invalid/' /etc/apt/sources.list.d/*",
    ),
    "curl without -f: the server answers with an error page": (
        "mkdir www && { python3 -m http.server 8123 -d www >/dev/null 2>&1 & sleep 1; }",
        "curl -s http://localhost:8123/prices.csv -o prices.csv; wc -l prices.csv; echo Import finished",
        "seq $((RANDOM % 200 + 4000)) > www/prices.csv",
        "rm www/prices.csv",
    ),
    "vite build: the app's code is no longer included": (
        "cp -r /src/web . && cd web && echo '<div id=a></div><script type=module src=/main.js></script>' > index.html"
        " && echo \"import _ from 'lodash-es'; document.body.textContent = _.chunk([1,2,3], 2) + _.VERSION\" > main.js",
        "cd web && npx vite build",
        "echo \"console.log('change $i')\" >> web/main.js",
        "echo > web/main.js",
    ),
    # Scenarios 8 to 13 were written after the rules were finished, to see how they do on unknown output.
    "psql -f: the table was renamed, and psql goes on after errors": (
        f"service postgresql start && sleep 3 && {DB} 'createdb shop' && {DB} \"psql -q shop -c 'create table orders (id serial, note text)'\""
        " && for n in 1 2 3; do echo 'insert into orders (note) select md5(random()::text) from generate_series(1, 50);'; done > /tmp/import.sql"
        " && echo 'select count(*) from orders;' >> /tmp/import.sql",
        f"{DB} 'psql shop -f /tmp/import.sql' 2>&1",
        "sed -i \"s/1, [0-9]*/1, $((RANDOM % 20 + 40))/\" /tmp/import.sql",
        f"{DB} \"psql -q shop -c 'alter table orders rename to orders_old'\"",
    ),
    "python -m unittest discover: a test file is renamed": (
        "mkdir tests && for n in a b c; do printf 'import unittest\nclass T(unittest.TestCase):\n' > tests/test_$n.py;"
        " for k in $(seq 20); do echo \"    def test_$k(self): pass\" >> tests/test_$n.py; done; done",
        "python3 -m unittest discover -s tests 2>&1",
        "[ $((i % 4)) = 0 ] && echo \"    def test_extra_$i(self): pass\" >> tests/test_a.py",
        "mv tests/test_b.py tests/b_test.py",
    ),
    "make: a file called 'all' appears, so make does nothing": (
        "for n in $(seq 12); do echo \"int f$n(void) { return $n; }\" > f$n.c; done"
        " && printf 'all: $(patsubst %%.c,%%.o,$(wildcard *.c))\\n\\tar rcs lib.a $^\\n%%.o: %%.c\\n\\tcc -c $< -o $@\\n' > Makefile",
        "find . -name '*.o' -delete; make",
        "[ $((i % 5)) = 0 ] && echo \"int g$i(void) { return $i; }\" > g$i.c",
        "touch all; sed -i 's/^all:.*/all:/' Makefile",
    ),
    "npm install: the list of dependencies is lost": (
        "mkdir app && cd app && npm init -y >/dev/null && npm install --silent lodash-es semver ms picocolors",
        "cd app && rm -rf node_modules && npm install",
        "true",
        "cd app && rm package-lock.json && npm pkg delete dependencies",
    ),
    "tar: a folder was moved, and its link leads nowhere": (
        "mkdir real data && for n in $(seq 80); do head -c 5000 /dev/urandom > real/$n.bin; done && ln -s ../real data/photos && echo x > data/notes.txt",
        "tar czvhf backup.tar.gz data --ignore-failed-read; ls -l backup.tar.gz",
        "head -c $((RANDOM + 1000)) /dev/urandom > real/new$i.bin",
        "rm data/photos && mkdir data/photos",
    ),
    "git pull: somebody turned the remote's branch back": (
        "git init -q -b main up && cd up && git config user.email a@b.c && git config user.name a && for n in $(seq 30); do echo $n > file$n.txt; done"
        " && git add . && git commit -qm start && cd .. && git clone -q up copy",
        "cd copy && git pull && git log --oneline | wc -l",
        "cd up && for k in $(seq $((RANDOM % 3 + 1))); do f=file$((RANDOM % 30 + 1)).txt; for l in $(seq $((RANDOM % 20 + 1))); do echo $RANDOM >> $f; done;"
        " git commit -qam \"change $i $k\"; done",
        "cd copy && git reset -q --hard $(git rev-list --max-parents=0 HEAD) && git remote set-url origin $PWD",
    ),
}


def measure(item):
    number, (name, (setup, script, change, broken)) = item
    folder = Path(f"/work/{number}")
    folder.mkdir(parents=True)
    env = dict(os.environ, ASUSUAL_HOME=str(folder / "memory"), LC_ALL="C.UTF-8")

    def shell(text, **extra):
        return subprocess.run(["bash", "-c", text], cwd=folder, env={**env, **extra}, capture_output=True, text=True)

    def run():
        result = shell("python3 /asusual.py --json bash run.sh")
        return json.loads(result.stdout)

    done = shell(setup)
    assert done.returncode == 0, done.stderr
    (folder / "run.sh").write_text(script + "\n")
    false_alarms = []
    for i in range(1, HEALTHY + 1):
        shell(change, i=str(i))
        result = run()
        if result["exit_code"]:
            sys.exit(f"{name}: healthy run {i} failed\n" + Path(result["output_file"]).read_text()[-3000:])
        if result["findings"]:
            false_alarms.append((i, result["findings"]))
    shell(broken)
    return name, false_alarms, run()


if __name__ == "__main__":
    random.seed(1)
    with ThreadPoolExecutor(4) as pool:
        chosen = [item for item in enumerate(SCENARIOS.items()) if not sys.argv[1:] or str(item[0]) in sys.argv[1:]]
        for name, false_alarms, broken in pool.map(measure, chosen):
            print(f"\n## {name}")
            print(f"healthy runs reported: {len(false_alarms)} of {HEALTHY - 5}")
            for i, findings in false_alarms:
                for f in findings[:10]:
                    print(f"   run {i}: {f['kind']}: {f['text']}  [{f['detail']}]")
            print(f"after the break: exit code {broken['exit_code']}, findings {len(broken['findings'])}")
            for f in broken["findings"][:10]:
                print(f"   {f['kind']}: {f['text']}  [{f['detail']}]")
            sys.stdout.flush()
