#!/bin/sh
# The login-only sandbox exposes no USB devices and implements no cutter protocol.
# Report unsupported version zero rather than advertising a working bridge.
if [ "$#" = 1 ] && [ "$1" = --version ]; then
    printf '%s\n' '0.0.0-linux-unavailable'
    exit 0
fi
exit 69
