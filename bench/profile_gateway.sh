#!/bin/sh
# Sample the bench gateway's CPU with py-spy while a load runs (`bench.run --profile`),
# and print the hottest frames by own time. Diagnostic only: nothing reads its output.
#
#   sh bench/profile_gateway.sh [seconds] > bench/results/<run>/profile.txt
set -eu
SECONDS_TO_SAMPLE="${1:-25}"
docker run --rm --pid=container:switchboard-bench-gateway-1 --cap-add SYS_PTRACE \
  python:3.14.9-slim-trixie sh -ec "
    pip install -q --disable-pip-version-check --root-user-action=ignore py-spy==0.4.4
    py-spy record --pid 1 --duration ${SECONDS_TO_SAMPLE} --rate 200 --format raw \
      --output /tmp/raw.txt --nonblocking >/dev/null 2>&1
    python3 -c '
from collections import Counter
own, total = Counter(), 0
for line in open(\"/tmp/raw.txt\"):
    stack, _, n = line.rstrip().rpartition(\" \")
    total += int(n)
    own[stack.split(\";\")[-1] or \"(native)\"] += int(n)
print(f\"py-spy 0.4.4, {total} samples at 200 Hz\")
print(\"\\nOwn time by package (the leaf frame):\")
by_package = Counter()
for frame, n in own.items():
    path = frame.rpartition(\"(\")[2]
    by_package[path.split(\"/\")[0] if \"/\" in path else \"(event loop, native)\"] += n
for package, n in by_package.most_common(10):
    print(f\"{n / total:6.1%}  {package}\")
print(\"\\nOwn time per frame:\")
for frame, n in own.most_common(25):
    print(f\"{n / total:6.1%}  {frame[:140]}\")
'"
