# What is proved

`bazel build //core:h2_core //server:rattle_h2` checks every proof here. "Proved" means for whatever bytes the peer sends, and
whatever order things happen in. "Tested" means that `tests/all.sh` tried it.

The crate `h2_core` has the rules of the protocol. It does no input or output: bytes go in, events and bytes come out. The crate
`rattle_h2` shares one such connection between the program's tasks.

| Property | Status | Where | Relies on |
| --- | --- | --- | --- |
| Taking any input ends, never panics and reads nothing out of bounds. | Proved | all of `core` (`#![total] #![never_panics]`), and everything done under the lock in `server` | |
| A frame is read as the RFC's tables say, or gets the error they ask for. | Proved | `read_frame` in `Frames.antt` | That `Frames.antt` says what the RFC says |
| Each kind of frame with content that the server sends is read as what was meant. | Proved | `HeadsComeBack`, `FramesComeBack`, `WordsComeBack` | |
| Each event has what its frame says: a body's bytes, and the fields that the whole header block stands for. | Proved | `Takes` in `Arrivals.antt`, the contract of `step` | |
| Between two ends that are both this library's, fields and bodies come out as they went in and in the same order, whatever both programs do, however the bytes between them are split and wherever they stop. Nothing else comes out. What follows an error may be missing. | Proved | `ArrivesAsSent` in `BothEnds.antt` | That the bytes in between are carried unchanged, as TCP or TLS does |
| Huffman coding is the code of RFC 7541's Appendix B, both ways. A wrong ending is refused. | Proved | `DecodesTheCode` | The table is made from the RFC's text by `tools/tables.py` |
| Numbers, strings and whole header blocks come back as they were. | Proved | `NumbersComeBack`, `StringsComeBack`, `BlocksComeBack` | |
| The examples C.3 to C.6 of RFC 7541 are read as printed there. | Proved, by computing them | `Examples.antt` | |
| A stream only goes along the arrows of the RFC's diagram (Figure 2), and each arrow is there. | Proved | `FollowsReceived`, `FollowsSent`; for a whole connection `FollowsTheDiagram` | `Receives` and `Sends` in `Phases.antt` are the diagram |
| A frame that its stream's state doesn't allow gets the RFC's error. | Proved for each stream (`after_receiving`, `TookFrame`) | `Phases.antt`, `Streams.antt` | |
| A DATA frame never has more than the client's two windows allow, nor more than 16 KiB. | Proved | `SentData` | |
| In its whole life, a connection sends no more than 65,535 bytes of bodies and what the client has added. | Proved | `NeverSendsTooMuch` | |
| No window goes over 2³¹ − 1, also when the settings change. | Proved | the invariant of `Connection` | |
| What an event says about a stream is all that happened, and no other stream has changed. | Proved | `Says` | |
| One bad message harms one stream: whatever the fields of a request are, and if there are too many of them, the connection goes on and every other stream is as it was. | Proved | `HarmsOne` in `Alone.antt` | That the block has an end within the limits below, and that it can be decoded; an error there ends the connection, since the table is lost (4.3) |
| A response that the RFC doesn't allow isn't sent, whatever the program asks for: first interim responses, then one response, then its body, and trailers at the end. The program is told, and only that request ends. | Proved | `SpeaksWell` in `Histories.antt`, `SaysWell` | |
| The last stream that a GOAWAY names never rises (6.8). | Proved | `GoodbyesNeverRise` in `BothEnds.antt` | |
| What a program sends on a stream leaves the others as they are, and carries the stream's number. | Proved | `Sent`, `SentData`, `Split` | |
| The body that a program reads is what came for its own request: all of it, in order, and once. | Proved | `Delivers`, `Reads` | |
| Once the connection is over, no request waits for it, or can begin to. | Proved | `IsOver` | |
| A waiting request is woken when something comes for it. | **Tested** | `tests/client.py`, `tests/fuzz.py` | See below |
| The fields of a request, a response or trailers are taken exactly if the RFC allows them: names, values, pseudo-header fields, lengths that agree (8.2, 8.3). | Proved, for the checks and for the events that come of them | `request_of`, `response_of`, `all_plain` in `Messages.antt`; `Says` | That `Messages.antt` says what the RFC says |
| If a message gives a `content-length`, its body is never longer, and exactly as long if its end comes. The answer to HEAD, a 204 and a 304 have no body. | Proved | `WholeBody`, `CountsDown` and `length_due` | |
| When the program stops (`Stop`), every connection sends a GOAWAY, takes no more requests, answers those it has, and ends; one that signs up later does so at once. Handlers can learn of it (`Stop::stopped`) and the program when all are gone (`Stop::done`). | **Tested** | `stopping` in `tests/client.py` sends the example SIGTERM, and `tests/all.sh` checks that it exits by itself. It fails when `stop` tells no connection. | |
| It works with others' programs. | **Tested** | curl, the `h2` library for Python, h2load, h2spec | |

## The client's side

The same connection can be a client's, and all of the above holds for it too. `client::connect` runs it on any `Transport`, with
the same driver as the server. The program in `examples/plain` uses the core on a blocking socket, for the tests.

| Property | Status | Where |
| --- | --- | --- |
| Each request gets an odd number of its own, above all earlier ones, also after resets. | Proved | `NumbersRise` |
| No request goes out while as many are open as the server's last settings allow, or 100. | Proved | `Opened`, and `setting` for what the settings say |
| After a GOAWAY no request goes out on this connection. | Proved | `NoneAfterLeaving` |
| A GOAWAY ends the requests above its number, which may be sent again, and no other. | Proved | `Says (Leaving …)` |
| A request gets one response at most. What it is told before belongs to responses with a status below 200. | Proved | `AnsweredOnce`, `Says` |
| No body and no trailers are given for a request before its response. | Proved | `AnswerComesFirst` |
| A response, a body or an end is for the request whose stream it came on, and changes no other. An answer to a request that wasn't made ends the connection. | Proved | `Says` |
| What the program is told is what a server of another make sent, and no request is sent again that the server has done something with. | **Tested** | `tests/fuzz_client.py`, against the `h2` library for Python |
| It works with others' servers. | **Tested** | `nghttpd` and `nginx`, with limits on streams, early closes, uploads, trailers |
| The client on a transport works with this server: many bodies both ways at once, more requests than may be open, requests that are given up, and leaving in good order. | **Tested** | `tests/both`, with the client on the small runtime in `tests/tiny` |

A hostile server is bounded by the limits below. A server that refuses each request doesn't end the connection by that alone, so
how often to try again is up to the program.

## Attacks

| Attack | Limit | Status |
| --- | --- | --- |
| Rapid reset of a server | 2,000 streams may end early at once, one more for each request that ends well, and 100 more in each second. Then the connection ends. The program can choose other numbers, and the clock that counts the seconds (`Server::with_clock`). | Proved: `EndsEarlyBounded`; tested: `rapid_reset` |
| Rapid reset of requests that take long | While the program holds 256 requests, the server refuses more, and a refused request is no work and costs nothing. So a short burst may pass, but one that goes on ends the connection: in 12 to 13 seconds for answers that take one second. | Tested: `rapid_reset_slow` |
| Many visitors on one connection, as behind a proxy, of whom some always leave | No connection ends for that, however long it lives, as long as they stay under the limit above. | Proved: `SlowIsFree` |
| Connections that ask nothing | With `Server::idle` and a clock that can wait, a connection ends in good order once it has had no open stream, no request that the program holds, and no new request for that long. Other input doesn't count, so this also lets go of a client that connects and never asks, one that only sends PINGs, and one that sends a byte at a time; a client that asks now and then stays, and so does one that only listens to a response that the server goes on sending, such as server-sent events, however slowly. Without it, there is no limit. | Tested: `quiet`, `chatty`, `trickle`, `steady`, `listening` (and `listening_long`, by name: 20 seconds between events) |
| Responses that the client never takes | With `Server::stalled` and a clock that can wait, a response's `send` or `end` that has moved nothing for that long (no window, or a connection that takes nothing) resets its stream with CANCEL and gives the handler an error; other streams go on. Futures written by hand with `poll_send` aren't limited. Without it, a handler may wait for ever, though it holds only its own stream. | Tested: `stalled`, which fails when the writer doesn't give up |
| Too many streams | 100 open at once; 256 requests that the program still holds | Proved: invariants of `Connection` and `Boxes` |
| CONTINUATION flood | 64 frames and 256 KiB for one header block. More ends the connection. | Proved: invariant of `Pending` |
| HPACK bomb | The sizes of a message's fields add up to 64 KiB at most. If it's more, only its own stream ends, but the block is still read, up to 256 KiB, since the table has to see it. The dynamic table has 4 KiB at most. | Proved: `StaysInBudget`, invariant of `Table` |
| SETTINGS and PING floods | One frame adds at most 64 bytes of output (`Took 64`). While 64 KiB wait to be sent, no input is taken. | Proved: `Took`; the stop is the first line of `State::step` |
| Bodies that the program doesn't read | 64 KiB for one request and 1 MiB for all of a connection, given back only as they are read | Proved: `held` in `State` and `Credit` |
| Empty DATA frames | They take no memory. | Proved: a body is one run of bytes |
| A client that opens no window | A response waits, and holds what the program gave it. How long is up to the program, which can put a time limit around `send`. | By design |
| A slow or silent client | The same: how long to wait is up to the program. | By design |

## What isn't proved, and why

- **That waiting tasks are woken.** The proofs say what is there for each request, and that nobody can wait on a connection
  that is over. They don't say that the waker which was kept is the one that is called. The code takes it in the same step
  that adds something to wait for. The fuzzer found a mistake of this kind, before `IsOver` was stated.
- **The async functions around the lock** in `request.rt` and `server.rt` are proved to stay in bounds. That they
  call the shared state in the right order is tested. They may panic if the program's own waker does.
- **Memory in all.** Each limit above is proved, but not one number for the whole process. In a fuzzing run of 31,000 connections it was 17 MiB at most.
- **Time.** Finding a stream or a request looks through at most 100 or 256 of them.

## Trusted

- Rattle, its checker and its standard library, with what they rest on.
- No axioms, no `unsafe`, and no clause that is skipped or only checked when it runs.
- The specifications in `core/specs` and `server/specs` say what the RFCs say. They are there to be read. `tests/mutations.py`
  breaks the code in 95 ways, and a proof refuses each.

## Not here

TLS, so clients have to know that it is HTTP/2 ("prior knowledge"). The upgrade from HTTP/1.1, which RFC 9113 has dropped. Server
push: a client turns it off, and a push then ends the connection. Priorities are read and ignored. h2spec, written for the older RFC 7540, has two cases that want an error for a stream
that depends on itself; RFC 9113 has dropped that rule.
