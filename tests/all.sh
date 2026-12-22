#!/bin/bash
# Checks every proof, and then tries the example server with what can be found of these:
#   H2SPEC   the program h2spec, from github.com/summerwind/h2spec
#   WHEELS   a folder with the wheels of h2, hpack and hyperframe from PyPI
# tests/mutations.py is apart, since it takes a quarter of an hour.
set -e
cd "$(dirname "$0")/.."
tests/dependencies.sh
nice bazel build //core:h2_core //server:rattle_h2 //examples/hello:hello //examples/plain:plain //tests/both:both
bazel-bin/examples/hello/hello & server=$!
trap 'kill $server 2>/dev/null || true' EXIT
sleep 0.5
bazel-bin/examples/plain/plain 7008 200 GET / 0 POST /echo 100000 GET /large 0 | grep -c ^done | grep -qx 600 && echo "ok our client"
bazel-bin/tests/both/both 7008
curl -sS -m 5 --http2-prior-knowledge http://127.0.0.1:7008/ | grep -q "Hello from Rattle!" && echo "ok curl"
if [ -n "$H2SPEC" ]; then tests/conformance.sh "$H2SPEC"; fi
if [ -n "$WHEELS" ]; then
    export PYTHONPATH=$(ls "$WHEELS"/*.whl | paste -sd:)
    SERVER_PID=$server tests/client.py 7008
    tests/fuzz.py 7008 40 $server "$RANDOM"
    tests/fuzz_client.py bazel-bin/examples/plain/plain 40 "$RANDOM"
    # It sends the server SIGTERM, after which it has to exit by itself.
    SERVER_PID=$server tests/client.py 7008 stopping
    for _ in $(seq 1 50); do kill -0 $server 2>/dev/null || break; sleep 0.1; done
    if kill -0 $server 2>/dev/null; then echo "the server didn't exit after it stopped"; exit 1; fi
    echo "ok the server exited after it stopped"
fi
