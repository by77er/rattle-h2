#!/bin/bash
# Checks that the libraries don't need a runtime. Only examples and tests may name one.
cd "$(dirname "$0")/.."
found=$(bazel query --ui_event_filters=-info --noshow_progress \
    'filter("rattle_async", deps(//core:all + //server:all))') || exit 1
if [ -n "$found" ]; then echo "a library depends on the runtime:"; echo "$found"; exit 1; fi
echo "no library depends on a runtime"
