#!/usr/bin/env python3
"""Breaks the code in many ways, and checks that a proof refuses each one.

Run it from the repository's root:  tests/mutations.py [word]
With a word, it runs only the mutations whose names have it. It changes only a copy of the sources.
JOBS says how many run at once, at first 3. Each takes up to 1.6 GB of memory, and some space in TMPDIR.
"""

import concurrent.futures
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

CONNECTION, STREAM, STREAMS = "core/src/connection.rt", "core/src/stream.rt", "core/src/streams.rt"
FLOW, FRAME, PHASE = "core/src/flow.rt", "core/src/frame.rt", "core/src/phase.rt"
BLOCK, TABLE, HUFFMAN = "core/src/hpack/block.rt", "core/src/hpack/table.rt", "core/src/huffman.rt"
NUMBER, MESSAGE = "core/src/hpack/number.rt", "core/src/message.rt"
BOXES, STATE, SERVER = "server/src/boxes.rt", "server/src/mailbox.rt", "server/src/server.rt"

# What it breaks, the file, the text to replace, and the new text.
MUTATIONS = [
    ("a DATA frame may pass the connection's window", CONNECTION,
     "least(least(self.window.room(START), one.window.room(self.start)), MOST_PAYLOAD)",
     "least(one.window.room(self.start), MOST_PAYLOAD)"),
    ("a DATA frame may pass the stream's window", CONNECTION,
     "least(least(self.window.room(START), one.window.room(self.start)), MOST_PAYLOAD)",
     "least(self.window.room(START), MOST_PAYLOAD)"),
    ("a DATA frame may be too long", CONNECTION,
     "least(least(self.window.room(START), one.window.room(self.start)), MOST_PAYLOAD)",
     "least(self.window.room(START), one.window.room(self.start))"),
    ("bytes that are sent aren't taken off the connection's window", CONNECTION, "        self.window.spend(START, count);\n", ""),
    ("bytes that are sent aren't taken off the stream's window", CONNECTION, "        one.window.spend(self.start, count);\n", ""),
    ("DATA goes to another stream", CONNECTION,
     "kind: 0, flags: if ends { 1 } else { 0 }, stream }", "kind: 0, flags: if ends { 1 } else { 0 }, stream: 1 }"),
    ("every DATA frame ends its stream", CONNECTION,
     "kind: 0, flags: if ends { 1 } else { 0 }, stream }", "kind: 0, flags: 1, stream }"),
    ("a window may overflow", FLOW, "MAX as u64 + self.below as u64", "MAX as u64 + self.below as u64 + 1"),
    ("a window update counts twice", FLOW, "self.below -= by;", "self.below -= by / 2;"),
    ("new settings may push a window over its limit", CONNECTION, "value > crate::flow::MAX || !self.streams.all_fit(value)", "value > crate::flow::MAX"),
    ("more streams than allowed", CONNECTION, "self.leaving || self.streams.len() >= MOST_STREAMS", "self.leaving"),
    ("a header block has no limit", CONNECTION, "pending.parts >= MOST_PARTS || part.len() > MOST_BLOCK - pending.block.len()", "pending.parts >= MOST_PARTS"),
    ("CONTINUATION frames have no limit", CONNECTION, "pending.parts >= MOST_PARTS || part.len()", "part.len()"),
    ("streams that end early aren't counted", "core/src/patience.rt", "        self.left -= 1;\n", ""),
    ("points come back too fast", "core/src/patience.rt", "let count = (now - self.since) / self.every as u64;", "let count = now - self.since;"),
    ("points never come back", "core/src/patience.rt", "self.left = if count < room as u64 { self.left + count as u32 } else { self.most };", "self.left = if count < room as u64 { self.left } else { self.left + (room - room) };"),
    ("the same time gives points twice", "core/src/patience.rt", "        self.since += count * self.every as u64;\n", ""),
    ("a rest of the time is lost", "core/src/patience.rt", "self.since += count * self.every as u64;", "self.since = now;"),
    ("the last stream of a GOAWAY may rise", CONNECTION, "        if last < self.said {\n            self.said = last;\n        }\n", "        self.said = last;\n"),
    ("fields that are too large end the connection", CONNECTION, "            self.streams.pass(stream);\n            return Err(Fault::OfStream(stream, ENHANCE_YOUR_CALM));", "            self.streams.pass(stream);\n            return Err(Fault::OfConnection(ENHANCE_YOUR_CALM));"),
    ("a request may have fields of any size", CONNECTION, "            self.streams.pass(stream);\n            return Err(Fault::OfStream(stream, ENHANCE_YOUR_CALM));", "            self.streams.pass(stream);"),
    ("a wrong response is sent", CONNECTION, "            let Some(status) = message::check_response(fields) else {\n                return false;\n            };\n            if status.is_interim && ends", "            let status = message::check_response(fields).unwrap_or(message::Status { is_interim: false, is_empty: false, length: None });\n            if status.is_interim && ends"),
    ("wrong trailers are sent", CONNECTION, "} else if !ends || !message::check_trailers(fields) {", "} else if !ends {"),
    ("a body goes out before its response", CONNECTION, "        if one.owes {\n            return None;\n        }\n", ""),
    ("a refused request is taken later", CONNECTION, "        if self.leaving || self.streams.len() >= MOST_STREAMS {\n            self.streams.pass(stream);\n", "        if self.leaving || self.streams.len() >= MOST_STREAMS {\n"),
    ("a connection remembers too many streams", CONNECTION, "self.forgotten.len() >= MOST_FORGOTTEN", "self.forgotten.len() > MOST_FORGOTTEN"),
    ("an error of one stream closes nothing", CONNECTION, "        self.streams.remove(stream);\n        Event::Gone", "        Event::Gone"),
    ("the client may send more than its window", STREAM, "        if count > self.left {\n            return false;\n        }\n", ""),
    ("a body that nobody consumed is given back", CONNECTION, "self.consumed(stream, whole as usize - data.len());", "self.consumed(stream, whole as usize);"),
    ("a trailer doesn't end the request", STREAM, "|| !ends || !self.count(0, true)", "|| !self.count(0, true)"),
    ("a frame is taken before it is whole", CONNECTION, "        if input.len() < whole {\n            return (0, Event::Wait);\n        }\n", ""),
    ("a stream may be used after its end", PHASE, "(Phase::HalfClosedRemote, Act::Fields(_) | Act::Content(_)) => Err(Fault::OfStream(stream, STREAM_CLOSED)),",
     "(Phase::HalfClosedRemote, Act::Fields(_) | Act::Content(_)) => Ok(Phase::HalfClosedRemote),"),
    ("DATA on an idle stream has the wrong error", PHASE, "(Phase::Idle, _) => Err(Fault::OfConnection(PROTOCOL_ERROR))", "(Phase::Idle, _) => Err(Fault::OfConnection(STREAM_CLOSED))"),
    ("this side may send after its end", PHASE, "(Phase::HalfClosedLocal, Act::Fields(_) | Act::Content(_)) => None", "(Phase::HalfClosedLocal, Act::Fields(_) | Act::Content(_)) => Some(phase)"),
    ("the wrong stream is found", STREAMS, "if self.list[place].id == id {", "if self.list[place].id >= id {"),
    ("a closed stream stays", STREAMS, "                self.remove_at(place);\n            } else {", "            } else {"),
    ("padding is taken for data", FRAME, "Ok(&payload[1..payload.len() - padding])", "Ok(&payload[1..])"),
    ("the reserved bit counts", FRAME, "word_at(bytes, 5) % 0x8000_0000", "word_at(bytes, 5)"),
    ("a PUSH_PROMISE from a client passes", FRAME, "5 => Err(PROTOCOL),", "5 => Ok(Frame::Unknown),"),
    ("a window update of nothing passes", FRAME, "if by == 0 {", "if by == 0 && stream == 0 {"),
    ("the dynamic table forgets its limit", TABLE, "while self.size > room && ", "while self.size > room + 1 && "),
    ("a name may have upper case", MESSAGE, "b'a'..=b'z' | b'0'", "b'A'..=b'Z' | b'a'..=b'z' | b'0'"),
    ("a name may be empty", MESSAGE, "let mut is_right = name.len() > 0;", "let mut is_right = true;"),
    ("a value may have a line's end", MESSAGE, " && octet != b'\\r'", ""),
    ("a value may end with a space", MESSAGE, " && !is_space(value[value.len() - 1])", ""),
    ("a message may have transfer-encoding", MESSAGE, "        || is(name, b\"transfer-encoding\")\n", ""),
    ("two lengths may differ", MESSAGE, " && earlier != given", " && earlier > given"),
    ("a length may have other signs", MESSAGE, "octet < b'0' || octet > b'9' {", "octet > b'9' || octet < b'+' {"),
    ("a second path passes", MESSAGE, "_ => Found::Several,", "other => other,"),
    ("a pseudo-header field may be unknown", MESSAGE, "        are_right = are_right\n            && (is(name, b\":method\") || is(name, b\":scheme\") || is(name, b\":path\") || is(name, b\":authority\"))\n            &&", "        are_right = are_right &&"),
    ("a path may be empty", MESSAGE, " && path.len() > 0", ""),
    ("CONNECT may have a path", MESSAGE, "if !is(method, b\"CONNECT\") && method.len() > 0", "if method.len() > 0"),
    ("a response may say 101", MESSAGE, " || a == b'1' && b == b'0' && c == b'1'", ""),
    ("malformed trailers pass", CONNECTION, "message::check_trailers(&fields)", "true"),
    ("a malformed response passes", CONNECTION, "let Some(status) = message::check_response(&fields) else {\n            return Err(Fault::OfStream(stream, PROTOCOL_ERROR));\n        };", "let status = message::check_response(&fields).unwrap_or(message::Status { is_interim: false, is_empty: false, length: None });"),
    ("a body may end before its length", STREAM, "!ends || missing == count as u64", "true"),
    ("the bytes of a body aren't counted", STREAM, "self.missing = Some(missing - count as u64);", "self.missing = Some(missing);"),
    ("the length of an answer to HEAD counts", STREAM, "if self.part == Part::HeadOnly || status.is_empty", "if status.is_empty"),
    ("a request's length is lost", CONNECTION, "credit: Credit::new(START), missing, part: Part::Body", "credit: Credit::new(START), missing: None, part: Part::Body"),
    # A client's side
    ("a client opens more streams than the server takes", CONNECTION, "self.streams.len() < self.limit as usize\n            && ", ""),
    ("a client opens more streams than its memory allows", CONNECTION, "\n            && self.streams.len() < MOST_STREAMS", ""),
    ("a client opens a stream after a GOAWAY", CONNECTION, "self.is_client && !self.leaving && self.failed.is_none() && self.streams.len()", "self.is_client && self.failed.is_none() && self.streams.len()"),
    ("a GOAWAY is forgotten", CONNECTION, "        self.leaving = true;\n        self.streams.cut(last);", "        self.streams.cut(last);"),
    ("a server opens a stream", CONNECTION, "self.is_client && !self.leaving && self.failed.is_none() && self.streams.len()", "!self.leaving && self.failed.is_none() && self.streams.len()"),
    ("a client uses an even number", CONNECTION, "let stream = last + 1 + last % 2;", "let stream = last + 1;"),
    ("a client uses a number again", CONNECTION, "let stream = last + 1 + last % 2;", "let stream = if last > 0 { last } else { 1 };"),
    ("a request goes to another stream", CONNECTION, "put_fields(&mut self.out, stream, fields, ends);\n        Some(stream)", "put_fields(&mut self.out, last, fields, ends);\n        Some(stream)"),
    ("the limit on streams is read from another setting", CONNECTION, "if name == 3 {", "if name == 6 {"),
    ("the limit on streams doesn't count", CONNECTION, "        self.limit = limit;\n", ""),
    ("a GOAWAY closes the last stream that the server took", STREAMS, "self.list[self.list.len() - 1].id > last", "self.list[self.list.len() - 1].id >= last"),
    ("a GOAWAY leaves streams that the server never took", STREAMS, "self.list[self.list.len() - 1].id > last", "self.list[self.list.len() - 1].id > last + 2"),
    ("a second response passes", STREAM, "        self.part = Part::Body;\n", ""),
    ("a body passes before its response", STREAM, "        if self.part != Part::Body {\n            return Err(Fault::OfStream(self.id, PROTOCOL_ERROR));\n        }\n", ""),
    ("trailers pass before their response", STREAM, "self.part != Part::Body || !ends", "!ends"),
    ("an early response ends the wait", CONNECTION, "return Ok(Event::Interim { stream, fields });", "return Ok(Event::Response { stream, fields, ends });"),
    ("an answer to nothing passes", CONNECTION, "            Err(Fault::OfConnection(PROTOCOL_ERROR))\n        } else {\n            self.take_request", "            self.take_request(pending.stream, fields, pending.ends)\n        } else {\n            self.take_request"),
    ("a request gets another one's bytes", BOXES, "if self.list[place].stream == stream {\n                return Some(", "if true {\n                return Some("),
    ("bytes of a body are lost", STATE, "            one.body.extend_from_slice(&bytes);\n", ""),
    ("the end of a body is lost", STATE, "            one.body.extend_from_slice(&bytes);\n            one.has_ended = ends;\n", "            one.body.extend_from_slice(&bytes);\n"),
    ("bytes are read twice", STATE, "std::mem::take(&mut one.body)", "one.body.clone()"),
    ("a body is given back before it is read", STATE, "            one.has_ended = ends;\n            wakers", "            one.has_ended = ends;\n            self.core.consumed(stream, bytes.len());\n            wakers"),
    ("a waker is dropped under the lock", STATE, "        wakers.take(&mut one.writer);\n        one.writer = Some(waker);", "        one.writer = Some(waker);"),
    ("a request may wait on a connection that is over", STATE, "        self.core.close(code);\n", ""),
    ("one request isn't told of the end", BOXES, "        if one.reset.is_none() {\n            one.reset = Some(code);\n        }\n", ""),
    ("more input is taken than there is", "server/src/drive.rt", "            self.used += used;", "            self.used += used + 1;"),
    # What one end sends is what the other gets
    ("a body's bytes come out as others", "core/src/connection.rt", "bytes: data.to_vec(), ends }", "bytes: vec![0; data.len()], ends }"),
    ("a body's end isn't told", "core/src/connection.rt", "bytes: data.to_vec(), ends }", "bytes: data.to_vec(), ends: false }"),
    ("a response is given without its fields", "core/src/connection.rt", "Ok(Event::Response { stream, fields, ends })", "Ok(Event::Response { stream, fields: Vec::new(), ends })"),
    ("trailers are given to another stream", "core/src/connection.rt", "Ok(Event::Trailers { stream, fields })", "Ok(Event::Trailers { stream: stream + 2, fields })"),
    ("a part of a block is lost", "core/src/connection.rt", "        if !is_whole {\n            self.pending = Some(pending);", "        if !is_whole {\n            pending.block = part.to_vec();\n            self.pending = Some(pending);"),
    ("a frame is taken by its payload's length", "core/src/connection.rt", "        (whole, self.take_or_end(", "        (whole - HEAD_LENGTH, self.take_or_end("),
    ("a frame says that it's longer than it is", CONNECTION, "Head { length: payload.len() as u32, kind, flags, stream: 0 }.put(out);", "Head { length: payload.len() as u32 + 1, kind, flags, stream: 0 }.put(out);"),
    ("the settings come before the preface", CONNECTION, "joined(&PREFACE, &connection.out)", "joined(&connection.out, &PREFACE)"),
    ("a client's settings aren't sent", CONNECTION, "connection.out = joined(&PREFACE, &connection.out);", "connection.out = joined(&PREFACE, &PREFACE);"),
    ("a GOAWAY loses its last word", CONNECTION, "    put_word(out, last);\n    put_word(out, code);", "    put_word(out, last);"),
]

CRATES = {"core": "h2_core", "server": "rattle_h2"}


def refusal(root, work, mutation):
    """The first error that the broken code gives, or none if it passes."""
    name, file, old, new = mutation
    package = file.split("/")[0]
    trial = f"{CRATES[package]}.dev"
    runfiles = root / "bazel-bin" / package / f"{trial}.runfiles"
    copy = pathlib.Path(tempfile.mkdtemp(dir=work))
    shutil.copytree(runfiles / "_main", copy / "_main")
    for entry in runfiles.iterdir():
        if entry.name not in ("_main", "MANIFEST"):
            (copy / entry.name).symlink_to(entry)
    path = copy / "_main" / file
    source = path.read_text()
    if source.count(old) != 1:
        return f"BAD MUTATION: its text is there {source.count(old)} times"
    source = source.replace(old, new)
    path.chmod(0o644)
    path.write_text(source)
    run = subprocess.run(
        ["nice", "-n", "15", f"{package}/{trial}"], cwd=copy / "_main", text=True, capture_output=True,
        env={**os.environ, "RATTLE_DEV_STATE": str(copy / "state")}, check=False)
    output = run.stdout + run.stderr
    shutil.rmtree(copy, ignore_errors=True)
    if run.returncode == 0:
        return None
    if len(sys.argv) > 1:
        print(output)
    errors = [line for line in output.splitlines() if line.startswith("error")]
    return errors[0] if errors else output[:300]


def main():
    root = pathlib.Path(__file__).resolve().parent.parent
    word = sys.argv[1] if len(sys.argv) > 1 else ""
    chosen = [mutation for mutation in MUTATIONS if word in mutation[0]]
    for package, crate in CRATES.items():
        subprocess.run(["bazel", "run", "--ui_event_filters=-info", "--noshow_progress", f"//{package}:{crate}.dev"],
                       cwd=root, check=True, stdout=subprocess.DEVNULL)
    missed = 0
    with tempfile.TemporaryDirectory() as work, concurrent.futures.ThreadPoolExecutor(int(os.environ.get("JOBS", "3"))) as pool:
        for mutation, error in zip(chosen, pool.map(lambda it: refusal(root, work, it), chosen)):
            if error is None or error.startswith("BAD"):
                missed += 1
                print(f"MISSED   {mutation[0]}: {error or 'the broken code passes'}")
            else:
                print(f"refused  {mutation[0]}\n           {error[:150]}")
    print(f"{len(chosen) - missed} of {len(chosen)} broken versions were refused")
    sys.exit(missed != 0)


main()
