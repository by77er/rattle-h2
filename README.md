# rattle-h2

An HTTP/2 server for [Rattle](https://github.com/anthropics/rattle), with proofs. Bodies are streams both ways, with trailers and
resets. It runs over any transport, and starts no tasks of its own. [`examples/hello`](examples/hello/src/main.rt) is a whole
server. The protocol core can also be a client; its part on sockets is still to come. [VERIFICATION.md](VERIFICATION.md) lists what is proved, what is only tested, and what isn't here.

`tests/all.sh` checks the proofs and tries the example. `tests/mutations.py` breaks the code on purpose.

Measured with h2load, with 32 connections and four threads, on a desktop with other work running: 83,000 requests a second one at a time,
187,000 with 50 at once, and 1.4 GB/s of large bodies.
