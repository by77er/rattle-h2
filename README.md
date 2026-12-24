# rattle-h2

HTTP/2 (RFC 9113, with HPACK, RFC 7541) for [Rattle](https://github.com/anthropics/rattle): a server and a client, with proofs.
Bodies are streams both ways, with trailers and resets. It runs over any byte stream that implements
[`rattle_transport::Transport`](https://github.com/by77er/rattle-transport), such as a TCP socket or a TLS session, and starts no
tasks of its own, so it works with any executor. [VERIFICATION.md](VERIFICATION.md) lists what is proved, what is only tested,
and what isn't here.

**This is a research project.** It is unofficial, and not affiliated with or endorsed by Anthropic. It is built on Rattle, a
research preview with known holes, and isn't meant for production.

**Documentation:** [`rattle_h2`](https://by77er.github.io/rattle-doc/rattle_h2/0.1.0/rattle_h2/) · [`h2_core`](https://by77er.github.io/rattle-doc/rattle_h2/0.1.0/h2_core/), made by [rattle-doc](https://github.com/by77er/rattle-doc): each item's contract and whether it is proved.

## A server

```rust
use rattle_async::Handle;
use rattle_h2::{Field, Request, Reset, Response, Server, Transport};

fn field(name: &[u8], value: &[u8]) -> Field {
    Field { name: name.to_vec(), value: value.to_vec() }
}

#[partial]
#[unconfined]
async fn answer(request: Request, response: Response) -> Result<(), Reset> {
    match request.get(b":path") {
        Some(b"/") => response.send(&[field(b":status", b"200")])?.end(b"Hello!\n").await,
        _ => response.send_empty(&[field(b":status", b"404")]),
    }
}

/// One connection. `accept` also moves its bytes, so keep calling it, and answer each request in a task of its own.
#[partial]
#[unconfined]
async fn talk<T: Transport + Drop + Send + 'static>(handle: Handle, transport: T) {
    let mut server = Server::new(transport);
    while let Some(Ok((request, _body, response))) = server.accept().await {
        let _task = handle.spawn(answer(request, response));
    }
}
```

[`examples/hello`](examples/hello/src/main.rt) is a whole server on [rattle-async](https://github.com/by77er/rattle-async): it
listens, runs one task per connection and per request, streams bodies both ways, and lets go of connections that stay quiet
(`Server::idle`) or that never take a response (`Server::stalled`). A handler reads a body with `body.next().await`, and streams a response, such as server-sent events, with
`response.send(&fields)?` and then `send(bytes).await` for as long as it likes. `rattle_h2::client::connect` gives the client's
side of a connection; `tests/both` uses it.

To stop without dropping requests, sign each connection up to one `Stop` with `Server::stop_with(&stop)`. Then `stop.stop()`
(or `stop.stop_when(signal)`, with any future, in a task of its own) sends every connection a GOAWAY: each takes no more requests and ends once those it has are answered. A handler that would go
on for ever, such as one of server-sent events, ends when `stop.stopped()` does, and `stop.done()` ends once every connection
is gone. Wait for it as long as you are willing to, and then exit. The example does this on SIGTERM or SIGINT, with rattle-async's signals.

The limits are fixed and proved: 100 open streams, 64 KiB of request fields, 64 KiB of unread body for one request and 1 MiB for
a connection, and a Rapid Reset limit that a normal pace never reaches (`Patience`). VERIFICATION.md has the whole list.

## Build and test

You need Linux on x86-64 with AVX2, Bazel, and a built checkout of Rattle at commit
[`3237c1496`](https://github.com/anthropics/rattle/commit/3237c1496bb7566637d2bacf51c67d8c984d4e56), built as its README says, at
`../ext/rattle/rattle` beside this repository, or named with `--override_module=rattle=/path/to/rattle/rattle`.

```sh
bazel build //core:h2_core //server:rattle_h2     # checks every proof
tests/all.sh                                     # the proofs, then the example against our client, curl, h2spec and fuzzers
python3 tests/mutations.py                       # breaks the code in 95 ways, and checks that a proof refuses each
```

`tests/all.sh` uses what it finds of these: `H2SPEC`, the program [h2spec](https://github.com/summerwind/h2spec); `WHEELS`, a
folder with the wheels of `h2`, `hpack` and `hyperframe` from PyPI. The server listens on 127.0.0.1:7008.

## Versioning

Releases follow [semantic versioning](https://semver.org): the version is in `MODULE.bazel`, and each release has a tag
`vX.Y.Z` and a GitHub release. While the version is 0.x, a minor release (0.1 → 0.2) may break what uses it, and a patch
release (0.1.0 → 0.1.1) only fixes. The public API is the public items of `@rattle_h2//core:h2_core` and
`@rattle_h2//server:rattle_h2`, the contracts on those items, and the labels of those targets. A contract that asks more
of its caller, or promises less, is a breaking change. Examples, tests and tools may change in any release.

The `rat.toml` files are for [rat](https://github.com/querygraph/rat), a package manager for Rattle. A release changes the
version there too.

## Licence

Apache-2.0, as Rattle. The HPACK tables and RFC 7541's examples are generated from the RFC's text by `tools/tables.py`.
