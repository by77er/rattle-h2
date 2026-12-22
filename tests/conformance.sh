#!/bin/bash
# h2spec against the example server: tests/conformance.sh H2SPEC [PORT]
#
# h2spec is written for RFC 7540, which RFC 9113 replaces. Two cases want an error for a stream that depends on itself.
# RFC 9113 (5.3.2) has dropped that rule along with the priorities, and says that the fields are to be ignored. Any
# other failure is one.
#
# The cases on flow control need a response with a body, and the one on the number of streams needs requests that stay
# open, so they get other pages than the rest. So does the case that makes a stream's window too large: on a page that is
# answered at once, the stream may have ended by then, and then the frames are to be ignored (5.1).
#
# h2spec's TLS stops at 1.2. For a server that speaks HTTP/2 over TLS 1.3 only, put tests/relay.py in front of it and give
# this script the relay's port: tests/relay.py 7020 SERVER_PORT ROOTS.pem & tests/conformance.sh H2SPEC 7020
spec=$1 port=${2:-7008} out=$(mktemp -d)
"$spec" -p "$port" -P /echo --timeout 1 > "$out/all" &
"$spec" -p "$port" -P / --timeout 1 generic http2/6.9 http2/6.9.1 http2/6.9.2 > "$out/bodies" &
"$spec" -p "$port" -P /slow --timeout 1 http2/5.1.2 http2/6.9.1/3 > "$out/streams" &
wait
for part in all bodies streams; do
    summary=$(grep -a 'tests,' "$out/$part") || { echo "h2spec didn't run: $(head -c 300 "$out/$part")"; exit 1; }
    echo "$part: $summary"
done
failed=$(cat "$out"/bodies "$out"/streams "$out"/all | tr '\r' '\n' | grep -a '×' | sed 's/^.*× [0-9]*: //' | sort -u \
    | grep -v 'HEADERS frame that depends on itself\|PRIORITY frame that depend on itself')
if grep -aq '2 passed' "$out/streams"; then
    failed=$(grep -v 'advertised concurrent stream limit\|above 2^31-1 on a stream' <<< "$failed")
fi
rm -r "$out"
if [ -n "$failed" ]; then echo "failed: $failed"; exit 1; fi
echo "every case passes, but for the two that RFC 9113 has dropped"
