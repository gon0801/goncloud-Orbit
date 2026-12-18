#!/usr/bin/env bash
# uso: tgw-ab.sh work|base <comando agent-browser...>
. /Users/gon/dev/.tgw-env
export PATH=/Users/gon/.openclaw/tools/ab/node_modules/.bin:/Users/gon/.openclaw/tools/node/bin:$PATH
s=$1; shift; exec agent-browser --session tgw-$s "$@"
