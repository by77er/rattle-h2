# What is proved

`bazel build //core:h2_core //server:rattle_h2` checks every proof here. "Proved" means for whatever bytes a client sends, and
whatever order things happen in. "Tested" means that `tests/all.sh` tried it.

The crate `h2_core` has the rules of the protocol. It does no input or output: bytes go in, events and bytes come out. The crate
`rattle_h2` shares one such connection between the program's tasks.

| Property | Status | Where | Relies on |
| --- | --- | --- | --- |
| Taking any input ends, never panics and reads nothing out of bounds. | Proved | all of `core` (`#![total] #![never_panics]`), and everything done under the lock in `server` | |
| A frame is read as the RFC's tables say, or gets the error they ask for. | Proved | `read_frame` in `Frames.antt` | That `Frames.antt` says what the RFC says |
| Each kind of frame with content that the server sends is read as what was meant. | Proved | `HeadsComeBack`, `FramesComeBack`, `WordsComeBack` | |
| Huffman coding is the code of RFC 7541's Appendix B, both ways. A wrong ending is refused. | Proved | `DecodesTheCode` | The table is made from the RFC's text by `tools/tables.py` |
| Numbers, strings and whole header blocks come back as they were. | Proved | `NumbersComeBack`, `StringsComeBack`, `BlocksComeBack` | |
| The examples C.3 to C.6 of RFC 7541 are read as printed there. | Proved, by computing them | `Examples.antt` | |
| A stream only goes along the arrows of the RFC's diagram (Figure 2), and each arrow is there. | Proved | `FollowsReceived`, `FollowsSent`; for a whole connection `FollowsTheDiagram` | `Receives` and `Sends` in `Phases.antt` are the diagram |
| A frame that its stream's state doesn't allow gets the RFC's error. | Proved for each stream (`after_receiving`, `TookFrame`) | `Phases.antt`, `Streams.antt` | |
| A DATA frame never has more than the client's two windows allow, nor more than 16 KiB. | Proved | `SentData` | |
| In its whole life, a connection sends no more than 65,535 bytes of bodies and what the client has added. | Proved | `NeverSendsTooMuch` | |
| No window goes over 2³¹ − 1, also when the settings change. | Proved | the invariant of `Connection` | |
| What an event says about a stream is all that happened, and no other stream has changed. | Proved | `Says` | |
| What a program sends on a stream leaves the others as they are, and carries the stream's number. | Proved | `Sent`, `SentData`, `Split` | |
| The body that a program reads is what came for its own request: all of it, in order, and once. | Proved | `Delivers`, `Reads` | |
| Once the connection is over, no request waits for it, or can begin to. | Proved | `IsOver` | |
| A waiting request is woken when something comes for it. | **Tested** | `tests/client.py`, `tests/fuzz.py` | See below |
| What a request says about itself is well formed (8.2, 8.3). | **Tested** | h2spec, on `message.rt` | |
| It works with others' programs. | **Tested** | curl, the `h2` library for Python, h2load, h2spec | |

## Attacks

| Attack | Limit | Status |
| --- | --- | --- |
| Rapid reset | 200 streams may end early, and one more for each request that ends well or that the program forgives. Then the connection ends. | Proved: `EndsEarlyBounded` |
| Too many streams | 100 open at once; 256 requests that the program still holds | Proved: invariants of `Connection` and `Boxes` |
| CONTINUATION flood | 64 frames and 64 KiB for one header block | Proved: invariant of `Pending` |
| HPACK bomb | The sizes of a block's fields add up to 64 KiB at most, and the dynamic table to 4 KiB. | Proved: `StaysInBudget`, invariant of `Table` |
| SETTINGS and PING floods | One frame adds at most 64 bytes of output (`Took 64`). While 64 KiB wait to be sent, no input is taken. | Proved: `Took`; the stop is the first line of `State::step` |
| Bodies that the program doesn't read | 64 KiB for one request and 1 MiB for all of a connection, given back only as they are read | Proved: `held` in `State` and `Credit` |
| Empty DATA frames | They take no memory. | Proved: a body is one run of bytes |
| A client that opens no window | A response waits, and holds what the program gave it. How long is up to the program, which can put a time limit around `send`. | By design |
| A slow or silent client | The same: how long to wait is up to the program. | By design |

## What isn't proved, and why

- **That waiting tasks are woken.** The proofs say what is there for each request, and that nobody can wait on a connection
  that is over. They don't say that the waker which was kept is the one that is called. The code takes it in the same step
  that adds something to wait for. The fuzzer found a mistake of this kind, before `IsOver` was stated.
- **That a malformed request is always refused.** `message.rt` is proved to end and not to panic. That its checks are those
  of the RFC is only tested.
- **The async functions around the lock** in `request.rt` and `server.rt` are proved to stay in bounds. That they
  call the shared state in the right order is tested. They may panic if the program's own waker does.
- **Memory in all.** Each limit above is proved, but not one number for the whole process. In a fuzzing run of 31,000 connections it was 17 MiB at most.
- **Time.** Finding a stream or a request looks through at most 100 or 256 of them.

## Trusted

- Rattle, its checker and its standard library, with what they rest on.
- No axioms, no `unsafe`, and no clause that is skipped or only checked when it runs.
- The specifications in `core/specs` and `server/specs` say what the RFCs say. They are there to be read. `tests/mutations.py`
  breaks the code in 39 ways, and a proof refuses each.

## Not here

TLS, so clients have to know that it is HTTP/2 ("prior knowledge"). The upgrade from HTTP/1.1, which RFC 9113 has dropped. Server
push. Priorities are read and ignored. h2spec, written for the older RFC 7540, has two cases that want an error for a stream
that depends on itself; RFC 9113 has dropped that rule.
