#!/bin/sh
set -eu
test "$#" -eq 1
dest=$(cd "$1" && pwd)
test ! -e "$dest/coredns"
tmp=$(mktemp -d)
cd "$tmp"
go mod download github.com/coredns/coredns@v1.15.0
source_dir="$(go env GOMODCACHE)/github.com/coredns/coredns@v1.15.0"
trap 'rm -f "$tmp/main.go" && rmdir "$tmp"' EXIT
cat > main.go <<'EOF'
package main

import (
    "github.com/coredns/coredns/coremain"
    _ "github.com/coredns/coredns/plugin/bind"
    _ "github.com/coredns/coredns/plugin/cache"
    _ "github.com/coredns/coredns/plugin/errors"
    _ "github.com/coredns/coredns/plugin/forward"
    _ "github.com/coredns/coredns/plugin/health"
    _ "github.com/coredns/coredns/plugin/hosts"
    _ "github.com/coredns/coredns/plugin/kubernetes"
    _ "github.com/coredns/coredns/plugin/loadbalance"
    _ "github.com/coredns/coredns/plugin/log"
    _ "github.com/coredns/coredns/plugin/loop"
    _ "github.com/coredns/coredns/plugin/metrics"
    _ "github.com/coredns/coredns/plugin/ready"
    _ "github.com/coredns/coredns/plugin/reload"
)

func main() { coremain.Run() }
EOF
cd "$source_dir"
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false -ldflags='-s -w -buildid=' -o "$dest/coredns" "$tmp/main.go"
